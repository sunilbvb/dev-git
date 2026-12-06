import functools
import json
import logging
import os
import re
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple

from devgit.core.git import get_workspace_root, discover_git_repos, run_git, validate_ref

logger = logging.getLogger("devgit.policy")

POLICY_MODES = ("off", "warn", "block")
MAX_PATTERN_LENGTH = 300

DEFAULT_BRANCH_PATTERN = (
    r"^(main|master|develop|staging)$"
    r"|^(features?|bugfix(es)?|hotfix(es)?|releases?|chore|support|docs|refactor|test|ci|perf|build)"
    r"/[a-z0-9._-]+(/[a-z0-9._-]+)*$"
)

DEFAULT_POLICY: Dict[str, Any] = {
    "mode": "warn",
    "branchPattern": DEFAULT_BRANCH_PATTERN,
    "protectedBranches": ["main", "master"],
    "blockDirectCommits": True,
}


def _store_file() -> Path:
    base = os.environ.get("DEVGIT_CONFIG_DIR")
    root = Path(base).expanduser() if base else Path.home() / ".devgit"
    return root / "policy.json"


def load_policy() -> Dict[str, Any]:
    """Saved policy merged over defaults; a missing or broken file gives the defaults."""
    policy = dict(DEFAULT_POLICY)
    policy["protectedBranches"] = list(DEFAULT_POLICY["protectedBranches"])
    try:
        saved = json.loads(_store_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return policy
    if not isinstance(saved, dict):
        return policy
    if saved.get("mode") in POLICY_MODES:
        policy["mode"] = saved["mode"]
    pattern = saved.get("branchPattern")
    if isinstance(pattern, str) and _validate_pattern(pattern)[0]:
        policy["branchPattern"] = pattern
    if isinstance(saved.get("protectedBranches"), list):
        policy["protectedBranches"] = [str(b) for b in saved["protectedBranches"] if validate_ref(str(b))[0]]
    if isinstance(saved.get("blockDirectCommits"), bool):
        policy["blockDirectCommits"] = saved["blockDirectCommits"]
    return policy


def _write_policy(policy: Dict[str, Any]) -> None:
    path = _store_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(policy, indent=2), encoding="utf-8")
    tmp.replace(path)


def _validate_pattern(pattern: str) -> Tuple[bool, str]:
    if not pattern:
        return False, "Branch pattern is empty"
    if len(pattern) > MAX_PATTERN_LENGTH:
        return False, f"Branch pattern is longer than {MAX_PATTERN_LENGTH} characters"
    try:
        re.compile(pattern)
    except re.error as e:
        return False, f"Invalid regular expression: {e}"
    return True, ""


def _matches(name: str, pattern: str) -> bool:
    try:
        return re.fullmatch(pattern, name) is not None
    except re.error:
        return True


def policy_mode() -> str:
    return load_policy()["mode"]


def check_branch_name(name: str) -> Tuple[bool, str]:
    """(ok, reason) for a new branch name; always ok when the policy is off."""
    policy = load_policy()
    if policy["mode"] == "off":
        return True, ""
    if _matches(name, policy["branchPattern"]):
        return True, ""
    return False, f"Branch name '{name}' does not match the branch naming policy"


def check_commit_allowed(repo_path, branch: Optional[str] = None) -> Tuple[bool, str]:
    """(ok, reason) for committing on `branch` (current branch of repo_path when omitted)."""
    policy = load_policy()
    if policy["mode"] == "off" or not policy["blockDirectCommits"]:
        return True, ""
    if not branch:
        code, out, _ = run_git(Path(repo_path), ["rev-parse", "--abbrev-ref", "HEAD"])
        branch = out.strip() if code == 0 else ""
    if branch and branch in policy["protectedBranches"]:
        return False, f"Direct commits to protected branch '{branch}' are not allowed by the DevGit policy"
    return True, ""


def _gate(ok: bool, reason: str) -> Tuple[Optional[Dict[str, Any]], str]:
    """Turn a check result into (blocking response, warning) for the current mode."""
    if ok:
        return None, ""
    if policy_mode() == "block":
        return {"success": False, "error": reason, "policy": True}, ""
    return None, reason


def _with_warning(result: Any, warning: str) -> Any:
    if warning and isinstance(result, dict):
        result["policyWarning"] = warning
    return result


def enforce_branch_policy(name_fn=None):
    """Decorator for branch-creating handlers: blocks or warns on names that break the policy."""
    def decorator(fn):
        @functools.wraps(fn)
        def wrapper(data: dict):
            if name_fn:
                name = name_fn(data)
            else:
                name = str(data.get("branchName") or data.get("name") or "").strip()
            blocked, warning = (None, "")
            if name:
                blocked, warning = _gate(*check_branch_name(name))
            if blocked:
                return blocked
            return _with_warning(fn(data), warning)
        return wrapper
    return decorator


