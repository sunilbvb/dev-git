import datetime
import logging
import re
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple

from devgit.core.git import get_workspace_root, discover_git_repos, run_git, validate_ref

logger = logging.getLogger("devgit.changelog")

DEFAULT_CHANGELOG_FILE = "CHANGELOG.md"

# Display order of changelog sections; commit types not listed land in "Other".
GROUP_ORDER = [
    ("breaking", "Breaking Changes"),
    ("feat", "Features"),
    ("fix", "Bug Fixes"),
    ("perf", "Performance"),
    ("refactor", "Refactoring"),
    ("docs", "Documentation"),
    ("other", "Other"),
]

_CONVENTIONAL_RE = re.compile(r"^(?P<type>[A-Za-z]+)(?:\((?P<scope>[^)]*)\))?(?P<bang>!)?:\s*(?P<desc>.+)$")
_FIELD_SEP = "\x1f"
_RECORD_SEP = "\x1e"


def parse_commit_message(subject: str, body: str = "") -> Dict[str, Any]:
    """Split a commit message into conventional-commit parts (type, scope, description, breaking)."""
    subject = (subject or "").strip()
    match = _CONVENTIONAL_RE.match(subject)
    breaking = bool(re.search(r"^BREAKING[ -]CHANGE:", body or "", re.MULTILINE))
    if match:
        return {
            "type": match.group("type").lower(),
            "scope": (match.group("scope") or "").strip(),
            "description": match.group("desc").strip(),
            "breaking": breaking or bool(match.group("bang")),
        }
    return {"type": "", "scope": "", "description": subject, "breaking": breaking}


def _group_key(commit: Dict[str, Any]) -> str:
    if commit.get("breaking"):
        return "breaking"
    ctype = commit.get("type") or ""
    return ctype if ctype in {"feat", "fix", "perf", "refactor", "docs"} else "other"


def read_commits(target: Path, rev_range: str) -> Tuple[Optional[List[Dict[str, Any]]], str]:
    """Return non-merge commits in rev_range (newest first) parsed as conventional commits."""
    fmt = f"%H{_FIELD_SEP}%h{_FIELD_SEP}%s{_FIELD_SEP}%b{_RECORD_SEP}"
    code, out, err = run_git(target, ["log", "--no-merges", f"--format={fmt}", rev_range, "--"])
    if code != 0:
        return None, err or "Failed to read commit log"
    commits: List[Dict[str, Any]] = []
    for record in out.split(_RECORD_SEP):
        record = record.strip("\n")
        if not record.strip():
            continue
        parts = record.split(_FIELD_SEP)
        if len(parts) < 3:
            continue
        full, short, subject = parts[0].strip(), parts[1].strip(), parts[2]
        body = parts[3] if len(parts) > 3 else ""
        commit = {"hash": full, "short": short, "subject": subject.strip()}
        commit.update(parse_commit_message(subject, body))
        commits.append(commit)
    return commits, ""


