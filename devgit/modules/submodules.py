import logging
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple
from urllib.parse import urlparse, parse_qs

from devgit.core.git import get_workspace_root, discover_git_repos, run_git

logger = logging.getLogger("devgit.submodules")

STATE_BY_PREFIX = {
    " ": "ok",
    "-": "uninitialized",
    "+": "modified",
    "U": "conflict",
}


def _resolve_repo(repo_path: str) -> Tuple[Optional[Path], Optional[str]]:
    if not repo_path:
        return None, "Missing repoPath"
    target = Path(repo_path).resolve()
    if target not in discover_git_repos(get_workspace_root()):
        return None, "Unknown repoPath"
    return target, None


def _to_bool(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _read_gitmodules(repo: Path) -> Dict[str, Dict[str, str]]:
    """Map submodule path -> {name, url, branch} from .gitmodules."""
    if not (repo / ".gitmodules").is_file():
        return {}
    code, out, _ = run_git(repo, ["config", "-f", ".gitmodules", "--get-regexp", r"^submodule\."])
    if code != 0:
        return {}

    by_name: Dict[str, Dict[str, str]] = {}
    for line in out.splitlines():
        key, _, value = line.strip().partition(" ")
        if not key.startswith("submodule."):
            continue
        name, _, field = key[len("submodule."):].rpartition(".")
        if not name:
            continue
        by_name.setdefault(name, {"name": name})[field] = value.strip()

    by_path: Dict[str, Dict[str, str]] = {}
    for name, cfg in by_name.items():
        path = cfg.get("path") or name
        by_path[path] = {"name": name, "url": cfg.get("url", ""), "branch": cfg.get("branch", "")}
    return by_path


def _list_submodules(repo: Path) -> List[Dict[str, Any]]:
    config = _read_gitmodules(repo)
    code, out, _ = run_git(repo, ["submodule", "status", "--recursive"], timeout=30, strip=False)

    submodules: List[Dict[str, Any]] = []
    seen = set()
    if code == 0:
        for line in out.splitlines():
            if len(line) < 2:
                continue
            prefix, rest = line[0], line[1:]
            sha, _, remainder = rest.partition(" ")
            remainder = remainder.strip()
            if not sha or not remainder:
                continue
            path, describe = remainder, ""
            if remainder.endswith(")") and " (" in remainder:
                path, _, describe = remainder.rpartition(" (")
                describe = describe[:-1]
            cfg = config.get(path, {})
            seen.add(path)
            submodules.append({
                "name": cfg.get("name", path),
                "path": path,
                "url": cfg.get("url", ""),
                "branch": cfg.get("branch", ""),
                "sha": sha,
                "state": STATE_BY_PREFIX.get(prefix, "unknown"),
                "describe": describe,
            })

    # Entries declared in .gitmodules but not registered in the index yet
    for path, cfg in config.items():
        if path in seen:
            continue
        submodules.append({
            "name": cfg.get("name", path),
            "path": path,
            "url": cfg.get("url", ""),
            "branch": cfg.get("branch", ""),
            "sha": "",
            "state": "unregistered",
            "describe": "",
        })
    return submodules


def serve_git_submodules(path_str: str) -> Dict[str, Any]:
    """List submodules (recursive) with their checkout state."""
    query = parse_qs(urlparse(path_str).query)
    target, error = _resolve_repo((query.get("repoPath") or [""])[0].strip())
    if error:
        return {"success": False, "error": error}

    submodules = _list_submodules(target)
    return {"success": True, "repo": str(target), "submodules": submodules, "count": len(submodules)}


def handle_git_submodules_update(data: dict) -> Dict[str, Any]:
    """Run `git submodule update` (init/recursive/remote), optionally for one submodule path."""
    target, error = _resolve_repo(str(data.get("repoPath") or "").strip())
    if error:
        return {"success": False, "error": error}

    sub_path = str(data.get("path") or "").strip()
    if sub_path:
        known = {s["path"] for s in _list_submodules(target)}
        if sub_path not in known:
            return {"success": False, "error": f"Unknown submodule path: {sub_path}"}

    args = ["submodule", "update"]
    if _to_bool(data.get("init"), True):
        args.append("--init")
    if _to_bool(data.get("recursive"), True):
        args.append("--recursive")
    if _to_bool(data.get("remote"), False):
        args.append("--remote")
    if sub_path:
        args.extend(["--", sub_path])

    token = str(data.get("githubToken") or "").strip()
    code, out, err = run_git(target, args, timeout=120, token=token)
    if code != 0:
        return {"success": False, "error": err or out or "Submodule update failed"}

    return {
        "success": True,
        "message": f"Updated {'submodule ' + sub_path if sub_path else 'all submodules'}.",
        "output": "\n".join(x for x in (out, err) if x),
        "submodules": _list_submodules(target),
    }


def handle_git_submodules_sync(data: dict) -> Dict[str, Any]:
    """Run `git submodule sync` so submodule remotes match .gitmodules URLs."""
    target, error = _resolve_repo(str(data.get("repoPath") or "").strip())
    if error:
        return {"success": False, "error": error}

    args = ["submodule", "sync"]
    if _to_bool(data.get("recursive"), True):
        args.append("--recursive")

    code, out, err = run_git(target, args, timeout=60)
    if code != 0:
        return {"success": False, "error": err or out or "Submodule sync failed"}

    return {
        "success": True,
        "message": "Submodule URLs synced from .gitmodules.",
        "output": "\n".join(x for x in (out, err) if x),
        "submodules": _list_submodules(target),
    }
