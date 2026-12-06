import logging
import os
import re
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple
from urllib.parse import urlparse, parse_qs

from devgit.core.git import get_workspace_root, discover_git_repos

logger = logging.getLogger("devgit.dependencies")

DEP_SECTIONS = ("dependencies", "dev_dependencies", "dependency_overrides")
SUBPACKAGE_ROOTS = ("packages", "apps", "plugins", "modules")
SUBPACKAGE_MAX_DEPTH = 3
SKIP_DIRS = {"build", ".dart_tool", "ios", "android", "macos", "windows", "linux", ".git",
             "node_modules", ".symlinks", ".pub-cache", ".idea", ".fvm"}

_SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.\-]+))?(?:\+([0-9A-Za-z.\-]+))?$")
_SEMVER_TEXT = r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.\-]+)?(?:\+[0-9A-Za-z.\-]+)?"
_CONSTRAINT_RE = re.compile(
    rf"^(?:any|\^?{_SEMVER_TEXT}|(?:>=|>|<=|<)\s*{_SEMVER_TEXT}(?:\s+(?:>=|>|<=|<)\s*{_SEMVER_TEXT})?)$"
)
_ENTRY_RE = re.compile(r"^(\s*)([A-Za-z0-9_]+)(\s*:)(.*)$")


# ---------- pubspec parsing ----------

def _strip_comment(line: str) -> str:
    """Remove a trailing YAML comment that is not inside quotes."""
    quote = ""
    for i, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = ""
        elif ch in ("'", '"'):
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
            return line[:i].rstrip()
    return line.rstrip()


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1].strip()
    return value


def _indent_of(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def parse_pubspec(text: str) -> Dict[str, Any]:
    """Line-based pubspec.yaml parser for name, version and dependency sections.

    Each dependency records the line index holding its editable constraint
    (`editLine`, None when it lives only in a git/path/sdk map).
    """
    lines = text.splitlines()
    result: Dict[str, Any] = {"name": "", "version": "", "deps": []}
    section: Optional[str] = None
    entry_indent: Optional[int] = None
    current: Optional[Dict[str, Any]] = None

    def finish_current():
        nonlocal current
        if current is None:
            return
        if current["kind"] is None:
            current["kind"] = "hosted"
        if current["kind"] == "hosted" and current["constraint"] == "":
            current["constraint"] = "any"
        result["deps"].append(current)
        current = None

    for idx, raw in enumerate(lines):
        line = _strip_comment(raw)
        if not line.strip():
            continue
        indent = _indent_of(line)

        if indent == 0:
            finish_current()
            entry_indent = None
            m = _ENTRY_RE.match(line)
            if not m:
                section = None
                continue
            key, value = m.group(2), _unquote(m.group(4))
            if key in DEP_SECTIONS:
                section = key
            else:
                section = None
                if key == "name":
                    result["name"] = value
                elif key == "version":
                    result["version"] = value
            continue

        if section is None:
            continue

        if entry_indent is None:
            entry_indent = indent

        if indent == entry_indent:
            finish_current()
            m = _ENTRY_RE.match(line)
            if not m:
                continue
            value = _unquote(m.group(4))
            current = {
                "section": section,
                "name": m.group(2),
                "constraint": value,
                "kind": "hosted" if value else None,
                "sdk": "",
                "line": idx,
                "editLine": idx,
                "editStyle": "value" if value else "empty",
                "nestedIndent": None,
            }
            continue

        if current is None or indent < entry_indent:
            continue

        # Nested map under a dependency (sdk / git / path / hosted / version);
        # only its first level counts (git: {url, path} must not read as a path dep).
        if current["nestedIndent"] is None:
            current["nestedIndent"] = indent
        if indent != current["nestedIndent"]:
            continue
        m = _ENTRY_RE.match(line)
        if not m:
            continue
        key, value = m.group(2), _unquote(m.group(4))
        if current["editStyle"] == "empty":
            current["editStyle"] = "map"
            current["editLine"] = None
        if key == "sdk":
            current["kind"] = "sdk"
            current["sdk"] = value
        elif key == "git":
            current["kind"] = "git"
        elif key == "path":
            current["kind"] = "path"
        elif key == "hosted" and current["kind"] is None:
            current["kind"] = "hosted"
        elif key == "version":
            current["constraint"] = value
            current["editLine"] = idx
            current["editStyle"] = "version"

    finish_current()
    return result


def find_pubspecs(repo: Path) -> List[Path]:
    """Repo-root pubspec.yaml plus Melos-style subpackages (packages/*, apps/* ...)."""
    found: List[Path] = []
    root_pubspec = repo / "pubspec.yaml"
    if root_pubspec.is_file():
        found.append(root_pubspec)

    for sub in SUBPACKAGE_ROOTS:
        start = repo / sub
        if not start.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(start):
            dp = Path(dirpath)
            depth = len(dp.relative_to(repo).parts)
            # Nested git repos are separate workspace repos; they are scanned on their own.
            dirnames[:] = [
                d for d in dirnames
                if d not in SKIP_DIRS and not d.startswith(".") and not (dp / d / ".git").exists()
            ]
            if depth >= SUBPACKAGE_MAX_DEPTH:
                dirnames[:] = []
            if "pubspec.yaml" in filenames:
                found.append(dp / "pubspec.yaml")
    return sorted(set(found), key=lambda p: str(p))


# ---------- semver helpers (best effort) ----------

def _parse_version(text: str) -> Optional[Tuple[int, int, int, str]]:
    m = _SEMVER_RE.match(_unquote(text or ""))
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4) or ""


