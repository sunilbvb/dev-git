"""DevGit tools, prompts and resources for the MCP server (devgit/mcp_server.py).

Kept free of the MCP SDK so it runs, and is tested, on Python 3.9 like the rest of DevGit.
Every tool wraps a router handler and returns compact JSON text. Tools sit in three tiers:
  read - never changes a repo
  safe - local changes you can undo (fetch, pull, branch, checkout, stage, stash, ...)
  full - commits, pushes, tags, merges, deletes and history rewrites
The server registers only the tiers its --mode allows (read < safe < full).
"""
import json
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Literal, Optional
from urllib.parse import urlencode

from devgit import router
from devgit.core.git import discover_git_repos, get_workspace_root, git_repo_status
from devgit.core.jobs import get_job

TIERS = ("read", "safe", "full")
MAX_OUTPUT_CHARS = 60_000
MAX_WAIT_SECONDS = 600
DRY_RUN_TTL_SECONDS = 30 * 60

ROOT_DIR = Path(__file__).resolve().parent.parent
DOCS_DIR = ROOT_DIR / "docs"

_MODE = "safe"
_DRY_RUNS: Dict[str, float] = {}
_DRY_RUNS_LOCK = threading.Lock()


class DevGitError(Exception):
    """A tool failure the client should show as an error result."""


@dataclass
class ToolSpec:
    name: str
    fn: Callable[..., str]
    tier: str
    remote: bool

    @property
    def read_only(self) -> bool:
        return self.tier == "read"

    @property
    def destructive(self) -> bool:
        return self.tier == "full"


@dataclass
class PromptSpec:
    name: str
    description: str
    fn: Callable[..., str]


@dataclass
class ResourceSpec:
    uri: str
    name: str
    description: str
    mime_type: str
    fn: Callable[[], str]


TOOLS: List[ToolSpec] = []
PROMPTS: List[PromptSpec] = []
RESOURCES: List[ResourceSpec] = []


def tool(tier: str, remote: bool = False):
    def register(fn: Callable[..., str]) -> Callable[..., str]:
        TOOLS.append(ToolSpec(fn.__name__, fn, tier, remote))
        return fn
    return register


def tools_for_mode(mode: str) -> List[ToolSpec]:
    allowed = TIERS[: TIERS.index(mode) + 1]
    return [t for t in TOOLS if t.tier in allowed]


def set_mode(mode: str) -> None:
    global _MODE
    if mode not in TIERS:
        raise ValueError(f"mode must be one of {', '.join(TIERS)}")
    _MODE = mode


def current_mode() -> str:
    return _MODE


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _rel(path: Path) -> str:
    try:
        rel = path.relative_to(get_workspace_root())
    except ValueError:
        return str(path)
    return str(rel) if str(rel) != "." else "."


def resolve_repo(repo: str) -> Path:
    """Accept an absolute path, a path relative to the workspace, or a repo folder name."""
    value = (repo or "").strip()
    if not value:
        raise DevGitError("Missing repo. Use a name or path from list_repos.")
    repos = discover_git_repos(get_workspace_root())
    candidate = Path(value).expanduser()
    if not candidate.is_absolute():
        candidate = get_workspace_root() / candidate
    if candidate.resolve() in repos:
        return candidate.resolve()
    matches = [r for r in repos if r.name == value]
    if len(matches) == 1:
        return matches[0]
    if matches:
        raise DevGitError(f"Repo name '{value}' is ambiguous: {', '.join(_rel(r) for r in matches)}. Use the path.")
    raise DevGitError(f"Unknown repo '{value}'. Call list_repos for valid names.")


def _repo_paths(repos: Optional[List[str]]) -> Optional[List[str]]:
    if not repos:
        return None
    return [str(resolve_repo(r)) for r in repos]


def _token() -> Dict[str, str]:
    """GitHub token for remote operations, read from the server's environment, never from tool input."""
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
    return {"githubToken": token} if token else {}


def _get(handler: Callable[[str], Dict[str, Any]], **params: Any) -> Dict[str, Any]:
    query = {}
    for key, value in params.items():
        if value is None or value == "":
            continue
        query[key] = ("true" if value else "false") if isinstance(value, bool) else str(value)
    return handler("/mcp?" + urlencode(query))


def _post(handler: Callable[[dict], Dict[str, Any]], **data: Any) -> Dict[str, Any]:
    return handler({k: v for k, v in data.items() if v is not None})


def _dump(value: Any) -> str:
    text = json.dumps(value, default=str, ensure_ascii=False, separators=(",", ":"))
    if len(text) > MAX_OUTPUT_CHARS:
        cut = len(text) - MAX_OUTPUT_CHARS
        text = text[:MAX_OUTPUT_CHARS] + f"... [truncated {cut} chars; narrow the request]"
    return text


def wait_for_job(job_id: str, timeout: float) -> Dict[str, Any]:
    deadline = time.monotonic() + max(0.0, min(timeout, MAX_WAIT_SECONDS))
    while True:
        job = get_job(job_id)
        if job is None:
            return {"id": job_id, "status": "unknown", "error": "Job not found (finished jobs expire after 10 minutes)"}
        if job.get("status") not in ("running", "stopping") or time.monotonic() >= deadline:
            return job
        time.sleep(0.5)


def _result(res: Any, wait: float = 0) -> str:
    if not isinstance(res, dict) or res.get("success") is False:
        raise DevGitError(_dump(res))
    if res.get("jobId") and wait > 0:
        job = wait_for_job(str(res["jobId"]), wait)
        res = dict(res, job=job)
        if job.get("status") == "error":
            raise DevGitError(_dump(res))
        if job.get("status") in ("running", "stopping"):
            res["note"] = f"Still running. Call job_status(job_id='{res['jobId']}') later."
    return _dump(res)


def _dry_run_key(*parts: Any) -> str:
    return json.dumps(parts, sort_keys=True, default=str)


def _remember_dry_run(key: str) -> None:
    with _DRY_RUNS_LOCK:
        _DRY_RUNS[key] = time.monotonic()


