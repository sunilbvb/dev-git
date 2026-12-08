import json
import logging
import re
import urllib.error
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse, parse_qs

from devgit.core.git import get_workspace_root, discover_git_repos, run_git, validate_ref
from devgit.core.github import GITHUB_API_BASE, GITHUB_HOSTS, github_error_detail, github_request
from devgit.modules.changelog import read_commits, group_commits, render_groups_markdown

logger = logging.getLogger("devgit.pull_requests")

_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_BRANCH_TYPE_MAP = {
    "feature": "feat",
    "feat": "feat",
    "bugfix": "fix",
    "fix": "fix",
    "hotfix": "fix",
    "release": "chore(release)",
    "chore": "chore",
    "docs": "docs",
    "refactor": "refactor",
    "perf": "perf",
}


def parse_remote_url(url: str) -> Optional[Dict[str, str]]:
    """Parse a GitHub-style remote URL (https, scp-like ssh, ssh://) into host/owner/repo."""
    url = (url or "").strip()
    if not url:
        return None
    m = re.match(r"^[\w.-]+@(?P<host>[\w.-]+):(?P<path>[^/].*)$", url)
    if m and "://" not in url:
        host, path = m.group("host"), m.group("path")
    else:
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https", "ssh", "git"} or not parsed.hostname:
            return None
        host, path = parsed.hostname, parsed.path.lstrip("/")
    path = path.rstrip("/")
    if path.endswith(".git"):
        path = path[:-4]
    parts = path.split("/")
    if len(parts) != 2 or not all(_NAME_RE.match(p) for p in parts):
        return None
    return {"host": host.lower(), "owner": parts[0], "repo": parts[1]}


def _api_base(host: str) -> str:
    # The saved token is a github.com token; never send it to a host taken from a remote URL.
    if host not in GITHUB_HOSTS:
        raise ValueError(f"Pull requests are only supported for github.com remotes (origin host: {host})")
    return GITHUB_API_BASE


def _resolve_repo(repo_path: str):
    if not repo_path:
        return None, {"success": False, "error": "Missing repoPath"}
    target = Path(repo_path).resolve()
    if target not in discover_git_repos(get_workspace_root()):
        return None, {"success": False, "error": "Unknown repoPath"}
    return target, None


def _ref_exists(target: Path, ref: str) -> bool:
    return run_git(target, ["rev-parse", "-q", "--verify", ref])[0] == 0


def _default_base(target: Path) -> str:
    for name in ("develop", "main", "master"):
        if _ref_exists(target, f"refs/heads/{name}") or _ref_exists(target, f"refs/remotes/origin/{name}"):
            return name
    return ""


def _log_ref(target: Path, branch: str) -> str:
    """Prefer the local branch; fall back to origin's copy for log ranges."""
    if _ref_exists(target, f"refs/heads/{branch}"):
        return f"refs/heads/{branch}"
    if _ref_exists(target, f"refs/remotes/origin/{branch}"):
        return f"refs/remotes/origin/{branch}"
    return ""


def _title_from_branch(head: str) -> str:
    prefix, _, rest = head.partition("/")
    words = re.sub(r"[-_]+", " ", rest if rest else head).strip()
    words = words[:1].upper() + words[1:] if words else head
    ctype = _BRANCH_TYPE_MAP.get(prefix.lower()) if rest else None
    return f"{ctype}: {words[:1].lower() + words[1:]}" if ctype else words


def _build_body(commits, head: str, base: str) -> str:
    lines = [f"Merges `{head}` into `{base}`.", ""]
    groups = group_commits(commits)
    if any(g["key"] == "breaking" for g in groups):
        lines += ["> ⚠️ This pull request contains breaking changes.", ""]
    if groups:
        lines += ["## Changes", "", render_groups_markdown(groups).rstrip(), ""]
    lines += ["## Commits", ""]
    lines += [f"- {c['subject']} ({c['short']})" for c in commits] or ["_No commits._"]
    return "\n".join(lines).rstrip() + "\n"


