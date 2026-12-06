import logging
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, Any, List
from urllib.parse import urlparse, parse_qs

from devgit.core.git import get_workspace_root, discover_git_repos, run_git

logger = logging.getLogger("devgit.code_search")

MIN_QUERY_LEN = 2
MAX_QUERY_LEN = 200
DEFAULT_MAX_PER_REPO = 200
TOTAL_RESULTS_CAP = 1000
MAX_TEXT_LEN = 300
MAX_WORKERS = 8


def _flag(query: Dict[str, List[str]], key: str, default: bool = False) -> bool:
    raw = (query.get(key) or [""])[0].strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


def _parse_grep_line(line: str):
    # Format: <file>:<line>:<text>; file names may contain ':' so split on the first ':<digits>:'
    idx = 0
    while True:
        idx = line.find(":", idx)
        if idx < 0:
            return None
        end = line.find(":", idx + 1)
        if end < 0:
            return None
        num = line[idx + 1:end]
        if num.isdigit():
            return line[:idx], int(num), line[end + 1:]
        idx += 1


def _search_repo(repo: Path, pattern: str, regex: bool, ignore_case: bool, path_glob: str, max_per_repo: int) -> Dict[str, Any]:
    args = ["grep", "-n", "-I", "--no-color", "-E" if regex else "-F"]
    if ignore_case:
        args.append("-i")
    args.extend(["-e", pattern, "--"])
    if path_glob:
        args.append(path_glob)

    code, out, err = run_git(repo, args, timeout=30, strip=False)
    entry: Dict[str, Any] = {
        "repo": str(repo),
        "repoName": repo.name,
        "matches": [],
        "truncated": False,
    }
    if code == 1:
        return entry
    if code != 0:
        entry["error"] = err or "git grep failed"
        return entry

    matches: List[Dict[str, Any]] = []
    for line in out.splitlines():
        parsed = _parse_grep_line(line)
        if not parsed:
            continue
        if len(matches) >= max_per_repo:
            entry["truncated"] = True
            break
        file_name, line_no, text = parsed
        text = text.strip()
        if len(text) > MAX_TEXT_LEN:
            text = text[:MAX_TEXT_LEN] + "…"
        matches.append({"file": file_name, "line": line_no, "text": text})
    entry["matches"] = matches
    return entry


def serve_git_search(path_str: str) -> Dict[str, Any]:
    """Search tracked files across workspace repos with `git grep`."""
    started = time.time()
    parsed = urlparse(path_str)
    query = parse_qs(parsed.query)

    pattern = (query.get("q") or [""])[0]
    if len(pattern.strip()) < MIN_QUERY_LEN:
        return {"success": False, "error": f"Query must be at least {MIN_QUERY_LEN} characters"}
    if len(pattern) > MAX_QUERY_LEN:
        return {"success": False, "error": f"Query must be at most {MAX_QUERY_LEN} characters"}
    if "\n" in pattern or "\x00" in pattern:
        return {"success": False, "error": "Query must be a single line"}

    regex = _flag(query, "regex")
    ignore_case = _flag(query, "ignoreCase")
    path_glob = (query.get("pathGlob") or [""])[0].strip()
    if path_glob and (path_glob.startswith("-") or "\x00" in path_glob):
        return {"success": False, "error": "Invalid pathGlob"}

    try:
        max_per_repo = int((query.get("maxPerRepo") or [str(DEFAULT_MAX_PER_REPO)])[0])
    except ValueError:
        max_per_repo = DEFAULT_MAX_PER_REPO
    max_per_repo = max(1, min(max_per_repo, TOTAL_RESULTS_CAP))

    workspace_root = get_workspace_root()
    repos = discover_git_repos(workspace_root)
    repo_path = (query.get("repoPath") or [""])[0].strip()
    if repo_path:
        target = Path(repo_path).resolve()
        if target not in repos:
            return {"success": False, "error": "Unknown repoPath"}
        repos = [target]

    if not repos:
        return {"success": True, "results": [], "totalMatches": 0, "repoCount": 0, "truncated": False,
                "elapsedMs": int((time.time() - started) * 1000)}

    with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(repos))) as pool:
        entries = list(pool.map(
            lambda r: _search_repo(r, pattern, regex, ignore_case, path_glob, max_per_repo), repos
        ))

    results: List[Dict[str, Any]] = []
    total = 0
    capped = False
    for entry in entries:
        if not entry["matches"] and not entry.get("error"):
            continue
        remaining = TOTAL_RESULTS_CAP - total
        if remaining <= 0:
            capped = True
            break
        if len(entry["matches"]) > remaining:
            entry["matches"] = entry["matches"][:remaining]
            entry["truncated"] = True
            capped = True
        total += len(entry["matches"])
        results.append(entry)

    return {
        "success": True,
        "query": pattern,
        "results": results,
        "totalMatches": total,
        "repoCount": len(results),
        "searchedRepos": len(repos),
        "truncated": capped or any(e["truncated"] for e in results),
        "elapsedMs": int((time.time() - started) * 1000),
    }
