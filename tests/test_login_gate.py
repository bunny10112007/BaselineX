import json
from urllib.parse import parse_qs, urlparse

import httpx
from fastapi.testclient import TestClient

from app.cloud.gcp_sync import _get_audit_db_path, _sqlite_session
from app.main import app
from app.services.auth_service import SESSION_COOKIE_NAME
from app.services.oauth_service import (
    GITHUB_EMAILS_URL,
    GITHUB_TOKEN_URL,
    GITHUB_USER_URL,
    GOOGLE_TOKEN_URL,
    GOOGLE_USERINFO_URL,
)

client = TestClient(app)


def test_allowlist_blocks_unauthorized_password_register_and_login(monkeypatch):
    # Pre-seed an existing user before tightening allowlists
    pre_res = client.post(
        "/api/auth/register",
        json={
            "email": "legacy@oldorg.io",
            "password": "LegacyPassword!1",
            "full_name": "Legacy User",
            "org_name": "Old Org",
        },
    )
    assert pre_res.status_code == 201

    monkeypatch.setenv("BASELINEX_ALLOWED_DOMAINS", "trusted.org")
    monkeypatch.setenv("BASELINEX_ALLOWED_EMAILS", "vip@partner.dev")

    # Non-allowlisted registration is blocked with 403 and inserts no DB row
    blocked_reg = client.post(
        "/api/auth/register",
        json={
            "email": "intruder@evil.com",
            "password": "IntruderPass!99",
            "full_name": "Intruder",
        },
    )
    assert blocked_reg.status_code == 403
    assert SESSION_COOKIE_NAME not in blocked_reg.headers.get("set-cookie", "")
    with _sqlite_session(_get_audit_db_path()) as conn:
        assert (
            conn.execute(
                "SELECT 1 FROM users WHERE email = ?", ("intruder@evil.com",)
            ).fetchone()
            is None
        )

    # A matching unverified domain is insufficient to establish ownership.
    domain_reg = client.post(
        "/api/auth/register",
        json={
            "email": "alice@trusted.org",
            "password": "AliceTrusted!1",
            "full_name": "Alice Trusted",
            "org_name": "Trusted Org",
        },
    )
    assert domain_reg.status_code == 403

    # Explicitly allowlisted email outside allowed domain succeeds
    vip_reg = client.post(
        "/api/auth/register",
        json={
            "email": "VIP@Partner.Dev",
            "password": "VipPassword!1",
            "full_name": "VIP Partner",
        },
    )
    assert vip_reg.status_code == 403

    # Existing user outside tightened allowlist: bad password -> 401, valid password -> 403
    bad_pw = client.post(
        "/api/auth/login",
        json={"email": "legacy@oldorg.io", "password": "wrong"},
    )
    assert bad_pw.status_code == 401

    denied_login = TestClient(app).post(
        "/api/auth/login",
        json={"email": "legacy@oldorg.io", "password": "LegacyPassword!1"},
    )
    assert denied_login.status_code == 403
    assert SESSION_COOKIE_NAME not in denied_login.headers.get("set-cookie", "")


