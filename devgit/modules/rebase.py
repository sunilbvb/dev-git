import logging
import shlex
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple
from urllib.parse import urlparse, parse_qs

from devgit.core.git import get_workspace_root, discover_git_repos, run_git, validate_ref, get_enhanced_env

logger = logging.getLogger("devgit.rebase")

PROTECTED_BRANCHES = {"main", "master", "develop"}
VALID_ACTIONS = {"pick", "fixup", "squash", "reword", "drop"}
REBASE_TIMEOUT_SECONDS = 120


def _resolve_repo(repo_path: str) -> Tuple[Optional[Path], str]:
    if not repo_path:
        return None, "Missing repoPath"
    target = Path(repo_path).resolve()
    if target not in discover_git_repos(get_workspace_root()):
        return None, "Unknown repoPath"
    return target, ""


def _current_branch(target: Path) -> str:
    code, out, _ = run_git(target, ["rev-parse", "--abbrev-ref", "HEAD"])
    return out.strip() if code == 0 else ""


def _ref_exists(target: Path, ref: str) -> bool:
    code, _, _ = run_git(target, ["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"])
    return code == 0


def _default_base(target: Path) -> str:
    for name in ("develop", "main", "master"):
        if _ref_exists(target, name):
            return name
        if _ref_exists(target, f"origin/{name}"):
            return f"origin/{name}"
    return ""


def _rebase_in_progress(target: Path) -> bool:
    for marker in ("rebase-merge", "rebase-apply"):
        code, out, _ = run_git(target, ["rev-parse", "--git-path", marker])
        if code == 0 and out and (target / out).resolve().exists():
            return True
    return False