def _origin_info(target: Path) -> Optional[Dict[str, str]]:
    code, url, _ = run_git(target, ["remote", "get-url", "origin"])
    return parse_remote_url(url) if code == 0 else None


def serve_git_pr_preview(path_str: str) -> Dict[str, Any]:
    """Suggest a PR title/body from commits on head that are not on base."""
    query = parse_qs(urlparse(path_str).query)
    target, error = _resolve_repo((query.get("repoPath") or [""])[0].strip())
    if error:
        return error

    head = (query.get("head") or [""])[0].strip()
    if not head:
        code, out, _ = run_git(target, ["rev-parse", "--abbrev-ref", "HEAD"])
        head = out.strip() if code == 0 else ""
        if not head or head == "HEAD":
            return {"success": False, "error": "Repository is in detached HEAD state; choose a head branch"}
    base = (query.get("base") or [""])[0].strip() or _default_base(target)
    if not base:
        return {"success": False, "error": "Could not find a base branch (develop, main or master)"}
    for label, ref in (("head", head), ("base", base)):
        valid, reason = validate_ref(ref)
        if not valid:
            return {"success": False, "error": f"Invalid {label}: {reason}"}
    if head == base:
        return {"success": False, "error": "Head and base branches are the same"}

    head_ref, base_ref = _log_ref(target, head), _log_ref(target, base)
    if not head_ref:
        return {"success": False, "error": f"Branch '{head}' not found"}
    if not base_ref:
        return {"success": False, "error": f"Base branch '{base}' not found"}

    commits, err = read_commits(target, f"{base_ref}..{head_ref}")
    if commits is None:
        return {"success": False, "error": err}

    remote_ref = f"refs/remotes/origin/{head}"
    pushed = _ref_exists(target, remote_ref)
    unpushed = 0
    if pushed:
        code, out, _ = run_git(target, ["rev-list", "--count", f"{remote_ref}..{head_ref}"])
        unpushed = int(out) if code == 0 and out.strip().isdigit() else 0
    else:
        unpushed = len(commits)

    title = commits[0]["subject"] if len(commits) == 1 else _title_from_branch(head)
    origin = _origin_info(target)
    return {
        "success": True,
        "repo": str(target),
        "head": head,
        "base": base,
        "title": title,
        "body": _build_body(commits, head, base),
        "commits": [{"hash": c["hash"], "short": c["short"], "subject": c["subject"]} for c in commits],
        "remote": origin,
        "pushed": pushed,
        "upToDate": pushed and unpushed == 0,
        "unpushedCount": unpushed,
    }


def _github_request(method: str, url: str, token: str, payload: Optional[dict] = None) -> Tuple[int, Any]:
    status, body, _ = github_request(method, url, token, payload)
    return status, body


def _github_error(status: int, body: Any) -> str:
    if isinstance(body, dict):
        msg = str(body.get("message") or f"HTTP {status}")
        details = [str(e.get("message") or e.get("code") or "") for e in body.get("errors") or [] if isinstance(e, dict)]
        details = [d for d in details if d]
        return f"GitHub: {msg}" + (f" ({'; '.join(details)})" if details else "")
    return f"GitHub request failed (HTTP {status})"


