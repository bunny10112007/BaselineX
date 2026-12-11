import json
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app.cloud.gcp_sync import _get_audit_db_path, _sqlite_session
from app.main import app
from app.services.auth_service import SESSION_COOKIE_NAME, hash_session_token
from app.services.modernizer import SAMPLE_LEGACY_CODE

client = TestClient(app)


def test_register_sets_cookie_slugifies_tenant_and_blocks_duplicate_email():
    res = client.post(
        "/api/auth/register",
        json={
            "email": "Alice@Acme.com",
            "password": "S3curePassword!9",
            "full_name": "Alice Engineer",
            "org_name": "Acme FinTech Corp",
            "workspace_name": "Payments Core",
        },
    )
    assert res.status_code == 201, res.text
    body = res.json()
    assert "password_hash" not in json.dumps(body)
    assert body["user"]["email"] == "alice@acme.com"
    assert body["user"]["full_name"] == "Alice Engineer"
    assert body["user"]["org_id"].startswith("acme-fintech-corp-")
    assert body["user"]["workspace_id"] == "payments-core"
    assert body["user"]["role"] == "owner"
    token = res.cookies[SESSION_COOKIE_NAME]
    assert isinstance(token, str) and len(token) >= 24

    set_cookie = res.headers.get("set-cookie", "").lower()
    assert f"{SESSION_COOKIE_NAME}=" in set_cookie
    assert "httponly" in set_cookie
    assert "samesite=lax" in set_cookie

    # Verify DB stores scrypt hash and SHA-256 token hash only (never plaintext secret/token)
    with _sqlite_session(_get_audit_db_path()) as conn:
        user_row = conn.execute(
            "SELECT email, password_hash FROM users WHERE email = ?", ("alice@acme.com",)
        ).fetchone()
        assert user_row is not None
        assert str(user_row["password_hash"]).startswith("scrypt$16384$8$1$")
        assert "S3curePassword!9" not in str(user_row["password_hash"])

        sessions = conn.execute("SELECT token_hash, revoked FROM user_sessions").fetchall()
        assert len(sessions) == 1
        assert sessions[0]["token_hash"] == hash_session_token(token)
        assert sessions[0]["token_hash"] != token
        assert sessions[0]["revoked"] == 0

    # Duplicate email returns 409 Conflict regardless of casing
    dup_res = client.post(
        "/api/auth/register",
        json={
            "email": "ALICE@ACME.COM",
            "password": "AnotherPassword1",
            "full_name": "Duplicate Alice",
        },
    )
    assert dup_res.status_code == 409


def test_register_validation_and_signup_disabled(monkeypatch):
    bad_pw = client.post(
        "/api/auth/register",
        json={
            "email": "user@example.com",
            "password": "short",
            "full_name": "Short Pass",
        },
    )
    assert bad_pw.status_code == 400

    bad_email = client.post(
        "/api/auth/register",
        json={
            "email": "not-an-email",
            "password": "LongEnoughPassword1",
            "full_name": "Bad Email",
        },
    )
    assert bad_email.status_code == 400

    monkeypatch.setenv("BASELINEX_ALLOW_SIGNUP", "false")
    health = client.get("/api/health").json()
    assert health["allow_signup"] is False
    me = client.get("/api/auth/me").json()
    assert me["allow_signup"] is False

    blocked = client.post(
        "/api/auth/register",
        json={
            "email": "blocked@example.com",
            "password": "LongEnoughPassword1",
            "full_name": "Blocked User",
        },
    )
    assert blocked.status_code == 403


def test_login_valid_and_invalid_credentials():
    reg = client.post(
        "/api/auth/register",
        json={
            "email": "bob@beta.io",
            "password": "CorrectHorseBattery9",
            "full_name": "Bob Builder",
            "org_name": "Beta Org",
        },
    )
    assert reg.status_code == 201

    bad_pw = client.post(
        "/api/auth/login",
        json={"email": "bob@beta.io", "password": "wrong-password"},
    )
    assert bad_pw.status_code == 401

    unknown = client.post(
        "/api/auth/login",
        json={"email": "nobody@beta.io", "password": "CorrectHorseBattery9"},
    )
    assert unknown.status_code == 401

    good = client.post(
        "/api/auth/login",
        json={"email": "BOB@BETA.IO", "password": "CorrectHorseBattery9"},
    )
    assert good.status_code == 200
    payload = good.json()
    assert "password_hash" not in json.dumps(payload)
    assert payload["user"]["email"] == "bob@beta.io"
    assert payload["user"]["org_id"] == reg.json()["user"]["org_id"]
    assert payload["user"]["workspace_id"] == "ws_default"
    assert "session_token" not in payload
    assert good.cookies[SESSION_COOKIE_NAME]


