"""Monitor GitHub Actions workflow runs, inspect job failures, and re-run workflows."""
import urllib.error
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from devgit.core.git import discover_git_repos, get_workspace_root, run_git
from devgit.core.github import GITHUB_API_BASE, GITHUB_HOSTS, github_error_detail, github_request
from devgit.modules.pull_requests import parse_remote_url

_ALLOWED_STATUSES = {"", "completed", "in_progress", "queued", "failure", "success", "cancelled"}


def _resolve_repo(repo_path: str) -> Tuple[Optional[Path], Optional[Dict[str, Any]]]:
    if not repo_path:
        return None, {"success": False, "error": "Missing repoPath"}
    target = Path(repo_path).resolve()
    if target not in discover_git_repos(get_workspace_root()):
        return None, {"success": False, "error": "Unknown repoPath"}
    return target, None


def _github_origin(repo: Path) -> Optional[Dict[str, str]]:
    code, url, _ = run_git(repo, ["remote", "get-url", "origin"])
    if code != 0:
        return None
    parsed = parse_remote_url(url)
    if not parsed or parsed["host"] not in GITHUB_HOSTS:
        return None
    return parsed


def _fetch_repo_runs(
    repo: Path,
    origin: Dict[str, str],
    branch: str,
    status_filter: str,
    limit: int,
    token: str,
) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, str]]]:
    params: Dict[str, Any] = {"per_page": limit}
    if branch:
        params["branch"] = branch
    if status_filter:
        params["status"] = status_filter
    qs = urllib.parse.urlencode(params)
    url = f"{GITHUB_API_BASE}/repos/{origin['owner']}/{origin['repo']}/actions/runs?{qs}"

    try:
        st, body, hdrs = github_request("GET", url, token)
    except (urllib.error.URLError, OSError, ValueError) as e:
        return [], {"repo": repo.name, "repoPath": str(repo), "error": f"Could not reach GitHub: {getattr(e, 'reason', e)}"}

    if st != 200 or not isinstance(body, dict):
        err = github_error_detail(st, body, hdrs, f"listing Actions runs for {origin['owner']}/{origin['repo']}")
        return [], {"repo": repo.name, "repoPath": str(repo), "error": err["error"]}

    runs: List[Dict[str, Any]] = []
    for r in body.get("workflow_runs") or []:
        if not isinstance(r, dict):
            continue
        actor = r.get("actor") if isinstance(r.get("actor"), dict) else {}
        runs.append({
            "id": r.get("id"),
            "repo": repo.name,
            "repoPath": str(repo),
            "owner": origin["owner"],
            "repoName": origin["repo"],
            "name": str(r.get("name") or "Workflow"),
            "displayTitle": str(r.get("display_title") or ""),
            "headBranch": str(r.get("head_branch") or ""),
            "headSha": str(r.get("head_sha") or "")[:7],
            "event": str(r.get("event") or ""),
            "status": str(r.get("status") or ""),
            "conclusion": str(r.get("conclusion") or ""),
            "runNumber": r.get("run_number"),
            "htmlUrl": str(r.get("html_url") or ""),
            "actor": str(actor.get("login") or ""),
            "createdAt": str(r.get("created_at") or ""),
            "updatedAt": str(r.get("updated_at") or ""),
        })
    return runs, None


def handle_git_actions_runs(data: dict) -> Dict[str, Any]:
    """List recent GitHub Actions workflow runs for one repo or all workspace GitHub repos."""
    repo_path = str(data.get("repoPath") or "").strip()
    branch = str(data.get("branch") or "").strip()
    status_filter = str(data.get("status") or "").strip().lower()
    token = str(data.get("githubToken") or "").strip()

    if status_filter not in _ALLOWED_STATUSES:
        return {"success": False, "error": f"Invalid status filter: {status_filter}"}
    try:
        limit = max(1, min(50, int(data.get("limit") or 15)))
    except (TypeError, ValueError):
        return {"success": False, "error": "limit must be a number"}

    if repo_path and repo_path.lower() != "all":
        target, err = _resolve_repo(repo_path)
        if err:
            return err
        targets = [target]
    else:
        targets = discover_git_repos(get_workspace_root())

    github_targets: List[Tuple[Path, Dict[str, str]]] = []
    skipped: List[str] = []
    for t in targets:
        origin = _github_origin(t)
        if origin:
            github_targets.append((t, origin))
        else:
            skipped.append(t.name)

    if repo_path and repo_path.lower() != "all" and not github_targets:
        return {"success": False, "error": "Origin remote is not a recognizable github.com URL"}

    runs: List[Dict[str, Any]] = []
    repo_errors: List[Dict[str, str]] = []
    if github_targets:
        with ThreadPoolExecutor(max_workers=min(4, len(github_targets))) as pool:
            futs = [pool.submit(_fetch_repo_runs, t, origin, branch, status_filter, limit, token) for t, origin in github_targets]
            for fut in futs:
                items, r_err = fut.result()
                runs.extend(items)
                if r_err:
                    repo_errors.append(r_err)

    runs.sort(key=lambda r: r.get("updatedAt", ""), reverse=True)
    return {
        "success": True,
        "runs": runs,
        "repoCount": len(github_targets),
        "repoErrors": repo_errors,
        "skippedNonGithub": skipped,
    }