def handle_git_pr_create(data: dict) -> Dict[str, Any]:
    """Push head (optional) and open a GitHub pull request head -> base."""
    target, error = _resolve_repo(str(data.get("repoPath") or "").strip())
    if error:
        return error

    head = str(data.get("head") or "").strip()
    base = str(data.get("base") or "").strip()
    title = str(data.get("title") or "").strip()
    body = str(data.get("body") or "")
    draft = data.get("draft") is True
    push = data.get("push", True) is not False
    token = str(data.get("githubToken") or "").strip()

    if not head or not base or not title:
        return {"success": False, "error": "Missing head, base or title"}
    for label, ref in (("head", head), ("base", base)):
        valid, reason = validate_ref(ref)
        if not valid:
            return {"success": False, "error": f"Invalid {label}: {reason}"}
    if head == base:
        return {"success": False, "error": "Head and base branches are the same"}
    if not token:
        return {"success": False, "error": "A GitHub token is required to create pull requests"}

    origin = _origin_info(target)
    if not origin:
        return {"success": False, "error": "Origin remote is not a recognizable GitHub URL"}
    try:
        api = _api_base(origin["host"])
    except ValueError as e:
        return {"success": False, "error": str(e)}

    if push:
        if not _ref_exists(target, f"refs/heads/{head}"):
            return {"success": False, "error": f"Local branch '{head}' not found"}
        code, out, err = run_git(target, ["push", "-u", "origin", "--", head], timeout=60, token=token)
        if code != 0:
            return {"success": False, "error": f"Failed to push '{head}': {err or out}"}

    owner, repo = origin["owner"], origin["repo"]
    pulls_url = f"{api}/repos/{owner}/{repo}/pulls"
    try:
        status, resp = _github_request("POST", pulls_url, token, {
            "title": title, "head": head, "base": base, "body": body, "draft": draft,
        })
    except (urllib.error.URLError, OSError, ValueError) as e:
        return {"success": False, "error": f"Could not reach GitHub: {getattr(e, 'reason', e)}"}

    if status in (200, 201) and isinstance(resp, dict):
        return {
            "success": True,
            "existing": False,
            "url": resp.get("html_url"),
            "number": resp.get("number"),
            "message": f"Opened PR #{resp.get('number')} for {repo}: {head} → {base}",
        }

    if status == 422 and "already exists" in json.dumps(resp or {}).lower():
        query = urllib.parse.urlencode({"head": f"{owner}:{head}", "base": base, "state": "open"})
        try:
            s2, existing = _github_request("GET", f"{pulls_url}?{query}", token)
        except (urllib.error.URLError, OSError, ValueError):
            s2, existing = 0, None
        if s2 == 200 and isinstance(existing, list) and existing:
            pr = existing[0]
            return {
                "success": True,
                "existing": True,
                "url": pr.get("html_url"),
                "number": pr.get("number"),
                "message": f"PR #{pr.get('number')} already exists for {head} → {base}",
            }
        return {"success": False, "error": "A pull request for this branch already exists"}

    logger.warning("GitHub PR create failed for %s/%s: HTTP %s", owner, repo, status)
    return {"success": False, "error": _github_error(status, resp)}


_PR_STATES = {"open", "closed", "all"}
_PR_ROLES = {"all", "authored", "review_requested", "involved"}


def _resolve_viewer(token: str) -> Tuple[str, Optional[Dict[str, Any]]]:
    if not token:
        return "", None
    try:
        st, body, hdrs = github_request("GET", f"{GITHUB_API_BASE}/user", token)
    except (urllib.error.URLError, OSError, ValueError) as e:
        return "", {"success": False, "error": f"Could not reach GitHub: {getattr(e, 'reason', e)}"}
    if st != 200 or not isinstance(body, dict):
        return "", github_error_detail(st, body, hdrs, "authenticating GitHub user")
    return str(body.get("login") or ""), None


