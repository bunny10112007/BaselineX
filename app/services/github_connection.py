"""User-scoped GitHub connections. Credentials are encrypted and never returned."""
from __future__ import annotations

import asyncio
import os
import re
import threading

import httpx
from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException

from app.cloud.gcp_sync import _get_audit_db_path, _sqlite_session
from app.core import is_cloud_mode

API = "https://api.github.com"
_KEY_LOCK = threading.Lock()
REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def _cipher() -> Fernet:
    with _KEY_LOCK:
        return _load_cipher()


def _load_cipher() -> Fernet:
    configured = os.getenv("BASELINEX_CONNECTION_ENCRYPTION_KEY", "").strip()
    if not configured:
        if is_cloud_mode():
            raise HTTPException(503, "Configure BASELINEX_CONNECTION_ENCRYPTION_KEY to save GitHub connections.")
        path = _get_audit_db_path().parent / "connection.key"
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(fd, "wb") as handle:
                handle.write(Fernet.generate_key())
        configured = path.read_text().strip()
    try:
        return Fernet(configured.encode())
    except (ValueError, TypeError) as exc:
        raise HTTPException(503, "GitHub connection encryption configuration is invalid.") from exc


def _connection_db():
    return _sqlite_session(_get_audit_db_path())


def _schema(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS github_connections (
        user_id TEXT PRIMARY KEY, org_id TEXT NOT NULL, workspace_id TEXT NOT NULL,
        login TEXT NOT NULL, encrypted_token TEXT NOT NULL)""")


def _identity(user):
    return user.id, user.org_id, user.workspace_id


def connection_status(user):
    with _connection_db() as conn:
        with conn:
            _schema(conn)
        row = conn.execute("SELECT login FROM github_connections WHERE user_id=? AND org_id=? AND workspace_id=?", _identity(user)).fetchone()
    return {"connected": row is not None, "login": row["login"] if row else None}


def save_connection(user, login, token):
    encrypted = _cipher().encrypt(token.encode()).decode()
    with _connection_db() as conn:
        with conn:
            _schema(conn)
            conn.execute("INSERT INTO github_connections VALUES (?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET org_id=excluded.org_id, workspace_id=excluded.workspace_id, login=excluded.login, encrypted_token=excluded.encrypted_token", (*_identity(user), login, encrypted))


def disconnect(user):
    with _connection_db() as conn:
        with conn:
            _schema(conn)
            conn.execute("DELETE FROM github_connections WHERE user_id=? AND org_id=? AND workspace_id=?", _identity(user))


def connection_token(user):
    with _connection_db() as conn:
        with conn:
            _schema(conn)
        row = conn.execute("SELECT encrypted_token FROM github_connections WHERE user_id=? AND org_id=? AND workspace_id=?", _identity(user)).fetchone()
    if row is None:
        raise HTTPException(409, "Connect a GitHub account first.")
    try:
        return _cipher().decrypt(row["encrypted_token"].encode()).decode()
    except InvalidToken as exc:
        raise HTTPException(503, "Saved GitHub connection cannot be decrypted; reconnect or restore the encryption key.") from exc


async def github_get(path, token, *, params=None, transport=None):
    try:
        async with httpx.AsyncClient(base_url=API, timeout=20, trust_env=False,
                follow_redirects=False, transport=transport,
                headers={"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}) as client:
            response = await client.get(path, params=params)
    except httpx.HTTPError as exc:
        raise HTTPException(502, "Cannot contact GitHub. Try again later.") from exc
    if response.status_code == 401:
        raise HTTPException(409, "GitHub token is invalid or expired. Reconnect your account.")
    if response.status_code in {403, 404}:
        raise HTTPException(403, "GitHub denied access. Check repository selection, token permissions, and organization approval.")
    if response.status_code != 200:
        raise HTTPException(502, "GitHub could not complete this request.")
    try:
        return response.json()
    except ValueError as exc:
        raise HTTPException(502, "GitHub returned an invalid response.") from exc


async def connect(user, token, *, transport=None):
    profile = await github_get("/user", token, transport=transport)
    if not isinstance(profile, dict) or not isinstance(profile.get("login"), str):
        raise HTTPException(502, "GitHub returned an invalid account profile.")
    await asyncio.to_thread(save_connection, user, profile["login"], token)
    return {"connected": True, "login": profile["login"]}


async def repositories(user, page=1, *, transport=None):
    token = await asyncio.to_thread(connection_token, user)
    data = await github_get("/user/repos", token, params={"per_page": 100, "page": page, "sort": "updated"}, transport=transport)
    if not isinstance(data, list):
        raise HTTPException(502, "GitHub returned an invalid repository list.")
    repos = [{"full_name": item["full_name"], "default_branch": item.get("default_branch", "main"), "private": bool(item.get("private"))}
             for item in data if isinstance(item, dict) and isinstance(item.get("full_name"), str)
             and isinstance(item.get("permissions"), dict) and item["permissions"].get("push") and not item.get("archived")]
    return {"repositories": repos, "page": page, "has_more": len(data) == 100}


async def authorized_token(user, repository, *, transport=None):
    if not REPO.fullmatch(repository) or ".." in repository:
        raise HTTPException(422, "Select a valid owner/repository.")
    token = await asyncio.to_thread(connection_token, user)
    repo = await github_get("/repos/" + repository, token, transport=transport)
    if not isinstance(repo, dict) or repo.get("archived") or not isinstance(repo.get("permissions"), dict) or not repo["permissions"].get("push"):
        raise HTTPException(403, "Your connected account cannot write to this repository.")
    return token
