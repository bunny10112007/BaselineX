import hmac
import os
from fastapi import Depends, HTTPException, Request

from app.core.tenant import TenantContext, get_tenant_context
from app.services.auth_service import (
    is_auth_required,
    resolve_session_user_from_request,
)

API_KEYS_ENV_VAR = "BASELINEX_API_KEYS"
AUTH_ERROR_DETAIL = "Invalid or missing API key"


def get_configured_api_keys() -> tuple[str, ...]:
    """Return deduplicated non-empty API keys from BASELINEX_API_KEYS."""
    raw = os.getenv(API_KEYS_ENV_VAR, "")
    keys: list[str] = []
    seen: set[str] = set()
    for part in raw.split(","):
        cleaned = part.strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            keys.append(cleaned)
    return tuple(keys)


def is_api_key_auth_enabled() -> bool:
    """Return True when one or more valid API keys are configured."""
    return bool(get_configured_api_keys())


def is_auth_gate_enabled() -> bool:
    """Return True when API key auth or mandatory session login is active."""
    return is_api_key_auth_enabled() or is_auth_required()


def extract_api_key(request: Request) -> str | None:
    """Extract a presented API key from Authorization: Bearer <token> or X-API-Key."""
    auth_header = (request.headers.get("Authorization") or "").strip()
    if auth_header:
        parts = auth_header.split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            bearer_token = parts[1].strip()
            if bearer_token:
                return bearer_token
    header_key = (request.headers.get("X-API-Key") or "").strip()
    if header_key:
        return header_key
    return None


def is_valid_api_key(presented_key: str, allowed_keys: tuple[str, ...]) -> bool:
    """Constant-time check of a presented key against configured allowed keys."""
    if not presented_key or not allowed_keys:
        return False
    presented_bytes = presented_key.encode("utf-8")
    matched = False
    for expected in allowed_keys:
        if hmac.compare_digest(presented_bytes, expected.encode("utf-8")):
            matched = True
    return matched


def require_api_key(request: Request) -> str | None:
    """Enforce API key or active user session when auth is enabled, and bind session user."""
    allowed_keys = get_configured_api_keys()
    presented_key = extract_api_key(request)
    if allowed_keys and presented_key and is_valid_api_key(presented_key, allowed_keys):
        request.state.session_user = None
        request.state._session_checked = True
        return presented_key

    session_user = resolve_session_user_from_request(request)
    request.state.session_user = session_user
    request.state._session_checked = True
    if session_user is not None:
        return f"session:{session_user.id}"

    if allowed_keys or is_auth_required():
        raise HTTPException(
            status_code=401,
            detail=AUTH_ERROR_DETAIL,
            headers={"WWW-Authenticate": "Bearer"},
        )
    return None


def get_authenticated_tenant_context(
    _api_key: str | None = Depends(require_api_key),
    tenant: TenantContext = Depends(get_tenant_context),
) -> TenantContext:
    """Enforce API key / session gate (when configured) and resolve TenantContext."""
    return tenant