def _normalize_pr_item(repo_dir: Path, origin: Dict[str, str], pr: dict, viewer: str) -> Dict[str, Any]:
    user_obj = pr.get("user") if isinstance(pr.get("user"), dict) else {}
    author = str(user_obj.get("login") or "")
    head_obj = pr.get("head") if isinstance(pr.get("head"), dict) else {}
    base_obj = pr.get("base") if isinstance(pr.get("base"), dict) else {}
    reviewers = [
        str(r.get("login") or "")
        for r in (pr.get("requested_reviewers") or [])
        if isinstance(r, dict) and r.get("login")
    ]
    assignees = [
        str(a.get("login") or "")
        for a in (pr.get("assignees") or [])
        if isinstance(a, dict) and a.get("login")
    ]
    labels = [
        {"name": str(lb.get("name") or ""), "color": str(lb.get("color") or "")}
        for lb in (pr.get("labels") or [])
        if isinstance(lb, dict) and lb.get("name")
    ]
    viewer_l = viewer.lower()
    is_mine = bool(viewer_l and author.lower() == viewer_l)
    needs_review = bool(viewer_l and any(r.lower() == viewer_l for r in reviewers))
    is_assigned = bool(viewer_l and any(a.lower() == viewer_l for a in assignees))
    return {
        "repo": repo_dir.name,
        "repoPath": str(repo_dir),
        "owner": origin["owner"],
        "repoName": origin["repo"],
        "number": pr.get("number"),
        "title": str(pr.get("title") or ""),
        "state": str(pr.get("state") or ""),
        "draft": bool(pr.get("draft")),
        "htmlUrl": str(pr.get("html_url") or ""),
        "headRef": str(head_obj.get("ref") or ""),
        "headSha": str(head_obj.get("sha") or ""),
        "baseRef": str(base_obj.get("ref") or ""),
        "author": author,
        "requestedReviewers": reviewers,
        "assignees": assignees,
        "labels": labels,
        "isMine": is_mine,
        "needsMyReview": needs_review,
        "isInvolved": is_mine or needs_review or is_assigned,
        "createdAt": str(pr.get("created_at") or ""),
        "updatedAt": str(pr.get("updated_at") or ""),
    }


def _fetch_repo_prs(
    repo_dir: Path,
    origin: Dict[str, str],
    state: str,
    limit: int,
    token: str,
    viewer: str,
) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, str]]]:
    qs = urllib.parse.urlencode({"state": state, "sort": "updated", "direction": "desc", "per_page": limit})
    url = f"{GITHUB_API_BASE}/repos/{origin['owner']}/{origin['repo']}/pulls?{qs}"
    try:
        st, body, hdrs = github_request("GET", url, token)
    except (urllib.error.URLError, OSError, ValueError) as e:
        return [], {"repo": repo_dir.name, "repoPath": str(repo_dir), "error": f"Could not reach GitHub: {getattr(e, 'reason', e)}"}
    if st != 200 or not isinstance(body, list):
        err = github_error_detail(st, body, hdrs, f"listing PRs for {origin['owner']}/{origin['repo']}")
        return [], {"repo": repo_dir.name, "repoPath": str(repo_dir), "error": err["error"]}
    return [_normalize_pr_item(repo_dir, origin, pr, viewer) for pr in body if isinstance(pr, dict)], None