def _require_dry_run(key: str, how: str) -> None:
    with _DRY_RUNS_LOCK:
        at = _DRY_RUNS.get(key)
    if at is None or time.monotonic() - at > DRY_RUN_TTL_SECONDS:
        raise DevGitError(f"Refused: run {how} with the same arguments first, show the user the plan, "
                          "then repeat the call once they approve.")


def load_apps_config() -> List[Any]:
    """DevGit's apps_config.json, falling back to the workspace's .dev-dashboard copy."""
    for f in (ROOT_DIR / "workspace_assets" / "apps_config.json",
              get_workspace_root() / ".dev-dashboard" / "apps_config.json"):
        if not f.is_file():
            continue
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, list):
            return data
    return []


# ---------------------------------------------------------------------------
# Tier: read
# ---------------------------------------------------------------------------

@tool("read")
def workspace_info() -> str:
    """Active workspace root, saved workspaces, the app list (apps_config.json: id, version, stack, app or package),
    this server's mode (read/safe/full) and whether a GitHub token is set for remote operations."""
    return _result({
        "success": True,
        "workspace": str(get_workspace_root()),
        "savedWorkspaces": router.list_workspaces(),
        "apps": load_apps_config(),
        "mode": current_mode(),
        "githubToken": bool(_token()),
    })


@tool("read")
def list_repos() -> str:
    """Every Git repo in the workspace: branch, uncommitted changes, ahead/behind upstream, conflicts, stashes.
    Start here. Every `repo` argument in other tools takes a name or path from this list."""
    res = router.serve_git_repos("/mcp")
    rows = []
    for r in res.get("repos", []):
        row = {
            "repo": r.get("name"),
            "path": _rel(Path(r.get("path", ""))),
            "branch": r.get("branch"),
            "dirty": r.get("dirty"),
            "changes": r.get("changes"),
            "ahead": r.get("ahead"),
            "behind": r.get("behind"),
            "conflict": r.get("conflict"),
            "stashes": r.get("stashCount"),
        }
        if r.get("isWorktree"):
            row["worktreeOf"] = r.get("mainWorktree")
        rows.append(row)
    return _result({"success": True, "workspace": res.get("workspace"), "repos": rows})


@tool("read", remote=True)
def repo_info(
    repo: str,
    section: Literal["branches", "status", "files", "commits", "graph", "stashes", "tags",
                     "worktrees", "submodules", "reflog", "contributors", "user"],
    limit: int = 0,
    branch: str = "",
    ref: str = "",
) -> str:
    """Details for one repo.

    section: branches (local/remote) | status | files (staged/unstaged/untracked) | commits | graph (commit DAG)
    | stashes | tags (local and on origin) | worktrees | submodules | reflog (also recently deleted branches)
    | contributors | user (git identity).
    limit: max entries for commits, graph and reflog (0 = default).
    branch: commits only, branch to list (default: current).
    ref: reflog only, ref to read (default: HEAD)."""
    path = str(resolve_repo(repo))
    lim = limit or None
    handlers: Dict[str, Callable[[], Dict[str, Any]]] = {
        "branches": lambda: _get(router.serve_git_branches, repoPath=path),
        "status": lambda: _get(router.serve_git_status, repoPath=path),
        "files": lambda: _get(router.serve_git_status_files, repoPath=path),
        "commits": lambda: _get(router.serve_git_commits, repoPath=path, branch=branch, limit=lim),
        "graph": lambda: _get(router.serve_git_graph, repoPath=path, limit=lim),
        "stashes": lambda: _get(router.serve_git_stashes, repoPath=path),
        "tags": lambda: _post(router.handle_git_tags_list, repoPath=path, **_token()),
        "worktrees": lambda: _get(router.serve_git_worktrees, repoPath=path),
        "submodules": lambda: _get(router.serve_git_submodules, repoPath=path),
        "reflog": lambda: _get(router.serve_git_reflog, repoPath=path, ref=ref, limit=lim),
        "contributors": lambda: _post(router.handle_git_contributors, repoPath=path),
        "user": lambda: _get(router.serve_git_user, repoPath=path),
    }
    if section not in handlers:
        raise DevGitError(f"Unknown section '{section}'. Use one of: {', '.join(handlers)}")
    return _result(handlers[section]())


@tool("read")
def diff(repo: str, file: str = "", staged: bool = False, max_chars: int = 20000) -> str:
    """Unified diff of uncommitted changes in a repo (working tree, or the index when staged=true).
    file: limit to one path. max_chars: cut the diff text after this many characters."""
    res = _get(router.serve_git_diff, repoPath=str(resolve_repo(repo)), file=file, staged=staged)
    text = res.get("diff")
    if isinstance(text, str) and max_chars > 0 and len(text) > max_chars:
        res = dict(res, diff=text[:max_chars], truncated=True, totalChars=len(text))
    return _result(res)


@tool("read")
def search_code(query: str, repo: str = "", regex: bool = False, ignore_case: bool = False,
                path_glob: str = "", max_per_repo: int = 0) -> str:
    """git grep across every repo (or one repo), grouped by repo.
    regex: treat query as a regular expression. path_glob: e.g. '*.dart' or 'lib/**'.
    max_per_repo: cap matches per repo (0 = default)."""
    return _result(_get(
        router.serve_git_search, q=query, repoPath=str(resolve_repo(repo)) if repo else None,
        regex=regex, ignoreCase=ignore_case, pathGlob=path_glob, maxPerRepo=max_per_repo or None,
    ))


@tool("read")
def file_info(repo: str, view: Literal["history", "blame", "tracked"], file: str = "", query: str = "",
              rev: str = "", limit: int = 0) -> str:
    """File-level history.
    view=history: commits touching `file` (follows renames). view=blame: line-by-line blame of `file` at `rev`
    (default HEAD). view=tracked: tracked files whose path contains `query`. limit: max entries (0 = default)."""
    path = str(resolve_repo(repo))
    if view == "history":
        res = _get(router.serve_git_file_history, repoPath=path, file=file, limit=limit or None)
    elif view == "blame":
        res = _get(router.serve_git_blame, repoPath=path, file=file, rev=rev)
    elif view == "tracked":
        res = _get(router.serve_git_tracked_files, repoPath=path, query=query, limit=limit or None)
    else:
        raise DevGitError("view must be history, blame or tracked")
    return _result(res)