def _cmp_versions(a: Tuple[int, int, int, str], b: Tuple[int, int, int, str]) -> int:
    if a[:3] != b[:3]:
        return -1 if a[:3] < b[:3] else 1
    if a[3] == b[3]:
        return 0
    if not a[3]:
        return 1  # release > pre-release
    if not b[3]:
        return -1
    return -1 if a[3] < b[3] else 1


def _caret_upper(v: Tuple[int, int, int, str]) -> Tuple[int, int, int, str]:
    if v[0] > 0:
        return v[0] + 1, 0, 0, ""
    if v[1] > 0:
        return 0, v[1] + 1, 0, ""
    return 0, 0, v[2] + 1, ""


def constraint_allows(constraint: str, version: str) -> Optional[bool]:
    """True/False if decidable, None when the constraint or version is not understood."""
    ver = _parse_version(version)
    constraint = _unquote(constraint or "")
    if ver is None or not constraint:
        return None
    if constraint == "any":
        return True
    if constraint.startswith("^"):
        low = _parse_version(constraint[1:])
        if low is None:
            return None
        return _cmp_versions(ver, low) >= 0 and _cmp_versions(ver, _caret_upper(low)) < 0
    exact = _parse_version(constraint)
    if exact is not None:
        return _cmp_versions(ver, exact) == 0
    parts = re.findall(r"(>=|>|<=|<)\s*([0-9][0-9A-Za-z.\-+]*)", constraint)
    if not parts:
        return None
    for op, v_text in parts:
        bound = _parse_version(v_text)
        if bound is None:
            return None
        c = _cmp_versions(ver, bound)
        if (op == ">=" and c < 0) or (op == ">" and c <= 0) or (op == "<=" and c > 0) or (op == "<" and c >= 0):
            return False
    return True


def _constraint_floor(constraint: str) -> Optional[Tuple[int, int, int, str]]:
    constraint = _unquote(constraint or "")
    if constraint.startswith("^"):
        return _parse_version(constraint[1:])
    exact = _parse_version(constraint)
    if exact is not None:
        return exact
    m = re.search(r">=?\s*([0-9][0-9A-Za-z.\-+]*)", constraint)
    return _parse_version(m.group(1)) if m else None


def _strip_build(version: str) -> str:
    return (version or "").split("+", 1)[0]


# ---------- workspace scan ----------