def handle_git_pr_list(data: dict) -> Dict[str, Any]:
    """List GitHub pull requests for one repo or across all GitHub repos in the workspace."""
    repo_path = str(data.get("repoPath") or "").strip()
    state = str(data.get("state") or "open").strip().lower()
    role = str(data.get("role") or "all").strip().lower()
    token = str(data.get("githubToken") or "").strip()

    if state not in _PR_STATES:
        return {"success": False, "error": f"state must be one of {', '.join(sorted(_PR_STATES))}"}
    if role not in _PR_ROLES:
        return {"success": False, "error": f"role must be one of {', '.join(sorted(_PR_ROLES))}"}
    try:
        limit = max(1, min(100, int(data.get("limit") or 30)))
    except (TypeError, ValueError):
        return {"success": False, "error": "limit must be a number"}

    if role != "all" and not token:
        return {"success": False, "error": "A GitHub token is required to filter PRs by your user"}

    if repo_path and repo_path.lower() != "all":
        target, err = _resolve_repo(repo_path)
        if err:
            return err
        targets = [target]
    else:
        targets = discover_git_repos(get_workspace_root())

    viewer, viewer_err = _resolve_viewer(token)
    if viewer_err:
        return viewer_err

    github_targets: List[Tuple[Path, Dict[str, str]]] = []
    skipped_non_github: List[str] = []
    for t in targets:
        origin = _origin_info(t)
        if not origin or origin["host"] not in GITHUB_HOSTS:
            skipped_non_github.append(t.name)
            continue
        github_targets.append((t, origin))

    if repo_path and repo_path.lower() != "all" and not github_targets:
        return {"success": False, "error": "Origin remote is not a recognizable github.com URL"}

    all_prs: List[Dict[str, Any]] = []
    repo_errors: List[Dict[str, str]] = []
    if github_targets:
        with ThreadPoolExecutor(max_workers=min(4, len(github_targets))) as pool:
            futs = [pool.submit(_fetch_repo_prs, t, origin, state, limit, token, viewer) for t, origin in github_targets]
            for fut in futs:
                items, r_err = fut.result()
                all_prs.extend(items)
                if r_err:
                    repo_errors.append(r_err)

    counts = {
        "total": len(all_prs),
        "authored": sum(1 for p in all_prs if p["isMine"]),
        "reviewRequested": sum(1 for p in all_prs if p["needsMyReview"]),
        "involved": sum(1 for p in all_prs if p["isInvolved"]),
    }

    if role == "authored":
        filtered = [p for p in all_prs if p["isMine"]]
    elif role == "review_requested":
        filtered = [p for p in all_prs if p["needsMyReview"]]
    elif role == "involved":
        filtered = [p for p in all_prs if p["isInvolved"]]
    else:
        filtered = all_prs

    filtered.sort(key=lambda p: p.get("updatedAt", ""), reverse=True)
    return {
        "success": True,
        "viewer": viewer,
        "state": state,
        "role": role,
        "prs": filtered,
        "counts": counts,
        "repoCount": len(github_targets),
        "repoErrors": repo_errors,
        "skippedNonGithub": skipped_non_github,
    }


def _summarize_reviews(reviews_body: Any) -> List[Dict[str, str]]:
    if not isinstance(reviews_body, list):
        return []
    latest: Dict[str, str] = {}
    for rv in reviews_body:
        if not isinstance(rv, dict):
            continue
        user = rv.get("user") if isinstance(rv.get("user"), dict) else {}
        login = str(user.get("login") or "")
        st = str(rv.get("state") or "")
        if login and st and st != "COMMENTED":
            latest[login] = st
        elif login and st and login not in latest:
            latest[login] = st
    return [{"reviewer": k, "state": v} for k, v in latest.items()]


def _summarize_checks(runs_body: Any) -> Dict[str, Any]:
    runs_raw = runs_body.get("check_runs") if isinstance(runs_body, dict) else []
    if not isinstance(runs_raw, list) or not runs_raw:
        return {"state": "none", "total": 0, "passed": 0, "failed": 0, "pending": 0, "runs": []}

    runs = []
    passed = failed = pending = 0
    for r in runs_raw:
        if not isinstance(r, dict):
            continue
        status = str(r.get("status") or "")
        conclusion = str(r.get("conclusion") or "")
        if status != "completed":
            pending += 1
        elif conclusion in ("success", "neutral", "skipped"):
            passed += 1
        else:
            failed += 1
        runs.append({
            "name": str(r.get("name") or ""),
            "status": status,
            "conclusion": conclusion,
            "detailsUrl": str(r.get("html_url") or ""),
        })

    overall = "failure" if failed else ("pending" if pending else "success")
    return {
        "state": overall,
        "total": len(runs),
        "passed": passed,
        "failed": failed,
        "pending": pending,
        "runs": runs,
    }


