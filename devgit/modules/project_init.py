"""Initialize a local Git repository (new or existing folder), create it on GitHub, and push."""
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from devgit.core.git import get_workspace_root, run_git, validate_ref
from devgit.core.workspaces import list_workspaces
from devgit.modules.pull_requests import parse_remote_url

GITHUB_API_BASE = "https://api.github.com"

_REPO_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_OWNER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")
_TOPIC_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,49}$")
_TEMPLATE_RE = re.compile(r"^[A-Za-z0-9.+-]+$")

_SENSITIVE_NAMES = {
    ".env",
    ".env.local",
    ".env.development",
    ".env.production",
    "credentials.json",
    "service-account.json",
}
_SENSITIVE_EXTS = (".pem", ".key", ".p12", ".pfx")

_DEFAULT_GITIGNORE = (
    "# OS & Editor\n"
    ".DS_Store\n"
    ".idea/\n"
    ".vscode/\n"
    "*.swp\n\n"
    "# Environment & Secrets\n"
    ".env\n"
    ".env.*\n\n"
    "# Build & Caches\n"
    "__pycache__/\n"
    "*.py[cod]\n"
    "node_modules/\n"
    "dist/\n"
    "build/\n"
)


def _allowed_roots() -> List[Path]:
    roots = [get_workspace_root().resolve()]
    for w in list_workspaces():
        p = w.get("path")
        if p:
            resolved = Path(p).expanduser().resolve()
            if resolved not in roots:
                roots.append(resolved)
    return roots


def _resolve_target_dir(raw_path: str) -> Tuple[Optional[Path], Optional[Dict[str, Any]]]:
    cleaned = (raw_path or "").strip()
    if not cleaned:
        return None, {"success": False, "error": "Missing project path"}

    active_root = get_workspace_root().resolve()
    p = Path(cleaned).expanduser()
    target = (active_root / p).resolve() if not p.is_absolute() else p.resolve()

    roots = _allowed_roots()
    if not any(target == r or r in target.parents for r in roots):
        return None, {
            "success": False,
            "error": "Target path must be inside the active workspace or a saved workspace",
        }

    if target.exists() and not target.is_dir():
        return None, {"success": False, "error": f"Target path exists and is not a directory: {target}"}

    return target, None


def _scan_sensitive_files(target: Path) -> List[str]:
    if not target.is_dir():
        return []
    found: List[str] = []
    try:
        entries = list(target.iterdir())
    except OSError:
        return []
    for entry in entries:
        if entry.name == ".git":
            continue
        lower = entry.name.lower()
        if entry.is_file() and (lower in _SENSITIVE_NAMES or lower.startswith(".env.") or lower.endswith(_SENSITIVE_EXTS)):
            found.append(entry.name)
    return sorted(found)


def _github_request(method: str, url: str, token: str, payload: Optional[dict] = None) -> Tuple[int, Any, Dict[str, str]]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "DevGit",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            raw = resp.read().decode("utf-8") or "null"
            return resp.status, json.loads(raw), resp_headers
    except urllib.error.HTTPError as e:
        resp_headers = {k.lower(): v for k, v in (e.headers.items() if e.headers else [])}
        try:
            body = json.loads(e.read().decode("utf-8") or "null")
        except (ValueError, OSError):
            body = None
        return e.code, body, resp_headers


