import json
import logging
import os
import shutil
import signal
import subprocess
import threading
import time
from functools import lru_cache
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple

from devgit.core.git import get_workspace_root, discover_git_repos, get_enhanced_env
from devgit.core.jobs import create_job, append_job_log, complete_job, get_job, _JOBS, _JOBS_LOCK
from devgit.modules.dependencies import find_pubspecs, parse_pubspec

logger = logging.getLogger("devgit.checks")

CHECK_KINDS = ("analyze", "lint", "test")
DEFAULT_RUN_KINDS = ["analyze", "test"]
COMMAND_TIMEOUT_SECONDS = 900
_NPM_PLACEHOLDER_TEST = "no test specified"


def _which(name: str) -> Optional[str]:
    return shutil.which(name, path=get_enhanced_env().get("PATH", ""))


@lru_cache(maxsize=8)
def _python_has_pytest(python_exe: str) -> bool:
    try:
        proc = subprocess.run([python_exe, "-c", "import pytest"], capture_output=True, timeout=15)
        return proc.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _check(kind: str, label: str, command: List[str], repo: Path, cwd: Path) -> Dict[str, Any]:
    return {
        "kind": kind,
        "label": label,
        "command": command,
        "cwd": "." if cwd == repo else str(cwd.relative_to(repo)),
        "available": _which(command[0]) is not None,
    }


def _uses_flutter(pubspec: Path) -> bool:
    try:
        deps = parse_pubspec(pubspec.read_text(encoding="utf-8"))["deps"]
    except (OSError, UnicodeDecodeError):
        return False
    return any(d["kind"] == "sdk" and d["sdk"] == "flutter" for d in deps)


def detect_repo_checks(repo: Path) -> List[Dict[str, Any]]:
    """Checks from a fixed allowlist; nothing is ever read as a command from repo files."""
    checks: List[Dict[str, Any]] = []

    # Dart / Flutter: analyze once at the root (the analyzer walks subpackages),
    # or per package when only subpackages have a pubspec. Tests run per package.
    pubspecs = find_pubspecs(repo)
    if pubspecs:
        root_pubspec = repo / "pubspec.yaml"
        analyze_dirs = [repo] if root_pubspec in pubspecs else [p.parent for p in pubspecs]
        for d in analyze_dirs:
            pubspec = d / "pubspec.yaml"
            tool = "flutter" if _uses_flutter(pubspec) else "dart"
            where = "" if d == repo else f" ({d.relative_to(repo)})"
            checks.append(_check("analyze", f"{tool} analyze{where}", [tool, "analyze"], repo, d))
        for pubspec in pubspecs:
            d = pubspec.parent
            if (d / "test").is_dir():
                tool = "flutter" if _uses_flutter(pubspec) else "dart"
                where = "" if d == repo else f" ({d.relative_to(repo)})"
                checks.append(_check("test", f"{tool} test{where}", [tool, "test"], repo, d))

    # Node: only the conventional script names.
    package_json = repo / "package.json"
    if package_json.is_file():
        try:
            scripts = json.loads(package_json.read_text(encoding="utf-8")).get("scripts") or {}
        except (OSError, ValueError, AttributeError):
            scripts = {}
        if isinstance(scripts, dict):
            if "lint" in scripts:
                checks.append(_check("lint", "npm run lint", ["npm", "run", "lint"], repo, repo))
            test_script = str(scripts.get("test") or "")
            if test_script and _NPM_PLACEHOLDER_TEST not in test_script:
                checks.append(_check("test", "npm test", ["npm", "test"], repo, repo))

    # Python
    if ((repo / "pyproject.toml").is_file() or (repo / "setup.py").is_file()) and (repo / "tests").is_dir():
        python = _which("python3")
        if python and _python_has_pytest(python):
            checks.append(_check("test", "pytest", ["python3", "-m", "pytest", "-q"], repo, repo))
        else:
            checks.append(_check("test", "unittest", ["python3", "-m", "unittest", "discover", "-s", "tests"], repo, repo))

    return checks


def _resolve_repos(repo_paths) -> Tuple[Optional[List[Path]], str]:
    repos = discover_git_repos(get_workspace_root())
    if repo_paths is None or repo_paths == []:
        return repos, ""
    if not isinstance(repo_paths, list):
        return None, "repoPaths must be a list"
    selected: List[Path] = []
    for rp in repo_paths:
        target = Path(str(rp or "")).resolve()
        if target not in repos:
            return None, f"Unknown repoPath: {rp}"
        if target not in selected:
            selected.append(target)
    return selected, ""


def handle_git_checks_detect(data: dict) -> Dict[str, Any]:
    """List the analyze/lint/test commands DevGit would run for each repo."""
    repos, err = _resolve_repos(data.get("repoPaths"))
    if repos is None:
        return {"success": False, "error": err}
    return {
        "success": True,
        "repos": [{"repo": str(r), "repoName": r.name, "checks": detect_repo_checks(r)} for r in repos],
    }


def _job_stop_requested(job_id: str) -> bool:
    job = get_job(job_id)
    return bool(job and job.get("status") == "stopping")


def _record_result(job_id: str, result: Dict[str, Any]) -> None:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if job is not None:
            job.setdefault("results", []).append(result)