def test_oauth_allowlists_reject_unauthorized_google_and_github(monkeypatch):
    monkeypatch.setenv("BASELINEX_GOOGLE_CLIENT_ID", "g-allow-id")
    monkeypatch.setenv("BASELINEX_GOOGLE_CLIENT_SECRET", "g-allow-secret-xyz")
    monkeypatch.setenv("BASELINEX_GITHUB_OAUTH_CLIENT_ID", "gh-allow-id")
    monkeypatch.setenv("BASELINEX_GITHUB_OAUTH_CLIENT_SECRET", "gh-allow-secret-xyz")
    monkeypatch.setenv("BASELINEX_ALLOWED_DOMAINS", "acme.com")
    monkeypatch.setenv("BASELINEX_ALLOWED_GITHUB_LOGINS", "allowed_octo")

    google_email = "outsider@gmail.com"
    gh_login = "rogue_user"
    gh_email = "rogue@acme.com"

    def transport_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == GOOGLE_TOKEN_URL:
            return httpx.Response(200, json={"access_token": "g-tok-secret"})
        if url == GOOGLE_USERINFO_URL:
            return httpx.Response(
                200,
                json={
                    "sub": "g-sub-1",
                    "email": google_email,
                    "email_verified": True,
                    "name": "Google User",
                },
            )
        if url == GITHUB_TOKEN_URL:
            return httpx.Response(200, json={"access_token": "gh-tok-secret"})
        if url == GITHUB_USER_URL:
            return httpx.Response(
                200,
                json={"id": 888, "login": gh_login, "name": "GH User"},
            )
        if url == GITHUB_EMAILS_URL:
            return httpx.Response(
                200,
                json=[{"email": gh_email, "primary": True, "verified": True}],
            )
        raise AssertionError(f"Unexpected URL: {url}")

    app.state.oauth_http_transport = httpx.MockTransport(transport_handler)
    try:
        # 1. Google email domain denied -> redirect with not_authorized & no session
        g_client = TestClient(app)
        g_start = g_client.get("/api/auth/oauth/google/start", follow_redirects=False)
        g_state = parse_qs(urlparse(g_start.headers["location"]).query)["state"][0]
        g_cb = g_client.get(
            f"/api/auth/oauth/google/callback?code=c1&state={g_state}",
            follow_redirects=False,
        )
        assert g_cb.status_code == 302
        assert g_cb.headers["location"] == "/?auth_error=not_authorized"
        assert SESSION_COOKIE_NAME not in g_cb.headers.get("set-cookie", "")
        assert "g-allow-secret-xyz" not in g_cb.text

        # JSON callback also gets 403 not_authorized
        g_start2 = g_client.get("/api/auth/oauth/google/start", follow_redirects=False)
        g_state2 = parse_qs(urlparse(g_start2.headers["location"]).query)["state"][0]
        g_cb_json = g_client.get(
            f"/api/auth/oauth/google/callback?code=c1&state={g_state2}",
            headers={"Accept": "application/json"},
            follow_redirects=False,
        )
        assert g_cb_json.status_code == 403
        assert g_cb_json.json()["auth_error"] == "not_authorized"

        # 2. GitHub login denied even though email matches allowed domain
        gh_client = TestClient(app)
        gh_start = gh_client.get("/api/auth/oauth/github/start", follow_redirects=False)
        gh_state = parse_qs(urlparse(gh_start.headers["location"]).query)["state"][0]
        gh_cb = gh_client.get(
            f"/api/auth/oauth/github/callback?code=c2&state={gh_state}",
            headers={"Accept": "application/json"},
            follow_redirects=False,
        )
        assert gh_cb.status_code == 403
        assert gh_cb.json()["auth_error"] == "not_authorized"
        assert "gh-allow-secret-xyz" not in gh_cb.text
        assert "gh-tok-secret" not in gh_cb.text

        with _sqlite_session(_get_audit_db_path()) as conn:
            assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0

        # 3. GitHub user matching BOTH allowed login AND allowed domain succeeds
        gh_login = "Allowed_Octo"
        gh_email = "octo@acme.com"
        gh_start_ok = gh_client.get("/api/auth/oauth/github/start", follow_redirects=False)
        gh_state_ok = parse_qs(urlparse(gh_start_ok.headers["location"]).query)["state"][0]
        gh_ok = gh_client.get(
            f"/api/auth/oauth/github/callback?code=c3&state={gh_state_ok}",
            follow_redirects=False,
        )
        assert gh_ok.status_code == 302
        assert gh_ok.headers["location"] == "/"
        me = gh_client.get("/api/auth/me").json()
        assert me["authenticated"] is True
        assert me["user"]["email"] == "octo@acme.com"
    finally:
        app.state.oauth_http_transport = None


