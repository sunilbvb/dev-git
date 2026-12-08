"""Audit and align Git user identity, remote protocols, and upstream tracking across workspace repos."""
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from devgit.core.git import discover_git_repos, get_workspace_root, run_git
from devgit.modules.pull_requests import parse_remote_url


def _classify_protocol(url: str) -> str:
    u = (url or "").strip()
    if not u:
        return "none"
    if u.startswith("https://") or u.startswith("http://"):
        return "https"
    if u.startswith("ssh://") or ("@" in u and ":" in u and "://" not in u):
        return "ssh"
    if u.startswith("/") or u.startswith("file://") or u.startswith("."):
        return "local"
    return "other"


def _inspect_repo(repo: Path) -> Dict[str, Any]:
    c_name, name_out, _ = run_git(repo, ["config", "user.name"])
    c_email, email_out, _ = run_git(repo, ["config", "user.email"])
    user_name = name_out.strip() if c_name == 0 else ""
    user_email = email_out.strip() if c_email == 0 else ""

    c_url, url_out, _ = run_git(repo, ["remote", "get-url", "origin"])
    origin_url = url_out.strip() if c_url == 0 else ""
    protocol = _classify_protocol(origin_url)

    c_br, br_out, _ = run_git(repo, ["rev-parse", "--abbrev-ref", "HEAD"])
    branch = br_out.strip() if c_br == 0 and br_out.strip() != "HEAD" else ""

    c_up, up_out, _ = run_git(repo, ["rev-parse", "--abbrev-ref", "@{u}"])
    upstream = up_out.strip() if c_up == 0 else ""

    can_auto_upstream = False
    if branch and not upstream:
        can_auto_upstream = run_git(repo, ["rev-parse", "-q", "--verify", f"refs/remotes/origin/{branch}"])[0] == 0

    issues: List[str] = []
    if not user_name or not user_email:
        issues.append("missing_identity")
    if not origin_url:
        issues.append("missing_origin")
    if branch and not upstream:
        issues.append("missing_upstream")
    if not (repo / ".gitignore").exists():
        issues.append("missing_gitignore")

    return {
        "repo": repo.name,
        "repoPath": str(repo),
        "userName": user_name,
        "userEmail": user_email,
        "originUrl": origin_url,
        "protocol": protocol,
        "branch": branch,
        "upstream": upstream,
        "canAutoUpstream": can_auto_upstream,
        "hasGitignore": (repo / ".gitignore").exists(),
        "issues": issues,
    }


def serve_git_audit_remotes(path_str: str) -> Dict[str, Any]:
    """Audit user.name/email, origin URL protocols, and upstream tracking across repos."""
    query = parse_qs(urlparse(path_str).query)
    raw_repo = (query.get("repoPath") or [""])[0].strip()

    repos = discover_git_repos(get_workspace_root())
    if raw_repo and raw_repo.lower() != "all":
        target = Path(raw_repo).resolve()
        if target not in repos:
            return {"success": False, "error": "Unknown repoPath"}
        targets = [target]
    else:
        targets = repos

    rows = [_inspect_repo(r) for r in targets]
    identities = sorted({(r["userName"], r["userEmail"]) for r in rows if r["userName"] or r["userEmail"]})
    protocols = {r["protocol"] for r in rows if r["protocol"] in ("https", "ssh")}

    identity_mismatch = len(identities) > 1
    protocol_mismatch = len(protocols) > 1
    if identity_mismatch:
        for r in rows:
            if r["userName"] or r["userEmail"]:
                r["issues"].append("identity_mismatch")
    if protocol_mismatch:
        for r in rows:
            if r["protocol"] in ("https", "ssh"):
                r["issues"].append("protocol_mismatch")

    return {
        "success": True,
        "repos": rows,
        "summary": {
            "repoCount": len(rows),
            "uniqueIdentities": [{"name": n, "email": e} for n, e in identities],
            "identityMismatch": identity_mismatch,
            "protocolMismatch": protocol_mismatch,
            "issueCount": sum(len(r["issues"]) for r in rows),
        },
    }


