"""Pre-commit and pre-push secret, sensitive-file, and large-file hygiene scanner."""
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from devgit.core.git import discover_git_repos, get_workspace_root, run_git

LARGE_FILE_BYTES = 5 * 1024 * 1024  # 5 MB
MAX_SCAN_FILE_BYTES = 512 * 1024

_SENSITIVE_NAMES = {
    ".env",
    ".env.local",
    ".env.development",
    ".env.production",
    "credentials.json",
    "service-account.json",
    "id_rsa",
    "id_ed25519",
}
_SENSITIVE_EXTS = (".pem", ".key", ".p12", ".pfx")

_SECRET_RULES = [
    ("github_pat", "high", re.compile(r"\b(?:ghp|gho|ghu|ghs)_[A-Za-z0-9]{20,}\b|\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("aws_access_key", "high", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("google_api_key", "high", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("private_key_header", "high", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |)?PRIVATE KEY-----")),
    ("slack_token", "high", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    (
        "hardcoded_credential",
        "medium",
        re.compile(r"""(?i)\b(?:password|secret|api_key|apikey|access_token)\s*[:=]\s*["']([^"'\s]{8,})["']"""),
    ),
]
_PLACEHOLDER_WORDS = ("example", "placeholder", "changeme", "dummy", "sample", "xxxx", "your_")


def _redact(text: str) -> str:
    if len(text) <= 8:
        return "****"
    return f"{text[:4]}****{text[-4:]}"


def _is_sensitive_filename(rel_path: str) -> bool:
    name = Path(rel_path).name.lower()
    return (
        name in _SENSITIVE_NAMES
        or name.startswith(".env.")
        or name.endswith(_SENSITIVE_EXTS)
    )


def _scan_lines(
    lines: List[str],
    repo: Path,
    scope: str,
    file_path: str,
    findings: List[Dict[str, Any]],
) -> None:
    for idx, line in enumerate(lines, start=1):
        for rule_name, severity, pattern in _SECRET_RULES:
            m = pattern.search(line)
            if not m:
                continue
            matched = m.group(1) if (rule_name == "hardcoded_credential" and m.lastindex) else m.group(0)
            lowered = matched.lower()
            if rule_name == "hardcoded_credential" and any(w in lowered for w in _PLACEHOLDER_WORDS):
                continue
            if rule_name == "github_pat" and "xxxx" in lowered:
                continue
            findings.append({
                "repo": repo.name,
                "repoPath": str(repo),
                "scope": scope,
                "file": file_path,
                "line": idx,
                "rule": rule_name,
                "severity": severity,
                "preview": _redact(matched),
            })


def _scan_diff_output(diff_text: str, repo: Path, scope: str, findings: List[Dict[str, Any]]) -> None:
    current_file = ""
    current_line = 0
    for raw in diff_text.splitlines():
        if raw.startswith("+++ b/"):
            current_file = raw[6:].strip()
            current_line = 0
            continue
        if raw.startswith("@@ "):
            m = re.search(r"\+(\d+)", raw)
            current_line = int(m.group(1)) - 1 if m else 0
            continue
        if raw.startswith("+") and not raw.startswith("+++"):
            current_line += 1
            if current_file:
                before = len(findings)
                _scan_lines([raw[1:]], repo, scope, current_file, findings)
                for item in findings[before:]:
                    item["line"] = current_line


def _scan_repo(repo: Path) -> List[Dict[str, Any]]:
    findings: List[Dict[str, Any]] = []

    # 1. Working tree status (untracked & modified files)
    code, status_out, _ = run_git(repo, ["status", "--porcelain", "-u"])
    if code == 0 and status_out:
        for line in status_out.splitlines():
            if len(line) < 4:
                continue
            xy = line[:2]
            rel_path = line[3:].strip().split(" -> ")[-1].strip('"')
            scope = "staged" if xy[0] not in (" ", "?") else "working"
            if _is_sensitive_filename(rel_path):
                findings.append({
                    "repo": repo.name,
                    "repoPath": str(repo),
                    "scope": scope,
                    "file": rel_path,
                    "line": 0,
                    "rule": "sensitive_filename",
                    "severity": "high",
                    "preview": Path(rel_path).name,
                })
            full = repo / rel_path
            if full.is_file():
                try:
                    size = full.stat().st_size
                except OSError:
                    size = 0
                if size >= LARGE_FILE_BYTES:
                    findings.append({
                        "repo": repo.name,
                        "repoPath": str(repo),
                        "scope": scope,
                        "file": rel_path,
                        "line": 0,
                        "rule": "large_file",
                        "severity": "medium",
                        "preview": f"{round(size / (1024 * 1024), 2)} MB",
                    })
                elif xy == "??" and size <= MAX_SCAN_FILE_BYTES:
                    try:
                        text = full.read_text(encoding="utf-8", errors="ignore")
                        _scan_lines(text.splitlines(), repo, "working", rel_path, findings)
                    except OSError:
                        pass

    # 2. Staged diff
    c_staged, staged_diff, _ = run_git(repo, ["diff", "--cached", "-U0"], strip=False)
    if c_staged == 0 and staged_diff:
        _scan_diff_output(staged_diff, repo, "staged", findings)

    # 3. Unstaged diff (tracked files)
    c_work, work_diff, _ = run_git(repo, ["diff", "-U0"], strip=False)
    if c_work == 0 and work_diff:
        _scan_diff_output(work_diff, repo, "working", findings)

    # 4. Unpushed commits against upstream (if upstream exists)
    if run_git(repo, ["rev-parse", "--abbrev-ref", "@{u}"])[0] == 0:
        c_unp, unp_diff, _ = run_git(repo, ["diff", "@{u}..HEAD", "-U0"], strip=False)
        if c_unp == 0 and unp_diff:
            _scan_diff_output(unp_diff, repo, "unpushed", findings)

    return findings


def serve_git_guard_scan(path_str: str) -> Dict[str, Any]:
    """Scan staged, working, and unpushed changes for secrets, sensitive files, and oversized files."""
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

    all_findings: List[Dict[str, Any]] = []
    for repo in targets:
        all_findings.extend(_scan_repo(repo))

    high_count = sum(1 for f in all_findings if f["severity"] == "high")
    med_count = sum(1 for f in all_findings if f["severity"] == "medium")
    return {
        "success": True,
        "repoCount": len(targets),
        "findings": all_findings,
        "summary": {
            "total": len(all_findings),
            "high": high_count,
            "medium": med_count,
            "clean": len(all_findings) == 0,
        },
    }
