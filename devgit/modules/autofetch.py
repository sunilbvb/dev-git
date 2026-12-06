import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, Any, List, Optional

from devgit.core.git import get_workspace_root, discover_git_repos, run_git, git_repo_status

logger = logging.getLogger("devgit.autofetch")

MIN_INTERVAL_MINUTES = 2
MAX_INTERVAL_MINUTES = 240
DEFAULT_INTERVAL_MINUTES = 10
FETCH_TIMEOUT_SECONDS = 60
MAX_WORKERS = 4

_LOCK = threading.Lock()
_CONFIG: Dict[str, Any] = {"enabled": False, "intervalMinutes": DEFAULT_INTERVAL_MINUTES}
_TOKEN = ""  # memory only; never persisted or returned
_STATE: Dict[str, Any] = {"running": False, "lastRunAt": None, "runId": 0, "repos": {}}
_WAKE = threading.Event()
_THREAD: Optional[threading.Thread] = None
_THREAD_STOP: Optional[threading.Event] = None


def _reset_state() -> None:
    """Stop the loop and forget config/results (used by tests)."""
    global _TOKEN
    with _LOCK:
        _CONFIG.update(enabled=False, intervalMinutes=DEFAULT_INTERVAL_MINUTES)
        _TOKEN = ""
        _STATE.update(running=False, lastRunAt=None, runId=0, repos={})
    _ensure_thread()


def _operation_in_progress(repo: Path) -> bool:
    code, git_dir, _ = run_git(repo, ["rev-parse", "--absolute-git-dir"])
    if code != 0 or not git_dir:
        return False
    d = Path(git_dir)
    return any((d / name).exists() for name in ("MERGE_HEAD", "rebase-merge", "rebase-apply", "CHERRY_PICK_HEAD"))


def _behind_count(repo: Path) -> int:
    code, out, _ = run_git(repo, ["rev-list", "--count", "HEAD..@{u}"])
    try:
        return int(out.strip()) if code == 0 else 0
    except ValueError:
        return 0


