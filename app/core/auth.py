import hmac
import hashlib
import json
import logging
import os
import re
from fastapi import Depends, HTTPException, Request

from app.core import is_cloud_mode
from app.core.tenant import TenantContext, get_tenant_context
from app.cloud.gcp_sync import _get_audit_db_path, _sqlite_session
from app.services.auth_service import (
    API_KEY_PREFIX,
    is_auth_required,
    is_email_authorized,
    is_login_gate_enabled,
    resolve_session_from_request,
    resolve_tenant_api_key,
)

API_KEYS_ENV_VAR = "BASELINEX_API_KEYS"
SCOPED_API_KEYS_ENV = "BASELINEX_SCOPED_API_KEYS"
logger = logging.getLogger(__name__)
AUTH_ERROR_DETAIL = "Invalid or missing API key"
LOGIN_VERIFICATION_REQUIRED_DETAIL = "Login verification required before accessing workspace endpoints."
ALLOWLIST_DENIED_DETAIL = "Account is not authorized by workspace allowlist policy."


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
    """Return True when API key auth, mandatory session login, or login gate is active."""
    return is_api_key_auth_enabled() or is_auth_required() or is_login_gate_enabled()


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
    """Enforce API key or verified user session when auth/login gate is enabled."""
    allowed_keys = () if is_cloud_mode() else get_configured_api_keys()
    presented_key = extract_api_key(request)
    request.state.api_key_tenant = None
    scoped = resolve_scoped_key(presented_key)
    if scoped is None and presented_key and presented_key.startswith("blx_live_"):
        digest = hashlib.sha256(presented_key.encode("utf-8")).hexdigest()
        with _sqlite_session(_get_audit_db_path()) as conn:
            row = conn.execute(
                "SELECT id, org_id, workspace_id FROM api_keys WHERE key_hash = ? AND revoked = 0",
                (digest,),
            ).fetchone()
        if row is None:
            raise HTTPException(status_code=401, detail=AUTH_ERROR_DETAIL,
                                headers={"WWW-Authenticate": "Bearer"})
        scoped = TenantContext(org_id=row["org_id"], workspace_id=row["workspace_id"],
                               actor=f"api_key:{row['id']}")
    if scoped is not None:
        request.state.api_key_tenant = scoped
        request.state.session_user = None
        request.state._session_checked = True
        return "scoped-api-key"
    if allowed_keys and presented_key and is_valid_api_key(presented_key, allowed_keys):
        request.state.session_user = None
        request.state.session_token = None
        request.state.api_key_tenant = None
        request.state.session_login_verified = True
        request.state._session_checked = True
        return presented_key

    if presented_key and presented_key.startswith(API_KEY_PREFIX):
        tenant_key = resolve_tenant_api_key(presented_key)
        if tenant_key is not None:
            request.state.session_user = None
            request.state.session_token = None
            request.state.api_key_tenant = tenant_key
            request.state.session_login_verified = True
            request.state._session_checked = True
            return f"api_key:{tenant_key.id}"
        raise HTTPException(
            status_code=401,
            detail=AUTH_ERROR_DETAIL,
            headers={"WWW-Authenticate": "Bearer"},
        )

    active_session = resolve_session_from_request(request)
    request.state.session_user = active_session.user if active_session is not None else None
    request.state.session_token = active_session.token if active_session is not None else None
    request.state.api_key_tenant = None
    request.state.session_login_verified = (
        active_session.login_verified if active_session is not None else False
    )
    request.state._session_checked = True

    if active_session is not None:
        if not is_email_authorized(active_session.user.email):
            raise HTTPException(status_code=403, detail=ALLOWLIST_DENIED_DETAIL)
        if is_login_gate_enabled() and not active_session.login_verified:
            raise HTTPException(
                status_code=403,
                detail=LOGIN_VERIFICATION_REQUIRED_DETAIL,
            )
        return f"session:{active_session.user.id}"

    if is_auth_gate_enabled():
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
