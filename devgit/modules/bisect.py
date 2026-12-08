"""Guided and automated (allowlisted-check) git bisect wizard."""
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from devgit.core.git import discover_git_repos, get_workspace_root, run_git, validate_ref
from devgit.modules.checks import detect_repo_checks

_VERDICTS = {"good", "bad", "skip", "reset"}
_CULPRIT_RE = re.compile(r"\b([0-9a-f]{7,40}) is the first ['\"]?bad['\"]? commit\b")


def _resolve_repo(repo_path: str) -> Tuple[Optional[Path], Optional[Dict[str, Any]]]:
    if not repo_path:
        return None, {"success": False, "error": "Missing repoPath"}
    target = Path(repo_path).resolve()
    if target not in discover_git_repos(get_workspace_root()):
        return None, {"success": False, "error": "Unknown repoPath"}
    return target, None


def _bisect_in_progress(repo: Path) -> bool:
    code, out, _ = run_git(repo, ["rev-parse", "--git-path", "BISECT_LOG"])
    if code != 0 or not out:
        return False
    p = Path(out.strip())
    return (p if p.is_absolute() else repo / p).exists()


def _head_info(repo: Path) -> Dict[str, str]:
    code, out, _ = run_git(repo, ["log", "-1", "--format=%h%x00%H%x00%s"])
    if code != 0 or "\x00" not in out:
        return {"short": "", "hash": "", "subject": ""}
    short, full, subject = out.split("\x00", 2)
    return {"short": short, "hash": full, "subject": subject}


def _parse_bisect_output(repo: Path, out: str, err: str) -> Dict[str, Any]:
    combined = "\n".join(p for p in (out, err) if p).strip()
    m = _CULPRIT_RE.search(combined)
    culprit = None
    if m:
        sha = m.group(1)
        c_subj, subj, _ = run_git(repo, ["log", "-1", "--format=%s", sha])
        culprit = {"hash": sha, "subject": subj.strip() if c_subj == 0 else ""}
    return {
        "culprit": culprit,
        "output": combined,
        "currentHead": _head_info(repo),
        "inProgress": _bisect_in_progress(repo),
    }


def serve_git_bisect_status(path_str: str) -> Dict[str, Any]:
    """Return current bisect state, HEAD commit, bisect log, and available allowlisted checks."""
    query = parse_qs(urlparse(path_str).query)
    repo_path = (query.get("repoPath") or [""])[0].strip()
    target, err = _resolve_repo(repo_path)
    if err:
        return err

    in_progress = _bisect_in_progress(target)
    log_text = ""
    if in_progress:
        code, out, _ = run_git(target, ["bisect", "log"])
        if code == 0:
            log_text = out

    checks = [c for c in detect_repo_checks(target) if c.get("available")]
    return {
        "success": True,
        "repoPath": str(target),
        "inProgress": in_progress,
        "currentHead": _head_info(target),
        "log": log_text,
        "availableChecks": [{"label": c["label"], "kind": c["kind"]} for c in checks],
    }


def handle_git_bisect_start(data: dict) -> Dict[str, Any]:
    """Start a git bisect session between goodRef and badRef (default HEAD)."""
    target, err = _resolve_repo(str(data.get("repoPath") or "").strip())
    if err:
        return err

    good_ref = str(data.get("goodRef") or "").strip()
    bad_ref = str(data.get("badRef") or "HEAD").strip() or "HEAD"
    for label, ref in (("goodRef", good_ref), ("badRef", bad_ref)):
        valid, reason = validate_ref(ref)
        if not valid:
            return {"success": False, "error": f"Invalid {label}: {reason}"}

    if _bisect_in_progress(target):
        return {"success": False, "error": "Bisect already in progress; reset it first."}

    _, status_out, _ = run_git(target, ["status", "--porcelain"])
    if status_out.strip():
        return {"success": False, "error": "Working tree has uncommitted changes; commit or stash before bisecting."}

    code, out, err_msg = run_git(target, ["bisect", "start", bad_ref, good_ref])
    if code != 0:
        run_git(target, ["bisect", "reset"])
        return {"success": False, "error": err_msg or out or "git bisect start failed"}

    parsed = _parse_bisect_output(target, out, err_msg)
    return {
        "success": True,
        **parsed,
        "message": f"Bisect started between {good_ref} (good) and {bad_ref} (bad).",
    }


def handle_git_bisect_step(data: dict) -> Dict[str, Any]:
    """Advance an active bisect session with verdict: good, bad, skip, or reset."""
    target, err = _resolve_repo(str(data.get("repoPath") or "").strip())
    if err:
        return err

    verdict = str(data.get("verdict") or "").strip().lower()
    if verdict not in _VERDICTS:
        return {"success": False, "error": f"verdict must be one of {', '.join(sorted(_VERDICTS))}"}

    if not _bisect_in_progress(target):
        return {"success": False, "error": "No bisect session is currently in progress."}

    code, out, err_msg = run_git(target, ["bisect", verdict])
    if code != 0:
        return {"success": False, "error": err_msg or out or f"git bisect {verdict} failed"}

    parsed = _parse_bisect_output(target, out, err_msg)
    msg = (
        "Bisect reset."
        if verdict == "reset"
        else (f"Found first bad commit {parsed['culprit']['hash']}!" if parsed["culprit"] else f"Marked commit {verdict}.")
    )
    return {"success": True, "verdict": verdict, **parsed, "message": msg}


def handle_git_bisect_auto(data: dict) -> Dict[str, Any]:
    """Run git bisect run automatically using an allowlisted check detected for this repo."""
    target, err = _resolve_repo(str(data.get("repoPath") or "").strip())
    if err:
        return err

    good_ref = str(data.get("goodRef") or "").strip()
    bad_ref = str(data.get("badRef") or "HEAD").strip() or "HEAD"
    check_label = str(data.get("checkLabel") or "").strip()
    for label, ref in (("goodRef", good_ref), ("badRef", bad_ref)):
        valid, reason = validate_ref(ref)
        if not valid:
            return {"success": False, "error": f"Invalid {label}: {reason}"}

    if _bisect_in_progress(target):
        return {"success": False, "error": "Bisect already in progress; reset it first."}

    _, status_out, _ = run_git(target, ["status", "--porcelain"])
    if status_out.strip():
        return {"success": False, "error": "Working tree has uncommitted changes; commit or stash before bisecting."}

    checks = [c for c in detect_repo_checks(target) if c.get("available")]
    chosen = next((c for c in checks if c["label"] == check_label), None)
    if not chosen:
        return {"success": False, "error": f"Unknown or unavailable check '{check_label}'"}

    code, out, err_msg = run_git(target, ["bisect", "start", bad_ref, good_ref])
    if code != 0:
        run_git(target, ["bisect", "reset"])
        return {"success": False, "error": err_msg or out or "git bisect start failed"}

    try:
        r_code, r_out, r_err = run_git(target, ["bisect", "run", *chosen["command"]], timeout=300)
        parsed = _parse_bisect_output(target, r_out, r_err)
    finally:
        run_git(target, ["bisect", "reset"])

    if r_code != 0 and not parsed["culprit"]:
        return {"success": False, "error": r_err or r_out or "git bisect run failed", "output": parsed["output"]}

    return {
        "success": True,
        "culprit": parsed["culprit"],
        "output": parsed["output"],
        "checkLabel": chosen["label"],
        "message": (
            f"Auto-bisect found first bad commit: {parsed['culprit']['hash']} ({parsed['culprit']['subject']})"
            if parsed["culprit"]
            else "Auto-bisect finished (reset)."
        ),
    }
