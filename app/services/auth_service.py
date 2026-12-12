from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import Request

from app.core import is_cloud_mode
from app.core.db import _get_audit_db_path, database_session
from app.core.tenant import (
    DEFAULT_WORKSPACE_ID,
    validate_tenant_identifier,
)

SESSION_COOKIE_NAME = "baselinex_session"
SESSION_HEADER_NAME = "X-BaseLineX-Session"
API_KEY_PREFIX = "blx_live_"

_AUTH_REQUIRED_ENV = "BASELINEX_AUTH_REQUIRED"
_ALLOW_SIGNUP_ENV = "BASELINEX_ALLOW_SIGNUP"
_SESSION_TTL_HOURS_ENV = "BASELINEX_SESSION_TTL_HOURS"
_LOGIN_GATE_ENABLED_ENV = "BASELINEX_LOGIN_GATE_ENABLED"
_ALLOWED_EMAILS_ENV = "BASELINEX_ALLOWED_EMAILS"
_ALLOWED_DOMAINS_ENV = "BASELINEX_ALLOWED_DOMAINS"
_ALLOWED_GITHUB_LOGINS_ENV = "BASELINEX_ALLOWED_GITHUB_LOGINS"
_DEFAULT_SESSION_TTL_HOURS = 168

_SCRYPT_N = 16384
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 64
_SCRYPT_SALT_BYTES = 16
_SCRYPT_MAXMEM = 32 * 1024 * 1024

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_NON_SLUG_CHARS_RE = re.compile(r"[^a-z0-9._-]+")
_MULTI_DASH_RE = re.compile(r"-{2,}")
_USER_PUBLIC_COLUMNS = "id, email, full_name, org_id, workspace_id, role, created_at"


class EmailAlreadyExistsError(Exception):
    """Raised when registering an email address that already exists."""


class NotAuthorizedError(Exception):
    """Raised when an account is rejected by configured allowlists or login policy."""


class InvalidCredentialsError(Exception):
    """Raised when password or credential verification fails."""


@dataclass(frozen=True)
class AuthUser:
    """Public authenticated user representation without credential hashes."""

    id: str
    email: str
    full_name: str
    org_id: str
    workspace_id: str
    role: str
    created_at: str

    def to_dict(self) -> dict[str, str]:
        return {
            "id": self.id,
            "email": self.email,
            "full_name": self.full_name,
            "org_id": self.org_id,
            "workspace_id": self.workspace_id,
            "role": self.role,
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class ActiveSession:
    """Authenticated session binding a user and step-up verification status."""

    user: AuthUser
    token: str
    login_verified: bool


@dataclass(frozen=True)
class TenantApiKeyRecord:
    """Non-secret metadata for a tenant-scoped workspace API key."""

    id: str
    key_prefix: str
    label: str
    org_id: str
    workspace_id: str
    created_by: str
    revoked: bool
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "key_prefix": self.key_prefix,
            "label": self.label,
            "org_id": self.org_id,
            "workspace_id": self.workspace_id,
            "created_by": self.created_by,
            "revoked": self.revoked,
            "created_at": self.created_at,
        }


def _parse_bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    cleaned = raw.strip().lower()
    if cleaned in {"1", "true", "yes", "on"}:
        return True
    if cleaned in {"0", "false", "no", "off"}:
        return False
    return default


def _parse_csv_env(name: str, *, strip_at: bool = False) -> tuple[str, ...]:
    raw = os.getenv(name) or ""
    items: list[str] = []
    seen: set[str] = set()
    for part in raw.split(","):
        cleaned = part.strip().lower()
        if strip_at:
            cleaned = cleaned.lstrip("@").strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            items.append(cleaned)
    return tuple(items)


def is_auth_required() -> bool:
    """Require authentication in public cloud mode; local dev may opt in."""
    return is_cloud_mode() or _parse_bool_env(_AUTH_REQUIRED_ENV, default=False)


def is_login_gate_enabled() -> bool:
    """Return True when BASELINEX_LOGIN_GATE_ENABLED requires explicit verified login."""
    return _parse_bool_env(_LOGIN_GATE_ENABLED_ENV, default=False)


def get_allowed_emails() -> tuple[str, ...]:
    """Return normalized allowed email addresses from BASELINEX_ALLOWED_EMAILS."""
    return _parse_csv_env(_ALLOWED_EMAILS_ENV)