@tool("read")
def doctor(repo: str) -> str:
    """Health audit of one repo: stale or merged branches, tags not pushed, large files, with suggested fixes."""
    return _result(_get(router.serve_git_doctor, repoPath=str(resolve_repo(repo))))


@tool("read")
def branch_policy(check_branch: str = "") -> str:
    """Branch policy (mode off/warn/block, naming pattern, protected branches) and current violations.
    check_branch: also test this branch name against the policy."""
    res = _get(router.serve_git_policy)
    if check_branch and res.get("success") is not False:
        res = dict(res, check=router.handle_git_policy_check({"name": check_branch}))
    return _result(res)


@tool("read")
def dependencies(package: str = "", only_mismatched: bool = False) -> str:
    """pubspec.yaml dependency constraints across every repo and Melos package.
    package: limit to one package. only_mismatched: only packages whose constraints differ between users."""
    return _result(_get(router.serve_git_deps, package=package, onlyMismatched=only_mismatched or None))


@tool("read")
def conflicts(repo: str, file: str = "") -> str:
    """Merge conflicts. Without file: conflicted files and the operation in progress (merge, rebase,
    cherry-pick, revert). With file: that file's conflict blocks, ours vs theirs."""
    path = str(resolve_repo(repo))
    if file:
        return _result(_get(router.serve_git_conflict_file, repoPath=path, file=file))
    return _result(_get(router.serve_git_conflicts_list, repoPath=path))


@tool("read")
def detect_checks(repos: List[str]) -> str:
    """The analyze, lint and test commands DevGit would run for each repo (see run_checks)."""
    return _result(_post(router.handle_git_checks_detect, repoPaths=_repo_paths(repos)))


@tool("read")
def job_status(job_id: str, wait_seconds: int = 0) -> str:
    """Status and output of a background job (fetch, pull, push, switch_all_repos, run_checks, release_all_run).
    wait_seconds: wait up to this long for it to finish."""
    return _result({"success": True, "job": wait_for_job(job_id, wait_seconds)})


@tool("read")
def pr_preview(repo: str, head: str = "", base: str = "") -> str:
    """Suggested PR title and body from the commits on head that are not on base, plus the origin
    owner/repo and whether head is pushed. head defaults to the current branch."""
    return _result(_get(router.serve_git_pr_preview, repoPath=str(resolve_repo(repo)), head=head, base=base))


@tool("read", remote=True)
def list_prs(repo: str = "", state: Literal["open", "closed", "all"] = "open",
             role: Literal["all", "authored", "review_requested", "involved"] = "all",
             limit: int = 30) -> str:
    """List GitHub pull requests for `repo` or across all GitHub repos in the workspace when `repo` is empty.
    role=authored|review_requested|involved requires GITHUB_TOKEN in the server environment."""
    path = str(resolve_repo(repo)) if repo else "all"
    return _result(_post(router.handle_git_pr_list, repoPath=path, state=state, role=role,
                         limit=limit, **_token()))


@tool("read", remote=True)
def pr_detail(repo: str, number: int) -> str:
    """Inspect a GitHub PR's body, mergeability, file stats, reviewer verdicts, and CI check runs."""
    return _result(_post(router.handle_git_pr_detail, repoPath=str(resolve_repo(repo)),
                         number=number, **_token()))


@tool("read", remote=True)
def actions_runs(repo: str = "", branch: str = "", status: str = "", limit: int = 15) -> str:
    """List recent GitHub Actions workflow runs for `repo` or across all GitHub repos when empty."""
    path = str(resolve_repo(repo)) if repo else "all"
    return _result(_post(router.handle_git_actions_runs, repoPath=path, branch=branch,
                         status=status, limit=limit, **_token()))


@tool("read")
def scan_secrets(repo: str = "") -> str:
    """Scan staged, working-tree, and unpushed changes for accidental secrets, .env files, and large files."""
    path = str(resolve_repo(repo)) if repo else "all"
    return _result(_get(router.serve_git_guard_scan, repoPath=path))


@tool("read")
def audit_remotes(repo: str = "") -> str:
    """Audit git user.name/email, origin SSH/HTTPS protocols, and upstream tracking across workspace repos."""
    path = str(resolve_repo(repo)) if repo else "all"
    return _result(_get(router.serve_git_audit_remotes, repoPath=path))


@tool("read")
def bisect_status(repo: str) -> str:
    """Return active git bisect status, current HEAD, bisect log, and allowlisted checks for `repo`."""
    return _result(_get(router.serve_git_bisect_status, repoPath=str(resolve_repo(repo))))


@tool("read")
def changelog_preview(repo: str, from_ref: str = "", to_ref: str = "HEAD", version: str = "") -> str:
    """Changelog Markdown grouped by conventional-commit type for from_ref..to_ref.
    from_ref defaults to the latest tag. version: heading to use (default Unreleased)."""
    return _result(_post(router.handle_git_changelog_preview, repoPath=str(resolve_repo(repo)),
                         fromRef=from_ref, toRef=to_ref, version=version))


@tool("read")
def rebase_plan(repo: str, base: str) -> str:
    """Commits on the current branch since its merge-base with base, oldest first, each with a `pushed` flag.
    Use it to build the steps for rewrite_history."""
    return _result(_get(router.serve_git_rebase_plan, repoPath=str(resolve_repo(repo)), base=base))


@tool("read")
def release_info(repo: str, view: Literal["recommend_bump", "compare_tags"], from_tag: str = "",
                 to_tag: str = "") -> str:
    """Release helpers. view=recommend_bump: next semantic version from commits since the last tag.
    view=compare_tags: commits between from_tag and to_tag."""
    path = str(resolve_repo(repo))
    if view == "recommend_bump":
        return _result(_post(router.handle_git_recommend_bump, repoPath=path))
    if view == "compare_tags":
        return _result(_post(router.handle_git_tags_compare, repoPath=path, fromTag=from_tag, toTag=to_tag))
    raise DevGitError("view must be recommend_bump or compare_tags")


