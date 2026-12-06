import logging
import re
from pathlib import Path, PurePosixPath
from typing import Dict, Any, List, Optional, Tuple
from urllib.parse import urlparse, parse_qs

from devgit.core.git import get_workspace_root, discover_git_repos, run_git, validate_ref

logger = logging.getLogger("devgit.file_history")

MAX_BLAME_LINES = 5000
MAX_BLAME_BYTES = 10 * 1024 * 1024  # 10 MB
_QUOTE_OFF = ["-c", "core.quotePath=false"]
_HASH_RE = re.compile(r"^[0-9a-f]{40}$")
_BRACE_RENAME_RE = re.compile(r"^(.*)\{(.*) => (.*)\}(.*)$")


def _q(query: Dict[str, List[str]], key: str, default: str = "") -> str:
    return (query.get(key) or [default])[0].strip()


def _int(value: str, default: int, upper: int) -> int:
    try:
        return max(1, min(int(value), upper))
    except (TypeError, ValueError):
        return default


def _resolve_repo(repo_path: str) -> Tuple[Optional[Path], str]:
    if not repo_path:
        return None, "Missing repoPath"
    target = Path(repo_path).resolve()
    if target not in discover_git_repos(get_workspace_root()):
        return None, "Unknown repoPath"
    return target, ""


def _safe_file(target: Path, file_path: str) -> Tuple[str, str]:
    """Accept only repo-relative paths that stay inside the repository."""
    raw = (file_path or "").strip().replace("\\", "/")
    if not raw:
        return "", "Missing file"
    if "\x00" in raw:
        return "", "Invalid file path"
    p = PurePosixPath(raw)
    if p.is_absolute() or raw.startswith("~") or ".." in p.parts:
        return "", "File path must be relative to the repository and must not contain '..'"
    try:
        (target / raw).resolve().relative_to(target)
    except ValueError:
        return "", "File path escapes the repository"
    return str(p), ""


def _split_rename(path_field: str) -> Tuple[str, str]:
    """Numstat rename forms: 'old => new' or 'dir/{old => new}/file'. Returns (new, old)."""
    m = _BRACE_RENAME_RE.match(path_field)
    if m:
        prefix, old, new, suffix = m.groups()
        clean = lambda s: re.sub(r"/{2,}", "/", s)
        return clean(prefix + new + suffix), clean(prefix + old + suffix)
    if " => " in path_field:
        old, new = path_field.split(" => ", 1)
        return new, old
    return path_field, ""


def serve_git_tracked_files(path_str: str) -> Dict[str, Any]:
    """List tracked files, optionally filtered by a case-insensitive substring."""
    query = parse_qs(urlparse(path_str).query)
    target, error = _resolve_repo(_q(query, "repoPath"))
    if not target:
        return {"success": False, "error": error}
    needle = _q(query, "query").lower()
    limit = _int(_q(query, "limit"), 200, 2000)

    code, out, err = run_git(target, _QUOTE_OFF + ["ls-files", "-z"], timeout=20, strip=False)
    if code != 0:
        return {"success": False, "error": err or "Failed to list files"}

    files = [f for f in out.split("\x00") if f]
    if needle:
        files = [f for f in files if needle in f.lower()]
    total = len(files)
    return {
        "success": True,
        "repo": str(target),
        "files": files[:limit],
        "total": total,
        "truncated": total > limit,
    }


def serve_git_file_history(path_str: str) -> Dict[str, Any]:
    """Commits touching a file (following renames) with per-commit line stats."""
    query = parse_qs(urlparse(path_str).query)
    target, error = _resolve_repo(_q(query, "repoPath"))
    if not target:
        return {"success": False, "error": error}
    file_rel, error = _safe_file(target, _q(query, "file"))
    if error:
        return {"success": False, "error": error}
    limit = _int(_q(query, "limit"), 100, 1000)

    code, out, err = run_git(target, _QUOTE_OFF + [
        "log", "--follow", "-M", "--numstat", f"-n{limit}",
        "--format=%x1e%H%x1f%h%x1f%an%x1f%ae%x1f%aI%x1f%s",
        "--", file_rel,
    ], timeout=30)
    if code != 0:
        return {"success": False, "error": err or "Failed to read file history"}

    commits: List[Dict[str, Any]] = []
    for block in out.split("\x1e"):
        block = block.strip("\n")
        if not block:
            continue
        header, _, rest = block.partition("\n")
        parts = header.split("\x1f")
        if len(parts) < 6:
            continue
        entry: Dict[str, Any] = {
            "hash": parts[0],
            "shortHash": parts[1],
            "author": parts[2],
            "email": parts[3],
            "date": parts[4],
            "subject": parts[5],
            "additions": None,
            "deletions": None,
            "path": file_rel,
            "renamedFrom": "",
        }
        for stat in rest.splitlines():
            cols = stat.split("\t", 2)
            if len(cols) != 3:
                continue
            new_path, old_path = _split_rename(cols[2])
            entry["path"] = new_path
            entry["renamedFrom"] = old_path
            entry["additions"] = int(cols[0]) if cols[0].isdigit() else None
            entry["deletions"] = int(cols[1]) if cols[1].isdigit() else None
            break
        commits.append(entry)

    return {"success": True, "repo": str(target), "file": file_rel, "commits": commits}