def get_allowed_domains() -> tuple[str, ...]:
    """Return normalized allowed email domains from BASELINEX_ALLOWED_DOMAINS."""
    return _parse_csv_env(_ALLOWED_DOMAINS_ENV, strip_at=True)


def get_allowed_github_logins() -> tuple[str, ...]:
    """Return normalized allowed GitHub handles from BASELINEX_ALLOWED_GITHUB_LOGINS."""
    return _parse_csv_env(_ALLOWED_GITHUB_LOGINS_ENV, strip_at=True)


def is_email_authorized(email: str) -> bool:
    """Check an email address against BASELINEX_ALLOWED_EMAILS and BASELINEX_ALLOWED_DOMAINS."""
    allowed_emails = get_allowed_emails()
    allowed_domains = get_allowed_domains()
    if not allowed_emails and not allowed_domains:
        return True
    cleaned = (email or "").strip().lower()
    if "@" not in cleaned:
        return False
    if cleaned in allowed_emails:
        return True
    domain = cleaned.rsplit("@", 1)[-1]
    return domain in allowed_domains


def is_github_login_authorized(github_login: str | None) -> bool:
    """Check a GitHub username against BASELINEX_ALLOWED_GITHUB_LOGINS when configured."""
    allowed_logins = get_allowed_github_logins()
    if not allowed_logins:
        return True
    cleaned = (github_login or "").strip().lstrip("@").lower()
    return bool(cleaned and cleaned in allowed_logins)


def is_signup_allowed() -> bool:
    """Return True when self-serve workspace registration is enabled."""
    return _parse_bool_env(_ALLOW_SIGNUP_ENV, default=True)


def get_session_ttl_hours() -> int:
    """Return configured session TTL in hours (defaults to 168 / 7 days)."""
    raw = (os.getenv(_SESSION_TTL_HOURS_ENV) or "").strip()
    if not raw:
        return _DEFAULT_SESSION_TTL_HOURS
    try:
        parsed = int(raw)
    except ValueError:
        return _DEFAULT_SESSION_TTL_HOURS
    if parsed <= 0:
        return _DEFAULT_SESSION_TTL_HOURS
    return min(parsed, 8760)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _row_to_auth_user(row: sqlite3.Row) -> AuthUser:
    return AuthUser(
        id=str(row["id"]),
        email=str(row["email"]),
        full_name=str(row["full_name"]),
        org_id=str(row["org_id"]),
        workspace_id=str(row["workspace_id"]),
        role=str(row["role"]),
        created_at=str(row["created_at"]),
    )


def normalize_email(email: str) -> str:
    """Normalize and validate an email address."""
    cleaned = email.strip().lower()
    if not cleaned or len(cleaned) > 254 or any(ord(ch) < 32 for ch in cleaned):
        raise ValueError("A valid email address is required.")
    if not _EMAIL_RE.match(cleaned):
        raise ValueError("A valid email address is required.")
    return cleaned


def validate_password_strength(password: str) -> str:
    """Validate minimum password length and avoid empty/oversized inputs."""
    if not isinstance(password, str) or len(password) < 8:
        raise ValueError("Password must be at least 8 characters long.")
    if len(password) > 256:
        raise ValueError("Password must not exceed 256 characters.")
    return password


def hash_password(password: str) -> str:
    """Hash a password with stdlib hashlib.scrypt and a 16-byte random salt."""
    salt = os.urandom(_SCRYPT_SALT_BYTES)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        maxmem=_SCRYPT_MAXMEM,
        dklen=_SCRYPT_DKLEN,
    )
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Constant-time verification of a password against a stored scrypt hash."""
    if not password or not stored_hash:
        return False
    parts = stored_hash.split("$")
    if len(parts) != 6 or parts[0] != "scrypt":
        return False
    try:
        n = int(parts[1])
        r = int(parts[2])
        p = int(parts[3])
        salt = bytes.fromhex(parts[4])
        expected_digest = bytes.fromhex(parts[5])
    except ValueError:
        return False
    if n <= 1 or r <= 0 or p <= 0 or not salt or not expected_digest:
        return False
    computed = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=n,
        r=r,
        p=p,
        maxmem=_SCRYPT_MAXMEM,
        dklen=len(expected_digest),
    )
    return hmac.compare_digest(computed, expected_digest)


def hash_session_token(raw_token: str) -> str:
    """Hash an opaque session token with SHA-256 before database lookup/storage."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def slugify_tenant_name(raw: str | None, *, fallback: str) -> str:
    """Convert an arbitrary organization or workspace display name into a valid tenant slug."""
    text = (raw or "").strip().lower()
    if text:
        slug = _NON_SLUG_CHARS_RE.sub("-", text)
        slug = _MULTI_DASH_RE.sub("-", slug)
        while ".." in slug:
            slug = slug.replace("..", ".")
        slug = slug.strip(".-_")
        if slug and not slug[0].isalnum():
            slug = f"t-{slug}".strip(".-_")
        if len(slug) > 64:
            slug = slug[:64].strip(".-_")
        if slug:
            return validate_tenant_identifier(slug, "tenant_slug")
    return validate_tenant_identifier(fallback, "tenant_slug")