def _align_targets(targets: Optional[List[Dict[str, str]]]) -> Optional[List[Dict[str, str]]]:
    if not targets:
        return None
    out = []
    for t in targets:
        item = dict(t)
        item["repo"] = str(resolve_repo(str(t.get("repo") or "")))
        out.append(item)
    return out


@tool("read")
def project_preview(path: str = "", name: str = "") -> str:
    """Inspect a folder inside the active or saved workspace before creating and pushing a GitHub project."""
    return _result(_get(router.serve_git_project_preview, path=path or None, name=name or None))


@tool("read")
def align_dependency_preview(package: str, constraint: str,
                             targets: Optional[List[Dict[str, str]]] = None) -> str:
    """Dry run: which pubspec.yaml files align_dependency would change to set `package` to `constraint`
    (e.g. ^1.2.3). targets: optional list of {repo, pubspec, section}; default is every hosted usage."""
    resolved = _align_targets(targets)
    res = _post(router.handle_git_deps_align, package=package, constraint=constraint, targets=resolved,
                dryRun=True)
    out = _result(res)
    _remember_dry_run(_dry_run_key("align_dependency", package, constraint, resolved))
    return out


# ---------------------------------------------------------------------------
# Tier: safe (local changes you can undo)
# ---------------------------------------------------------------------------

@tool("safe", remote=True)
def fetch(repo: str = "", wait_seconds: int = 60) -> str:
    """git fetch for one repo, or every repo when repo is empty. Runs as a job; waits up to wait_seconds."""
    data: Dict[str, Any] = {"scope": "one", "repoPath": str(resolve_repo(repo))} if repo else {"scope": "all"}
    return _result(router.handle_git_fetch({**data, **_token()}), wait=wait_seconds)


@tool("safe", remote=True)
def pull(repo: str, wait_seconds: int = 60) -> str:
    """git pull on the repo's current branch (creates a merge commit if the branch has diverged; check
    ahead/behind in list_repos first). Runs as a job; waits up to wait_seconds."""
    return _result(_post(router.handle_git_pull, repoPath=str(resolve_repo(repo)), **_token()), wait=wait_seconds)


@tool("safe", remote=True)
def checkout_pr(repo: str, head_ref: str) -> str:
    """Fetch a PR's head branch from origin and check it out locally (requires a clean working tree)."""
    return _result(_post(router.handle_git_pr_checkout, repoPath=str(resolve_repo(repo)),
                         headRef=head_ref, **_token()))


@tool("safe")
def fix_remote_identity(action: Literal["set_identity", "set_upstream", "switch_protocol"],
                        repo: str = "", user_name: str = "", user_email: str = "",
                        protocol: str = "") -> str:
    """Fix identity/remote consistency across `repo` (or all repos when empty)."""
    path = str(resolve_repo(repo)) if repo else "all"
    return _result(_post(router.handle_git_audit_fix, repoPath=path, action=action,
                         userName=user_name, userEmail=user_email, protocol=protocol))


@tool("safe")
def bisect_action(repo: str, action: Literal["start", "good", "bad", "skip", "reset"],
                  good_ref: str = "", bad_ref: str = "HEAD") -> str:
    """Start or step through a git bisect session in `repo` (requires a clean working tree to start)."""
    path = str(resolve_repo(repo))
    if action == "start":
        return _result(_post(router.handle_git_bisect_start, repoPath=path, goodRef=good_ref, badRef=bad_ref))
    return _result(_post(router.handle_git_bisect_step, repoPath=path, verdict=action))


@tool("safe", remote=True)
def create_branch(repo: str, branch: str, base_branch: str = "", scoped: bool = True, dry_run: bool = True,
                  skip_existing: bool = False) -> str:
    """Create a branch. Always call with dry_run=true first and show the user the plan; a real run is refused
    until a dry run with the same arguments succeeded.

    scoped=true (default): DevGit's Melos fan-out. `repo` is the app; its dependent package repos are found
    with melos. The app repo gets `branch`; each package repo gets the app slug nested in
    (hotfix/v1.0.8/x -> hotfix/gyo-business/v1.0.8/x). Each repo: checkout base_branch (default main),
    pull --ff-only, checkout -b. Pre-checks every repo first and changes nothing if any check fails.
    If the branch exists somewhere, nothing changes; ask the user, then retry with skip_existing=true.
    scoped=false: one `git checkout -b` in this repo from its current HEAD (base_branch not allowed)."""
    path = str(resolve_repo(repo))
    key = _dry_run_key("create_branch", path, branch, base_branch, scoped, skip_existing)
    if not scoped:
        if base_branch:
            raise DevGitError("base_branch needs scoped=true; scoped=false branches from the current HEAD.")
        if dry_run:
            status = git_repo_status(Path(path))
            _remember_dry_run(key)
            return _result({"success": True, "dryRun": True, "changed": False, "repo": _rel(Path(path)),
                            "from": status.get("branch"), "dirty": status.get("dirty"), "branch": branch})
        _require_dry_run(key, "create_branch with dry_run=true")
        return _result(_post(router.handle_git_branch_create, repoPath=path, branchName=branch, checkout=True))

    data = {"repoPath": path, "branchName": branch, "baseBranch": base_branch or None,
            "skipExisting": skip_existing, **_token()}
    if dry_run:
        out = _result(_post(router.handle_git_branch_create_scoped, **data, dryRun=True))
        _remember_dry_run(key)
        return out
    _require_dry_run(key, "create_branch with dry_run=true")
    return _result(_post(router.handle_git_branch_create_scoped, **data, dryRun=False))


