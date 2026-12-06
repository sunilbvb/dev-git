import logging
import re
from pathlib import Path
from typing import Dict, Any, List, Optional

from devgit.core.git import get_workspace_root, discover_git_repos, run_git, validate_ref

logger = logging.getLogger("devgit.commit_ops")

_HASH_RE = re.compile(r"^[0-9a-fA-F]{4,40}$")


def _resolve_repo(repo_path: str) -> Optional[Path]:
    if not repo_path:
        return None
    repos = discover_git_repos(get_workspace_root())
    target = Path(repo_path).resolve()
    return target if target in repos else None


def _resolve_commit(target: Path, rev: str) -> Optional[str]:
    rev = (rev or "").strip()
    if not _HASH_RE.match(rev):
        return None
    code, out, _ = run_git(target, ["rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}"])
    out = out.strip()
    return out if code == 0 and re.match(r"^[0-9a-f]{40}$", out) else None


def _is_merge_commit(target: Path, full_hash: str) -> bool:
    code, out, _ = run_git(target, ["rev-list", "--parents", "-n1", full_hash])
    return code == 0 and len(out.split()) > 2


def _git_path_exists(target: Path, name: str) -> bool:
    # Works for linked worktrees too, where .git is a file.
    code, out, _ = run_git(target, ["rev-parse", "--git-path", name])
    if code != 0 or not out.strip():
        return False
    p = Path(out.strip())
    if not p.is_absolute():
        p = target / p
    return p.exists()


def _current_branch(target: Path) -> str:
    code, out, _ = run_git(target, ["symbolic-ref", "--short", "-q", "HEAD"])
    return out.strip() if code == 0 else ""


def _failure(target: Path, operation: str, state_file: str, err: str, done: List[str]) -> Dict[str, Any]:
    code, out, _ = run_git(target, ["diff", "--name-only", "--diff-filter=U"])
    conflicts = [f.strip() for f in out.splitlines() if f.strip()] if code == 0 else []
    in_progress = _git_path_exists(target, state_file)
    if conflicts:
        message = (f"{operation.capitalize()} stopped on conflicts in {len(conflicts)} file(s). "
                   f"Resolve them in the Conflict Resolver, or abort the {operation}.")
    elif in_progress:
        message = f"{operation.capitalize()} stopped: {err or 'nothing to apply'}. Abort it, or resolve and continue."
    else:
        message = err or f"{operation.capitalize()} failed"
    return {
        "success": False,
        "conflict": bool(conflicts),
        "inProgress": in_progress,
        "conflicts": conflicts,
        "operation": operation,
        "completed": done,
        "error": message,
    }


def handle_git_cherry_pick(data: dict) -> Dict[str, Any]:
    """Cherry-pick one or more commits (with -x) onto the current or a chosen branch."""
    repo_path = str(data.get("repoPath") or "").strip()
    hashes = data.get("hashes")
    if not hashes:
        hashes = [data.get("hash")] if data.get("hash") else []
    if isinstance(hashes, str):
        hashes = [hashes]
    target_branch = str(data.get("targetBranch") or "").strip()

    if not repo_path or not hashes:
        return {"success": False, "error": "Missing repoPath or commit hash"}

    target = _resolve_repo(repo_path)
    if target is None:
        return {"success": False, "error": "Unknown repoPath"}

    resolved: List[str] = []
    for h in hashes:
        full = _resolve_commit(target, str(h or ""))
        if not full:
            return {"success": False, "error": f"'{h}' is not a valid commit"}
        resolved.append(full)

    current = _current_branch(target)
    if target_branch and target_branch != current:
        valid, reason = validate_ref(target_branch)
        if not valid:
            return {"success": False, "error": f"Invalid target branch: {reason}"}
        code, _, _ = run_git(target, ["show-ref", "--verify", "--quiet", f"refs/heads/{target_branch}"])
        if code != 0:
            return {"success": False, "error": f"Branch '{target_branch}' does not exist"}
        code, out, _ = run_git(target, ["status", "--porcelain", "--untracked-files=no"])
        if code == 0 and out.strip():
            return {"success": False, "error": "Working tree has uncommitted changes. Commit or stash before switching branches."}
        code, out, err = run_git(target, ["checkout", target_branch, "--"])
        if code != 0:
            return {"success": False, "error": f"Failed to checkout {target_branch}: {err or out}"}
        current = target_branch

    picked: List[str] = []
    for full in resolved:
        args = ["cherry-pick", "-x"]
        if _is_merge_commit(target, full):
            args += ["-m", "1"]
        args.append(full)
        code, out, err = run_git(target, args, timeout=60)
        if code != 0:
            res = _failure(target, "cherry-pick", "CHERRY_PICK_HEAD", err or out, picked)
            res["branch"] = current
            res["failedCommit"] = full
            return res
        picked.append(full)

    code, head, _ = run_git(target, ["rev-parse", "HEAD"])
    return {
        "success": True,
        "message": f"Cherry-picked {len(picked)} commit(s) onto '{current or 'HEAD'}'.",
        "branch": current,
        "picked": picked,
        "head": head.strip() if code == 0 else "",
    }


def handle_git_revert(data: dict) -> Dict[str, Any]:
    """Revert a commit on the current branch (merge commits revert against their first parent)."""
    repo_path = str(data.get("repoPath") or "").strip()
    rev = str(data.get("hash") or "").strip()

    if not repo_path or not rev:
        return {"success": False, "error": "Missing repoPath or hash"}

    target = _resolve_repo(repo_path)
    if target is None:
        return {"success": False, "error": "Unknown repoPath"}

    full = _resolve_commit(target, rev)
    if not full:
        return {"success": False, "error": f"'{rev}' is not a valid commit"}

    args = ["revert", "--no-edit"]
    is_merge = _is_merge_commit(target, full)
    if is_merge:
        args += ["-m", "1"]
    args.append(full)

    current = _current_branch(target)
    code, out, err = run_git(target, args, timeout=60)
    if code != 0:
        res = _failure(target, "revert", "REVERT_HEAD", err or out, [])
        res["branch"] = current
        return res

    code, head, _ = run_git(target, ["rev-parse", "HEAD"])
    return {
        "success": True,
        "message": f"Reverted {full[:7]}{' (merge, against first parent)' if is_merge else ''} on '{current or 'HEAD'}'.",
        "branch": current,
        "reverted": full,
        "head": head.strip() if code == 0 else "",
    }