def _convert_remote_url(url: str, target_protocol: str) -> Tuple[Optional[str], Optional[str]]:
    parsed = parse_remote_url(url)
    if not parsed:
        return None, f"Cannot parse origin URL '{url}' as host/owner/repo"
    host, owner, repo = parsed["host"], parsed["owner"], parsed["repo"]
    if target_protocol == "https":
        return f"https://{host}/{owner}/{repo}.git", None
    if target_protocol == "ssh":
        return f"git@{host}:{owner}/{repo}.git", None
    return None, "protocol must be 'https' or 'ssh'"


def handle_git_audit_fix(data: dict) -> Dict[str, Any]:
    """Apply safe consistency fixes: set_identity, set_upstream, or switch_protocol."""
    repo_path = str(data.get("repoPath") or "").strip()
    action = str(data.get("action") or "").strip()

    repos = discover_git_repos(get_workspace_root())
    if repo_path and repo_path.lower() != "all":
        target = Path(repo_path).resolve()
        if target not in repos:
            return {"success": False, "error": "Unknown repoPath"}
        targets = [target]
    else:
        targets = repos

    if not targets:
        return {"success": False, "error": "No repositories found"}

    if action == "set_identity":
        user_name = str(data.get("userName") or "").strip()
        user_email = str(data.get("userEmail") or "").strip()
        if not user_name or not user_email:
            return {"success": False, "error": "Both userName and userEmail are required"}
        for r in targets:
            c1, _, e1 = run_git(r, ["config", "user.name", user_name])
            c2, _, e2 = run_git(r, ["config", "user.email", user_email])
            if c1 != 0 or c2 != 0:
                return {"success": False, "error": e1 or e2 or f"Failed to update identity in {r.name}"}
        return {"success": True, "updated": len(targets), "message": f"Set identity in {len(targets)} repo(s)."}

    if action == "set_upstream":
        updated = 0
        skipped = []
        for r in targets:
            c_br, br, _ = run_git(r, ["rev-parse", "--abbrev-ref", "HEAD"])
            branch = br.strip() if c_br == 0 and br.strip() != "HEAD" else ""
            if not branch:
                skipped.append(f"{r.name} (detached HEAD)")
                continue
            if run_git(r, ["rev-parse", "-q", "--verify", f"refs/remotes/origin/{branch}"])[0] != 0:
                skipped.append(f"{r.name} (no origin/{branch})")
                continue
            code, out, err = run_git(r, ["branch", "--set-upstream-to", f"origin/{branch}", branch])
            if code != 0:
                return {"success": False, "error": f"Failed in {r.name}: {err or out}"}
            updated += 1
        return {
            "success": True,
            "updated": updated,
            "skipped": skipped,
            "message": f"Configured upstream in {updated} repo(s).",
        }

    if action == "switch_protocol":
        protocol = str(data.get("protocol") or "").strip().lower()
        if protocol not in ("https", "ssh"):
            return {"success": False, "error": "protocol must be 'https' or 'ssh'"}
        updated = 0
        skipped = []
        for r in targets:
            c_url, cur_url, _ = run_git(r, ["remote", "get-url", "origin"])
            if c_url != 0 or not cur_url.strip():
                skipped.append(f"{r.name} (no origin)")
                continue
            new_url, conv_err = _convert_remote_url(cur_url.strip(), protocol)
            if conv_err or not new_url:
                skipped.append(f"{r.name} ({conv_err})")
                continue
            code, out, err = run_git(r, ["remote", "set-url", "origin", new_url])
            if code != 0:
                return {"success": False, "error": f"Failed in {r.name}: {err or out}"}
            updated += 1
        return {
            "success": True,
            "updated": updated,
            "skipped": skipped,
            "message": f"Switched origin protocol to {protocol} in {updated} repo(s).",
        }

    return {"success": False, "error": "action must be set_identity, set_upstream, or switch_protocol"}
