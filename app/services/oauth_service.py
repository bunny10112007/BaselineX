from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlencode

import httpx
from fastapi import Request

from app.core.db import _get_audit_db_path, database_session
from app.services.auth_service import (
    AuthUser,
    derive_signup_tenant_ids,
    is_email_authorized,
    is_github_login_authorized,
    is_signup_allowed,
    normalize_email,
)

OAUTH_STATE_COOKIE_NAME = "baselinex_oauth_state"
OAUTH_STATE_TTL_SECONDS = 600
SUPPORTED_OAUTH_PROVIDERS = frozenset({"google", "github"})

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"

GITHUB_AUTH_URL = "https://github.com/login/oauth/authorize"
GITHUB_TOKEN_URL = "https://github.com/login/oauth/access_token"
GITHUB_USER_URL = "https://api.github.com/user"
GITHUB_EMAILS_URL = "https://api.github.com/user/emails"

_USER_PUBLIC_COLUMNS = "u.id, u.email, u.full_name, u.org_id, u.workspace_id, u.role, u.created_at"


class OAuthCallbackError(Exception):
    """Structured non-leaking OAuth2 callback error with a safe URL query error code."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class OAuthProviderConfig:
    provider: str
    client_id: str
    client_secret: str


@dataclass(frozen=True)
class OAuthProfile:
    provider: str
    provider_subject: str
    email: str
    full_name: str
    github_login: str | None = None


def _env_pair(id_var: str, secret_var: str) -> tuple[str, str]:
    return (os.getenv(id_var) or "").strip(), (os.getenv(secret_var) or "").strip()


def get_oauth_provider_config(provider: str) -> OAuthProviderConfig | None:
    """Return configured client credentials for 'google' or 'github', or None if unset."""
    normalized = provider.strip().lower()
    if normalized == "google":
        cid, csec = _env_pair("BASELINEX_GOOGLE_CLIENT_ID", "BASELINEX_GOOGLE_CLIENT_SECRET")
    elif normalized == "github":
        cid, csec = _env_pair(
            "BASELINEX_GITHUB_OAUTH_CLIENT_ID",
            "BASELINEX_GITHUB_OAUTH_CLIENT_SECRET",
        )
    else:
        return None
    if not cid or not csec:
        return None
    return OAuthProviderConfig(provider=normalized, client_id=cid, client_secret=csec)


def get_configured_oauth_providers() -> dict[str, bool]:
    """Return provider availability map without exposing credentials."""
    return {
        "google": get_oauth_provider_config("google") is not None,
        "github": get_oauth_provider_config("github") is not None,
    }


def validate_oauth_provider(provider: str) -> str:
    cleaned = provider.strip().lower()
    if cleaned not in SUPPORTED_OAUTH_PROVIDERS:
        raise ValueError(f"Unsupported OAuth provider: '{provider}'.")
    return cleaned


def build_oauth_redirect_uri(request: Request, provider: str) -> str:
    """Resolve public OAuth callback URL from BASELINEX_PUBLIC_BASE_URL or request.base_url."""
    raw_base = (os.getenv("BASELINEX_PUBLIC_BASE_URL") or "").strip().rstrip("/")
    if raw_base:
        lower = raw_base.lower()
        if not (lower.startswith("http://") or lower.startswith("https://")):
            raise ValueError("BASELINEX_PUBLIC_BASE_URL must start with http:// or https://")
        base_url = raw_base
    else:
        base_url = str(request.base_url).rstrip("/")
    return f"{base_url}/api/auth/oauth/{provider}/callback"


def generate_oauth_state() -> str:
    """Generate a high-entropy CSRF state token."""
    return secrets.token_urlsafe(24)


def build_oauth_authorize_url(
    *,
    provider: str,
    config: OAuthProviderConfig,
    redirect_uri: str,
    state: str,
) -> str:
    """Build the provider authorization redirect URL with minimal required scopes."""
    if provider == "google":
        params = urlencode(
            {
                "client_id": config.client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": "openid email profile",
                "state": state,
                "access_type": "online",
                "prompt": "select_account",
            }
        )
        return f"{GOOGLE_AUTH_URL}?{params}"

    if provider == "github":
        params = urlencode(
            {
                "client_id": config.client_id,
                "redirect_uri": redirect_uri,
                "scope": "read:user user:email",
                "state": state,
            }
        )
        return f"{GITHUB_AUTH_URL}?{params}"

    raise ValueError(f"Unsupported OAuth provider: '{provider}'.")


def _build_httpx_client(transport: httpx.BaseTransport | None = None) -> httpx.Client:
    kwargs: dict[str, Any] = {"timeout": 10.0}
    if transport is not None:
        kwargs["transport"] = transport
    return httpx.Client(**kwargs)


def _fetch_google_profile(
    client: httpx.Client,
    *,
    config: OAuthProviderConfig,
    code: str,
    redirect_uri: str,
) -> OAuthProfile:
    try:
        token_resp = client.post(
            GOOGLE_TOKEN_URL,
            data={
                "code": code,
                "client_id": config.client_id,
                "client_secret": config.client_secret,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            },
            headers={"Accept": "application/json"},
        )
    except httpx.HTTPError as exc:
        raise OAuthCallbackError(
            "token_exchange_failed",
            "Unable to contact Google token endpoint.",
        ) from exc

    if token_resp.status_code != 200:
        raise OAuthCallbackError(
            "token_exchange_failed",
            "Google authorization code exchange was rejected.",
        )

    try:
        token_data = token_resp.json()
    except ValueError as exc:
        raise OAuthCallbackError(
            "token_exchange_failed",
            "Google token endpoint returned invalid JSON.",
        ) from exc

    access_token = str(token_data.get("access_token") or "").strip()
    if not access_token:
        raise OAuthCallbackError(
            "token_exchange_failed",
            "Google token response omitted access_token.",
        )

    try:
        info_resp = client.get(
            GOOGLE_USERINFO_URL,
            headers={"Authorization": f"Bearer {access_token}"},
        )
    except httpx.HTTPError as exc:
        raise OAuthCallbackError(
            "profile_fetch_failed",
            "Unable to fetch Google OpenID profile.",
        ) from exc

    if info_resp.status_code != 200:
        raise OAuthCallbackError(
            "profile_fetch_failed",
            "Google userinfo request failed.",
        )

    try:
        info = info_resp.json()
    except ValueError as exc:
        raise OAuthCallbackError(
            "profile_fetch_failed",
            "Google userinfo endpoint returned invalid JSON.",
        ) from exc

    if info.get("email_verified") is not True:
        raise OAuthCallbackError(
            "unverified_email",
            "Google account must have a verified email address.",
        )

    subject = str(info.get("sub") or "").strip()
    raw_email = str(info.get("email") or "").strip()
    if not subject or not raw_email:
        raise OAuthCallbackError(
            "profile_fetch_failed",
            "Google profile did not include required subject or email.",
        )

    try:
        email = normalize_email(raw_email)
    except ValueError as exc:
        raise OAuthCallbackError("profile_fetch_failed", "Google returned an invalid email.") from exc

    full_name = str(info.get("name") or "").strip() or email.split("@", 1)[0]
    return OAuthProfile(
        provider="google",
        provider_subject=subject,
        email=email,
        full_name=full_name[:120],
    )


def _select_github_verified_email(emails_payload: Any, fallback_email: str = "") -> str | None:
    verified_entries: list[dict[str, Any]] = []
    if isinstance(emails_payload, list):
        for entry in emails_payload:
            if isinstance(entry, dict) and entry.get("verified") is True:
                verified_entries.append(entry)

    # 1. Primary + verified
    for entry in verified_entries:
        if entry.get("primary") is True and isinstance(entry.get("email"), str):
            return entry["email"]
    # 2. Any verified non-noreply email
    for entry in verified_entries:
        email_val = entry.get("email")
        if isinstance(email_val, str) and not email_val.lower().endswith("@users.noreply.github.com"):
            return email_val
    # 3. Any verified email
    for entry in verified_entries:
        email_val = entry.get("email")
        if isinstance(email_val, str):
            return email_val
    return None


def _fetch_github_profile(
    client: httpx.Client,
    *,
    config: OAuthProviderConfig,
    code: str,
    redirect_uri: str,
) -> OAuthProfile:
    try:
        token_resp = client.post(
            GITHUB_TOKEN_URL,
            data={
                "client_id": config.client_id,
                "client_secret": config.client_secret,
                "code": code,
                "redirect_uri": redirect_uri,
            },
            headers={"Accept": "application/json"},
        )
    except httpx.HTTPError as exc:
        raise OAuthCallbackError(
            "token_exchange_failed",
            "Unable to contact GitHub token endpoint.",
        ) from exc

    if token_resp.status_code != 200:
        raise OAuthCallbackError(
            "token_exchange_failed",
            "GitHub authorization code exchange was rejected.",
        )

    try:
        token_data = token_resp.json()
    except ValueError as exc:
        raise OAuthCallbackError(
            "token_exchange_failed",
            "GitHub token endpoint returned invalid JSON.",
        ) from exc

    access_token = str(token_data.get("access_token") or "").strip()
    if not access_token or token_data.get("error"):
        raise OAuthCallbackError(
            "token_exchange_failed",
            "GitHub token response did not return a valid access token.",
        )

    api_headers = {
        "Authorization": f"Bearer {access_token}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "BaseLineX-OAuth",
    }
    try:
        user_resp = client.get(GITHUB_USER_URL, headers=api_headers)
        emails_resp = client.get(GITHUB_EMAILS_URL, headers=api_headers)
    except httpx.HTTPError as exc:
        raise OAuthCallbackError(
            "profile_fetch_failed",
            "Unable to fetch GitHub user profile.",
        ) from exc

    if user_resp.status_code != 200:
        raise OAuthCallbackError(
            "profile_fetch_failed",
            "GitHub user profile request failed.",
        )

    try:
        user_json = user_resp.json()
    except ValueError as exc:
        raise OAuthCallbackError(
            "profile_fetch_failed",
            "GitHub user endpoint returned invalid JSON.",
        ) from exc

    subject = str(user_json.get("id") or "").strip()
    if not subject:
        raise OAuthCallbackError(
            "profile_fetch_failed",
            "GitHub profile did not include user id.",
        )

    emails_payload: Any = []
    if emails_resp.status_code == 200:
        try:
            emails_payload = emails_resp.json()
        except ValueError:
            emails_payload = []
    else:
        raise OAuthCallbackError(
            "profile_fetch_failed",
            "GitHub verified email lookup failed.",
        )

    selected_email = _select_github_verified_email(emails_payload)
    if not selected_email:
        raise OAuthCallbackError(
            "unverified_email",
            "GitHub account must have a verified email address.",
        )

    try:
        email = normalize_email(selected_email)
    except ValueError as exc:
        raise OAuthCallbackError("profile_fetch_failed", "GitHub returned an invalid email.") from exc

    github_login = str(user_json.get("login") or "").strip() or None
    full_name = (
        str(user_json.get("name") or "").strip()
        or (github_login or "")
        or email.split("@", 1)[0]
    )
    return OAuthProfile(
        provider="github",
        provider_subject=subject,
        email=email,
        full_name=full_name[:120],
        github_login=github_login,
    )


def exchange_oauth_code_for_profile(
    *,
    provider: str,
    config: OAuthProviderConfig,
    code: str,
    redirect_uri: str,
    transport: httpx.BaseTransport | None = None,
) -> OAuthProfile:
    """Exchange an OAuth2 authorization code and fetch the verified user profile."""
    with _build_httpx_client(transport) as client:
        if provider == "google":
            return _fetch_google_profile(
                client,
                config=config,
                code=code,
                redirect_uri=redirect_uri,
            )
        if provider == "github":
            return _fetch_github_profile(
                client,
                config=config,
                code=code,
                redirect_uri=redirect_uri,
            )
    raise OAuthCallbackError("unsupported_provider", f"Unsupported OAuth provider '{provider}'.")


def _row_to_user(row: Any) -> AuthUser:
    return AuthUser(
        id=str(row["id"]),
        email=str(row["email"]),
        full_name=str(row["full_name"]),
        org_id=str(row["org_id"]),
        workspace_id=str(row["workspace_id"]),
        role=str(row["role"]),
        created_at=str(row["created_at"]),
    )


def enforce_oauth_allowlists(profile: OAuthProfile) -> None:
    """Validate OAuth identity email, domain, and GitHub handle against allowlists."""
    if not is_email_authorized(profile.email):
        raise OAuthCallbackError(
            "not_authorized",
            "Your email or domain is not authorized to access this workspace.",
        )
    if profile.provider == "github" and not is_github_login_authorized(profile.github_login):
        raise OAuthCallbackError(
            "not_authorized",
            "Your GitHub username is not authorized to access this workspace.",
        )


def link_or_provision_oauth_user(profile: OAuthProfile) -> AuthUser:
    """Enforce allowlists, then link an existing user or provision a new workspace user."""
    enforce_oauth_allowlists(profile)
    now_iso = datetime.now(timezone.utc).isoformat()
    db_path = _get_audit_db_path()
    with database_session(db_path) as conn:
        # 1. Existing provider identity link
        linked_row = conn.execute(
            f"""
            SELECT {_USER_PUBLIC_COLUMNS}
            FROM user_oauth_identities AS oid
            JOIN users AS u ON u.id = oid.user_id
            WHERE oid.provider = ? AND oid.provider_subject = ?
            LIMIT 1
            """,
            (profile.provider, profile.provider_subject),
        ).fetchone()
        if linked_row is not None:
            if not is_email_authorized(str(linked_row["email"])):
                raise OAuthCallbackError("not_authorized", "Account is not authorized for this workspace.")
            return _row_to_user(linked_row)

        # 2. Existing user account matching verified email -> link identity automatically
        existing_row = conn.execute(
            f"""
            SELECT {_USER_PUBLIC_COLUMNS}
            FROM users AS u
            WHERE u.email = ?
            LIMIT 1
            """,
            (profile.email,),
        ).fetchone()
        if existing_row is not None:
            with conn:
                conn.execute(
                    """
                    INSERT INTO user_oauth_identities (
                        provider, provider_subject, user_id, email, created_at
                    ) VALUES (?, ?, ?, ?, ?) ON CONFLICT (provider, provider_subject) DO NOTHING
                    """,
                    (
                        profile.provider,
                        profile.provider_subject,
                        str(existing_row["id"]),
                        profile.email,
                        now_iso,
                    ),
                )
            return _row_to_user(existing_row)

        # 3. Provision new tenant user if signup is enabled
        if not is_signup_allowed():
            raise OAuthCallbackError(
                "signup_disabled",
                "Self-serve account registration is disabled on this workspace.",
            )

        org_id, workspace_id = derive_signup_tenant_ids(email=profile.email)
        import uuid

        new_user = AuthUser(
            id=f"usr_{uuid.uuid4().hex[:16]}",
            email=profile.email,
            full_name=profile.full_name,
            org_id=org_id,
            workspace_id=workspace_id,
            role="owner",
            created_at=now_iso,
        )
        # Non-password sentinel hash guarantees password login returns False for OAuth-only users
        oauth_password_sentinel = f"!oauth!{secrets.token_hex(16)}"

        with conn:
            conn.execute(
                """
                INSERT INTO users (
                    id, email, password_hash, full_name, org_id, workspace_id, role, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_user.id,
                    new_user.email,
                    oauth_password_sentinel,
                    new_user.full_name,
                    new_user.org_id,
                    new_user.workspace_id,
                    new_user.role,
                    new_user.created_at,
                ),
            )
            conn.execute(
                """
                INSERT INTO user_oauth_identities (
                    provider, provider_subject, user_id, email, created_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    profile.provider,
                    profile.provider_subject,
                    new_user.id,
                    new_user.email,
                    now_iso,
                ),
            )
        return new_user