def _github_error_detail(status: int, body: Any, headers: Dict[str, str], context: str) -> Dict[str, Any]:
    msg = f"HTTP {status}"
    details: List[str] = []
    if isinstance(body, dict):
        msg = str(body.get("message") or msg)
        for err in body.get("errors") or []:
            if isinstance(err, dict):
                part = str(err.get("message") or err.get("code") or "").strip()
                if part:
                    details.append(part)

    detail_str = f" ({'; '.join(details)})" if details else ""
    oauth_scopes = headers.get("x-oauth-scopes")
    accepted_scopes = headers.get("x-accepted-oauth-scopes")

    if status == 401:
        error = f"GitHub authentication failed (HTTP 401): {msg}. Check that your token is valid and not expired."
    elif status == 403:
        scope_note = ""
        if oauth_scopes is not None or accepted_scopes:
            scope_note = f" [token scopes: '{oauth_scopes or 'none'}'; accepted: '{accepted_scopes or 'unknown'}']"
        error = (
            f"Permission denied by GitHub while {context} (HTTP 403): {msg}{detail_str}.{scope_note} "
            "Classic PATs need 'repo' (or 'public_repo' for public repos); fine-grained PATs need "
            "'Administration: Read and write' and 'Contents: Read and write'."
        )
    elif status == 404:
        error = f"GitHub resource not found or inaccessible with this token while {context} (HTTP 404): {msg}{detail_str}"
    elif status == 422:
        error = f"GitHub rejected the request while {context} (HTTP 422): {msg}{detail_str}"
    else:
        error = f"GitHub failed while {context} (HTTP {status}): {msg}{detail_str}"

    result: Dict[str, Any] = {
        "success": False,
        "error": error,
        "httpStatus": status,
        "githubMessage": msg,
    }
    if oauth_scopes is not None:
        result["tokenScopes"] = oauth_scopes
    if accepted_scopes:
        result["acceptedScopes"] = accepted_scopes
    return result


def _verify_token_permissions(token: str, private: bool, owner: str) -> Tuple[Optional[dict], Optional[Dict[str, Any]]]:
    try:
        status, user_body, headers = _github_request("GET", f"{GITHUB_API_BASE}/user", token)
    except (urllib.error.URLError, OSError, ValueError) as e:
        return None, {"success": False, "error": f"Could not reach GitHub: {getattr(e, 'reason', e)}"}

    if status != 200 or not isinstance(user_body, dict):
        return None, _github_error_detail(status, user_body, headers, "verifying token")

    # Classic PATs return X-OAuth-Scopes; fine-grained PATs omit it and enforce per-endpoint ACLs.
    if "x-oauth-scopes" in headers:
        raw_scopes = headers.get("x-oauth-scopes") or ""
        scopes = {s.strip() for s in raw_scopes.split(",") if s.strip()}
        if private and "repo" not in scopes:
            return None, {
                "success": False,
                "httpStatus": 403,
                "code": "insufficient_scope",
                "tokenScopes": raw_scopes,
                "error": (
                    "Token lacks required permission to create a private repository. "
                    f"Required scope: 'repo'; granted scopes: '{raw_scopes or 'none'}'."
                ),
            }
        if not private and not ({"repo", "public_repo"} & scopes):
            return None, {
                "success": False,
                "httpStatus": 403,
                "code": "insufficient_scope",
                "tokenScopes": raw_scopes,
                "error": (
                    "Token lacks required permission to create a public repository. "
                    f"Required scope: 'repo' or 'public_repo'; granted scopes: '{raw_scopes or 'none'}'."
                ),
            }

    login = str(user_body.get("login") or "")
    if owner and owner.lower() != login.lower():
        try:
            org_status, org_body, org_headers = _github_request(
                "GET", f"{GITHUB_API_BASE}/orgs/{urllib.parse.quote(owner, safe='')}", token
            )
        except (urllib.error.URLError, OSError, ValueError) as e:
            return None, {"success": False, "error": f"Could not verify organization '{owner}': {getattr(e, 'reason', e)}"}
        if org_status != 200:
            return None, _github_error_detail(org_status, org_body, org_headers, f"accessing organization '{owner}'")

    return user_body, None


def _parse_topics(raw: Any) -> Tuple[List[str], Optional[str]]:
    if raw is None or raw == "":
        return [], None
    items = raw.split(",") if isinstance(raw, str) else (raw if isinstance(raw, list) else None)
    if items is None:
        return [], "topics must be a list of strings or a comma-separated string"
    topics: List[str] = []
    for item in items:
        t = str(item or "").strip().lower()
        if not t:
            continue
        if not _TOPIC_RE.match(t):
            return [], f"Invalid GitHub topic '{t}' (use lowercase letters, digits, and hyphens)"
        if t not in topics:
            topics.append(t)
    if len(topics) > 20:
        return [], "At most 20 topics are allowed"
    return topics, None