def _scan_workspace() -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, str]]]:
    """Returns (pubspec infos, usages, parse errors) for every repo in the workspace."""
    workspace_root = get_workspace_root()
    infos: List[Dict[str, Any]] = []
    usages: List[Dict[str, Any]] = []
    errors: List[Dict[str, str]] = []
    for repo in discover_git_repos(workspace_root):
        for pubspec in find_pubspecs(repo):
            rel = str(pubspec.relative_to(repo))
            try:
                parsed = parse_pubspec(pubspec.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError) as e:
                errors.append({"repo": str(repo), "pubspec": rel, "error": str(e)})
                continue
            infos.append({"repo": str(repo), "repoName": repo.name, "pubspec": rel,
                          "name": parsed["name"], "version": parsed["version"]})
            for dep in parsed["deps"]:
                usages.append({
                    "package": dep["name"],
                    "repo": str(repo),
                    "repoName": repo.name,
                    "pubspec": rel,
                    "section": dep["section"],
                    "constraint": dep["constraint"],
                    "kind": dep["kind"],
                })
    return infos, usages, errors


def serve_git_deps(path_str: str) -> Dict[str, Any]:
    """List dependency constraints across all workspace pubspecs and flag mismatches."""
    parsed = urlparse(path_str)
    query = parse_qs(parsed.query)
    package_filter = (query.get("package") or [""])[0].strip().lower()
    only_mismatched = (query.get("onlyMismatched") or ["true"])[0].strip().lower() not in ("false", "0", "no")

    infos, usages, errors = _scan_workspace()
    internal_by_name = {i["name"]: i for i in infos if i["name"]}

    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for u in usages:
        grouped.setdefault(u["package"], []).append({k: v for k, v in u.items() if k != "package"})

    packages: List[Dict[str, Any]] = []
    for name, pkg_usages in grouped.items():
        if package_filter and package_filter not in name.lower():
            continue
        hosted = [u for u in pkg_usages if u["kind"] == "hosted"]
        distinct = sorted({_unquote(u["constraint"]) for u in hosted})
        mismatched = len(distinct) > 1

        entry: Dict[str, Any] = {
            "name": name,
            "mismatched": mismatched,
            "constraints": distinct,
            "kinds": sorted({u["kind"] for u in pkg_usages}),
            "usages": sorted(pkg_usages, key=lambda u: (u["repoName"], u["pubspec"], u["section"])),
            "internal": False,
            "outdatedInternal": False,
        }

        internal = internal_by_name.get(name)
        if internal:
            entry["internal"] = True
            entry["internalVersion"] = internal["version"]
            entry["internalRepo"] = internal["repo"]
            entry["internalPubspec"] = internal["pubspec"]
            for u in hosted:
                allowed = constraint_allows(u["constraint"], internal["version"])
                u["allowsInternal"] = allowed
                if allowed is False:
                    entry["outdatedInternal"] = True

        if internal and _parse_version(internal["version"]):
            entry["suggestedConstraint"] = "^" + _strip_build(internal["version"])
        else:
            floors = [(f, c) for c in distinct if (f := _constraint_floor(c)) is not None]
            if floors:
                best = max(floors, key=lambda fc: (fc[0][:3], fc[0][3] == "", fc[0][3]))
                entry["suggestedConstraint"] = best[1]
            else:
                entry["suggestedConstraint"] = distinct[0] if distinct else ""

        if only_mismatched and not (mismatched or entry["outdatedInternal"]):
            continue
        packages.append(entry)

    packages.sort(key=lambda p: (not p["mismatched"], not p["outdatedInternal"], p["name"]))
    return {
        "success": True,
        "packages": packages,
        "pubspecCount": len(infos),
        "repoCount": len({i["repo"] for i in infos}),
        "pubspecs": infos,
        "errors": errors,
    }


# ---------- align ----------

def _format_constraint(constraint: str) -> str:
    """YAML-safe value: ranges start with < or > and contain spaces, so quote them."""
    if constraint[0] in "<>" or " " in constraint:
        return f"'{constraint}'"
    return constraint


def _rewrite_value(line: str, new_value: str) -> str:
    """Replace the value after `key:` keeping indentation and any trailing comment."""
    m = re.match(r"^(\s*[A-Za-z0-9_]+\s*:)([^\r\n]*?)(\s+#[^\r\n]*)?(\r?\n?)$", line)
    if not m:
        return line
    return f"{m.group(1)} {new_value}{m.group(3) or ''}{m.group(4)}"