def _load_plan(target: Path, base: str) -> Dict[str, Any]:
    """Shared validation + commit listing for plan/apply/squash."""
    branch = _current_branch(target)
    if not branch or branch == "HEAD":
        return {"success": False, "error": "Repository is in detached HEAD state"}
    if branch in PROTECTED_BRANCHES:
        return {"success": False, "error": f"Refusing to rewrite history on protected branch '{branch}'"}

    base = (base or "").strip() or _default_base(target)
    if not base:
        return {"success": False, "error": "No base branch found (develop/main/master). Pass base explicitly."}
    valid, reason = validate_ref(base)
    if not valid:
        return {"success": False, "error": f"Invalid base: {reason}"}
    if not _ref_exists(target, base):
        return {"success": False, "error": f"Base '{base}' does not exist"}

    code, merge_base, err = run_git(target, ["merge-base", base, "HEAD"])
    if code != 0 or not merge_base:
        return {"success": False, "error": err or f"No common ancestor between '{base}' and HEAD"}
    merge_base = merge_base.strip()

    code, out, err = run_git(target, [
        "log", "--reverse", "--format=%H%x1f%h%x1f%s%x1f%an%x1f%aI%x1f%P", f"{merge_base}..HEAD", "--",
    ])
    if code != 0:
        return {"success": False, "error": err or "Failed to list commits"}

    commits: List[Dict[str, Any]] = []
    has_merges = False
    for line in out.splitlines():
        parts = line.split("\x1f")
        if len(parts) < 6:
            continue
        is_merge = len(parts[5].split()) > 1
        has_merges = has_merges or is_merge
        commits.append({
            "hash": parts[0],
            "shortHash": parts[1],
            "subject": parts[2],
            "author": parts[3],
            "date": parts[4],
            "isMerge": is_merge,
        })

    # Any commit already on a remote means rewriting requires a force push.
    # Ancestors of a pushed commit are pushed too, so checking the oldest one is enough.
    pushed = False
    if commits:
        code, out, _ = run_git(target, ["for-each-ref", "--contains", commits[0]["hash"], "--format=%(refname)", "refs/remotes"])
        pushed = code == 0 and bool(out.strip())

    code, upstream, _ = run_git(target, ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"])

    return {
        "success": True,
        "branch": branch,
        "base": base,
        "mergeBase": merge_base,
        "commits": commits,
        "hasMerges": has_merges,
        "pushed": pushed,
        "upstream": upstream.strip() if code == 0 else "",
    }


def _guard_writable(target: Path) -> str:
    if _rebase_in_progress(target):
        return "A rebase is already in progress. Finish or abort it first."
    code, out, _ = run_git(target, ["status", "--porcelain", "--untracked-files=no"])
    if code != 0:
        return "Could not read working tree status"
    if out.strip():
        return "Working tree has uncommitted changes. Commit or stash them first."
    return ""


def _create_backup_branch(target: Path, branch: str) -> Tuple[str, str]:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    candidate = f"devgit-backup/{branch}-{stamp}"
    suffix = 1
    while _ref_exists(target, f"refs/heads/{candidate}"):
        suffix += 1
        candidate = f"devgit-backup/{branch}-{stamp}-{suffix}"
    valid, reason = validate_ref(candidate)
    if not valid:
        return "", f"Cannot create backup branch: {reason}"
    code, out, err = run_git(target, ["branch", candidate, "HEAD"])
    if code != 0:
        return "", err or out or "Failed to create backup branch"
    return candidate, ""


def serve_git_rebase_plan(path_str: str) -> Dict[str, Any]:
    """List the commits on the current branch since it forked from base (oldest first)."""
    query = parse_qs(urlparse(path_str).query)
    target, error = _resolve_repo((query.get("repoPath") or [""])[0].strip())
    if not target:
        return {"success": False, "error": error}
    plan = _load_plan(target, (query.get("base") or [""])[0])
    if plan.get("success"):
        plan["repo"] = str(target)
    return plan


def _build_todo(steps: List[Dict[str, Any]], msg_dir: Path) -> Tuple[List[str], str]:
    """Translate UI steps into rebase todo lines; messages go into files amended via exec."""
    lines: List[str] = []
    group_open = False
    group_message: Optional[str] = None
    msg_count = 0

    def close_group():
        nonlocal msg_count, group_message
        if group_open and group_message:
            msg_count += 1
            msg_file = msg_dir / f"msg-{msg_count}.txt"
            msg_file.write_text(group_message.rstrip() + "\n", encoding="utf-8")
            lines.append(f"exec git commit --amend --allow-empty -F {shlex.quote(str(msg_file))}")
        group_message = None

    for step in steps:
        action = step["action"]
        commit = step["hash"]
        message = (step.get("message") or "").strip()
        if action == "drop":
            lines.append(f"drop {commit}")
            continue
        if action in ("pick", "reword"):
            close_group()
            group_open = True
            lines.append(f"pick {commit}")
            if action == "reword":
                if not message:
                    return [], f"Reword of {commit[:8]} needs a message"
                group_message = message
            continue
        # fixup / squash fold into the open group
        if not group_open:
            return [], f"'{action}' on {commit[:8]} has no earlier commit to fold into"
        if action == "squash" and not message:
            # Keep git's combined message; GIT_EDITOR=true accepts it unchanged.
            lines.append(f"squash {commit}")
        else:
            lines.append(f"fixup {commit}")
            if action == "squash":
                group_message = message
    close_group()
    if not group_open:
        return [], "The plan drops every commit. Delete the branch instead."
    return lines, ""


def _normalize_steps(raw_steps: Any, plan_commits: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], str]:
    if not isinstance(raw_steps, list) or not raw_steps:
        return [], "Missing steps"
    plan_hashes = [c["hash"] for c in plan_commits]
    steps: List[Dict[str, Any]] = []
    seen = set()
    for raw in raw_steps:
        if not isinstance(raw, dict):
            return [], "Invalid step"
        ref = str(raw.get("hash") or "").strip().lower()
        action = str(raw.get("action") or "pick").strip().lower()
        if action not in VALID_ACTIONS:
            return [], f"Unknown action '{action}'"
        matches = [h for h in plan_hashes if ref and h.startswith(ref)] if len(ref) >= 4 else []
        if len(matches) != 1:
            return [], f"Commit '{ref}' is not part of this branch's plan"
        full = matches[0]
        if full in seen:
            return [], f"Commit {full[:8]} appears twice"
        seen.add(full)
        steps.append({"hash": full, "action": action, "message": str(raw.get("message") or "")})
    if seen != set(plan_hashes):
        return [], "Steps must include every commit of the branch exactly once (use 'drop' to remove one)"
    return steps, ""