def serve_git_blame(path_str: str) -> Dict[str, Any]:
    """Line-by-line blame of a file at a revision (default HEAD), capped at MAX_BLAME_LINES."""
    query = parse_qs(urlparse(path_str).query)
    target, error = _resolve_repo(_q(query, "repoPath"))
    if not target:
        return {"success": False, "error": error}
    file_rel, error = _safe_file(target, _q(query, "file"))
    if error:
        return {"success": False, "error": error}
    rev = _q(query, "rev") or "HEAD"
    valid, reason = validate_ref(rev)
    if not valid or ":" in rev:
        return {"success": False, "error": f"Invalid rev: {reason or rev}"}

    spec = f"{rev}:{file_rel}"
    code, size_out, err = run_git(target, ["cat-file", "-s", spec])
    if code != 0:
        return {"success": False, "error": f"'{file_rel}' does not exist at {rev}"}
    if int(size_out or 0) > MAX_BLAME_BYTES:
        return {"success": False, "error": "File is too large to blame in the browser"}

    code, content, err = run_git(target, ["cat-file", "-p", spec], timeout=20, strip=False)
    if code != 0:
        return {"success": False, "error": err or "Failed to read file"}
    if "\x00" in content:
        return {"success": False, "error": "Binary file; blame is not available"}
    total_lines = content.count("\n") + (1 if content and not content.endswith("\n") else 0)

    result: Dict[str, Any] = {
        "success": True,
        "repo": str(target),
        "file": file_rel,
        "rev": rev,
        "totalLines": total_lines,
        "truncated": total_lines > MAX_BLAME_LINES,
        "lines": [],
        "commits": {},
    }
    if total_lines == 0:
        return result

    end = min(total_lines, MAX_BLAME_LINES)
    code, out, err = run_git(target, _QUOTE_OFF + [
        "blame", "--line-porcelain", "-L", f"1,{end}", rev, "--", file_rel,
    ], timeout=60, strip=False)
    if code != 0:
        return {"success": False, "error": err or "Failed to run blame"}

    lines: List[Dict[str, Any]] = []
    commits: Dict[str, Dict[str, Any]] = {}
    current: Dict[str, Any] = {}
    for raw in out.split("\n"):
        if raw.startswith("\t"):
            h = current.get("hash", "")
            info = commits.setdefault(h, {
                "author": current.get("author", ""),
                "time": current.get("time", 0),
                "summary": current.get("summary", ""),
                "filename": current.get("filename", file_rel),
            })
            lines.append({
                "lineNo": current.get("lineNo", len(lines) + 1),
                "hash": h,
                "shortHash": h[:8],
                "author": info["author"],
                "time": info["time"],
                "summary": info["summary"],
                "content": raw[1:],
            })
            current = {}
            continue
        head, _, value = raw.partition(" ")
        if _HASH_RE.match(head) and not current.get("hash"):
            nums = value.split()
            current = {"hash": head, "lineNo": int(nums[1]) if len(nums) > 1 and nums[1].isdigit() else 0}
            # Repeated commits in --line-porcelain still carry full headers; keep cached info.
            if head in commits:
                current.update({k: commits[head][k] for k in ("author", "time", "summary", "filename")})
        elif head == "author":
            current["author"] = value
        elif head == "author-time":
            current["time"] = int(value) if value.isdigit() else 0
        elif head == "summary":
            current["summary"] = value
        elif head == "filename":
            current["filename"] = value

    result["lines"] = lines
    result["commits"] = commits
    return result