@tool("safe")
def checkout(repo: str, branch: str) -> str:
    """Switch a repo to an existing branch. Refuses when the working tree has uncommitted changes.
    If the branch does not exist it returns prompt=true and changes nothing."""
    return _result(_post(router.handle_git_branch_action, repoPath=str(resolve_repo(repo)), branch=branch,
                         action="checkout"))


@tool("safe", remote=True)
def switch_all_repos(target_branch: str, wait_seconds: int = 180) -> str:
    """Check out target_branch and git pull in EVERY repo of the workspace (the dashboard's Sync All).
    Repos where checkout or pull fails are reported and skipped. Runs as a job; waits up to wait_seconds."""
    return _result(_post(router.handle_git_sync_all_branches, targetBranch=target_branch, **_token()),
                   wait=wait_seconds)


@tool("safe")
def stage(repo: str, files: Optional[List[str]] = None, unstage: bool = False) -> str:
    """Stage files (or unstage them with unstage=true). Empty files means every changed file."""
    action = ("unstage" if unstage else "stage") + ("" if files else "_all")
    return _result(_post(router.handle_git_stage, repoPath=str(resolve_repo(repo)), action=action,
                         files=files or []))


@tool("safe")
def stash(repo: str, action: Literal["create", "apply"], message: str = "", include_untracked: bool = False,
          stash_ref: str = "") -> str:
    """action=create: stash uncommitted changes (message, include_untracked).
    action=apply: apply a stash and keep it (stash_ref like stash@{0}; default latest)."""
    path = str(resolve_repo(repo))
    if action == "create":
        return _result(_post(router.handle_git_stash_create, repoPath=path, message=message,
                             includeUntracked=include_untracked))
    if action == "apply":
        return _result(_post(router.handle_git_stash_apply, repoPath=path, stashRef=stash_ref or "stash@{0}"))
    raise DevGitError("action must be create or apply")


@tool("safe")
def add_worktree(repo: str, path: str, branch: str, new_branch: bool = False) -> str:
    """Add a git worktree for branch at path (relative paths are next to the repo).
    new_branch=true creates the branch from the current HEAD."""
    return _result(_post(router.handle_git_worktree_add, repoPath=str(resolve_repo(repo)), worktreePath=path,
                         branch=branch, newBranch=new_branch))


@tool("safe", remote=True)
def submodules(repo: str, action: Literal["update", "sync"], init: bool = True, recursive: bool = False,
               remote: bool = False, path: str = "") -> str:
    """action=update: git submodule update (init, recursive, remote = track the remote branch; path = one
    submodule). action=sync: git submodule sync (recursive)."""
    target = str(resolve_repo(repo))
    if action == "update":
        return _result(_post(router.handle_git_submodules_update, repoPath=target, init=init, recursive=recursive,
                             remote=remote, path=path or None, **_token()))
    if action == "sync":
        return _result(_post(router.handle_git_submodules_sync, repoPath=target, recursive=recursive))
    raise DevGitError("action must be update or sync")


@tool("safe")
def write_changelog(repo: str, from_ref: str = "", to_ref: str = "HEAD", version: str = "",
                    file: str = "CHANGELOG.md") -> str:
    """Prepend the changelog_preview section to a changelog file in the repo. Does not commit."""
    return _result(_post(router.handle_git_changelog_write, repoPath=str(resolve_repo(repo)), fromRef=from_ref,
                         toRef=to_ref, version=version, file=file))


@tool("safe")
def resolve_conflict(repo: str, file: str, strategy: Literal["ours", "theirs", "custom"],
                     content: str = "") -> str:
    """Resolve one conflicted file and stage it: keep ours, keep theirs, or write `content` (strategy=custom)."""
    if strategy == "custom" and not content:
        raise DevGitError("strategy=custom needs content")
    return _result(_post(router.handle_git_conflict_resolve, repoPath=str(resolve_repo(repo)), file=file,
                         strategy=strategy, content=content if strategy == "custom" else None))


@tool("safe")
def abort_operation(repo: str) -> str:
    """Abort the merge, rebase, cherry-pick or revert in progress and return to the state before it."""
    return _result(_post(router.handle_git_conflict_abort, repoPath=str(resolve_repo(repo))))


@tool("safe")
def run_checks(repos: List[str], kinds: Optional[List[Literal["analyze", "lint", "test"]]] = None,
               stop_on_failure: bool = False, wait_seconds: int = 0) -> str:
    """Run the analyze/lint/test commands from detect_checks as a background job (default kinds: analyze, test).
    Returns the job id; use job_status, or wait up to wait_seconds here."""
    return _result(_post(router.handle_git_checks_run, repoPaths=_repo_paths(repos), kinds=kinds,
                         stopOnFailure=stop_on_failure), wait=wait_seconds)


def _release_key(repos: Optional[List[str]], source: str, dest: str) -> str:
    return _dry_run_key("release_all", sorted(repos or []), source, dest)


@tool("safe", remote=True)
def release_all_preview(repos: Optional[List[str]] = None, source_branch: str = "develop",
                        release_branch: str = "main", tags: Optional[List[str]] = None) -> str:
    """Fetch, then report what release_all_run would do per repo: commits to merge from source_branch into
    release_branch, whether it fast-forwards, and the tags it would push. Changes no branches.
    repos: default every repo. tags: tag names to report (e.g. v1.2.0)."""
    paths = _repo_paths(repos)
    out = _result(_post(router.handle_git_release_all_preview, repoPaths=paths, sourceBranch=source_branch,
                        releaseBranch=release_branch, tags=tags, **_token()))
    _remember_dry_run(_release_key(paths, source_branch, release_branch))
    return out


# ---------------------------------------------------------------------------
# Tier: full (commits, pushes, tags, merges, deletes, history rewrites)
# Only registered with --mode full. Ask the user before every call.
# ---------------------------------------------------------------------------

@tool("full")
def commit(repo: str, message: str, stage_all: bool = False) -> str:
    """Commit staged changes (stage_all=true runs git add -A first). Branch policy may block direct commits."""
    return _result(_post(router.handle_git_commit_async, repoPath=str(resolve_repo(repo)), message=message,
                         stageAll=stage_all))


