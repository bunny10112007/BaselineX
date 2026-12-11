from __future__ import annotations

import hmac
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict

from app.core import is_cloud_mode
from app.core.auth import AUTH_ERROR_DETAIL, require_api_key
from app.core.tenant import TenantContext, get_tenant_context
from app.services.auth_service import (
    EmailAlreadyExistsError,
    InvalidCredentialsError,
    NotAuthorizedError,
    SESSION_COOKIE_NAME,
    authenticate_user,
    create_session,
    create_tenant_api_key,
    extract_session_token_candidates,
    get_request_session,
    get_session_ttl_hours,
    is_auth_required,
    is_email_authorized,
    is_login_gate_enabled,
    is_signup_allowed,
    list_tenant_api_keys,
    register_user,
    revoke_session_token,
    revoke_tenant_api_key,
    verify_active_session_login,
)
from app.services.oauth_service import (
    OAUTH_STATE_COOKIE_NAME,
    OAUTH_STATE_TTL_SECONDS,
    OAuthCallbackError,
    build_oauth_authorize_url,
    build_oauth_redirect_uri,
    exchange_oauth_code_for_profile,
    generate_oauth_state,
    get_configured_oauth_providers,
    get_oauth_provider_config,
    link_or_provision_oauth_user,
    validate_oauth_provider,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])


class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str
    password: str
    full_name: str
    org_name: str | None = None
    workspace_name: str | None = None


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str
    password: str


class VerifyLoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    password: str | None = None
    email: str | None = None
    confirm: bool = False


class CreateApiKeyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str


def _require_api_key_manager_context(request: Request) -> TenantContext:
    """Require a verified user session or valid API key and return its locked TenantContext."""
    identity = require_api_key(request)
    if identity is None:
        raise HTTPException(
            status_code=401,
            detail=AUTH_ERROR_DETAIL,
            headers={"WWW-Authenticate": "Bearer"},
        )
    return get_tenant_context(request)


def _set_session_cookie(response: Response, raw_token: str) -> None:
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=raw_token,
        httponly=True,
        samesite="lax",
        secure=is_cloud_mode(),
        max_age=get_session_ttl_hours() * 3600,
        path="/",
    )


def _clear_session_cookie(response: Response) -> None:
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="lax",
        secure=is_cloud_mode(),
    )


@router.post("/register", status_code=201)
def register(payload: RegisterRequest, response: Response) -> dict[str, Any]:
    """Create a user account and tenant workspace, issuing an HttpOnly session cookie."""
    if not is_signup_allowed():
        raise HTTPException(
            status_code=403,
            detail="Self-serve account registration is disabled.",
        )
    try:
        user, raw_token, expires_at = register_user(
            email=payload.email,
            password=payload.password,
            full_name=payload.full_name,
            org_name=payload.org_name,
            workspace_name=payload.workspace_name,
        )
    except EmailAlreadyExistsError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except NotAuthorizedError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    _set_session_cookie(response, raw_token)
    return {
        "user": user.to_dict(),
        "expires_at": expires_at,
        "login_verified": False,
        "login_gate_enabled": is_login_gate_enabled(),
    }


@router.post("/login")
def login(payload: LoginRequest, response: Response) -> dict[str, Any]:
    """Verify email/password credentials and issue a new verified session."""
    try:
        result = authenticate_user(email=payload.email, password=payload.password)
    except NotAuthorizedError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if result is None:
        raise HTTPException(status_code=401, detail="Invalid email or password.")
    user, raw_token, expires_at = result
    _set_session_cookie(response, raw_token)
    return {
        "user": user.to_dict(),
        "expires_at": expires_at,
        "login_verified": True,
        "login_gate_enabled": is_login_gate_enabled(),
    }