def test_login_gate_blocks_unverified_oauth_session_until_verify_login(monkeypatch):
    monkeypatch.setenv("BASELINEX_LOGIN_GATE_ENABLED", "true")
    monkeypatch.setenv("BASELINEX_GOOGLE_CLIENT_ID", "g-gate-id")
    monkeypatch.setenv("BASELINEX_GOOGLE_CLIENT_SECRET", "g-gate-secret-123")
    monkeypatch.setenv("BASELINEX_ALLOWED_DOMAINS", "acme.com")

    health = client.get("/api/health").json()
    assert health["auth_enabled"] is True
    assert health["login_gate_enabled"] is True

    # Anonymous requests blocked with 401 and /api/auth/me shows gate state
    anon = TestClient(app)
    assert anon.get("/api/usage").status_code == 401
    assert anon.get("/api/audit/runs").status_code == 401
    anon_me = anon.get("/api/auth/me").json()
    assert anon_me["authenticated"] is False
    assert anon_me["login_gate_enabled"] is True
    assert anon_me["login_verified"] is False

    def mock_google(request: httpx.Request) -> httpx.Response:
        if str(request.url) == GOOGLE_TOKEN_URL:
            return httpx.Response(200, json={"access_token": "gate-tok"})
        if str(request.url) == GOOGLE_USERINFO_URL:
            return httpx.Response(
                200,
                json={
                    "sub": "g-gate-sub",
                    "email": "ada@acme.com",
                    "email_verified": True,
                    "name": "Ada Acme",
                },
            )
        raise AssertionError(f"Unexpected URL: {request.url}")

    app.state.oauth_http_transport = httpx.MockTransport(mock_google)
    try:
        oauth_client = TestClient(app)
        start = oauth_client.get("/api/auth/oauth/google/start", follow_redirects=False)
        state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
        cb = oauth_client.get(
            f"/api/auth/oauth/google/callback?code=gate-code&state={state}",
            follow_redirects=False,
        )
        assert cb.status_code == 302
        assert cb.headers["location"] == "/"

        # Session exists but is NOT yet verified for workspace access
        me_pending = oauth_client.get("/api/auth/me").json()
        assert me_pending["authenticated"] is True
        assert me_pending["login_gate_enabled"] is True
        assert me_pending["login_verified"] is False

        assert oauth_client.get("/api/usage").status_code == 403
        assert oauth_client.get("/api/audit/runs").status_code == 403

        # Missing confirm & wrong password fail
        assert (
            oauth_client.post("/api/auth/verify-login", json={}).status_code == 400
        )
        assert (
            oauth_client.post(
                "/api/auth/verify-login",
                json={"password": "wrong-password", "confirm": True},
            ).status_code
            == 401
        )
        assert oauth_client.get("/api/usage").status_code == 403

        # Explicit step-up confirmation unlocks workspace endpoints
        verify_res = oauth_client.post(
            "/api/auth/verify-login",
            json={"confirm": True, "email": "ada@acme.com"},
        )
        assert verify_res.status_code == 200
        verify_body = verify_res.json()
        assert verify_body["authenticated"] is True
        assert verify_body["login_verified"] is True
        assert "password_hash" not in json.dumps(verify_body)
        assert "g-gate-secret-123" not in json.dumps(verify_body)

        me_verified = oauth_client.get("/api/auth/me").json()
        assert me_verified["login_verified"] is True
        assert oauth_client.get("/api/usage").status_code == 200
        assert oauth_client.get("/api/audit/runs").status_code == 200
    finally:
        app.state.oauth_http_transport = None


def test_verify_login_password_validation_and_email_mismatch(monkeypatch):
    monkeypatch.setenv("BASELINEX_LOGIN_GATE_ENABLED", "true")

    user_client = TestClient(app)
    reg = user_client.post(
        "/api/auth/register",
        json={
            "email": "bob@acme.com",
            "password": "BobStrongPassword!9",
            "full_name": "Bob Acme",
            "org_name": "Acme",
        },
    )
    assert reg.status_code == 201
    assert reg.json()["login_verified"] is False
    assert user_client.get("/api/usage").status_code == 403

    # Spoofed email on verify-login rejected with 403
    mismatch = user_client.post(
        "/api/auth/verify-login",
        json={"email": "alice@acme.com", "confirm": True},
    )
    assert mismatch.status_code == 403

    # Wrong password rejected with 401
    bad_pw = user_client.post(
        "/api/auth/verify-login",
        json={"password": "NotBobPassword"},
    )
    assert bad_pw.status_code == 401

    # Matching password succeeds cleanly
    ok = user_client.post(
        "/api/auth/verify-login",
        json={"password": "BobStrongPassword!9"},
    )
    assert ok.status_code == 200
    assert ok.json()["login_verified"] is True