def _kill_tree(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (OSError, ProcessLookupError):
        proc.kill()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (OSError, ProcessLookupError):
            proc.kill()


def _run_one(job_id: str, repo: Path, check: Dict[str, Any]) -> Dict[str, Any]:
    cwd = repo if check["cwd"] == "." else repo / check["cwd"]
    env = get_enhanced_env()
    exe = shutil.which(check["command"][0], path=env.get("PATH", ""))
    cmd = [exe] + check["command"][1:] if exe else check["command"]
    result = {
        "repo": str(repo),
        "repoName": repo.name,
        "kind": check["kind"],
        "label": check["label"],
        "cwd": check["cwd"],
        "command": check["command"],
        "exitCode": None,
        "durationMs": 0,
        "status": "skipped",
    }
    append_job_log(job_id, "output", f"\n=== {repo.name} · {check['label']} ===\n$ {' '.join(check['command'])}  (in {check['cwd']})\n")
    if not exe:
        append_job_log(job_id, "output", f"⚠️  {check['command'][0]} not found on PATH — skipped.\n")
        return result

    started = time.time()
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(cwd),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            text=True,
            env=env,
            bufsize=1,
            start_new_session=True,
        )
    except OSError as e:
        append_job_log(job_id, "output", f"❌ Failed to start: {e}\n")
        result.update(status="failed", exitCode=-1)
        return result

    def read_output():
        for line in iter(proc.stdout.readline, ""):
            append_job_log(job_id, "output", line)
        proc.stdout.close()

    reader = threading.Thread(target=read_output, daemon=True)
    reader.start()

    status = None
    while True:
        try:
            proc.wait(timeout=0.5)
            break
        except subprocess.TimeoutExpired:
            if _job_stop_requested(job_id):
                _kill_tree(proc)
                status = "stopped"
                break
            if time.time() - started > COMMAND_TIMEOUT_SECONDS:
                _kill_tree(proc)
                status = "timeout"
                append_job_log(job_id, "output", f"\n⏱  Timed out after {COMMAND_TIMEOUT_SECONDS}s.\n")
                break
    reader.join(timeout=5)

    result["exitCode"] = proc.returncode
    result["durationMs"] = int((time.time() - started) * 1000)
    result["status"] = status or ("passed" if proc.returncode == 0 else "failed")
    mark = "✅" if result["status"] == "passed" else "❌"
    append_job_log(job_id, "output", f"{mark} {result['status']} (exit {proc.returncode}, {result['durationMs']} ms)\n")
    return result


def handle_git_checks_run(data: dict) -> Dict[str, Any]:
    """Run detected checks for the selected repos sequentially as a background job."""
    repo_paths = data.get("repoPaths")
    if not isinstance(repo_paths, list) or not repo_paths:
        return {"success": False, "error": "Select at least one repo (repoPaths)"}
    repos, err = _resolve_repos(repo_paths)
    if repos is None:
        return {"success": False, "error": err}

    kinds = data.get("kinds") or DEFAULT_RUN_KINDS
    if not isinstance(kinds, list) or any(k not in CHECK_KINDS for k in kinds):
        return {"success": False, "error": f"kinds must be a list of {', '.join(CHECK_KINDS)}"}
    stop_on_failure = bool(data.get("stopOnFailure"))

    plan = [(repo, c) for repo in repos for c in detect_repo_checks(repo) if c["kind"] in kinds]
    job_id = create_job(
        "checks",
        f"checks ({', '.join(kinds)}) in {len(repos)} repo(s)",
        {"repos": [str(r) for r in repos], "kinds": kinds, "results": [], "summary": {}},
    )

    def _run():
        try:
            if not plan:
                append_job_log(job_id, "output", "No checks detected for the selected repos.\n")
            stopped = False
            for repo, check in plan:
                if _job_stop_requested(job_id):
                    stopped = True
                    break
                result = _run_one(job_id, repo, check)
                _record_result(job_id, result)
                if result["status"] == "stopped":
                    stopped = True
                    break
                if stop_on_failure and result["status"] in ("failed", "timeout"):
                    append_job_log(job_id, "output", "\nStopping after first failure.\n")
                    break

            job = get_job(job_id) or {}
            results = job.get("results") or []
            summary = {s: sum(1 for r in results if r["status"] == s)
                       for s in ("passed", "failed", "skipped", "timeout", "stopped")}
            with _JOBS_LOCK:
                if job_id in _JOBS:
                    _JOBS[job_id]["summary"] = summary
            append_job_log(job_id, "output",
                           f"\n=== Summary: {summary['passed']} passed, {summary['failed'] + summary['timeout']} failed, "
                           f"{summary['skipped']} skipped ===\n")
            if stopped:
                complete_job(job_id, status="error", error_msg="Stopped by user.")
            elif summary["failed"] or summary["timeout"]:
                complete_job(job_id, status="error", error_msg=f"{summary['failed'] + summary['timeout']} check(s) failed.")
            else:
                complete_job(job_id, status="success")
        except Exception as e:
            logger.exception("Error running checks job")
            complete_job(job_id, status="error", error_msg=str(e))

    threading.Thread(target=_run, daemon=True).start()
    return {"success": True, "jobId": job_id, "planned": len(plan)}
