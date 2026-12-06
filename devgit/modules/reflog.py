import logging
import re
import time
from pathlib import Path
from typing import Dict, Any, List, Optional
from urllib.parse import urlparse, parse_qs

from devgit.core.git import get_workspace_root, discover_git_repos, run_git, validate_ref

logger = logging.getLogger("devgit.reflog")

_HASH_RE = re.compile(r"^[0-9a-fA-F]{4,40}$")
_SELECTOR_RE = re.compile(r"^[A-Za-z0-9._/-]+@\{\d+\}$")
_DELETED_SCAN_LIMIT = 500
_MAX_DELETED_BRANCHES = 20


def _resolve_repo(repo_path: str) -> Optional[Path]:
    if not repo_path:
        return None
    repos = discover_git_repos(get_workspace_root())
    target = Path(repo_path).resolve()
    return target if target in repos else None


def _relative_time(ts: int) -> str:
    if ts <= 0:
        return ""
    delta = max(0, int(time.time()) - ts)
    for unit, secs in (("year", 31536000), ("month", 2592000), ("day", 86400), ("hour", 3600), ("minute", 60)):
        if delta >= secs:
            n = delta // secs
            return f"{n} {unit}{'s' if n != 1 else ''} ago"
    return "just now"


def _resolve_commit(target: Path, rev: str) -> Optional[str]:
    """Return the full commit hash for a hash or reflog selector, or None if it is not a commit."""
    rev = (rev or "").strip()
    if not (_HASH_RE.match(rev) or _SELECTOR_RE.match(rev)):
        return None
    code, out, _ = run_git(target, ["rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}"])
    out = out.strip()
    return out if code == 0 and re.match(r"^[0-9a-f]{40}$", out) else None


def _read_reflog(target: Path, ref: str, limit: int) -> Optional[List[Dict[str, Any]]]:
    # With --date=unix the %gd selector carries the reflog entry time: HEAD@{1700000000}
    code, out, _ = run_git(
        target,
        ["reflog", "show", f"-n{limit}", "--date=unix", "--format=%x1e%gd|%H|%h|%gs", ref, "--"],
    )
    if code != 0:
        return None

    entries: List[Dict[str, Any]] = []
    for record in out.split("\x1e"):
        record = record.strip()
        if not record:
            continue
        parts = record.split("|", 3)
        if len(parts) < 4:
            continue
        selector_dated, full_hash, short_hash, subject = parts
        ts = 0
        m = re.search(r"@\{(\d+)\}$", selector_dated)
        if m:
            ts = int(m.group(1))
        action_part, _, message = subject.partition(":")
        action = action_part.strip().split(" ")[0] if message else "other"
        entries.append({
            "index": len(entries),
            "selector": f"{ref}@{{{len(entries)}}}",
            "hash": full_hash,
            "shortHash": short_hash,
            "action": action,
            "actionDetail": action_part.strip() if message else "",
            "message": message.strip() if message else subject.strip(),
            "timestamp": ts,
            "date": _relative_time(ts),
        })
    return entries


