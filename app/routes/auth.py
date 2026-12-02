from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict

from app.core import is_cloud_mode
from app.services.auth_service import (
    EmailAlreadyExistsError,
    SESSION_COOKIE_NAME,
    authenticate_user,
    extract_session_token_candidates,
    get_request_session_user,
    get_session_ttl_hours,
    is_auth_required,
    is_signup_allowed,
    register_user,
    revoke_session_token,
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
    """Create a user account and tenant workspace, issuing a session cookie & token."""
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
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    _set_session_cookie(response, raw_token)
    return {
        "user": user.to_dict(),
        "session_token": raw_token,
        "expires_at": expires_at,
    }


@router.post("/login")
def login(payload: LoginRequest, response: Response) -> dict[str, Any]:
    """Verify email/password credentials and issue a new session."""
    result = authenticate_user(email=payload.email, password=payload.password)
    if result is None:
        raise HTTPException(status_code=401, detail="Invalid email or password.")
    user, raw_token, expires_at = result
    _set_session_cookie(response, raw_token)
    return {
        "user": user.to_dict(),
        "session_token": raw_token,
        "expires_at": expires_at,
    }


@router.post("/logout")
def logout(request: Request, response: Response) -> dict[str, Any]:
    """Revoke any presented session token and clear the session cookie."""
    for candidate in extract_session_token_candidates(request):
        revoke_session_token(candidate)
    _clear_session_cookie(response)
    return {"status": "ok", "logged_out": True}


@router.get("/me")
def get_me(request: Request) -> dict[str, Any]:
    """Return current session authentication state without throwing on anonymous access."""
    session_user = get_request_session_user(request)
    return {
        "authenticated": session_user is not None,
        "auth_required": is_auth_required(),
        "allow_signup": is_signup_allowed(),
        "user": session_user.to_dict() if session_user is not None else None,
    }