def _validate_inputs(data: dict) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    target, err = _resolve_target_dir(str(data.get("path") or ""))
    if err:
        return None, err

    name = str(data.get("name") or "").strip()
    if not name or name in (".", "..") or len(name) > 100 or not _REPO_NAME_RE.match(name):
        return None, {
            "success": False,
            "error": "Invalid repository name (use 1-100 characters of letters, digits, '.', '_' or '-')",
        }

    owner = str(data.get("owner") or data.get("org") or "").strip()
    if owner and not _OWNER_RE.match(owner):
        return None, {"success": False, "error": f"Invalid GitHub owner/org name: '{owner}'"}

    homepage = str(data.get("homepage") or "").strip()
    if homepage:
        parsed_hp = urlparse(homepage)
        if parsed_hp.scheme not in ("http", "https") or not parsed_hp.netloc:
            return None, {"success": False, "error": "homepage must be an http:// or https:// URL"}

    default_branch = str(data.get("defaultBranch") or "main").strip()
    valid_branch, branch_reason = validate_ref(default_branch)
    if not valid_branch:
        return None, {"success": False, "error": f"Invalid defaultBranch: {branch_reason}"}

    topics, topic_err = _parse_topics(data.get("topics"))
    if topic_err:
        return None, {"success": False, "error": topic_err}

    gitignore_tpl = str(data.get("gitignoreTemplate") or "").strip()
    if gitignore_tpl and not _TEMPLATE_RE.match(gitignore_tpl):
        return None, {"success": False, "error": f"Invalid gitignoreTemplate: '{gitignore_tpl}'"}

    license_tpl = str(data.get("licenseTemplate") or "").strip().lower()
    if license_tpl and not _TEMPLATE_RE.match(license_tpl):
        return None, {"success": False, "error": f"Invalid licenseTemplate: '{license_tpl}'"}

    private = True if "private" not in data else bool(data.get("private"))
    push = True if "push" not in data else bool(data.get("push"))

    return {
        "target": target,
        "name": name,
        "owner": owner,
        "private": private,
        "description": str(data.get("description") or "").strip(),
        "homepage": homepage,
        "hasIssues": True if "hasIssues" not in data else bool(data.get("hasIssues")),
        "hasWiki": True if "hasWiki" not in data else bool(data.get("hasWiki")),
        "hasProjects": True if "hasProjects" not in data else bool(data.get("hasProjects")),
        "topics": topics,
        "defaultBranch": default_branch,
        "createReadme": bool(data.get("createReadme")),
        "createGitignore": bool(data.get("createGitignore")) or bool(gitignore_tpl),
        "gitignoreTemplate": gitignore_tpl,
        "licenseTemplate": license_tpl,
        "commitMessage": str(data.get("commitMessage") or "chore: initial commit").strip() or "chore: initial commit",
        "gitUserName": str(data.get("gitUserName") or "").strip(),
        "gitUserEmail": str(data.get("gitUserEmail") or "").strip(),
        "push": push,
        "token": str(data.get("githubToken") or "").strip(),
        "dryRun": bool(data.get("dryRun")),
    }, None


def _inspect_local_dir(target: Path) -> Dict[str, Any]:
    exists = target.is_dir()
    is_git = exists and (target / ".git").exists()
    entries = []
    if exists:
        try:
            entries = [e for e in target.iterdir() if e.name != ".git"]
        except OSError:
            entries = []

    origin_url = ""
    current_branch = ""
    has_commits = False
    if is_git:
        code, url, _ = run_git(target, ["remote", "get-url", "origin"])
        if code == 0:
            origin_url = url.strip()
        code, br, _ = run_git(target, ["rev-parse", "--abbrev-ref", "HEAD"])
        if code == 0 and br.strip() and br.strip() != "HEAD":
            current_branch = br.strip()
        has_commits = run_git(target, ["rev-parse", "-q", "--verify", "HEAD"])[0] == 0

    return {
        "exists": exists,
        "isGitRepo": is_git,
        "hasFiles": bool(entries),
        "fileCount": len(entries),
        "hasOrigin": bool(origin_url),
        "originUrl": origin_url,
        "currentBranch": current_branch,
        "hasCommits": has_commits,
        "hasReadme": exists and (target / "README.md").exists(),
        "hasGitignore": exists and (target / ".gitignore").exists(),
        "hasLicense": exists and (target / "LICENSE").exists(),
        "sensitiveFiles": _scan_sensitive_files(target),
    }


