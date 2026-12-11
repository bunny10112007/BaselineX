"""Encrypted per-user GitHub connection storage bound strictly to session tenant."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import hmac
import os
import secrets
import sqlite3
from typing import Any

import httpx
from cryptography.fernet import Fernet, InvalidToken
from pydantic import BaseModel, ConfigDict

from app.core.db import DatabaseConfigurationError, _get_audit_db_path, database_session

GITHUB_USER_API_URL = "https://api.github.com/user"
_GITHUB_API_TIMEOUT_S = 10.0

_CREATE_CONNECTIONS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS user_github_connections (
    user_id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    workspace_id TEXT NOT NULL,
    github_login TEXT NOT NULL,
    token_ciphertext TEXT NOT NULL,
    scopes TEXT NOT NULL DEFAULT '',
    expires_at TEXT,
    updated_at TEXT NOT NULL,
    created_at TEXT NOT NULL
)
"""

_CREATE_CONNECTIONS_TENANT_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS idx_github_conn_tenant "
    "ON user_github_connections (org_id, workspace_id, user_id)"
)


class GitHubConnectionStatus(BaseModel):
    """Public GitHub connection status; never exposes credentials."""

    model_config = ConfigDict(strict=True, extra="forbid")

    connected: bool
    login: str | None = None


class GitHubConnectionError(Exception):
    """Typed GitHub connection error mapped cleanly to HTTP responses."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class GitHubConnectionMissingError(GitHubConnectionError):
    """Raised when a user's GitHub connection is absent or expired."""

    def __init__(
        self,
        detail: str = (
            "GitHub connection is missing or expired. "
            "Reconnect your GitHub account before accessing repositories."
        ),
    ) -> None:
        super().__init__(409, detail)


class GitHubConnectionStorageError(GitHubConnectionError):
    """Raised when GitHub connection storage is unavailable."""

    def __init__(self, detail: str = "GitHub connection storage is unavailable.") -> None:
        super().__init__(503, detail)


def _sanitize_secret(text: str, secret: str) -> str:
    cleaned = text.strip()
    if secret and secret in cleaned:
        cleaned = cleaned.replace(secret, "[REDACTED]")
    return cleaned


def _encryption_root_key() -> bytes:
    from app.core import is_cloud_mode
    raw = (os.getenv("BASELINEX_TOKEN_ENCRYPTION_KEY", "").strip()
           or os.getenv("BASELINEX_CONNECTION_ENCRYPTION_KEY", "").strip())
    if not raw:
        if is_cloud_mode():
            raise GitHubConnectionStorageError("Configure a stable BASELINEX_CONNECTION_ENCRYPTION_KEY before saving GitHub connections.")
        path = _get_audit_db_path().parent / "connection-storage.key"
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(fd, "w") as handle:
                handle.write(secrets.token_urlsafe(48))
        raw = path.read_text()
    if len(raw) < 32:
        raise GitHubConnectionStorageError("GitHub connection encryption key must contain at least 32 characters.")
    return hashlib.sha256(raw.encode("utf-8")).digest()


def _keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
    blocks = bytearray()
    counter = 0
    while len(blocks) < length:
        digest = hmac.new(
            enc_key,
            nonce + counter.to_bytes(4, "big"),
            hashlib.sha256,
        ).digest()
        blocks.extend(digest)
        counter += 1
    return bytes(blocks[:length])


def _encrypt_token(token: str) -> str:
    # New connections use an authenticated, maintained encryption primitive.
    cipher = Fernet(base64.urlsafe_b64encode(_encryption_root_key()))
    return "v2:" + cipher.encrypt(token.encode("utf-8")).decode("ascii")