def derive_signup_tenant_ids(
    *,
    email: str,
    org_name: str | None = None,
    workspace_name: str | None = None,
) -> tuple[str, str]:
    """Derive isolated tenant (org_id, workspace_id) slugs for a newly registered user."""
    # Names are labels, never authority to join an existing organization.
    base = slugify_tenant_name(org_name or email.split("@", 1)[0], fallback="org")
    org_id = validate_tenant_identifier(f"{base[:31].rstrip('.-_')}-{uuid.uuid4().hex}", "org_id")

    if workspace_name and workspace_name.strip():
        workspace_id = slugify_tenant_name(workspace_name, fallback=DEFAULT_WORKSPACE_ID)
    else:
        workspace_id = DEFAULT_WORKSPACE_ID
    return org_id, workspace_id


def has_identity_allowlist() -> bool:
    return bool(get_allowed_emails() or get_allowed_domains() or get_allowed_github_logins())


def user_identity_is_safe(user: AuthUser, *, identity_verified: bool = False) -> bool:
    """Reject legacy shared scopes and unverified allowlisted identities."""
    with database_session(_get_audit_db_path()) as conn:
        collision = conn.execute(
            "SELECT 1 FROM users WHERE org_id = ? AND workspace_id = ? AND id != ? LIMIT 1",
            (user.org_id, user.workspace_id, user.id),
        ).fetchone()
        verified = conn.execute(
            "SELECT 1 FROM user_oauth_identities WHERE user_id = ? LIMIT 1", (user.id,)
        ).fetchone()
    return collision is None and (
        not (has_identity_allowlist() or verified is not None) or identity_verified
    )


def create_session(
    user: AuthUser,
    ttl_hours: int | None = None,
    *,
    login_verified: bool = True,
    identity_verified: bool = False,
) -> tuple[str, str]:
    """Create a persisted opaque session and return (raw_token, expires_at_iso)."""
    raw_token = secrets.token_urlsafe(32)
    token_hash = hash_session_token(raw_token)
    now = _utc_now()
    effective_ttl = ttl_hours if (ttl_hours is not None and ttl_hours > 0) else get_session_ttl_hours()
    expires_at = (now + timedelta(hours=effective_ttl)).isoformat()
    created_at = now.isoformat()
    verified_flag = 1 if login_verified else 0

    db_path = _get_audit_db_path()
    with database_session(db_path) as conn:
        with conn:
            conn.execute(
                """
                INSERT INTO user_sessions (
                    token_hash, user_id, org_id, workspace_id, expires_at, revoked, login_verified, created_at, identity_verified
                ) VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?)
                """,
                (
                    token_hash,
                    user.id,
                    user.org_id,
                    user.workspace_id,
                    expires_at,
                    verified_flag,
                    created_at,
                    int(identity_verified),
                ),
            )
    return raw_token, expires_at