def group_commits(commits: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Group parsed commits into ordered, non-empty changelog sections."""
    buckets: Dict[str, List[Dict[str, Any]]] = {key: [] for key, _ in GROUP_ORDER}
    for commit in commits:
        buckets[_group_key(commit)].append(commit)
    return [
        {"key": key, "title": title, "items": buckets[key]}
        for key, title in GROUP_ORDER
        if buckets[key]
    ]


def render_groups_markdown(groups: List[Dict[str, Any]], heading_level: int = 3) -> str:
    hashes = "#" * heading_level
    lines: List[str] = []
    for group in groups:
        lines.append(f"{hashes} {group['title']}")
        lines.append("")
        for item in group["items"]:
            scope = f"**{item['scope']}:** " if item.get("scope") else ""
            lines.append(f"- {scope}{item['description']} ({item['short']})")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n" if lines else ""


def _version_heading(version: str) -> str:
    if version.lower() == "unreleased":
        return "## [Unreleased]"
    return f"## [{version}] - {datetime.date.today().isoformat()}"


def _resolve_repo(data: dict):
    repo_path = str(data.get("repoPath") or "").strip()
    if not repo_path:
        return None, {"success": False, "error": "Missing repoPath"}
    target = Path(repo_path).resolve()
    if target not in discover_git_repos(get_workspace_root()):
        return None, {"success": False, "error": "Unknown repoPath"}
    return target, None


def _build_changelog(data: dict) -> Dict[str, Any]:
    target, error = _resolve_repo(data)
    if error:
        return error

    from_ref = str(data.get("fromRef") or "").strip()
    to_ref = str(data.get("toRef") or "HEAD").strip()
    version = str(data.get("version") or "").strip() or "Unreleased"
    if "\n" in version or "\r" in version or len(version) > 100:
        return {"success": False, "error": "Invalid version"}

    for label, ref in (("fromRef", from_ref), ("toRef", to_ref)):
        if not ref:
            continue
        valid, reason = validate_ref(ref)
        if not valid:
            return {"success": False, "error": f"Invalid {label}: {reason}"}

    if run_git(target, ["rev-parse", "-q", "--verify", f"{to_ref}^{{commit}}"])[0] != 0:
        return {"success": False, "error": f"Unknown ref '{to_ref}'"}

    if not from_ref:
        code, latest_tag, _ = run_git(target, ["describe", "--tags", "--abbrev=0", to_ref])
        if code == 0 and latest_tag.strip():
            from_ref = latest_tag.strip()
    elif run_git(target, ["rev-parse", "-q", "--verify", f"{from_ref}^{{commit}}"])[0] != 0:
        return {"success": False, "error": f"Unknown ref '{from_ref}'"}

    rev_range = f"{from_ref}..{to_ref}" if from_ref else to_ref
    commits, err = read_commits(target, rev_range)
    if commits is None:
        return {"success": False, "error": err}

    groups = group_commits(commits)
    heading = _version_heading(version)
    body = render_groups_markdown(groups) if groups else "_No changes._\n"
    markdown = f"{heading}\n\n{body}"

    return {
        "success": True,
        "repo": str(target),
        "fromRef": from_ref,
        "toRef": to_ref,
        "version": version,
        "commitCount": len(commits),
        "groups": groups,
        "markdown": markdown,
        "_target": target,
    }


def handle_git_changelog_preview(data: dict) -> Dict[str, Any]:
    """Build a changelog section for commits between fromRef (default: latest tag) and toRef."""
    result = _build_changelog(data)
    result.pop("_target", None)
    return result


def _resolve_changelog_file(target: Path, file_str: str) -> Tuple[Optional[Path], str]:
    rel = Path(file_str)
    if rel.is_absolute() or ".." in rel.parts or not rel.parts:
        return None, "File must be a relative path inside the repository"
    path = (target / rel).resolve()
    try:
        path.relative_to(target)
    except ValueError:
        return None, "File must be inside the repository"
    if path.exists() and not path.is_file():
        return None, "Changelog path is not a file"
    return path, ""


def _has_version_heading(text: str, version: str) -> bool:
    pattern = rf"^##\s+\[?{re.escape(version)}\]?(\s|$)"
    return re.search(pattern, text, re.MULTILINE | re.IGNORECASE) is not None


def handle_git_changelog_write(data: dict) -> Dict[str, Any]:
    """Prepend the generated section to CHANGELOG.md under '# Changelog'. Does not commit."""
    result = _build_changelog(data)
    if not result.get("success"):
        return result
    target: Path = result.pop("_target")

    file_str = str(data.get("file") or DEFAULT_CHANGELOG_FILE).strip()
    path, err = _resolve_changelog_file(target, file_str)
    if path is None:
        return {"success": False, "error": err}

    section = result["markdown"].rstrip() + "\n"
    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    if existing and _has_version_heading(existing, result["version"]):
        return {"success": False, "error": f"{file_str} already has a section for '{result['version']}'"}

    lines = existing.splitlines()
    if lines and lines[0].strip().lower() == "# changelog":
        # Insert above the first existing version section, keeping any intro text.
        insert_at = next((i for i, line in enumerate(lines) if line.startswith("## ")), len(lines))
        head = "\n".join(lines[:insert_at]).rstrip()
        tail = "\n".join(lines[insert_at:]).strip()
        new_text = f"{head}\n\n{section}" + (f"\n{tail}\n" if tail else "")
    else:
        rest = existing.strip()
        new_text = f"# Changelog\n\n{section}" + (f"\n{rest}\n" if rest else "")

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(new_text, encoding="utf-8")

    result.update({
        "file": str(path.relative_to(target)),
        "message": f"Wrote {result['version']} section ({result['commitCount']} commits) to {path.relative_to(target)}.",
    })
    return result
