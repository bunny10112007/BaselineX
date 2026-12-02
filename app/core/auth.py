import hmac
import hashlib
import json
import logging
import os
import re
from fastapi import Depends, HTTPException, Request

from app.core import is_cloud_mode
from app.core.tenant import TenantContext, get_tenant_context
from app.services.auth_service import (
    is_auth_required,
    resolve_session_user_from_request,
)

API_KEYS_ENV_VAR = "BASELINEX_API_KEYS"
AUTH_ERROR_DETAIL = "Invalid or missing API key"
SCOPED_API_KEYS_ENV = "BASELINEX_SCOPED_API_KEYS"
logger = logging.getLogger(__name__)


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


def get_scoped_api_keys() -> dict[str, TenantContext]:
    """Operator-managed SHA-256 key digests mapped to exact tenant identities."""
    raw = os.getenv(SCOPED_API_KEYS_ENV, "").strip()
    if not raw:
        return {}
    try:
        entries = json.loads(raw)
        if not isinstance(entries, dict):
            raise ValueError("Expected key mapping")
        result = {}
        for digest, scope in entries.items():
            if not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise ValueError("Invalid key digest")
            if not isinstance(scope, dict) or set(scope) != {"org_id", "workspace_id", "actor"}:
                raise ValueError("Incomplete key scope")
            result[digest] = TenantContext.model_validate(scope)
        return result
    except (ValueError, TypeError):
        logger.error("Invalid scoped API key configuration; scoped keys rejected.")
        return {}


def resolve_scoped_key(presented: str | None) -> TenantContext | None:
    if not presented:
        return None
    digest = hashlib.sha256(presented.encode("utf-8")).hexdigest()
    match = None
    for expected, scope in get_scoped_api_keys().items():
        if hmac.compare_digest(digest, expected):
            match = scope
    return match


def is_api_key_auth_enabled() -> bool:
    """Return True when one or more valid API keys are configured."""
    return bool(os.getenv(SCOPED_API_KEYS_ENV, '').strip() or (not is_cloud_mode() and get_configured_api_keys()))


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
    allowed_keys = () if is_cloud_mode() else get_configured_api_keys()
    presented_key = extract_api_key(request)
    request.state.api_key_tenant = None
    scoped = resolve_scoped_key(presented_key)
    if scoped is not None:
        request.state.api_key_tenant = scoped
        request.state.session_user = None
        request.state._session_checked = True
        return "scoped-api-key"
    if allowed_keys and presented_key and is_valid_api_key(presented_key, allowed_keys):
        request.state.session_user = None
        request.state._session_checked = True
        return presented_key

    session_user = resolve_session_user_from_request(request)
    request.state.session_user = session_user
    request.state._session_checked = True
    if session_user is not None:
        return f"session:{session_user.id}"

    if allowed_keys or is_api_key_auth_enabled() or is_auth_required():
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