def handle_git_actions_jobs(data: dict) -> Dict[str, Any]:
    """List jobs and failing steps for a specific GitHub Actions workflow run."""
    target, err = _resolve_repo(str(data.get("repoPath") or "").strip())
    if err:
        return err
    try:
        run_id = int(data.get("runId") or 0)
    except (TypeError, ValueError):
        run_id = 0
    if run_id <= 0:
        return {"success": False, "error": "Missing or invalid runId"}

    origin = _github_origin(target)
    if not origin:
        return {"success": False, "error": "Origin remote is not a recognizable github.com URL"}

    token = str(data.get("githubToken") or "").strip()
    url = f"{GITHUB_API_BASE}/repos/{origin['owner']}/{origin['repo']}/actions/runs/{run_id}/jobs?per_page=50"
    try:
        st, body, hdrs = github_request("GET", url, token)
    except (urllib.error.URLError, OSError, ValueError) as e:
        return {"success": False, "error": f"Could not reach GitHub: {getattr(e, 'reason', e)}"}

    if st != 200 or not isinstance(body, dict):
        return github_error_detail(st, body, hdrs, f"fetching jobs for run {run_id}")

    jobs = []
    for j in body.get("jobs") or []:
        if not isinstance(j, dict):
            continue
        failed_steps = [
            str(s.get("name") or "")
            for s in (j.get("steps") or [])
            if isinstance(s, dict) and s.get("conclusion") == "failure"
        ]
        jobs.append({
            "id": j.get("id"),
            "name": str(j.get("name") or ""),
            "status": str(j.get("status") or ""),
            "conclusion": str(j.get("conclusion") or ""),
            "htmlUrl": str(j.get("html_url") or ""),
            "failedSteps": failed_steps,
        })
    return {"success": True, "runId": run_id, "jobs": jobs}


def handle_git_actions_rerun(data: dict) -> Dict[str, Any]:
    """Re-run a GitHub Actions workflow run (or failed jobs only); requires GitHub token."""
    target, err = _resolve_repo(str(data.get("repoPath") or "").strip())
    if err:
        return err
    try:
        run_id = int(data.get("runId") or 0)
    except (TypeError, ValueError):
        run_id = 0
    if run_id <= 0:
        return {"success": False, "error": "Missing or invalid runId"}

    token = str(data.get("githubToken") or "").strip()
    if not token:
        return {"success": False, "error": "A GitHub token is required to re-run workflow jobs"}

    origin = _github_origin(target)
    if not origin:
        return {"success": False, "error": "Origin remote is not a recognizable github.com URL"}

    failed_only = data.get("failedOnly", True) is not False
    suffix = "rerun-failed-jobs" if failed_only else "rerun"
    url = f"{GITHUB_API_BASE}/repos/{origin['owner']}/{origin['repo']}/actions/runs/{run_id}/{suffix}"

    try:
        st, body, hdrs = github_request("POST", url, token, payload={})
    except (urllib.error.URLError, OSError, ValueError) as e:
        return {"success": False, "error": f"Could not reach GitHub: {getattr(e, 'reason', e)}"}

    if st not in (200, 201, 202, 204):
        return github_error_detail(st, body, hdrs, f"re-running workflow run {run_id}")

    return {
        "success": True,
        "runId": run_id,
        "failedOnly": failed_only,
        "message": f"Triggered {'failed jobs re-run' if failed_only else 'full re-run'} for run #{run_id}.",
    }
