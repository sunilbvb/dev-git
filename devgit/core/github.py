"""Shared stdlib GitHub REST API client and error formatting for DevGit."""
import json
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

GITHUB_API_BASE = "https://api.github.com"
GITHUB_HOSTS = {"github.com", "www.github.com"}


def github_request(
    method: str,
    url: str,
    token: str = "",
    payload: Optional[dict] = None,
    timeout: int = 20,
) -> Tuple[int, Any, Dict[str, str]]:
    """Send a JSON request strictly to api.github.com, returning (status, body, lower_headers)."""
    if not url.startswith(GITHUB_API_BASE + "/"):
        raise ValueError(f"Refusing GitHub API request to non-GitHub URL: {url}")

    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "DevGit",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if data is not None:
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw_hdrs = getattr(resp, "headers", None)
            resp_headers = {k.lower(): v for k, v in raw_hdrs.items()} if raw_hdrs else {}
            raw = resp.read().decode("utf-8") or "null"
            return resp.status, json.loads(raw), resp_headers
    except urllib.error.HTTPError as e:
        resp_headers = {k.lower(): v for k, v in (e.headers.items() if e.headers else [])}
        try:
            body = json.loads(e.read().decode("utf-8") or "null")
        except (ValueError, OSError):
            body = None
        return e.code, body, resp_headers


def github_error_detail(
    status: int,
    body: Any,
    headers: Optional[Dict[str, str]] = None,
    context: str = "GitHub request",
) -> Dict[str, Any]:
    """Build a structured failure response with exact GitHub status, message, and scope hints."""
    hdrs = headers or {}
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
    oauth_scopes = hdrs.get("x-oauth-scopes")
    accepted_scopes = hdrs.get("x-accepted-oauth-scopes")

    if status == 401:
        error = f"GitHub authentication failed (HTTP 401): {msg}. Check that your token is valid and not expired."
    elif status == 403:
        scope_note = ""
        if oauth_scopes is not None or accepted_scopes:
            scope_note = f" [token scopes: '{oauth_scopes or 'none'}'; accepted: '{accepted_scopes or 'unknown'}']"
        error = f"Permission denied or rate-limited by GitHub while {context} (HTTP 403): {msg}{detail_str}.{scope_note}"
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
