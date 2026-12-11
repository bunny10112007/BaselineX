"""Session-locked GitHub access guards and live repository permission checks."""

from __future__ import annotations

import asyncio
import re
from typing import Any

from fastapi import HTTPException, Request
import httpx

from app.core.auth import ALLOWLIST_DENIED_DETAIL, LOGIN_VERIFICATION_REQUIRED_DETAIL
from app.core.tenant import TenantContext
from app.services.auth_service import (
    AuthUser,
    is_email_authorized,
    is_login_gate_enabled,
    resolve_session_from_request,
)
from app.services.github_connection import (
    GitHubConnectionError,
    get_user_github_token,
)

GITHUB_REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_GITHUB_API_BASE = "https://api.github.com"
_GITHUB_TIMEOUT_S = 10.0


def require_github_session_user(request: Request) -> tuple[AuthUser, TenantContext]:
    """Require a verified user session; operator API keys cannot act as user GitHub connections."""
    active_session = resolve_session_from_request(request)
    if active_session is None:
        raise HTTPException(
            status_code=401,
            detail="Authenticated user session required; operator API keys cannot act as user GitHub connections.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user = active_session.user
    if not is_email_authorized(user.email):
        raise HTTPException(status_code=403, detail=ALLOWLIST_DENIED_DETAIL)
    if is_login_gate_enabled() and not active_session.login_verified:
        raise HTTPException(status_code=403, detail=LOGIN_VERIFICATION_REQUIRED_DETAIL)

    try:
        locked_tenant = TenantContext(
            org_id=user.org_id,
            workspace_id=user.workspace_id,
            actor=user.email,
        )
    except ValueError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    return user, locked_tenant


def _sanitize_token(text: str, token: str) -> str:
    cleaned = text.strip()
    if token and token in cleaned:
        cleaned = cleaned.replace(token, "[REDACTED]")
    return cleaned


async def verify_github_repo_access(
    user: AuthUser,
    tenant: TenantContext,
    repo_full_name: str,
    *,
    require_push: bool = False,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[str, str]:
    """Recheck live GitHub repository access using the user's stored GitHub token."""
    repo_clean = (repo_full_name or "").strip().strip("/")
    if not repo_clean or ".." in repo_clean or not GITHUB_REPO_SLUG_RE.match(repo_clean):
        raise HTTPException(
            status_code=422,
            detail="Repository must be specified in 'owner/repo' format.",
        )

    try:
        token, login = await asyncio.to_thread(
            get_user_github_token,
            user.id,
            org_id=tenant.org_id,
            workspace_id=tenant.workspace_id,
        )
    except GitHubConnectionError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "BaseLineX-GitHub-Access/1.0",
    }
    try:
        async with httpx.AsyncClient(
            base_url=_GITHUB_API_BASE,
            headers=headers,
            timeout=_GITHUB_TIMEOUT_S,
            transport=transport,
        ) as client:
            resp = await client.get(f"/repos/{repo_clean}")
    except httpx.TimeoutException as exc:
        raise HTTPException(
            status_code=504,
            detail="Timed out verifying GitHub repository permissions.",
        ) from exc
    except httpx.HTTPError as exc:
        safe = _sanitize_token(str(exc), token)
        raise HTTPException(
            status_code=502,
            detail=f"Unable to verify GitHub repository access: {safe}",
        ) from exc

    if resp.status_code == 401:
        raise HTTPException(
            status_code=409,
            detail="GitHub connection expired or was revoked. Please reconnect your GitHub account.",
        )
    if resp.status_code in {403, 404}:
        raise HTTPException(
            status_code=403,
            detail=f"Your connected GitHub account is not authorized to access '{repo_clean}'.",
        )
    if resp.status_code >= 400:
        raise HTTPException(
            status_code=502,
            detail=f"GitHub repository access check returned status {resp.status_code}.",
        )

    if require_push:
        try:
            meta: Any = resp.json()
        except ValueError:
            meta = {}
        permissions = meta.get("permissions") if isinstance(meta, dict) else None
        if isinstance(permissions, dict) and permissions.get("push") is False:
            raise HTTPException(
                status_code=403,
                detail=f"Your connected GitHub account lacks write permission on '{repo_clean}'.",
            )

    return token, login