def serve_git_project_preview(path_str: str) -> Dict[str, Any]:
    """Inspect a target folder inside the workspace before creating/pushing a GitHub project."""
    query = parse_qs(urlparse(path_str).query)
    raw_path = (query.get("path") or [str(get_workspace_root())])[0]
    name_hint = (query.get("name") or [""])[0].strip()

    target, err = _resolve_target_dir(raw_path)
    if err:
        return err

    state = _inspect_local_dir(target)
    return {
        "success": True,
        "path": str(target),
        "suggestedName": name_hint or target.name,
        **state,
    }


def _fetch_optional_templates(cfg: Dict[str, Any], state: Dict[str, Any]) -> Tuple[Optional[str], Optional[str], Optional[Dict[str, Any]]]:
    token = cfg["token"]
    gitignore_text: Optional[str] = None
    license_text: Optional[str] = None

    if cfg["gitignoreTemplate"] and not state["hasGitignore"]:
        url = f"{GITHUB_API_BASE}/gitignore/templates/{urllib.parse.quote(cfg['gitignoreTemplate'], safe='')}"
        try:
            st, body, hdrs = _github_request("GET", url, token)
        except (urllib.error.URLError, OSError, ValueError) as e:
            return None, None, {"success": False, "error": f"Could not fetch gitignore template: {getattr(e, 'reason', e)}"}
        if st != 200 or not isinstance(body, dict) or not body.get("source"):
            return None, None, _github_error_detail(st, body, hdrs, f"fetching gitignore template '{cfg['gitignoreTemplate']}'")
        gitignore_text = str(body["source"])
    elif cfg["createGitignore"] and not state["hasGitignore"]:
        gitignore_text = _DEFAULT_GITIGNORE

    if cfg["licenseTemplate"] and not state["hasLicense"]:
        url = f"{GITHUB_API_BASE}/licenses/{urllib.parse.quote(cfg['licenseTemplate'], safe='')}"
        try:
            st, body, hdrs = _github_request("GET", url, token)
        except (urllib.error.URLError, OSError, ValueError) as e:
            return None, None, {"success": False, "error": f"Could not fetch license template: {getattr(e, 'reason', e)}"}
        if st != 200 or not isinstance(body, dict) or not body.get("body"):
            return None, None, _github_error_detail(st, body, hdrs, f"fetching license '{cfg['licenseTemplate']}'")
        license_text = str(body["body"])

    return gitignore_text, license_text, None


def _ensure_local_repo_and_commit(
    cfg: Dict[str, Any],
    state: Dict[str, Any],
    user_body: dict,
    gitignore_text: Optional[str],
    license_text: Optional[str],
) -> Tuple[str, List[str], Optional[str]]:
    target: Path = cfg["target"]
    warnings: List[str] = []
    target.mkdir(parents=True, exist_ok=True)

    if cfg["createReadme"] and not (target / "README.md").exists():
        desc = f"\n{cfg['description']}\n" if cfg["description"] else ""
        (target / "README.md").write_text(f"# {cfg['name']}\n{desc}", encoding="utf-8")

    if gitignore_text is not None and not (target / ".gitignore").exists():
        (target / ".gitignore").write_text(gitignore_text, encoding="utf-8")

    if license_text is not None and not (target / "LICENSE").exists():
        (target / "LICENSE").write_text(license_text, encoding="utf-8")

    branch = cfg["defaultBranch"]
    if not (target / ".git").exists():
        code, out, err = run_git(target, ["init", "-b", branch])
        if code != 0:
            code2, out2, err2 = run_git(target, ["init"])
            if code2 != 0:
                return "", warnings, f"git init failed: {err2 or out2 or err or out}"
            run_git(target, ["symbolic-ref", "HEAD", f"refs/heads/{branch}"])
    else:
        code, cur, _ = run_git(target, ["rev-parse", "--abbrev-ref", "HEAD"])
        if code == 0 and cur.strip() and cur.strip() != "HEAD":
            branch = cur.strip()

    has_commits = run_git(target, ["rev-parse", "-q", "--verify", "HEAD"])[0] == 0
    _, status_out, _ = run_git(target, ["status", "--porcelain"])

    if not has_commits or status_out.strip():
        code, out, err = run_git(target, ["add", "-A"])
        if code != 0:
            return branch, warnings, f"git add failed: {err or out}"

        staged_code, _, _ = run_git(target, ["diff", "--cached", "--quiet"])
        has_staged = staged_code != 0

        if has_staged or not has_commits:
            identity_args = _git_identity_args(target, cfg, user_body)
            commit_args = [*identity_args, "commit", "-m", cfg["commitMessage"]]
            if not has_staged and not has_commits:
                commit_args.append("--allow-empty")
            code, out, err = run_git(target, commit_args)
            if code != 0:
                return branch, warnings, f"git commit failed: {err or out}"

    return branch, warnings, None