def _decrypt_token(stored: str) -> str | None:
    if stored.startswith("v2:"):
        cipher = Fernet(base64.urlsafe_b64encode(_encryption_root_key()))
        try:
            return cipher.decrypt(stored[3:].encode("ascii")).decode("utf-8")
        except (InvalidToken, ValueError, UnicodeError):
            return None
    # Read existing v1 connections during migration; all new writes use v2.
    if not stored.startswith("v1:"):
        return None
    try:
        blob = base64.urlsafe_b64decode(stored[3:].encode("ascii"))
    except (ValueError, UnicodeEncodeError):
        return None
    if len(blob) < 49:
        return None
    nonce = blob[:16]
    tag = blob[16:48]
    ciphertext = blob[48:]
    root = _encryption_root_key()
    enc_key = hmac.new(root, b"enc", hashlib.sha256).digest()
    mac_key = hmac.new(root, b"mac", hashlib.sha256).digest()
    expected_tag = hmac.new(mac_key, nonce + ciphertext, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected_tag):
        return None
    stream = _keystream(enc_key, nonce, len(ciphertext))
    plaintext = bytes(a ^ b for a, b in zip(ciphertext, stream))
    try:
        return plaintext.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _is_expired(expires_at: str | None) -> bool:
    if not expires_at:
        return False
    try:
        dt = datetime.fromisoformat(expires_at)
    except ValueError:
        return True
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt <= datetime.now(timezone.utc)


def _ensure_connections_table(conn: Any) -> None:
    conn.execute(_CREATE_CONNECTIONS_TABLE_SQL)
    conn.execute(_CREATE_CONNECTIONS_TENANT_INDEX_SQL)


async def verify_github_user_token(
    github_token: str,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[str, str]:
    """Verify a GitHub user token via GET /user and return (login, scopes)."""
    token = github_token.strip()
    if not token:
        raise GitHubConnectionError(422, "GitHub token must not be empty.")

    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "BaseLineX-GitHub-Connection/1.0",
    }
    try:
        async with httpx.AsyncClient(
            timeout=_GITHUB_API_TIMEOUT_S,
            transport=transport,
        ) as client:
            resp = await client.get(GITHUB_USER_API_URL, headers=headers)
    except httpx.TimeoutException as exc:
        raise GitHubConnectionError(504, "Timed out verifying GitHub connection.") from exc
    except httpx.HTTPError as exc:
        safe = _sanitize_secret(str(exc), token)
        raise GitHubConnectionError(502, f"Unable to verify GitHub token: {safe}") from exc

    if resp.status_code in {401, 403}:
        raise GitHubConnectionError(
            401,
            "GitHub rejected the token. Reconnect with a valid GitHub token.",
        )
    if resp.status_code >= 400:
        raise GitHubConnectionError(
            502,
            f"GitHub user lookup returned status {resp.status_code}.",
        )

    try:
        data = resp.json()
    except ValueError as exc:
        raise GitHubConnectionError(502, "GitHub user lookup returned invalid JSON.") from exc

    login = str(data.get("login") or "").strip() if isinstance(data, dict) else ""
    if not login:
        raise GitHubConnectionError(502, "GitHub user profile omitted account login.")
    scopes = (resp.headers.get("X-OAuth-Scopes") or "").strip()
    return login, scopes