def test_auth_me_anonymous_and_session():
    anon_client = TestClient(app)
    anon = anon_client.get("/api/auth/me")
    assert anon.status_code == 200
    assert anon.json() == {
        "authenticated": False,
        "auth_required": False,
        "login_gate_enabled": False,
        "login_verified": False,
        "allow_signup": True,
        "oauth_providers": {"google": False, "github": False},
        "user": None,
    }

    reg = anon_client.post(
        "/api/auth/register",
        json={
            "email": "carol@gamma.dev",
            "password": "CarolPassword!2",
            "full_name": "Carol Dev",
            "org_name": "Gamma Labs",
            "workspace_name": "Ledger",
        },
    )
    assert reg.status_code == 201
    token = reg.cookies[SESSION_COOKIE_NAME]

    # Cookie works automatically on anon_client
    me_cookie = anon_client.get("/api/auth/me")
    assert me_cookie.status_code == 200
    assert me_cookie.json()["authenticated"] is True
    assert me_cookie.json()["user"]["org_id"] == reg.json()["user"]["org_id"]
    assert "password_hash" not in json.dumps(me_cookie.json())

    # Header works cleanly on a stateless client
    stateless = TestClient(app)
    me_hdr = stateless.get("/api/auth/me", headers={"X-BaseLineX-Session": token})
    assert me_hdr.status_code == 200
    assert me_hdr.json()["authenticated"] is True
    assert me_hdr.json()["user"]["email"] == "carol@gamma.dev"


def test_auth_required_enforces_401_and_accepts_session_or_api_key(monkeypatch):
    monkeypatch.setenv("BASELINEX_AUTH_REQUIRED", "true")
    monkeypatch.setenv("BASELINEX_API_KEYS", "blx_test_admin_key")

    health = client.get("/api/health").json()
    assert health["auth_enabled"] is True
    assert health["auth_required"] is True

    # Anonymous fails with 401
    anon_usage = client.get("/api/usage")
    assert anon_usage.status_code == 401

    # Register works even when BASELINEX_AUTH_REQUIRED=true
    user_client = TestClient(app)
    reg = user_client.post(
        "/api/auth/register",
        json={
            "email": "dana@delta.org",
            "password": "DanaStrongPassword8",
            "full_name": "Dana Ops",
            "org_name": "Delta Org",
            "workspace_name": "Core",
        },
    )
    assert reg.status_code == 201
    token = reg.cookies[SESSION_COOKIE_NAME]

    # Cookie auth succeeds and scopes to Delta Org
    cookie_usage = user_client.get("/api/usage")
    assert cookie_usage.status_code == 200
    assert cookie_usage.json()["org_id"] == reg.json()["user"]["org_id"]
    assert cookie_usage.json()["workspace_id"] == "core"

    # Header X-BaseLineX-Session and Authorization: Bearer both work
    fresh = TestClient(app)
    assert (
        fresh.get("/api/usage", headers={"X-BaseLineX-Session": token}).status_code == 200
    )
    assert (
        fresh.get("/api/usage", headers={"Authorization": f"Bearer {token}"}).status_code
        == 200
    )

    # Admin API key still works for machine callers
    api_usage = fresh.get(
        "/api/usage",
        headers={
            "X-API-Key": "blx_test_admin_key",
            "X-BaseLineX-Org-Id": "custom-machine-org",
            "X-BaseLineX-Workspace-Id": "ci-runner",
        },
    )
    assert api_usage.status_code == 200
    assert api_usage.json()["org_id"] == "custom-machine-org"
    assert api_usage.json()["workspace_id"] == "ci-runner"