def _git_identity_args(target: Path, cfg: Dict[str, Any], user_body: dict) -> List[str]:
    args: List[str] = []
    has_name = run_git(target, ["config", "user.name"])[0] == 0
    has_email = run_git(target, ["config", "user.email"])[0] == 0

    if not has_name:
        fallback_name = cfg["gitUserName"] or str(user_body.get("name") or user_body.get("login") or "DevGit")
        args.extend(["-c", f"user.name={fallback_name}"])
    if not has_email:
        login = str(user_body.get("login") or "devgit")
        fallback_email = cfg["gitUserEmail"] or str(user_body.get("email") or f"{login}@users.noreply.github.com")
        args.extend(["-c", f"user.email={fallback_email}"])
    return args


def handle_git_project_create(data: dict) -> Dict[str, Any]:
    """Validate token permissions, create a GitHub repository, initialize Git locally, commit, and push."""
    cfg, err = _validate_inputs(data)
    if err:
        return err

    if not cfg["token"]:
        return {
            "success": False,
            "code": "missing_token",
            "error": "A GitHub token is required to create and push a repository (set one in Settings or GITHUB_TOKEN).",
        }

    target: Path = cfg["target"]
    state = _inspect_local_dir(target)

    if state["hasOrigin"]:
        parsed_origin = parse_remote_url(state["originUrl"])
        if parsed_origin:
            expected_owner = cfg["owner"].lower() if cfg["owner"] else parsed_origin["owner"].lower()
            if parsed_origin["owner"].lower() != expected_owner or parsed_origin["repo"].lower() != cfg["name"].lower():
                return {
                    "success": False,
                    "error": f"Directory already has a different 'origin' remote: {state['originUrl']}",
                }

    if cfg["dryRun"]:
        files_to_create: List[str] = []
        if cfg["createReadme"] and not state["hasReadme"]:
            files_to_create.append("README.md")
        if cfg["createGitignore"] and not state["hasGitignore"]:
            files_to_create.append(".gitignore")
        if cfg["licenseTemplate"] and not state["hasLicense"]:
            files_to_create.append("LICENSE")
        return {
            "success": True,
            "dryRun": True,
            "path": str(target),
            "name": cfg["name"],
            "owner": cfg["owner"] or "(authenticated user)",
            "private": cfg["private"],
            "defaultBranch": state["currentBranch"] or cfg["defaultBranch"],
            "willCreateDir": not state["exists"],
            "willInitGit": not state["isGitRepo"],
            "filesToCreate": files_to_create,
            "sensitiveFiles": state["sensitiveFiles"],
            "push": cfg["push"],
        }

    user_body, perm_err = _verify_token_permissions(cfg["token"], cfg["private"], cfg["owner"])
    if perm_err:
        return perm_err

    gitignore_text, license_text, tpl_err = _fetch_optional_templates(cfg, state)
    if tpl_err:
        return tpl_err

    login = str(user_body.get("login") or "")
    create_under_org = bool(cfg["owner"] and cfg["owner"].lower() != login.lower())
    create_url = (
        f"{GITHUB_API_BASE}/orgs/{urllib.parse.quote(cfg['owner'], safe='')}/repos"
        if create_under_org
        else f"{GITHUB_API_BASE}/user/repos"
    )
    repo_payload: Dict[str, Any] = {
        "name": cfg["name"],
        "private": cfg["private"],
        "auto_init": False,
        "has_issues": cfg["hasIssues"],
        "has_wiki": cfg["hasWiki"],
        "has_projects": cfg["hasProjects"],
    }
    if cfg["description"]:
        repo_payload["description"] = cfg["description"]
    if cfg["homepage"]:
        repo_payload["homepage"] = cfg["homepage"]

    try:
        st, resp_body, resp_headers = _github_request("POST", create_url, cfg["token"], repo_payload)
    except (urllib.error.URLError, OSError, ValueError) as e:
        return {"success": False, "error": f"Could not reach GitHub: {getattr(e, 'reason', e)}"}

    if st not in (200, 201) or not isinstance(resp_body, dict):
        return _github_error_detail(st, resp_body, resp_headers, "creating repository on GitHub")

    html_url = str(resp_body.get("html_url") or "")
    clone_url = str(resp_body.get("clone_url") or "")
    full_name = str(resp_body.get("full_name") or f"{cfg['owner'] or login}/{cfg['name']}")
    actual_owner = full_name.split("/", 1)[0] if "/" in full_name else (cfg["owner"] or login)

    warnings: List[str] = []
    topics_applied = False
    if cfg["topics"]:
        topics_url = f"{GITHUB_API_BASE}/repos/{full_name}/topics"
        try:
            t_st, t_body, t_hdrs = _github_request("PUT", topics_url, cfg["token"], {"names": cfg["topics"]})
            if t_st in (200, 201):
                topics_applied = True
            else:
                warnings.append(_github_error_detail(t_st, t_body, t_hdrs, "setting repository topics")["error"])
        except (urllib.error.URLError, OSError, ValueError) as e:
            warnings.append(f"Could not set topics: {getattr(e, 'reason', e)}")

    branch, local_warnings, local_err = _ensure_local_repo_and_commit(cfg, state, user_body, gitignore_text, license_text)
    warnings.extend(local_warnings)
    if local_err:
        return {
            "success": False,
            "repoCreated": True,
            "pushed": False,
            "url": html_url,
            "cloneUrl": clone_url,
            "path": str(target),
            "error": f"Repository created on GitHub ({html_url}), but local setup failed: {local_err}",
        }

    if not state["hasOrigin"] and clone_url:
        code, out, err_msg = run_git(target, ["remote", "add", "origin", clone_url])
        if code != 0:
            return {
                "success": False,
                "repoCreated": True,
                "pushed": False,
                "url": html_url,
                "cloneUrl": clone_url,
                "path": str(target),
                "error": f"Repository created on GitHub ({html_url}), but adding 'origin' failed: {err_msg or out}",
            }

    pushed = False
    if cfg["push"]:
        code, out, err_msg = run_git(target, ["push", "-u", "origin", "--", branch], timeout=60, token=cfg["token"])
        if code != 0:
            return {
                "success": False,
                "repoCreated": True,
                "pushed": False,
                "url": html_url,
                "cloneUrl": clone_url,
                "path": str(target),
                "branch": branch,
                "error": (
                    f"Repository created on GitHub ({html_url}), but git push failed: {err_msg or out}. "
                    "(If using a fine-grained PAT, verify 'Contents: Read and write' permission.)"
                ),
            }
        pushed = True

    return {
        "success": True,
        "repoCreated": True,
        "pushed": pushed,
        "path": str(target),
        "name": cfg["name"],
        "owner": actual_owner,
        "fullName": full_name,
        "private": bool(resp_body.get("private", cfg["private"])),
        "url": html_url,
        "cloneUrl": clone_url,
        "branch": branch,
        "topicsApplied": topics_applied,
        "warnings": warnings,
        "message": (
            f"Created {full_name} and pushed '{branch}' to GitHub."
            if pushed
            else f"Created {full_name} on GitHub and initialized local repository."
        ),
    }