def store_user_github_connection(
    *,
    user_id: str,
    org_id: str,
    workspace_id: str,
    github_token: str,
    github_login: str,
    scopes: str = "",
    expires_at: str | None = None,
) -> GitHubConnectionStatus:
    """Persist an encrypted per-user GitHub connection bound to (user_id, org_id, workspace_id)."""
    clean_token = github_token.strip()
    clean_login = github_login.strip()
    if not clean_token:
        raise GitHubConnectionError(422, "GitHub token must not be empty.")
    if not clean_login:
        raise GitHubConnectionError(422, "GitHub login must not be empty.")

    now_iso = datetime.now(timezone.utc).isoformat()
    ciphertext = _encrypt_token(clean_token)

    try:
        with database_session(_get_audit_db_path()) as conn:
            _ensure_connections_table(conn)
            existing = conn.execute(
                "SELECT user_id FROM user_github_connections WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            if existing is not None:
                conn.execute(
                    """
                    UPDATE user_github_connections
                    SET org_id = ?, workspace_id = ?, github_login = ?,
                        token_ciphertext = ?, scopes = ?, expires_at = ?, updated_at = ?
                    WHERE user_id = ?
                    """,
                    (
                        org_id,
                        workspace_id,
                        clean_login,
                        ciphertext,
                        scopes,
                        expires_at,
                        now_iso,
                        user_id,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO user_github_connections (
                        user_id, org_id, workspace_id, github_login,
                        token_ciphertext, scopes, expires_at, updated_at, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        user_id,
                        org_id,
                        workspace_id,
                        clean_login,
                        ciphertext,
                        scopes,
                        expires_at,
                        now_iso,
                        now_iso,
                    ),
                )
    except (DatabaseConfigurationError, sqlite3.Error, OSError, RuntimeError):
        raise GitHubConnectionStorageError() from None

    return GitHubConnectionStatus(connected=True, login=clean_login)


async def connect_user_github_account(
    *,
    user_id: str,
    org_id: str,
    workspace_id: str,
    github_token: str,
    expires_at: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> GitHubConnectionStatus:
    """Verify a GitHub token against /user and persist it for the authenticated user."""
    login, scopes = await verify_github_user_token(github_token, transport=transport)
    return store_user_github_connection(
        user_id=user_id,
        org_id=org_id,
        workspace_id=workspace_id,
        github_token=github_token,
        github_login=login,
        scopes=scopes,
        expires_at=expires_at,
    )


def get_user_github_connection_status(
    user_id: str,
    *,
    org_id: str,
    workspace_id: str,
) -> GitHubConnectionStatus:
    """Return strict {connected, login} status without leaking any token."""
    try:
        with database_session(_get_audit_db_path()) as conn:
            _ensure_connections_table(conn)
            row = conn.execute(
                """
                SELECT github_login, token_ciphertext, expires_at
                FROM user_github_connections
                WHERE user_id = ? AND org_id = ? AND workspace_id = ?
                """,
                (user_id, org_id, workspace_id),
            ).fetchone()
    except (DatabaseConfigurationError, sqlite3.Error, OSError, RuntimeError):
        raise GitHubConnectionStorageError() from None

    if row is None:
        return GitHubConnectionStatus(connected=False, login=None)
    if _is_expired(row["expires_at"]):
        return GitHubConnectionStatus(connected=False, login=None)
    if _decrypt_token(str(row["token_ciphertext"])) is None:
        return GitHubConnectionStatus(connected=False, login=None)

    return GitHubConnectionStatus(connected=True, login=str(row["github_login"]))


def get_user_github_token(
    user_id: str,
    *,
    org_id: str,
    workspace_id: str,
) -> tuple[str, str]:
    """Return (token, github_login) for an active connection or raise HTTP 409."""
    try:
        with database_session(_get_audit_db_path()) as conn:
            _ensure_connections_table(conn)
            row = conn.execute(
                """
                SELECT github_login, token_ciphertext, expires_at
                FROM user_github_connections
                WHERE user_id = ? AND org_id = ? AND workspace_id = ?
                """,
                (user_id, org_id, workspace_id),
            ).fetchone()
    except (DatabaseConfigurationError, sqlite3.Error, OSError, RuntimeError):
        raise GitHubConnectionStorageError() from None

    if row is None or _is_expired(row["expires_at"]):
        raise GitHubConnectionMissingError()

    token = _decrypt_token(str(row["token_ciphertext"]))
    if not token:
        raise GitHubConnectionMissingError(
            "Stored GitHub connection could not be verified. Please reconnect your GitHub account."
        )
    return token, str(row["github_login"])


def disconnect_user_github_connection(
    user_id: str,
    *,
    org_id: str,
    workspace_id: str,
) -> GitHubConnectionStatus:
    """Remove any stored GitHub connection for the user."""
    try:
        with database_session(_get_audit_db_path()) as conn:
            _ensure_connections_table(conn)
            conn.execute(
                "DELETE FROM user_github_connections WHERE user_id = ? AND org_id = ? AND workspace_id = ?",
                (user_id, org_id, workspace_id),
            )
    except (DatabaseConfigurationError, sqlite3.Error, OSError, RuntimeError):
        raise GitHubConnectionStorageError() from None

    return GitHubConnectionStatus(connected=False, login=None)