@tool("full", remote=True)
def push(repo: str, force: bool = False, wait_seconds: int = 120) -> str:
    """git push the current branch to its upstream (the branch needs one; branch_action push pushes a named
    branch to origin). force=true uses --force-with-lease. Runs as a job; waits up to wait_seconds."""
    return _result(_post(router.handle_git_push, repoPath=str(resolve_repo(repo)), force=force, **_token()),
                   wait=wait_seconds)


@tool("full")
def discard_changes(repo: str, files: List[str]) -> str:
    """Throw away uncommitted changes in the listed files. Cannot be undone."""
    if not files:
        raise DevGitError("List the files to discard.")
    return _result(_post(router.handle_git_stage, repoPath=str(resolve_repo(repo)), action="discard",
                         files=files))


@tool("full")
def stash_drop(repo: str, action: Literal["pop", "drop"], stash_ref: str = "") -> str:
    """action=pop: apply a stash and delete it. action=drop: delete a stash without applying it.
    stash_ref like stash@{0} (default latest)."""
    path = str(resolve_repo(repo))
    ref = stash_ref or "stash@{0}"
    if action == "pop":
        return _result(_post(router.handle_git_stash_pop, repoPath=path, stashRef=ref))
    if action == "drop":
        return _result(_post(router.handle_git_stash_drop, repoPath=path, stashRef=ref))
    raise DevGitError("action must be pop or drop")


@tool("full")
def continue_operation(repo: str) -> str:
    """Continue the merge, rebase, cherry-pick or revert once every conflict is resolved and staged.
    Creates the commit(s)."""
    return _result(_post(router.handle_git_conflict_continue, repoPath=str(resolve_repo(repo))))


@tool("full")
def delete_branch(repo: str, branch: str, force: bool = False) -> str:
    """Delete a local branch (force=true deletes it even if unmerged)."""
    return _result(_post(router.handle_git_branch_delete, repoPath=str(resolve_repo(repo)), branchName=branch,
                         force=force))


@tool("full", remote=True)
def finish_branch(repo: str, branch: str, base_branch: str, delete_branch: bool = True) -> str:
    """Merge branch into base_branch, push base_branch, and delete branch (delete_branch=true)."""
    return _result(_post(router.handle_git_branch_finish, repoPath=str(resolve_repo(repo)), branchName=branch,
                         baseBranch=base_branch, deleteBranch=delete_branch, **_token()))


@tool("full", remote=True)
def hotfix_finish(repo: str, branch: str, tag_version: str, push: bool = True, message: str = "") -> str:
    """Finish a hotfix: merge into main, tag tag_version, merge into develop, delete the hotfix branch,
    and push (push=true)."""
    return _result(_post(router.handle_git_hotfix_finish, repoPath=str(resolve_repo(repo)), branchName=branch,
                         tagVersion=tag_version, push=push, message=message, **_token()))


@tool("full", remote=True)
def branch_action(repo: str, branch: str,
                  action: Literal["merge", "merge-current-into-this", "merge-this-into-current", "rebase",
                                  "push", "rename"],
                  new_branch: str = "", remote: bool = False) -> str:
    """Branch operations from the dashboard. Refuses when the working tree is dirty.
    merge / merge-this-into-current: merge branch into the current branch. merge-current-into-this: the
    reverse. rebase: rebase onto branch. push: push branch. rename: rename to new_branch (remote=true also
    renames it on origin)."""
    return _result(_post(router.handle_git_branch_action, repoPath=str(resolve_repo(repo)), branch=branch,
                         action=action, newBranch=new_branch or None, remote=remote, **_token()))


@tool("full", remote=True)
def tag(repo: str, action: Literal["create", "delete", "push", "edit"], tag: str = "", new_tag: str = "",
        message: str = "", push_to_remote: bool = False, scoped: bool = False, dry_run: bool = False) -> str:
    """Tags.
    create: annotated tag (blank tag = pubspec version); push_to_remote; scoped=true tags the app as v<ver>
    and each dependent package repo as <app-slug>-v<ver>; dry_run=true returns the plan.
    delete: delete local tag. push: push tag to origin (blank = all tags). edit: rename tag to new_tag with
    a new message."""
    path = str(resolve_repo(repo))
    if action == "create":
        return _result(_post(router.handle_git_tag_create, repoPath=path, tagName=tag, message=message,
                             pushToRemote=push_to_remote, useMelos=scoped, dryRun=dry_run, **_token()))
    if action == "delete":
        return _result(_post(router.handle_git_tag_delete, repoPath=path, version=tag))
    if action == "push":
        return _result(_post(router.handle_git_tag_push, repoPath=path, version=tag or None, **_token()))
    if action == "edit":
        return _result(_post(router.handle_git_tag_edit, repoPath=path, oldVersion=tag, newVersion=new_tag,
                             message=message))
    raise DevGitError("action must be create, delete, push or edit")


@tool("full", remote=True)
def create_release(repo: str, tag: str, title: str = "", body: str = "") -> str:
    """Create a GitHub release for an existing pushed tag (needs GITHUB_TOKEN in the server environment)."""
    return _result(_post(router.handle_git_release_create, repoPath=str(resolve_repo(repo)), tagName=tag,
                         title=title, body=body, **_token()))


@tool("full", remote=True)
def release_all_run(repos: List[str], source_branch: str = "develop", release_branch: str = "main",
                    mode: Literal["release", "sync"] = "release", notes: str = "", tags: Optional[List[str]] = None,
                    github_releases: bool = False, back_merge: bool = False, wait_seconds: int = 0) -> str:
    """Merge source_branch into release_branch and push, in each repo (mode=release also pushes `tags` and,
    with github_releases=true, creates GitHub releases; back_merge=true merges release_branch back into
    source_branch). Refused until release_all_preview ran with the same repos and branches.
    Runs as a job; waits up to wait_seconds."""
    paths = _repo_paths(repos)
    _require_dry_run(_release_key(paths, source_branch, release_branch), "release_all_preview")
    return _result(_post(router.handle_git_release_all_run, repoPaths=paths, sourceBranch=source_branch,
                         releaseBranch=release_branch, mode=mode, notes=notes, tags=tags,
                         githubReleases=github_releases, backMerge=back_merge, **_token()), wait=wait_seconds)