def _fetch_repo(repo: Path, token: str, previous: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    # Without an earlier record, compare against the pre-fetch count so old lag doesn't notify.
    previous_behind = previous["behind"] if previous else _behind_count(repo)
    error = ""
    if _operation_in_progress(repo):
        error = "Merge, rebase or cherry-pick in progress; skipped"
    else:
        code, out, err = run_git(repo, ["fetch", "--all", "--prune", "--quiet"], timeout=FETCH_TIMEOUT_SECONDS, token=token)
        if code != 0:
            error = err or out or "Fetch failed"

    status = git_repo_status(repo)
    behind = int(status.get("behind") or 0)
    return {
        "path": str(repo),
        "name": repo.name,
        "branch": status.get("branch") or "",
        "ahead": int(status.get("ahead") or 0),
        "behind": behind,
        "previousBehind": previous_behind,
        "newlyBehind": behind > previous_behind,
        "error": error,
        "fetchedAt": time.time(),
    }


def run_autofetch_once(token: Optional[str] = None) -> Dict[str, Any]:
    """Fetch every workspace repo once and record ahead/behind per repo."""
    with _LOCK:
        if _STATE["running"]:
            return {"success": False, "error": "Auto-fetch is already running"}
        _STATE["running"] = True
        previous_repos = dict(_STATE["repos"])
        use_token = token if token else _TOKEN

    results: List[Dict[str, Any]] = []
    try:
        repos = discover_git_repos(get_workspace_root())
        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
            futures = [pool.submit(_fetch_repo, repo, use_token, previous_repos.get(str(repo))) for repo in repos]
            for repo, fut in zip(repos, futures):
                try:
                    results.append(fut.result())
                except Exception as e:  # one broken repo must not stop the run
                    logger.exception("Auto-fetch failed for %s", repo)
                    results.append({"path": str(repo), "name": repo.name, "branch": "", "ahead": 0, "behind": 0,
                                    "previousBehind": 0, "newlyBehind": False, "error": str(e), "fetchedAt": time.time()})
    finally:
        with _LOCK:
            _STATE["repos"] = {r["path"]: r for r in results}
            _STATE["lastRunAt"] = time.time()
            _STATE["runId"] += 1
            _STATE["running"] = False
            run_id = _STATE["runId"]

    return {"success": True, "runId": run_id, "repos": results}


def _loop(stop: threading.Event) -> None:
    while not stop.is_set():
        with _LOCK:
            interval = _CONFIG["intervalMinutes"] * 60
            last = _STATE["lastRunAt"] or 0
            running = _STATE["running"]
        now = time.time()
        due = last + interval
        if now >= due and not running:
            try:
                run_autofetch_once()
            except Exception:
                logger.exception("Auto-fetch run failed")
            continue
        _WAKE.wait(timeout=max(1.0, due - now))
        _WAKE.clear()


def _ensure_thread() -> None:
    """Start the loop when enabled, wake it on config changes, stop it when disabled."""
    global _THREAD, _THREAD_STOP
    with _LOCK:
        enabled = _CONFIG["enabled"]
    if enabled:
        # A loop that was told to stop may still be finishing a run; start a fresh one.
        if _THREAD is None or not _THREAD.is_alive() or (_THREAD_STOP is not None and _THREAD_STOP.is_set()):
            _THREAD_STOP = threading.Event()
            _THREAD = threading.Thread(target=_loop, args=(_THREAD_STOP,), daemon=True, name="devgit-autofetch")
            _THREAD.start()
    elif _THREAD_STOP is not None:
        _THREAD_STOP.set()
    _WAKE.set()


def _status_payload() -> Dict[str, Any]:
    with _LOCK:
        repos = sorted(_STATE["repos"].values(), key=lambda r: r["name"].lower())
        last = _STATE["lastRunAt"]
        enabled = _CONFIG["enabled"]
        interval = _CONFIG["intervalMinutes"]
        payload = {
            "success": True,
            "config": {"enabled": enabled, "intervalMinutes": interval, "hasToken": bool(_TOKEN)},
            "running": _STATE["running"],
            "lastRunAt": last,
            "nextRunAt": (last + interval * 60) if (enabled and last) else None,
            "runId": _STATE["runId"],
            "repos": [dict(r) for r in repos],
        }
    payload["behindCount"] = sum(1 for r in repos if r["behind"] > 0)
    payload["newlyBehindCount"] = sum(1 for r in repos if r["newlyBehind"])
    return payload


def serve_git_autofetch_status(path_str: str) -> Dict[str, Any]:
    return _status_payload()


def handle_git_autofetch_config(data: dict) -> Dict[str, Any]:
    global _TOKEN
    interval = None
    if "intervalMinutes" in data:
        try:
            interval = int(data.get("intervalMinutes"))
        except (TypeError, ValueError):
            return {"success": False, "error": "intervalMinutes must be a number"}
        interval = max(MIN_INTERVAL_MINUTES, min(MAX_INTERVAL_MINUTES, interval))

    token = str(data.get("githubToken") or "").strip()
    with _LOCK:
        if "enabled" in data:
            _CONFIG["enabled"] = data.get("enabled") is True
        if interval is not None:
            _CONFIG["intervalMinutes"] = interval
        if token:
            _TOKEN = token
    _ensure_thread()
    return {**_status_payload(), "message": "Auto-fetch settings saved"}


def handle_git_autofetch_run(data: dict) -> Dict[str, Any]:
    token = str(data.get("githubToken") or "").strip() or None
    with _LOCK:
        running = _STATE["running"]
    if running:
        return {"success": True, "started": False, "message": "Auto-fetch is already running"}
    threading.Thread(target=run_autofetch_once, kwargs={"token": token}, daemon=True,
                     name="devgit-autofetch-now").start()
    return {"success": True, "started": True, "message": "Fetching all repositories in the background"}