def enforce_commit_policy(fn):
    """Decorator for commit handlers: blocks or warns on direct commits to protected branches."""
    @functools.wraps(fn)
    def wrapper(data: dict):
        repo_path = str(data.get("repoPath") or "").strip()
        blocked, warning = (None, "")
        if repo_path:
            target = Path(repo_path).resolve()
            if target in discover_git_repos(get_workspace_root()):
                blocked, warning = _gate(*check_commit_allowed(target))
        if blocked:
            return blocked
        return _with_warning(fn(data), warning)
    return wrapper


def _policy_response(policy: Dict[str, Any]) -> Dict[str, Any]:
    return {**policy, "defaultBranchPattern": DEFAULT_BRANCH_PATTERN, "modes": list(POLICY_MODES)}


def serve_git_policy(path_str: str) -> Dict[str, Any]:
    """Policy config plus violations across workspace repos."""
    policy = load_policy()
    repos = discover_git_repos(get_workspace_root())
    violations: List[Dict[str, Any]] = []

    for repo in repos:
        code, out, _ = run_git(repo, ["for-each-ref", "--format=%(refname:short)", "refs/heads"])
        branches = [b.strip() for b in out.splitlines() if b.strip()] if code == 0 else []
        for branch in branches:
            if not _matches(branch, policy["branchPattern"]):
                violations.append({
                    "type": "branch_name",
                    "repo": repo.name,
                    "path": str(repo),
                    "branch": branch,
                    "message": f"Branch '{branch}' does not match the naming pattern",
                })
        for branch in policy["protectedBranches"]:
            if branch not in branches:
                continue
            code, count, _ = run_git(repo, ["rev-list", "--count", f"{branch}@{{upstream}}..{branch}"])
            if code != 0:
                continue
            try:
                ahead = int(count.strip() or "0")
            except ValueError:
                continue
            if ahead > 0:
                violations.append({
                    "type": "direct_commits",
                    "repo": repo.name,
                    "path": str(repo),
                    "branch": branch,
                    "ahead": ahead,
                    "message": f"Protected branch '{branch}' has {ahead} local commit(s) not on its upstream",
                })

    return {
        "success": True,
        "policy": _policy_response(policy),
        "violations": violations,
        "repoCount": len(repos),
    }


def handle_git_policy_save(data: dict) -> Dict[str, Any]:
    policy = load_policy()

    if "mode" in data:
        mode = str(data.get("mode") or "").strip().lower()
        if mode not in POLICY_MODES:
            return {"success": False, "error": f"Invalid mode: expected one of {', '.join(POLICY_MODES)}"}
        policy["mode"] = mode

    if "branchPattern" in data:
        pattern = str(data.get("branchPattern") or "").strip()
        ok, reason = _validate_pattern(pattern)
        if not ok:
            return {"success": False, "error": reason}
        policy["branchPattern"] = pattern

    if "protectedBranches" in data:
        raw = data.get("protectedBranches")
        items = raw if isinstance(raw, list) else str(raw or "").split(",")
        branches: List[str] = []
        for item in items:
            name = str(item).strip()
            if not name:
                continue
            ok, reason = validate_ref(name)
            if not ok:
                return {"success": False, "error": f"Invalid protected branch '{name}': {reason}"}
            if name not in branches:
                branches.append(name)
        policy["protectedBranches"] = branches

    if "blockDirectCommits" in data:
        policy["blockDirectCommits"] = data.get("blockDirectCommits") is True

    try:
        _write_policy(policy)
    except OSError as e:
        return {"success": False, "error": f"Could not save policy: {e}"}
    return {"success": True, "message": "Policy saved", "policy": _policy_response(policy)}


def handle_git_policy_check(data: dict) -> Dict[str, Any]:
    """Test a branch name against the saved pattern, or an unsaved branchPattern when given."""
    name = str(data.get("name") or data.get("branchName") or "").strip()
    if not name:
        return {"success": False, "error": "Missing name"}

    policy = load_policy()
    pattern = str(data.get("branchPattern") or "").strip() or policy["branchPattern"]
    ok, reason = _validate_pattern(pattern)
    if not ok:
        return {"success": False, "error": reason}

    valid, ref_reason = validate_ref(name)
    if not valid:
        return {"success": True, "ok": False, "reason": f"Not a valid git branch name: {ref_reason}", "mode": policy["mode"]}
    if not _matches(name, pattern):
        return {"success": True, "ok": False, "reason": f"Branch name '{name}' does not match the branch naming policy",
                "mode": policy["mode"]}
    return {"success": True, "ok": True, "reason": "", "mode": policy["mode"]}