def handle_git_deps_align(data: dict) -> Dict[str, Any]:
    """Set one package's constraint across selected (or all hosted) pubspec usages."""
    package = str(data.get("package") or "").strip()
    constraint = _unquote(str(data.get("constraint") or ""))
    dry_run = bool(data.get("dryRun"))
    targets = data.get("targets")

    if not package or not re.match(r"^[A-Za-z0-9_]+$", package):
        return {"success": False, "error": "Missing or invalid package name"}
    if not constraint or len(constraint) >= 60 or "\n" in constraint or "\r" in constraint \
            or not _CONSTRAINT_RE.match(constraint):
        return {"success": False, "error": "Invalid constraint. Use ^1.2.3, 1.2.3, '>=1.0.0 <2.0.0' or any."}
    if targets is not None and not isinstance(targets, list):
        return {"success": False, "error": "targets must be a list of {repo, pubspec}"}

    workspace_root = get_workspace_root()
    repos = {str(r): r for r in discover_git_repos(workspace_root)}

    # Resolve the pubspec files to touch: (repo Path, pubspec Path, optional section)
    wanted: List[Tuple[Path, Path, Optional[str]]] = []
    if targets:
        for t in targets:
            if not isinstance(t, dict):
                return {"success": False, "error": "Each target must be {repo, pubspec}"}
            repo = repos.get(str(Path(str(t.get("repo") or "")).resolve()))
            if repo is None:
                return {"success": False, "error": f"Unknown repo: {t.get('repo')}"}
            pubspec = (repo / str(t.get("pubspec") or "pubspec.yaml")).resolve()
            if pubspec not in find_pubspecs(repo):
                return {"success": False, "error": f"Unknown pubspec: {t.get('pubspec')}"}
            section = t.get("section")
            if section is not None and section not in DEP_SECTIONS:
                return {"success": False, "error": f"Invalid section: {section}"}
            wanted.append((repo, pubspec, section))
    else:
        for repo in repos.values():
            for pubspec in find_pubspecs(repo):
                wanted.append((repo, pubspec, None))

    new_value = _format_constraint(constraint)
    changed: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    unchanged: List[Dict[str, Any]] = []
    seen = set()

    for repo, pubspec, section in wanted:
        key = (str(pubspec), section)
        if key in seen:
            continue
        seen.add(key)
        rel = str(pubspec.relative_to(repo))
        try:
            text = pubspec.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            skipped.append({"repo": str(repo), "repoName": repo.name, "pubspec": rel, "reason": str(e)})
            continue

        lines = text.splitlines(keepends=True)
        deps = [d for d in parse_pubspec(text)["deps"]
                if d["name"] == package and (section is None or d["section"] == section)]
        file_changes = []
        for dep in deps:
            base = {"repo": str(repo), "repoName": repo.name, "pubspec": rel, "section": dep["section"]}
            if dep["kind"] != "hosted" or dep["editLine"] is None:
                skipped.append({**base, "kind": dep["kind"], "reason": f"{dep['kind']} dependency is not version-pinned"})
                continue
            if _unquote(dep["constraint"]) == constraint:
                unchanged.append({**base, "constraint": dep["constraint"]})
                continue
            idx = dep["editLine"]
            before = lines[idx]
            after = _rewrite_value(before, new_value)
            if after == before:
                skipped.append({**base, "kind": dep["kind"], "reason": "Could not rewrite line"})
                continue
            lines[idx] = after
            file_changes.append({**base, "line": idx + 1,
                                 "before": before.rstrip("\r\n"), "after": after.rstrip("\r\n")})

        if file_changes:
            if not dry_run:
                try:
                    pubspec.write_text("".join(lines), encoding="utf-8")
                except OSError as e:
                    return {"success": False, "error": f"Failed to write {rel} in {repo.name}: {e}"}
            changed.extend(file_changes)

    return {
        "success": True,
        "dryRun": dry_run,
        "package": package,
        "constraint": constraint,
        "changed": changed,
        "skipped": skipped,
        "unchanged": unchanged,
        "message": (f"{'Would update' if dry_run else 'Updated'} {len(changed)} usage(s) of {package} to {constraint}."
                    + ("" if dry_run or not changed else " Run pub get to refresh lockfiles.")),
    }