@tool("full", remote=True)
def create_pr(repo: str, head: str, base: str, title: str, body: str = "", draft: bool = False,
              push: bool = True) -> str:
    """Open a GitHub pull request from head into base (push=true pushes head first). github.com remotes only;
    needs GITHUB_TOKEN in the server environment. Use pr_preview for the title and body."""
    return _result(_post(router.handle_git_pr_create, repoPath=str(resolve_repo(repo)), head=head, base=base,
                         title=title, body=body, draft=draft, push=push, **_token()))


@tool("full", remote=True)
def rerun_workflow(repo: str, run_id: int, failed_only: bool = True) -> str:
    """Re-run a GitHub Actions workflow run (or failed jobs only). Needs GITHUB_TOKEN in the server environment."""
    return _result(_post(router.handle_git_actions_rerun, repoPath=str(resolve_repo(repo)),
                         runId=run_id, failedOnly=failed_only, **_token()))


@tool("full", remote=True)
def create_project(path: str, name: str, owner: str = "", private: bool = True, description: str = "",
                   homepage: str = "", default_branch: str = "main", topics: Optional[List[str]] = None,
                   create_readme: bool = False, create_gitignore: bool = False,
                   gitignore_template: str = "", license_template: str = "",
                   commit_message: str = "chore: initial commit", push: bool = True,
                   dry_run: bool = True) -> str:
    """Initialize a new or existing folder with Git, create the repository on GitHub, commit, and push.
    Needs GITHUB_TOKEN in the server environment with repo creation & push permissions. Always call with
    dry_run=true first and show the user the plan; dry_run=false is refused until dry_run=true succeeded."""
    key = _dry_run_key("create_project", path, name, owner, private, default_branch, push)
    if dry_run:
        res = _post(router.handle_git_project_create, path=path, name=name, owner=owner, private=private,
                    description=description, homepage=homepage, defaultBranch=default_branch, topics=topics,
                    createReadme=create_readme, createGitignore=create_gitignore,
                    gitignoreTemplate=gitignore_template, licenseTemplate=license_template,
                    commitMessage=commit_message, push=push, dryRun=True, **_token())
        out = _result(res)
        _remember_dry_run(key)
        return out
    _require_dry_run(key, "create_project(..., dry_run=True)")
    return _result(_post(router.handle_git_project_create, path=path, name=name, owner=owner, private=private,
                         description=description, homepage=homepage, defaultBranch=default_branch, topics=topics,
                         createReadme=create_readme, createGitignore=create_gitignore,
                         gitignoreTemplate=gitignore_template, licenseTemplate=license_template,
                         commitMessage=commit_message, push=push, dryRun=False, **_token()))


@tool("full")
def rewrite_history(repo: str, action: Literal["rebase", "squash"], base: str,
                    steps: Optional[List[Dict[str, str]]] = None, message: str = "") -> str:
    """Rewrite the current branch's commits since base. Saves a devgit-backup/... branch first.
    action=rebase: apply `steps` from rebase_plan, a list of {hash, action: pick|reword|squash|fixup|drop,
    message}, in the new order. action=squash: squash the whole branch into one commit with `message`."""
    path = str(resolve_repo(repo))
    if action == "rebase":
        return _result(_post(router.handle_git_rebase_apply, repoPath=path, base=base, steps=steps or []))
    if action == "squash":
        return _result(_post(router.handle_git_rebase_squash, repoPath=path, base=base, message=message))
    raise DevGitError("action must be rebase or squash")


@tool("full")
def restore_from_reflog(repo: str, hash: str, mode: Literal["branch", "reset"], name: str = "") -> str:
    """Recover a lost commit from the reflog. mode=branch: new branch `name` at hash. mode=reset:
    git reset --keep to hash after saving a devgit-backup/... branch."""
    return _result(_post(router.handle_git_reflog_restore, repoPath=str(resolve_repo(repo)), hash=hash,
                         mode=mode, name=name or None))


@tool("full")
def cherry_pick(repo: str, hashes: List[str], target_branch: str = "") -> str:
    """Cherry-pick commits (with -x) onto target_branch (default current). Stops on conflict (conflict=true)."""
    return _result(_post(router.handle_git_cherry_pick, repoPath=str(resolve_repo(repo)), hashes=hashes,
                         targetBranch=target_branch or None))


@tool("full")
def revert(repo: str, hash: str) -> str:
    """Revert a commit (merge commits use -m 1). Stops on conflict (conflict=true)."""
    return _result(_post(router.handle_git_revert, repoPath=str(resolve_repo(repo)), hash=hash))


@tool("full", remote=True)
def doctor_fix(repo: str, action: Literal["delete_branch", "prune_remote", "push_tags"], item: str = "") -> str:
    """Apply a doctor fix: delete_branch (item = merged branch), prune_remote, or push_tags."""
    return _result(_post(router.handle_git_doctor_fix, repoPath=str(resolve_repo(repo)), action=action,
                         item=item, **_token()))


@tool("full")
def remove_worktree(repo: str, path: str = "", force: bool = False) -> str:
    """Remove the worktree at path (force=true even with uncommitted changes). Empty path prunes stale
    worktree records instead."""
    target = str(resolve_repo(repo))
    if not path:
        return _result(_post(router.handle_git_worktree_prune, repoPath=target))
    return _result(_post(router.handle_git_worktree_remove, repoPath=target, worktreePath=path, force=force))


@tool("full")
def align_dependency(package: str, constraint: str, targets: Optional[List[Dict[str, str]]] = None) -> str:
    """Rewrite `package`'s constraint in pubspec.yaml files (no commit, no pub get). Refused until
    align_dependency_preview ran with the same arguments."""
    resolved = _align_targets(targets)
    _require_dry_run(_dry_run_key("align_dependency", package, constraint, resolved), "align_dependency_preview")
    return _result(_post(router.handle_git_deps_align, package=package, constraint=constraint, targets=resolved,
                         dryRun=False))