def _find_deleted_branches(target: Path, head_entries: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Best effort: branches named in 'checkout: moving from A to B' entries that no longer exist."""
    code, out, _ = run_git(target, ["for-each-ref", "--format=%(refname:short)", "refs/heads"])
    local_branches = {line.strip() for line in out.splitlines() if line.strip()} if code == 0 else set()

    found: Dict[str, Dict[str, Any]] = {}
    for i, entry in enumerate(head_entries):
        if entry["action"] != "checkout":
            continue
        m = re.match(r"^moving from (\S+) to (\S+)$", entry["message"])
        if not m:
            continue
        old_name, new_name = m.groups()
        # Newest-first: the entry after a checkout holds the tip of the branch we left.
        candidates = [(new_name, entry)]
        if i + 1 < len(head_entries):
            candidates.insert(0, (old_name, head_entries[i + 1]))
        for name, source in candidates:
            if name in found or name in local_branches or name == "HEAD" or _HASH_RE.match(name):
                continue
            valid, _ = validate_ref(name)
            if not valid:
                continue
            found[name] = {"name": name, "hash": source["hash"], "shortHash": source["shortHash"],
                           "timestamp": source["timestamp"], "date": source["date"]}

    deleted: List[Dict[str, Any]] = []
    for name, info in found.items():
        # Tags, remote-tracking refs and relative revisions still resolve; they were never deleted.
        code, _, _ = run_git(target, ["rev-parse", "--verify", "--quiet", f"{name}^{{commit}}"])
        if code == 0:
            continue
        deleted.append(info)
        if len(deleted) >= _MAX_DELETED_BRANCHES:
            break
    return deleted


def serve_git_reflog(path_str: str) -> Dict[str, Any]:
    """List reflog entries for HEAD (or a branch) plus recently deleted branches."""
    parsed = urlparse(path_str)
    query = parse_qs(parsed.query)
    repo_path = (query.get("repoPath") or [""])[0].strip()
    ref = (query.get("ref") or ["HEAD"])[0].strip() or "HEAD"
    try:
        limit = max(1, min(int((query.get("limit") or ["50"])[0]), 500))
    except ValueError:
        limit = 50

    if not repo_path:
        return {"success": False, "error": "Missing repoPath"}
    valid, reason = validate_ref(ref)
    if not valid or ".." in ref:
        return {"success": False, "error": f"Invalid ref: {reason or ref}"}

    target = _resolve_repo(repo_path)
    if target is None:
        return {"success": False, "error": "Unknown repoPath"}

    entries = _read_reflog(target, ref, limit)
    if entries is None:
        return {"success": False, "error": f"No reflog found for '{ref}'"}

    head_entries = entries if ref == "HEAD" and limit >= _DELETED_SCAN_LIMIT else (_read_reflog(target, "HEAD", _DELETED_SCAN_LIMIT) or [])
    code, branch, _ = run_git(target, ["symbolic-ref", "--short", "-q", "HEAD"])

    return {
        "success": True,
        "repo": str(target),
        "ref": ref,
        "currentBranch": branch.strip() if code == 0 else "",
        "entries": entries,
        "deletedBranches": _find_deleted_branches(target, head_entries),
    }


def handle_git_reflog_restore(data: dict) -> Dict[str, Any]:
    """Restore a reflog state as a new branch, or reset the current branch to it (with a backup branch)."""
    repo_path = str(data.get("repoPath") or "").strip()
    rev = str(data.get("hash") or "").strip()
    mode = str(data.get("mode") or "branch").strip()

    if not repo_path or not rev:
        return {"success": False, "error": "Missing repoPath or hash"}
    if mode not in {"branch", "reset"}:
        return {"success": False, "error": "mode must be 'branch' or 'reset'"}

    target = _resolve_repo(repo_path)
    if target is None:
        return {"success": False, "error": "Unknown repoPath"}

    full_hash = _resolve_commit(target, rev)
    if not full_hash:
        return {"success": False, "error": f"'{rev}' is not a valid commit"}

    if mode == "branch":
        name = str(data.get("name") or "").strip()
        valid, reason = validate_ref(name)
        if not valid:
            return {"success": False, "error": f"Invalid branch name: {reason}"}
        code, _, _ = run_git(target, ["check-ref-format", "--branch", name])
        if code != 0:
            return {"success": False, "error": f"Invalid branch name: '{name}'"}
        code, _, _ = run_git(target, ["show-ref", "--verify", "--quiet", f"refs/heads/{name}"])
        if code == 0:
            return {"success": False, "error": f"Branch '{name}' already exists"}
        code, out, err = run_git(target, ["branch", name, full_hash])
        if code != 0:
            return {"success": False, "error": err or out or "Failed to create branch"}
        return {
            "success": True,
            "message": f"Created branch '{name}' at {full_hash[:7]}.",
            "branch": name,
            "hash": full_hash,
        }

    code, branch, _ = run_git(target, ["symbolic-ref", "--short", "-q", "HEAD"])
    branch = branch.strip()
    if code != 0 or not branch:
        return {"success": False, "error": "HEAD is detached; check out a branch before resetting."}

    backup = f"devgit-backup/{branch}-{time.strftime('%Y%m%d-%H%M%S')}"
    code, out, err = run_git(target, ["branch", backup, "HEAD"])
    if code != 0:
        return {"success": False, "error": f"Could not create backup branch: {err or out}"}

    code, out, err = run_git(target, ["reset", "--keep", full_hash])
    if code != 0:
        run_git(target, ["branch", "-D", backup])
        return {"success": False, "error": err or out or "Reset failed (local changes may conflict)"}

    return {
        "success": True,
        "message": f"Reset '{branch}' to {full_hash[:7]}. Previous tip saved as '{backup}'.",
        "branch": branch,
        "hash": full_hash,
        "backupBranch": backup,
    }