@router.post("/verify-login")
def verify_login(
    payload: VerifyLoginRequest,
    request: Request,
    response: Response,
) -> dict[str, Any]:
    """Explicit step-up confirmation or credential verification for active sessions."""
    active_session = get_request_session(request)
    if active_session is not None:
        try:
            verified = verify_active_session_login(
                token=active_session.token,
                password=payload.password,
                email=payload.email,
                confirm=payload.confirm,
            )
        except InvalidCredentialsError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        except NotAuthorizedError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {
            "authenticated": True,
            "login_gate_enabled": is_login_gate_enabled(),
            "login_verified": True,
            "user": verified.user.to_dict(),
        }

    # No active session yet: require explicit email + password sign-in
    if payload.email and payload.password:
        try:
            result = authenticate_user(email=payload.email, password=payload.password)
        except NotAuthorizedError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        if result is None:
            raise HTTPException(status_code=401, detail="Invalid email or password.")
        user, raw_token, expires_at = result
        _set_session_cookie(response, raw_token)
        return {
            "authenticated": True,
            "login_gate_enabled": is_login_gate_enabled(),
            "login_verified": True,
            "user": user.to_dict(),
            "expires_at": expires_at,
        }

    raise HTTPException(status_code=401, detail="Authentication required.")


@router.post("/logout")
def logout(request: Request, response: Response) -> dict[str, Any]:
    """Revoke any presented session token and clear the session cookie."""
    for candidate in extract_session_token_candidates(request):
        revoke_session_token(candidate)
    _clear_session_cookie(response)
    return {"status": "ok", "logged_out": True}


@router.get("/me")
def get_me(request: Request) -> dict[str, Any]:
    """Return current session authentication & login-gate state cleanly."""
    active_session = get_request_session(request)
    login_gate = is_login_gate_enabled()
    if active_session is not None and not is_email_authorized(active_session.user.email):
        return {
            "authenticated": False,
            "auth_required": is_auth_required(),
            "login_gate_enabled": login_gate,
            "login_verified": False,
            "allow_signup": is_signup_allowed(),
            "oauth_providers": get_configured_oauth_providers(),
            "user": None,
        }
    return {
        "authenticated": active_session is not None,
        "auth_required": is_auth_required(),
        "login_gate_enabled": login_gate,
        "login_verified": bool(active_session.login_verified) if active_session is not None else False,
        "allow_signup": is_signup_allowed(),
        "oauth_providers": get_configured_oauth_providers(),
        "user": active_session.user.to_dict() if active_session is not None else None,
    }


@router.get("/api-keys")
def list_api_keys(
    tenant: TenantContext = Depends(_require_api_key_manager_context),
) -> dict[str, Any]:
    """List non-secret metadata for API keys belonging to the caller's tenant."""
    records = list_tenant_api_keys(org_id=tenant.org_id, workspace_id=tenant.workspace_id)
    return {
        "org_id": tenant.org_id,
        "workspace_id": tenant.workspace_id,
        "api_keys": [rec.to_dict() for rec in records],
    }


@router.post("/api-keys", status_code=201)
def create_api_key(
    payload: CreateApiKeyRequest,
    tenant: TenantContext = Depends(_require_api_key_manager_context),
) -> dict[str, Any]:
    """Generate a tenant-scoped blx_live_ API key and return the raw secret once."""
    try:
        record, raw_key = create_tenant_api_key(
            label=payload.label,
            org_id=tenant.org_id,
            workspace_id=tenant.workspace_id,
            created_by=tenant.actor,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "api_key": record.to_dict(),
        "raw_key": raw_key,
    }


@router.delete("/api-keys/{key_id}")
def revoke_api_key(
    key_id: str,
    tenant: TenantContext = Depends(_require_api_key_manager_context),
) -> dict[str, Any]:
    """Revoke a tenant-scoped API key owned by the caller's org/workspace."""
    revoked = revoke_tenant_api_key(
        key_id=key_id,
        org_id=tenant.org_id,
        workspace_id=tenant.workspace_id,
    )
    if not revoked:
        raise HTTPException(
            status_code=404,
            detail="API key not found for this workspace or already revoked.",
        )
    return {"status": "ok", "revoked": True, "id": key_id}


