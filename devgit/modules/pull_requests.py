import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Dict, Any, Optional, Tuple
from urllib.parse import urlparse, parse_qs

from devgit.core.git import get_workspace_root, discover_git_repos, run_git, validate_ref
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


GITHUB_HOSTS = {"github.com", "www.github.com"}


def _api_base(host: str) -> str:
    # The saved token is a github.com token; never send it to a host taken from a remote URL.
    if host not in GITHUB_HOSTS:
        raise ValueError(f"Pull requests are only supported for github.com remotes (origin host: {host})")
    return "https://api.github.com"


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
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "DevGit",
        "Content-Type": "application/json",
    })
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8") or "null"
            return resp.status, json.loads(raw)
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read().decode("utf-8") or "null")
        except (ValueError, OSError):
            body = None
        return e.code, body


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