def test_tenant_helper_ignores_unverified_and_revoked_allowlist_sessions(monkeypatch):
    from starlette.requests import Request

    from app.core.tenant import DEFAULT_ORG_ID, get_tenant_context
    from app.services.auth_service import AuthUser, create_session

    monkeypatch.setenv("BASELINEX_LOGIN_GATE_ENABLED", "true")
    monkeypatch.setenv("BASELINEX_ALLOWED_DOMAINS", "acme.com")

    user = AuthUser(
        id="usr_test_gate",
        email="carol@acme.com",
        full_name="Carol Acme",
        org_id="acme-org",
        workspace_id="ws-core",
        role="owner",
        created_at="2026-01-01T00:00:00+00:00",
    )
    with _sqlite_session(_get_audit_db_path()) as conn:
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
                    "!oauth!test",
                    user.full_name,
                    user.org_id,
                    user.workspace_id,
                    user.role,
                    user.created_at,
                ),
            )

    unverified_token, _ = create_session(user, login_verified=False, identity_verified=True)

    def _make_request(token: str) -> Request:
        scope = {
            "type": "http",
            "method": "GET",
            "path": "/api/usage",
            "headers": [(b"x-baselinex-session", token.encode("utf-8"))],
        }
        return Request(scope)

    # Unverified session must not elevate tenant context when login gate is enabled
    unverified_ctx = get_tenant_context(_make_request(unverified_token))
    assert unverified_ctx.org_id == DEFAULT_ORG_ID

    # Verified session resolves user's tenant context
    verified_token, _ = create_session(user, login_verified=True, identity_verified=True)
    verified_ctx = get_tenant_context(_make_request(verified_token))
    assert verified_ctx.org_id == "acme-org"
    assert verified_ctx.workspace_id == "ws-core"

    # Tightening allowlist immediately drops trust for that session
    monkeypatch.setenv("BASELINEX_ALLOWED_DOMAINS", "other.com")
    denied_ctx = get_tenant_context(_make_request(verified_token))
    assert denied_ctx.org_id == DEFAULT_ORG_ID
    assert TestClient(app).get(
        "/api/usage", headers={"X-BaseLineX-Session": verified_token}
    ).status_code == 403
    assert TestClient(app).get(
        "/api/auth/me", headers={"X-BaseLineX-Session": verified_token}
    ).json()["authenticated"] is False


def test_session_credentials_and_validation_errors_stay_out_of_json(monkeypatch, caplog):
    monkeypatch.setenv("BASELINEX_LOGIN_GATE_ENABLED", "true")
    browser = TestClient(app)
    credentials = {"email": "member@example.test", "password": "Example-only-pass9!"}
    registered = browser.post("/api/auth/register", json={**credentials, "full_name": "Member"})
    assert registered.status_code == 201
    assert browser.get("/api/usage").status_code == 403
    signed_in = browser.post("/api/auth/login", json=credentials)
    assert signed_in.json()["login_verified"] is True
    assert browser.get("/api/usage").status_code == 200
    fresh = TestClient(app).post("/api/auth/verify-login", json=credentials)
    invalid = browser.post("/api/auth/login", json={**credentials, "password": [credentials["password"]]})
    assert fresh.status_code == 200 and invalid.status_code == 422
    responses = (registered, signed_in, fresh, invalid)
    public_text = caplog.text + "".join(r.text for r in responses)
    assert credentials["password"] not in public_text
    for response in (registered, signed_in, fresh):
        assert response.cookies[SESSION_COOKIE_NAME] not in public_text
        assert "session_token" not in response.json()


def test_automation_keys_work_while_browser_gate_is_required(monkeypatch):
    key = "automation-test-key"
    monkeypatch.setenv("BASELINEX_API_KEYS", key)
    monkeypatch.setenv("BASELINEX_AUTH_REQUIRED", "true")
    monkeypatch.setenv("BASELINEX_LOGIN_GATE_ENABLED", "true")
    for headers in ({"X-API-Key": key}, {"Authorization": f"Bearer {key}"}):
        response = TestClient(app).get("/api/usage", headers=headers)
        assert response.status_code == 200
        assert key not in response.text