def handle_git_rebase_apply(data: dict) -> Dict[str, Any]:
    """Run a non-interactive `git rebase -i` from a reordered/edited step list."""
    target, error = _resolve_repo(str(data.get("repoPath") or "").strip())
    if not target:
        return {"success": False, "error": error}

    plan = _load_plan(target, str(data.get("base") or ""))
    if not plan.get("success"):
        return plan
    if not plan["commits"]:
        return {"success": False, "error": "No commits to rebase"}
    if plan["hasMerges"]:
        return {"success": False, "error": "Branch contains merge commits; interactive rebase would flatten them. Rebase manually."}

    guard = _guard_writable(target)
    if guard:
        return {"success": False, "error": guard}

    steps, error = _normalize_steps(data.get("steps"), plan["commits"])
    if error:
        return {"success": False, "error": error}

    _, old_head, _ = run_git(target, ["rev-parse", "HEAD"])
    work_dir = Path(tempfile.mkdtemp(prefix="devgit-rebase-"))
    try:
        todo_lines, error = _build_todo(steps, work_dir)
        if error:
            return {"success": False, "error": error}
        todo_file = work_dir / "todo.txt"
        todo_file.write_text("\n".join(todo_lines) + "\n", encoding="utf-8")

        backup, error = _create_backup_branch(target, plan["branch"])
        if error:
            return {"success": False, "error": error}

        env = get_enhanced_env({
            "GIT_SEQUENCE_EDITOR": f"cp {shlex.quote(str(todo_file))}",
            "GIT_EDITOR": "true",
            "GIT_TERMINAL_PROMPT": "0",
        })
        try:
            proc = subprocess.run(
                ["git", "-C", str(target), "rebase", "-i", "--no-autosquash", plan["mergeBase"]],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                timeout=REBASE_TIMEOUT_SECONDS, env=env,
            )
            code, out, err = proc.returncode, proc.stdout, proc.stderr
        except subprocess.TimeoutExpired:
            code, out, err = 1, "", f"Rebase timed out after {REBASE_TIMEOUT_SECONDS} seconds"

        if code != 0:
            if _rebase_in_progress(target):
                run_git(target, ["rebase", "--abort"])
            detail = (err or out or "").strip()
            return {
                "success": False,
                "error": f"Rebase failed and was aborted; branch is unchanged. {detail[-1500:]}".strip(),
                "backupBranch": backup,
            }
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)

    _, new_head, _ = run_git(target, ["rev-parse", "HEAD"])
    after = _load_plan(target, plan["base"])
    changed = new_head.strip() != old_head.strip()
    return {
        "success": True,
        "message": f"Rebased '{plan['branch']}' ({len(plan['commits'])} → {len(after.get('commits', []))} commits). Backup: {backup}",
        "branch": plan["branch"],
        "backupBranch": backup,
        "oldHead": old_head.strip(),
        "newHead": new_head.strip(),
        "needsForcePush": bool(plan["pushed"] and changed),
        "commits": after.get("commits", []),
    }


def handle_git_rebase_squash(data: dict) -> Dict[str, Any]:
    """Squash every commit on the branch since merge-base into a single commit."""
    target, error = _resolve_repo(str(data.get("repoPath") or "").strip())
    if not target:
        return {"success": False, "error": error}
    message = str(data.get("message") or "").strip()
    if not message:
        return {"success": False, "error": "Missing commit message"}

    plan = _load_plan(target, str(data.get("base") or ""))
    if not plan.get("success"):
        return plan
    if not plan["commits"]:
        return {"success": False, "error": "No commits to squash"}

    guard = _guard_writable(target)
    if guard:
        return {"success": False, "error": guard}

    _, old_head, _ = run_git(target, ["rev-parse", "HEAD"])
    old_head = old_head.strip()
    backup, error = _create_backup_branch(target, plan["branch"])
    if error:
        return {"success": False, "error": error}

    code, out, err = run_git(target, ["reset", "--soft", plan["mergeBase"]])
    if code != 0:
        return {"success": False, "error": err or out or "Failed to reset", "backupBranch": backup}

    work_dir = Path(tempfile.mkdtemp(prefix="devgit-squash-"))
    try:
        msg_file = work_dir / "msg.txt"
        msg_file.write_text(message + "\n", encoding="utf-8")
        code, out, err = run_git(target, ["commit", "--allow-empty", "-F", str(msg_file)], timeout=60)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)

    if code != 0:
        run_git(target, ["reset", "--soft", old_head])
        return {"success": False, "error": f"Commit failed; branch restored. {err or out}".strip(), "backupBranch": backup}

    _, new_head, _ = run_git(target, ["rev-parse", "HEAD"])
    return {
        "success": True,
        "message": f"Squashed {len(plan['commits'])} commit(s) on '{plan['branch']}' into one. Backup: {backup}",
        "branch": plan["branch"],
        "backupBranch": backup,
        "oldHead": old_head,
        "newHead": new_head.strip(),
        "needsForcePush": bool(plan["pushed"]),
    }