def _set_oauth_state_cookie(response: Response, state: str) -> None:
    response.set_cookie(
        key=OAUTH_STATE_COOKIE_NAME,
        value=state,
        httponly=True,
        samesite="lax",
        secure=is_cloud_mode(),
        max_age=OAUTH_STATE_TTL_SECONDS,
        path="/",
    )


def _clear_oauth_state_cookie(response: Response) -> None:
    response.delete_cookie(
        key=OAUTH_STATE_COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="lax",
        secure=is_cloud_mode(),
    )


def _oauth_error_response(request: Request, code: str, detail: str) -> Response:
    accept = (request.headers.get("Accept") or "").lower()
    if "application/json" in accept:
        status_code = 403 if code == "not_authorized" else 400
        resp: Response = JSONResponse(
            status_code=status_code,
            content={"detail": detail, "auth_error": code},
        )
    else:
        resp = RedirectResponse(url=f"/?auth_error={code}", status_code=302)
    _clear_oauth_state_cookie(resp)
    return resp


@router.get("/oauth/{provider}/start")
def oauth_start(provider: str, request: Request) -> Response:
    """Initiate OAuth2 Authorization Code redirect for Google or GitHub."""
    try:
        clean_provider = validate_oauth_provider(provider)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    config = get_oauth_provider_config(clean_provider)
    if config is None:
        raise HTTPException(
            status_code=503,
            detail=f"OAuth provider '{clean_provider}' is not configured on this server.",
        )

    try:
        redirect_uri = build_oauth_redirect_uri(request, clean_provider)
    except ValueError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    state = generate_oauth_state()
    authorize_url = build_oauth_authorize_url(
        provider=clean_provider,
        config=config,
        redirect_uri=redirect_uri,
        state=state,
    )
    redirect_resp = RedirectResponse(url=authorize_url, status_code=302)
    _set_oauth_state_cookie(redirect_resp, state)
    return redirect_resp


@router.get("/oauth/{provider}/callback")
def oauth_callback(
    provider: str,
    request: Request,
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
) -> Response:
    """Handle OAuth2 callback, verify CSRF state, link/provision user, and set session."""
    try:
        clean_provider = validate_oauth_provider(provider)
    except ValueError as exc:
        return _oauth_error_response(request, "unsupported_provider", str(exc))

    if error and error.strip():
        return _oauth_error_response(
            request,
            "oauth_denied",
            "Authentication was canceled or denied by the OAuth provider.",
        )

    cookie_state = (request.cookies.get(OAUTH_STATE_COOKIE_NAME) or "").strip()
    query_state = (state or "").strip()
    if not cookie_state or not query_state or not hmac.compare_digest(cookie_state, query_state):
        return _oauth_error_response(
            request,
            "invalid_state",
            "OAuth state check failed or expired. Please try signing in again.",
        )

    clean_code = (code or "").strip()
    if not clean_code:
        return _oauth_error_response(
            request,
            "missing_code",
            "OAuth callback did not include an authorization code.",
        )

    config = get_oauth_provider_config(clean_provider)
    if config is None:
        return _oauth_error_response(
            request,
            "provider_not_configured",
            f"OAuth provider '{clean_provider}' is not configured on this server.",
        )

    try:
        redirect_uri = build_oauth_redirect_uri(request, clean_provider)
    except ValueError:
        return _oauth_error_response(
            request,
            "invalid_redirect",
            "Invalid server public base URL configuration.",
        )

    transport = getattr(request.app.state, "oauth_http_transport", None)
    try:
        profile = exchange_oauth_code_for_profile(
            provider=clean_provider,
            config=config,
            code=clean_code,
            redirect_uri=redirect_uri,
            transport=transport,
        )
        user = link_or_provision_oauth_user(profile)
    except OAuthCallbackError as exc:
        return _oauth_error_response(request, exc.code, exc.detail)

    raw_token, _expires_at = create_session(
        user,
        login_verified=False,
        identity_verified=True,
    )
    redirect_resp = RedirectResponse(url="/", status_code=302)
    _clear_oauth_state_cookie(redirect_resp)
    _set_session_cookie(redirect_resp, raw_token)
    return redirect_resp