def handle_git_pr_detail(data: dict) -> Dict[str, Any]:
    """Fetch detailed PR status: description, mergeability, diff stats, reviews, and CI checks."""
    target, error = _resolve_repo(str(data.get("repoPath") or "").strip())
    if error:
        return error
    try:
        number = int(data.get("number") or 0)
    except (TypeError, ValueError):
        number = 0
    if number <= 0:
        return {"success": False, "error": "Missing or invalid PR number"}

    token = str(data.get("githubToken") or "").strip()
    origin = _origin_info(target)
    if not origin or origin["host"] not in GITHUB_HOSTS:
        return {"success": False, "error": "Origin remote is not a recognizable github.com URL"}

    base_url = f"{GITHUB_API_BASE}/repos/{origin['owner']}/{origin['repo']}/pulls/{number}"
    try:
        st, pr_body, hdrs = github_request("GET", base_url, token)
    except (urllib.error.URLError, OSError, ValueError) as e:
        return {"success": False, "error": f"Could not reach GitHub: {getattr(e, 'reason', e)}"}
    if st != 200 or not isinstance(pr_body, dict):
        return github_error_detail(st, pr_body, hdrs, f"fetching PR #{number}")

    reviews: List[Dict[str, str]] = []
    try:
        rv_st, rv_body, _ = github_request("GET", f"{base_url}/reviews?per_page=50", token)
        if rv_st == 200:
            reviews = _summarize_reviews(rv_body)
    except (urllib.error.URLError, OSError, ValueError):
        pass

    head_sha = str((pr_body.get("head") or {}).get("sha") or "")
    checks: Dict[str, Any] = {"state": "none", "total": 0, "passed": 0, "failed": 0, "pending": 0, "runs": []}
    if head_sha:
        chk_url = f"{GITHUB_API_BASE}/repos/{origin['owner']}/{origin['repo']}/commits/{head_sha}/check-runs?per_page=50"
        try:
            ck_st, ck_body, _ = github_request("GET", chk_url, token)
            if ck_st == 200:
                checks = _summarize_checks(ck_body)
        except (urllib.error.URLError, OSError, ValueError):
            pass

    return {
        "success": True,
        "number": pr_body.get("number"),
        "title": str(pr_body.get("title") or ""),
        "body": str(pr_body.get("body") or ""),
        "state": str(pr_body.get("state") or ""),
        "draft": bool(pr_body.get("draft")),
        "merged": bool(pr_body.get("merged")),
        "mergeable": pr_body.get("mergeable"),
        "mergeableState": str(pr_body.get("mergeable_state") or ""),
        "htmlUrl": str(pr_body.get("html_url") or ""),
        "headRef": str((pr_body.get("head") or {}).get("ref") or ""),
        "baseRef": str((pr_body.get("base") or {}).get("ref") or ""),
        "commits": int(pr_body.get("commits") or 0),
        "additions": int(pr_body.get("additions") or 0),
        "deletions": int(pr_body.get("deletions") or 0),
        "changedFiles": int(pr_body.get("changed_files") or 0),
        "comments": int(pr_body.get("comments") or 0),
        "reviewComments": int(pr_body.get("review_comments") or 0),
        "reviews": reviews,
        "checks": checks,
    }


def handle_git_pr_checkout(data: dict) -> Dict[str, Any]:
    """Fetch a PR's head branch from origin and check it out locally (requires clean tree)."""
    target, error = _resolve_repo(str(data.get("repoPath") or "").strip())
    if error:
        return error

    head_ref = str(data.get("headRef") or "").strip()
    valid, reason = validate_ref(head_ref)
    if not valid:
        return {"success": False, "error": f"Invalid headRef: {reason}"}

    token = str(data.get("githubToken") or "").strip()
    _, status_out, _ = run_git(target, ["status", "--porcelain"])
    if status_out.strip():
        return {"success": False, "error": "Working tree has uncommitted changes; commit or stash before checking out a PR."}

    code, out, err = run_git(target, ["fetch", "origin", "--", head_ref], timeout=60, token=token)
    if code != 0:
        return {"success": False, "error": f"Failed to fetch '{head_ref}' from origin: {err or out}"}

    if _ref_exists(target, f"refs/heads/{head_ref}"):
        code, out, err = run_git(target, ["checkout", head_ref])
    else:
        code, out, err = run_git(target, ["checkout", "-B", head_ref, f"origin/{head_ref}"])
    if code != 0:
        return {"success": False, "error": f"Failed to checkout '{head_ref}': {err or out}"}

    return {"success": True, "branch": head_ref, "message": f"Checked out PR branch '{head_ref}'."}