@tool("full")
def save_branch_policy(mode: Literal["off", "warn", "block"], branch_pattern: str = "",
                       protected_branches: Optional[List[str]] = None,
                       block_direct_commits: Optional[bool] = None) -> str:
    """Save the branch policy (~/.devgit/policy.json), which the dashboard and this server enforce."""
    return _result(_post(router.handle_git_policy_save, mode=mode, branchPattern=branch_pattern or None,
                         protectedBranches=protected_branches, blockDirectCommits=block_direct_commits))


# ---------------------------------------------------------------------------
# Prompts (slash commands in Claude Code) and resources
# ---------------------------------------------------------------------------

_BRANCH_KINDS = {
    "hotfix": ("hotfix", "main"),
    "feature": ("features", "develop"),
    "bugfix": ("bugfix", "develop"),
    "release": ("releases", "develop"),
}


def start_branch(kind: str, app: str, version: str, ticket: str, base_branch: str = "") -> str:
    prefix, default_base = _BRANCH_KINDS.get(kind.strip().lower(), (kind.strip(), "develop"))
    base = base_branch.strip() or default_base
    name = f"{prefix}/v{version.strip().lstrip('vV')}/{ticket.strip()}"
    return (
        f"Start the {kind} branch `{name}` for app `{app}` and its dependent package repos with DevGit.\n\n"
        "1. Call list_repos. Confirm the app repo exists; note each repo's branch and uncommitted changes.\n"
        f"2. Call create_branch(repo=\"{app}\", branch=\"{name}\", base_branch=\"{base}\", scoped=true, "
        "dry_run=true).\n"
        "3. Show the plan as a table: repo | current branch | new branch | problem.\n"
        "4. If any repo is dirty, the base branch is missing, or the branch already exists, stop and report. "
        "Do not stash, discard or delete anything.\n"
        "5. Only after I approve, repeat the call with dry_run=false.\n"
        "6. Call list_repos and confirm every repo in the plan is on its new branch. "
        "Report: repo | previous branch | result | error.\n\n"
        "Do not commit, push or open pull requests."
    )


def status_report() -> str:
    return (
        "Call list_repos and report every repo as a table: repo | branch | changes | ahead | behind | conflict.\n"
        "Then list the repos that need attention: conflicts first, then behind upstream, then uncommitted "
        "changes. Change nothing."
    )


def sync_all() -> str:
    return (
        "1. Call fetch with no repo (all repos).\n"
        "2. Call list_repos.\n"
        "3. Pull only repos that are clean, behind, and not ahead. Skip and list the rest "
        "(dirty, diverged, no upstream).\n"
        "4. Report: repo | branch | before (ahead/behind) | result."
    )


def release_prep(app: str, version: str = "") -> str:
    heading = f" with version `{version}`" if version else ""
    return (
        f"Prepare a release of `{app}`{heading}. Read-only: change nothing.\n\n"
        f"1. release_info(repo=\"{app}\", view=\"recommend_bump\") for the suggested version.\n"
        f"2. changelog_preview(repo=\"{app}\"" + (f", version=\"{version}\"" if version else "") + ").\n"
        "3. release_all_preview for the app and its package repos (develop -> main).\n"
        "4. Show me the suggested version, the changelog, and the per-repo merge plan.\n\n"
        "Tagging, merging, pushing and releasing need my explicit go-ahead, and the server must run in full mode."
    )


PROMPTS.extend([
    PromptSpec("start_branch", "Start a hotfix, feature, bugfix or release branch on an app and its package "
               "repos (dry run, approval, run, verify).", start_branch),
    PromptSpec("status_report", "Branch, changes, ahead/behind and conflicts for every repo.", status_report),
    PromptSpec("sync_all", "Fetch every repo, then pull the ones that are clean and behind.", sync_all),
    PromptSpec("release_prep", "Read-only release plan: version bump, changelog, per-repo merge preview.",
               release_prep),
])


def _doc(name: str) -> Callable[[], str]:
    def read() -> str:
        f = DOCS_DIR / name
        return f.read_text(encoding="utf-8") if f.is_file() else f"{name} is not available in this install."
    return read


RESOURCES.extend([
    ResourceSpec("devgit://docs/agent-guide", "agent-guide", "DevGit rules for AI agents: scope, approvals, "
                 "branch naming, Melos fan-out, errors.", "text/markdown", _doc("AI_AGENT_GUIDE.md")),
    ResourceSpec("devgit://docs/git-workflow", "git-workflow", "Branching model: hotfix, feature, bugfix, "
                 "release prefixes and bases.", "text/markdown", _doc("GIT_WORKFLOW.md")),
    ResourceSpec("devgit://apps", "apps", "Apps and packages from apps_config.json.", "application/json",
                 lambda: json.dumps(load_apps_config(), indent=2)),
])


def instructions(mode: str) -> str:
    return (
        "DevGit manages Git across a multi-repo workspace: apps plus the repos of their Melos packages.\n"
        "- Start with list_repos. Every `repo` argument takes a name or path from it.\n"
        "- Git handling only. Do not read or change application code unless the user asks.\n"
        "- Ask the user before anything that commits, pushes, tags, merges, deletes or rewrites history.\n"
        "- create_branch, align_dependency and release_all_run need a dry run or preview first; show the user "
        "the plan before the real call.\n"
        "- On any error, stop and report the exact error. Do not work around it.\n"
        "- Branch names: <prefix>/v<version>/<ticket>; hotfix/ from main, features/, bugfix/, releases/ from "
        "develop. Package repos get the app slug nested in: hotfix/gyo-business/v1.0.8/x.\n"
        f"- This server runs in '{mode}' mode"
        + {"read": ": read-only tools only.",
           "safe": ": commits, pushes, tags, merges and deletes are not available.",
           "full": ": every tool is available, so confirm each destructive call with the user."}[mode]
    )