def register_user(
    *,
    email: str,
    password: str,
    full_name: str,
    org_name: str | None = None,
    workspace_name: str | None = None,
) -> tuple[AuthUser, str, str]:
    """Create a new user + tenant workspace and issue an initial session."""
    normalized_email = normalize_email(email)
    if has_identity_allowlist():
        raise NotAuthorizedError("Verified OAuth sign-in is required when identity allowlists are configured.")
    if not is_email_authorized(normalized_email):
        raise NotAuthorizedError(
            "Your email or domain is not authorized to register on this workspace."
        )
    validated_password = validate_password_strength(password)
    cleaned_name = full_name.strip()
    if not cleaned_name:
        raise ValueError("Full name must not be empty.")
    if len(cleaned_name) > 120 or any(ord(ch) < 32 for ch in cleaned_name):
        raise ValueError("Full name contains invalid characters or exceeds 120 chars.")

    org_id, workspace_id = derive_signup_tenant_ids(
        email=normalized_email,
        org_name=org_name,
        workspace_name=workspace_name,
    )
    user = AuthUser(
        id=f"usr_{uuid.uuid4().hex[:16]}",
        email=normalized_email,
        full_name=cleaned_name,
        org_id=org_id,
        workspace_id=workspace_id,
        role="owner",
        created_at=_utc_now().isoformat(),
    )
    pwd_hash = hash_password(validated_password)

    db_path = _get_audit_db_path()
    try:
        with database_session(db_path) as conn:
            with conn:
                conn.execute(
                    """
                    INSERT INTO users (
                        id, email, password_hash, full_name, org_id, workspace_id, role, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        user.id,
                        user.email,
                        pwd_hash,
                        user.full_name,
                        user.org_id,
                        user.workspace_id,
                        user.role,
                        user.created_at,
                    ),
                )
    except sqlite3.IntegrityError as exc:
        raise EmailAlreadyExistsError("An account with this email already exists.") from exc

    raw_token, expires_at = create_session(user, login_verified=False)
    return user, raw_token, expires_at


def authenticate_user(*, email: str, password: str) -> tuple[AuthUser, str, str] | None:
    """Verify credentials and issue a new opaque verified session when authorized."""
    try:
        normalized_email = normalize_email(email)
    except ValueError:
        return None
    if not password:
        return None

    db_path = _get_audit_db_path()
    with database_session(db_path) as conn:
        row = conn.execute(
            f"SELECT {_USER_PUBLIC_COLUMNS}, password_hash FROM users WHERE email = ?",
            (normalized_email,),
        ).fetchone()
    if row is None:
        return None
    if not verify_password(password, str(row["password_hash"])):
        return None
    if not is_email_authorized(normalized_email):
        raise NotAuthorizedError(
            "Your email or domain is not authorized to access this workspace."
        )

    user = _row_to_auth_user(row)
    if not user_identity_is_safe(user):
        raise NotAuthorizedError("Account requires verified identity or operator tenant repair.")
    raw_token, expires_at = create_session(user, login_verified=True)
    return user, raw_token, expires_at


def get_session_by_token(raw_token: str) -> ActiveSession | None:
    """Resolve an active, unrevoked, non-expired session token to an ActiveSession."""
    cleaned = (raw_token or "").strip()
    if not cleaned:
        return None
    token_hash = hash_session_token(cleaned)
    db_path = _get_audit_db_path()
    with database_session(db_path) as conn:
        row = conn.execute(
            f"""
            SELECT u.{_USER_PUBLIC_COLUMNS.replace(', ', ', u.')}, s.expires_at, s.login_verified, s.identity_verified
            FROM user_sessions AS s
            JOIN users AS u ON u.id = s.user_id
            WHERE s.token_hash = ? AND s.revoked = 0
            LIMIT 1
            """,
            (token_hash,),
        ).fetchone()
    if row is None:
        return None
    try:
        expires_at = datetime.fromisoformat(str(row["expires_at"]))
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    if expires_at <= _utc_now():
        return None
    if not user_identity_is_safe(_row_to_auth_user(row), identity_verified=bool(row["identity_verified"])):
        return None
    return ActiveSession(
        user=_row_to_auth_user(row),
        token=cleaned,
        login_verified=bool(row["login_verified"]),
    )


def get_user_by_session_token(raw_token: str) -> AuthUser | None:
    """Resolve an active, unrevoked, non-expired session token to an AuthUser."""
    active = get_session_by_token(raw_token)
    return active.user if active is not None else None


def verify_active_session_login(
    *,
    token: str,
    password: str | None = None,
    email: str | None = None,
    confirm: bool = False,
) -> ActiveSession:
    """Complete explicit step-up login verification on an active session."""
    active = get_session_by_token(token)
    if active is None:
        raise InvalidCredentialsError("Active session not found or expired.")
    if not is_email_authorized(active.user.email):
        raise NotAuthorizedError(
            "Your email or domain is not authorized to access this workspace."
        )
    if email is not None and email.strip():
        try:
            normalized_email = normalize_email(email)
        except ValueError as exc:
            raise InvalidCredentialsError("Invalid email address.") from exc
        if normalized_email != active.user.email:
            raise NotAuthorizedError("Email does not match the active signed-in session.")

    if password is not None and password != "":
        db_path = _get_audit_db_path()
        with database_session(db_path) as conn:
            row = conn.execute(
                "SELECT password_hash FROM users WHERE id = ?",
                (active.user.id,),
            ).fetchone()
        if row is None or not verify_password(password, str(row["password_hash"])):
            raise InvalidCredentialsError("Invalid password for login verification.")
    elif not confirm:
        raise ValueError("Provide your password or confirm login verification.")

    token_hash = hash_session_token(active.token)
    db_path = _get_audit_db_path()
    with database_session(db_path) as conn:
        with conn:
            updated = conn.execute(
                "UPDATE user_sessions SET login_verified = 1 WHERE token_hash = ? AND revoked = 0 AND expires_at > ?",
                (token_hash, _utc_now().isoformat()),
            )
            if updated.rowcount != 1:
                raise InvalidCredentialsError("Active session not found or expired.")
    return ActiveSession(user=active.user, token=active.token, login_verified=True)


def revoke_session_token(raw_token: str | None) -> bool:
    """Mark a session token hash revoked in SQLite; returns True if a row was updated."""
    cleaned = (raw_token or "").strip()
    if not cleaned:
        return False
    token_hash = hash_session_token(cleaned)
    db_path = _get_audit_db_path()
    with database_session(db_path) as conn:
        with conn:
            cur = conn.execute(
                "UPDATE user_sessions SET revoked = 1 WHERE token_hash = ? AND revoked = 0",
                (token_hash,),
            )
        return cur.rowcount > 0


def extract_session_token_candidates(request: Request) -> list[str]:
    """Collect candidate session tokens from header, cookie, and Bearer Authorization."""
    candidates: list[str] = []
    header_token = (request.headers.get(SESSION_HEADER_NAME) or "").strip()
    if header_token:
        candidates.append(header_token)

    cookie_token = (request.cookies.get(SESSION_COOKIE_NAME) or "").strip()
    if cookie_token and cookie_token not in candidates:
        candidates.append(cookie_token)

    auth_header = (request.headers.get("Authorization") or "").strip()
    if auth_header:
        parts = auth_header.split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            bearer_token = parts[1].strip()
            if bearer_token and bearer_token not in candidates:
                candidates.append(bearer_token)
    return candidates


def resolve_session_from_request(request: Request) -> ActiveSession | None:
    """Find the first active session from a request's session header/cookie/bearer."""
    for candidate in extract_session_token_candidates(request):
        active = get_session_by_token(candidate)
        if active is not None:
            return active
    return None


def resolve_session_user_from_request(request: Request) -> AuthUser | None:
    """Find the first active session user from a request's session header/cookie/bearer."""
    active = resolve_session_from_request(request)
    return active.user if active is not None else None


def get_request_session(request: Request) -> ActiveSession | None:
    """Return cached or freshly resolved ActiveSession for the request."""
    if getattr(request.state, "_session_checked", False):
        cached_user: Any = getattr(request.state, "session_user", None)
        if isinstance(cached_user, AuthUser):
            return ActiveSession(
                user=cached_user,
                token=str(getattr(request.state, "session_token", "") or ""),
                login_verified=bool(getattr(request.state, "session_login_verified", False)),
            )
        return None
    active = resolve_session_from_request(request)
    request.state.session_user = active.user if active is not None else None
    request.state.session_token = active.token if active is not None else None
    request.state.session_login_verified = active.login_verified if active is not None else False
    request.state._session_checked = True
    return active


def get_request_session_user(request: Request) -> AuthUser | None:
    """Return cached or freshly resolved session AuthUser for the request."""
    active = get_request_session(request)
    return active.user if active is not None else None


def hash_api_key(raw_key: str) -> str:
    """Hash a raw workspace API key with SHA-256 before persistence or lookup."""
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def _row_to_api_key_record(row: Any) -> TenantApiKeyRecord:
    return TenantApiKeyRecord(
        id=str(row["id"]),
        key_prefix=str(row["key_prefix"]),
        label=str(row["label"]),
        org_id=str(row["org_id"]),
        workspace_id=str(row["workspace_id"]),
        created_by=str(row["created_by"]),
        revoked=bool(row["revoked"]),
        created_at=str(row["created_at"]),
    )


def create_tenant_api_key(
    *,
    label: str,
    org_id: str,
    workspace_id: str,
    created_by: str,
) -> tuple[TenantApiKeyRecord, str]:
    """Generate a tenant-scoped blx_live_ API key, storing only its SHA-256 hash and short prefix."""
    cleaned_label = (label or "").strip()
    if not cleaned_label:
        raise ValueError("API key label must not be empty.")
    if len(cleaned_label) > 80 or any(ord(ch) < 32 for ch in cleaned_label):
        raise ValueError("API key label contains invalid characters or exceeds 80 chars.")

    clean_org = validate_tenant_identifier(org_id, "org_id")
    clean_ws = validate_tenant_identifier(workspace_id, "workspace_id")
    clean_actor = (created_by or "").strip() or "local_dev"

    raw_key = f"{API_KEY_PREFIX}{secrets.token_urlsafe(32)}"
    key_hash = hash_api_key(raw_key)
    key_prefix = f"{raw_key[:16]}..."
    created_at = _utc_now().isoformat()
    record = TenantApiKeyRecord(
        id=f"key_{uuid.uuid4().hex[:16]}",
        key_prefix=key_prefix,
        label=cleaned_label,
        org_id=clean_org,
        workspace_id=clean_ws,
        created_by=clean_actor,
        revoked=False,
        created_at=created_at,
    )

    db_path = _get_audit_db_path()
    with database_session(db_path) as conn:
        with conn:
            conn.execute(
                """
                INSERT INTO api_keys (
                    id, key_hash, key_prefix, label, org_id, workspace_id, created_by, revoked, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (
                    record.id,
                    key_hash,
                    record.key_prefix,
                    record.label,
                    record.org_id,
                    record.workspace_id,
                    record.created_by,
                    record.created_at,
                ),
            )
    return record, raw_key


def list_tenant_api_keys(*, org_id: str, workspace_id: str) -> list[TenantApiKeyRecord]:
    """List non-secret API key metadata scoped to a single org/workspace."""
    clean_org = validate_tenant_identifier(org_id, "org_id")
    clean_ws = validate_tenant_identifier(workspace_id, "workspace_id")
    db_path = _get_audit_db_path()
    with database_session(db_path) as conn:
        rows = conn.execute(
            """
            SELECT id, key_prefix, label, org_id, workspace_id, created_by, revoked, created_at
            FROM api_keys
            WHERE org_id = ? AND workspace_id = ?
            ORDER BY created_at DESC
            """,
            (clean_org, clean_ws),
        ).fetchall()
    return [_row_to_api_key_record(row) for row in rows]


def revoke_tenant_api_key(*, key_id: str, org_id: str, workspace_id: str) -> bool:
    """Revoke an API key only if it belongs to the caller's org/workspace."""
    cleaned_id = (key_id or "").strip()
    if not cleaned_id:
        return False
    clean_org = validate_tenant_identifier(org_id, "org_id")
    clean_ws = validate_tenant_identifier(workspace_id, "workspace_id")
    db_path = _get_audit_db_path()
    with database_session(db_path) as conn:
        with conn:
            cur = conn.execute(
                """
                UPDATE api_keys
                SET revoked = 1
                WHERE id = ? AND org_id = ? AND workspace_id = ? AND revoked = 0
                """,
                (cleaned_id, clean_org, clean_ws),
            )
        return cur.rowcount > 0


def resolve_tenant_api_key(raw_key: str) -> TenantApiKeyRecord | None:
    """Resolve an active, unrevoked blx_live_ API key to its bound tenant metadata."""
    cleaned = (raw_key or "").strip()
    if not cleaned.startswith(API_KEY_PREFIX) or len(cleaned) < len(API_KEY_PREFIX) + 16:
        return None
    key_hash = hash_api_key(cleaned)
    db_path = _get_audit_db_path()
    with database_session(db_path) as conn:
        row = conn.execute(
            """
            SELECT id, key_prefix, label, org_id, workspace_id, created_by, revoked, created_at
            FROM api_keys
            WHERE key_hash = ? AND revoked = 0
            LIMIT 1
            """,
            (key_hash,),
        ).fetchone()
    if row is None:
        return None
    return _row_to_api_key_record(row)