def test_session_blocks_cross_tenant_header_and_query_spoofing(monkeypatch):
    monkeypatch.setenv("BASELINEX_AUTH_REQUIRED", "true")
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")

    alice_client = TestClient(app)
    reg_a = alice_client.post(
        "/api/auth/register",
        json={
            "email": "alice.alpha@example.com",
            "password": "AlphaPassword!1",
            "full_name": "Alice Alpha",
            "org_name": "Org Alpha",
            "workspace_name": "WS Alpha",
        },
    )
    assert reg_a.status_code == 201

    bob_client = TestClient(app)
    reg_b = bob_client.post(
        "/api/auth/register",
        json={
            "email": "bob.beta@example.com",
            "password": "BetaPassword!2",
            "full_name": "Bob Beta",
            "org_name": "Org Beta",
            "workspace_name": "WS Beta",
        },
    )
    assert reg_b.status_code == 201
    alice_user = reg_a.json()["user"]
    bob_user = reg_b.json()["user"]
    assert alice_user["org_id"] != bob_user["org_id"]

    # Bob triggers a modernization run in Org Beta while attempting to spoof Alice's org header
    mod_res = bob_client.post(
        "/api/modernize/run",
        json={
            "file_path": "legacy_payroll.py",
            "legacy_code": SAMPLE_LEGACY_CODE,
            "target_runtime": "Python 3.12",
        },
        headers={
            "X-BaseLineX-Org-Id": alice_user["org_id"],
            "X-BaseLineX-Workspace-Id": "ws-alpha",
        },
    )
    assert mod_res.status_code == 200, mod_res.text

    # Alice tries to spoof X-BaseLineX-Org-Id / X-BaseLineX-Workspace-Id & query params
    spoof_usage = alice_client.get(
        f"/api/usage?org_id={bob_user['org_id']}&workspace_id={bob_user['workspace_id']}",
        headers={
            "X-BaseLineX-Org-Id": bob_user["org_id"],
            "X-BaseLineX-Workspace-Id": "ws-beta",
        },
    )
    assert spoof_usage.status_code == 200
    usage_data = spoof_usage.json()
    assert usage_data["org_id"] == reg_a.json()["user"]["org_id"]
    assert usage_data["workspace_id"] == "ws-alpha"
    assert usage_data["verified_modules"] == 0

    # Bob sees his own verified module recorded under org-beta (not spoofed org-alpha)
    bob_usage = bob_client.get("/api/usage").json()
    assert bob_usage["org_id"] == reg_b.json()["user"]["org_id"]
    assert bob_usage["workspace_id"] == "ws-beta"
    assert bob_usage["verified_modules"] == 1

    # Alice attempting ?org_id=org-beta on /api/audit/runs still stays pinned to org-alpha
    spoof_audit = alice_client.get(
        f"/api/audit/runs?org_id={bob_user['org_id']}&workspace_id={bob_user['workspace_id']}",
        headers={"X-BaseLineX-Org-Id": bob_user["org_id"]},
    )
    assert spoof_audit.status_code == 200
    assert spoof_audit.json()["runs"] == []

    # Bob sees his audit run with org/actor locked to his verified session
    bob_audit = bob_client.get("/api/audit/runs").json()
    assert len(bob_audit["runs"]) == 1
    assert bob_audit["runs"][0]["org_id"] == reg_b.json()["user"]["org_id"]
    assert bob_audit["runs"][0]["workspace_id"] == "ws-beta"
    assert bob_audit["runs"][0]["actor"] == "bob.beta@example.com"


def test_logout_revokes_session_and_expired_token_fails(monkeypatch):
    monkeypatch.setenv("BASELINEX_AUTH_REQUIRED", "true")

    user_client = TestClient(app)
    reg = user_client.post(
        "/api/auth/register",
        json={
            "email": "eve@epsilon.io",
            "password": "EvePassword!99",
            "full_name": "Eve Session",
            "org_name": "Epsilon",
        },
    )
    assert reg.status_code == 201
    token = reg.cookies[SESSION_COOKIE_NAME]

    assert user_client.get("/api/usage").status_code == 200

    logout_res = user_client.post("/api/auth/logout")
    assert logout_res.status_code == 200
    assert logout_res.json()["logged_out"] is True

    # Old cookie and old X-BaseLineX-Session token both become invalid immediately
    assert user_client.get("/api/usage").status_code == 401
    assert (
        TestClient(app)
        .get("/api/usage", headers={"X-BaseLineX-Session": token})
        .status_code
        == 401
    )
    assert user_client.get("/api/auth/me").json()["authenticated"] is False

    # Also verify expired session is rejected even when revoked=0
    login_res = user_client.post(
        "/api/auth/login",
        json={"email": "eve@epsilon.io", "password": "EvePassword!99"},
    )
    assert login_res.status_code == 200
    fresh_token = login_res.cookies[SESSION_COOKIE_NAME]
    expired_iso = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    with _sqlite_session(_get_audit_db_path()) as conn:
        with conn:
            conn.execute(
                "UPDATE user_sessions SET expires_at = ? WHERE token_hash = ?",
                (expired_iso, hash_session_token(fresh_token)),
            )

    assert user_client.get("/api/usage").status_code == 401
    assert user_client.get("/api/auth/me").json()["authenticated"] is False
