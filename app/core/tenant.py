from __future__ import annotations

import re
from typing import Any
from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, field_validator

DEFAULT_ORG_ID = "org_default"
DEFAULT_WORKSPACE_ID = "ws_default"
DEFAULT_ACTOR = "local_dev"

ORG_HEADER = "X-BaseLineX-Org-Id"
WORKSPACE_HEADER = "X-BaseLineX-Workspace-Id"
ACTOR_HEADER = "X-BaseLineX-Actor"

_TENANT_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_ACTOR_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@:-]{0,127}$")


def validate_tenant_identifier(value: str, field_name: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} must not be empty.")
    if ".." in cleaned or not _TENANT_SLUG_RE.match(cleaned):
        raise ValueError(
            f"Invalid {field_name}: '{cleaned}'. Must match ^[A-Za-z0-9][A-Za-z0-9._-]{{0,63}}$ without '..'."
        )
    return cleaned


def validate_actor(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("actor must not be empty.")
    if ".." in cleaned or not _ACTOR_RE.match(cleaned):
        raise ValueError(
            f"Invalid actor: '{cleaned}'. Must match ^[A-Za-z0-9][A-Za-z0-9._@:-]{{0,127}}$ without '..'."
        )
    return cleaned


class TenantContext(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    org_id: str = DEFAULT_ORG_ID
    workspace_id: str = DEFAULT_WORKSPACE_ID
    actor: str = DEFAULT_ACTOR

    @field_validator("org_id")
    @classmethod
    def _check_org_id(cls, value: str) -> str:
        return validate_tenant_identifier(value, "org_id")

    @field_validator("workspace_id")
    @classmethod
    def _check_workspace_id(cls, value: str) -> str:
        return validate_tenant_identifier(value, "workspace_id")

    @field_validator("actor")
    @classmethod
    def _check_actor(cls, value: str) -> str:
        return validate_actor(value)


def resolve_tenant_context(
    *,
    org_id: str | None = None,
    workspace_id: str | None = None,
    actor: str | None = None,
) -> TenantContext:
    """Resolve optional tenant values to a validated TenantContext with safe defaults."""
    resolved_org = org_id.strip() if isinstance(org_id, str) and org_id.strip() else DEFAULT_ORG_ID
    resolved_ws = (
        workspace_id.strip()
        if isinstance(workspace_id, str) and workspace_id.strip()
        else DEFAULT_WORKSPACE_ID
    )
    resolved_actor = actor.strip() if isinstance(actor, str) and actor.strip() else DEFAULT_ACTOR
    return TenantContext(
        org_id=resolved_org,
        workspace_id=resolved_ws,
        actor=resolved_actor,
    )


def _get_verified_session_user(request: Request) -> Any:
    """Return verified AuthUser bound by auth dependency or request session credentials."""
    from app.services.auth_service import (
        get_request_session,
        is_email_authorized,
        is_login_gate_enabled,
    )

    if getattr(request.state, "_session_checked", False):
        user = getattr(request.state, "session_user", None)
        if user is None:
            return None
        if not is_email_authorized(user.email):
            return None
        if is_login_gate_enabled() and not getattr(request.state, "session_login_verified", False):
            return None
        return user

    active = get_request_session(request)
    if active is None:
        return None
    if not is_email_authorized(active.user.email):
        return None
    if is_login_gate_enabled() and not active.login_verified:
        return None
    return active.user


def _get_verified_api_key_tenant(request: Request) -> Any:
    """Return TenantApiKeyRecord bound by auth dependency or direct blx_live_ request header."""
    if getattr(request.state, "_session_checked", False):
        return getattr(request.state, "api_key_tenant", None)

    from app.services.auth_service import API_KEY_PREFIX, resolve_tenant_api_key

    auth_header = (request.headers.get("Authorization") or "").strip()
    presented: str | None = None
    if auth_header:
        parts = auth_header.split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            presented = parts[1].strip() or None
    if not presented:
        presented = (request.headers.get("X-API-Key") or "").strip() or None
    if not presented or not presented.startswith(API_KEY_PREFIX):
        return None
    return resolve_tenant_api_key(presented)


def get_tenant_context(request: Request) -> TenantContext:
    """FastAPI dependency resolving TenantContext from session user, blx_live_ key, or headers."""
    session_user = _get_verified_session_user(request)
    if session_user is not None:
        try:
            return resolve_tenant_context(
                org_id=session_user.org_id,
                workspace_id=session_user.workspace_id,
                actor=session_user.email,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    api_key_tenant = _get_verified_api_key_tenant(request)
    if isinstance(api_key_tenant, TenantContext):
        return api_key_tenant
    if api_key_tenant is not None:
        try:
            return resolve_tenant_context(
                org_id=api_key_tenant.org_id,
                workspace_id=api_key_tenant.workspace_id,
                actor=f"api_key:{api_key_tenant.id}",
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        return resolve_tenant_context(
            org_id=request.headers.get(ORG_HEADER),
            workspace_id=request.headers.get(WORKSPACE_HEADER),
            actor=request.headers.get(ACTOR_HEADER),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def resolve_audit_scope(
    request: Request,
    query_org_id: str | None = None,
    query_workspace_id: str | None = None,
) -> tuple[str | None, str | None]:
    """Resolve effective (org_id, workspace_id) audit filters from session, blx_live_ key, or query/headers."""
    session_user = _get_verified_session_user(request)
    if session_user is not None:
        return session_user.org_id, session_user.workspace_id
    api_key_tenant = _get_verified_api_key_tenant(request)
    if api_key_tenant is not None:
        return api_key_tenant.org_id, api_key_tenant.workspace_id

    header_tenant = get_tenant_context(request)
    raw_hdr_org = (request.headers.get(ORG_HEADER) or "").strip()
    raw_hdr_ws = (request.headers.get(WORKSPACE_HEADER) or "").strip()

    try:
        q_org = (
            validate_tenant_identifier(query_org_id, "org_id")
            if isinstance(query_org_id, str) and query_org_id.strip()
            else None
        )
        q_ws = (
            validate_tenant_identifier(query_workspace_id, "workspace_id")
            if isinstance(query_workspace_id, str) and query_workspace_id.strip()
            else None
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if q_org is not None:
        # If an explicit org_id query filter is requested without a workspace filter/header,
        # list across all workspaces inside that org rather than pinning to ws_default.
        effective_ws = q_ws if q_ws is not None else (header_tenant.workspace_id if raw_hdr_ws else None)
        return q_org, effective_ws

    if q_ws is not None:
        effective_org = header_tenant.org_id if raw_hdr_org else DEFAULT_ORG_ID
        return effective_org, q_ws

    if raw_hdr_org or raw_hdr_ws:
        return header_tenant.org_id, header_tenant.workspace_id

    return DEFAULT_ORG_ID, DEFAULT_WORKSPACE_ID


def tenant_gcs_prefix(org_id: str, workspace_id: str) -> str:
    """Keep legacy prefix for default single-tenant mode while isolating multi-tenant artifacts."""
    if org_id == DEFAULT_ORG_ID and workspace_id == DEFAULT_WORKSPACE_ID:
        return "modernization-diffs"
    return f"tenants/{org_id}/{workspace_id}/modernization-diffs"


def tenant_metadata_dict(tenant: TenantContext | Any) -> dict[str, str]:
    if isinstance(tenant, TenantContext):
        return {
            "org_id": tenant.org_id,
            "workspace_id": tenant.workspace_id,
            "actor": tenant.actor,
        }
    return {
        "org_id": DEFAULT_ORG_ID,
        "workspace_id": DEFAULT_WORKSPACE_ID,
        "actor": DEFAULT_ACTOR,
    }
