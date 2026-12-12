import json
from urllib.parse import parse_qs, urlparse

import httpx
from fastapi.testclient import TestClient

from app.cloud.gcp_sync import _get_audit_db_path, _sqlite_session
from app.main import app
from app.services.auth_service import SESSION_COOKIE_NAME
from app.services.oauth_service import (
    GITHUB_AUTH_URL,
    GITHUB_EMAILS_URL,
    GITHUB_TOKEN_URL,
    GITHUB_USER_URL,
    GOOGLE_AUTH_URL,
    GOOGLE_TOKEN_URL,
    GOOGLE_USERINFO_URL,
    OAUTH_STATE_COOKIE_NAME,
)

client = TestClient(app)


def test_auth_me_reports_oauth_providers_flags(monkeypatch):
    me_default = client.get("/api/auth/me")
    assert me_default.status_code == 200
    assert me_default.json()["oauth_providers"] == {"google": False, "github": False}

    # Partial config remains False
    monkeypatch.setenv("BASELINEX_GOOGLE_CLIENT_ID", "google-client-only")
    assert client.get("/api/auth/me").json()["oauth_providers"] == {
        "google": False,
        "github": False,
    }

    monkeypatch.setenv("BASELINEX_GOOGLE_CLIENT_SECRET", "google-secret-xyz")
    monkeypatch.setenv("BASELINEX_GITHUB_OAUTH_CLIENT_ID", "gh-client-123")
    monkeypatch.setenv("BASELINEX_GITHUB_OAUTH_CLIENT_SECRET", "gh-secret-456")
    assert client.get("/api/auth/me").json()["oauth_providers"] == {
        "google": True,
        "github": True,
    }


def test_oauth_start_returns_503_when_unconfigured_and_400_unsupported():
    assert client.get("/api/auth/oauth/google/start", follow_redirects=False).status_code == 503
    assert client.get("/api/auth/oauth/github/start", follow_redirects=False).status_code == 503
    assert client.get("/api/auth/oauth/twitter/start", follow_redirects=False).status_code == 400


def test_oauth_start_google_and_github_set_state_cookie_and_redirect(monkeypatch):
    monkeypatch.setenv("BASELINEX_GOOGLE_CLIENT_ID", "g-id-123")
    monkeypatch.setenv("BASELINEX_GOOGLE_CLIENT_SECRET", "g-sec-456")
    monkeypatch.setenv("BASELINEX_GITHUB_OAUTH_CLIENT_ID", "gh-id-789")
    monkeypatch.setenv("BASELINEX_GITHUB_OAUTH_CLIENT_SECRET", "gh-sec-012")
    monkeypatch.setenv("BASELINEX_PUBLIC_BASE_URL", "https://app.baselinex.dev")
    monkeypatch.setenv("BASELINEX_CLOUD_MODE", "true")

    try:
        g_res = client.get("/api/auth/oauth/google/start", follow_redirects=False)
        assert g_res.status_code == 302
        g_loc = urlparse(g_res.headers["location"])
        assert f"{g_loc.scheme}://{g_loc.netloc}{g_loc.path}" == GOOGLE_AUTH_URL
        g_qs = parse_qs(g_loc.query)
        assert g_qs["client_id"] == ["g-id-123"]
        assert g_qs["scope"] == ["openid email profile"]
        assert g_qs["redirect_uri"] == [
            "https://app.baselinex.dev/api/auth/oauth/google/callback"
        ]
        state_val = g_qs["state"][0]
        assert len(state_val) >= 20
        set_cookie = g_res.headers.get("set-cookie", "").lower()
        assert f"{OAUTH_STATE_COOKIE_NAME}=" in set_cookie
        assert "httponly" in set_cookie
        assert "secure" in set_cookie
        assert "samesite=lax" in set_cookie

        gh_res = client.get("/api/auth/oauth/github/start", follow_redirects=False)
        assert gh_res.status_code == 302
        gh_loc = urlparse(gh_res.headers["location"])
        assert f"{gh_loc.scheme}://{gh_loc.netloc}{gh_loc.path}" == GITHUB_AUTH_URL
        gh_qs = parse_qs(gh_loc.query)
        assert gh_qs["client_id"] == ["gh-id-789"]
        assert gh_qs["scope"] == ["read:user user:email"]
        assert gh_qs["redirect_uri"] == [
            "https://app.baselinex.dev/api/auth/oauth/github/callback"
        ]
    finally:
        monkeypatch.delenv("BASELINEX_CLOUD_MODE", raising=False)


def test_oauth_callback_rejects_state_mismatch_missing_code_and_denied(monkeypatch):
    monkeypatch.setenv("BASELINEX_GOOGLE_CLIENT_ID", "g-id")
    monkeypatch.setenv("BASELINEX_GOOGLE_CLIENT_SECRET", "g-sec")

    # Missing state cookie -> redirect with auth_error=invalid_state
    local = TestClient(app)
    res_redirect = local.get(
        "/api/auth/oauth/google/callback?code=abc&state=wrong",
        follow_redirects=False,
    )
    assert res_redirect.status_code == 302
    assert res_redirect.headers["location"] == "/?auth_error=invalid_state"
    assert SESSION_COOKIE_NAME not in res_redirect.headers.get("set-cookie", "")

    # Accept: application/json returns 400
    local.cookies.set(OAUTH_STATE_COOKIE_NAME, "expected-state")
    res_json = local.get(
        "/api/auth/oauth/google/callback?code=abc&state=tampered",
        headers={"Accept": "application/json"},
        follow_redirects=False,
    )
    assert res_json.status_code == 400
    assert res_json.json()["auth_error"] == "invalid_state"

    # Provider error param returns oauth_denied
    res_denied = local.get(
        "/api/auth/oauth/google/callback?error=access_denied&state=expected-state",
        follow_redirects=False,
    )
    assert res_denied.status_code == 302
    assert res_denied.headers["location"] == "/?auth_error=oauth_denied"

    # Missing code param
    local.cookies.set(OAUTH_STATE_COOKIE_NAME, "expected-state")
    res_no_code = local.get(
        "/api/auth/oauth/google/callback?state=expected-state",
        follow_redirects=False,
    )
    assert res_no_code.status_code == 302
    assert res_no_code.headers["location"] == "/?auth_error=missing_code"


def test_google_oauth_callback_provisions_user_and_rejects_unverified_or_blocked_signup(
    monkeypatch,
):
    monkeypatch.setenv("BASELINEX_GOOGLE_CLIENT_ID", "g-client-id")
    monkeypatch.setenv("BASELINEX_GOOGLE_CLIENT_SECRET", "g-secret-super-sensitive")
    monkeypatch.setenv("BASELINEX_AUTH_REQUIRED", "true")

    verified_flag = True

    def mock_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == GOOGLE_TOKEN_URL:
            return httpx.Response(
                200,
                json={"access_token": "google-access-token-secret", "token_type": "Bearer"},
            )
        if url == GOOGLE_USERINFO_URL:
            assert request.headers.get("Authorization") == "Bearer google-access-token-secret"
            return httpx.Response(
                200,
                json={
                    "sub": "google-sub-9991",
                    "email": "Grace.Hopper@Navy.Mil",
                    "email_verified": verified_flag,
                    "name": "Grace Hopper",
                },
            )
        raise AssertionError(f"Unexpected URL requested: {url}")

    app.state.oauth_http_transport = httpx.MockTransport(mock_handler)
    try:
        # 1. Unverified email rejected
        verified_flag = False
        unverified_client = TestClient(app)
        start_res = unverified_client.get(
            "/api/auth/oauth/google/start", follow_redirects=False
        )
        state = parse_qs(urlparse(start_res.headers["location"]).query)["state"][0]
        unverified_cb = unverified_client.get(
            f"/api/auth/oauth/google/callback?code=g-code-1&state={state}",
            follow_redirects=False,
        )
        assert unverified_cb.status_code == 302
        assert unverified_cb.headers["location"] == "/?auth_error=unverified_email"

        # 2. Signup disabled rejects brand-new OAuth account
        verified_flag = True
        monkeypatch.setenv("BASELINEX_ALLOW_SIGNUP", "false")
        start_res2 = unverified_client.get(
            "/api/auth/oauth/google/start", follow_redirects=False
        )
        state2 = parse_qs(urlparse(start_res2.headers["location"]).query)["state"][0]
        disabled_cb = unverified_client.get(
            f"/api/auth/oauth/google/callback?code=g-code-2&state={state2}",
            follow_redirects=False,
        )
        assert disabled_cb.status_code == 302
        assert disabled_cb.headers["location"] == "/?auth_error=signup_disabled"

        # 3. Valid verified signup creates user, identity link, and session cookie
        monkeypatch.setenv("BASELINEX_ALLOW_SIGNUP", "true")
        oauth_client = TestClient(app)
        start_res3 = oauth_client.get(
            "/api/auth/oauth/google/start", follow_redirects=False
        )
        state3 = parse_qs(urlparse(start_res3.headers["location"]).query)["state"][0]
        cb_res = oauth_client.get(
            f"/api/auth/oauth/google/callback?code=g-code-3&state={state3}",
            follow_redirects=False,
        )
        assert cb_res.status_code == 302
        assert cb_res.headers["location"] == "/"

        raw_cookies = "; ".join(cb_res.headers.get_list("set-cookie")).lower()
        assert f"{SESSION_COOKIE_NAME}=" in raw_cookies
        assert "g-secret-super-sensitive" not in raw_cookies
        assert "google-access-token-secret" not in raw_cookies

        # Session authenticates /api/auth/me and /api/usage
        me = oauth_client.get("/api/auth/me").json()
        assert me["authenticated"] is True
        assert me["user"]["email"] == "grace.hopper@navy.mil"
        assert me["user"]["full_name"] == "Grace Hopper"
        assert me["user"]["org_id"].startswith("grace.hopper-")
        assert "g-secret-super-sensitive" not in json.dumps(me)
        assert oauth_client.get("/api/usage").status_code == 200

        with _sqlite_session(_get_audit_db_path()) as conn:
            row = conn.execute(
                "SELECT provider, provider_subject, email FROM user_oauth_identities WHERE provider = 'google'"
            ).fetchone()
            assert row is not None
            assert row["provider_subject"] == "google-sub-9991"
            assert row["email"] == "grace.hopper@navy.mil"
    finally:
        app.state.oauth_http_transport = None


def test_github_oauth_refuses_automatic_link_to_unverified_password_account(
    monkeypatch,
):
    monkeypatch.setenv("BASELINEX_GITHUB_OAUTH_CLIENT_ID", "gh-client-1")
    monkeypatch.setenv("BASELINEX_GITHUB_OAUTH_CLIENT_SECRET", "gh-secret-dont-leak")
    monkeypatch.setenv("BASELINEX_AUTH_REQUIRED", "true")

    # Pre-create an email/password account in Acme Corp
    reg_client = TestClient(app)
    reg = reg_client.post(
        "/api/auth/register",
        json={
            "email": "octocat@acme.dev",
            "password": "StrongPassword!88",
            "full_name": "Original Octocat",
            "org_name": "Acme Robotics",
            "workspace_name": "Firmware",
        },
    )
    assert reg.status_code == 201
    existing_user_id = reg.json()["user"]["id"]

    def mock_gh_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == GITHUB_TOKEN_URL:
            return httpx.Response(
                200,
                json={"access_token": "ghu_secret_oauth_token", "token_type": "bearer"},
            )
        if url == GITHUB_USER_URL:
            assert request.headers.get("Authorization") == "Bearer ghu_secret_oauth_token"
            return httpx.Response(
                200,
                json={"id": 424242, "login": "octocat", "name": "The Octocat"},
            )
        if url == GITHUB_EMAILS_URL:
            return httpx.Response(
                200,
                json=[
                    {"email": "unverified@other.com", "primary": False, "verified": False},
                    {"email": "secondary@acme.dev", "primary": False, "verified": True},
                    {"email": "Octocat@Acme.dev", "primary": True, "verified": True},
                ],
            )
        raise AssertionError(f"Unexpected URL requested: {url}")

    app.state.oauth_http_transport = httpx.MockTransport(mock_gh_handler)
    try:
        gh_client = TestClient(app)
        start_res = gh_client.get("/api/auth/oauth/github/start", follow_redirects=False)
        assert start_res.status_code == 302
        state = parse_qs(urlparse(start_res.headers["location"]).query)["state"][0]

        cb_res = gh_client.get(
            f"/api/auth/oauth/github/callback?code=gh-code-9&state={state}",
            follow_redirects=False,
        )
        assert cb_res.status_code == 302
        assert cb_res.headers["location"] == "/"

        me = gh_client.get("/api/auth/me").json()
        assert me["authenticated"] is True
        assert me["user"]["id"] == existing_user_id
        assert me["user"]["org_id"] == reg.json()["user"]["org_id"]
        assert me["user"]["workspace_id"] == "firmware"

        usage = gh_client.get("/api/usage")
        assert usage.status_code == 200
        assert usage.json()["org_id"] == reg.json()["user"]["org_id"]
        assert cb_res.headers["location"] == "/?auth_error=account_link_required"
        assert gh_client.get("/api/auth/me").json()["authenticated"] is False
        with _sqlite_session(_get_audit_db_path()) as conn:
            assert conn.execute("SELECT 1 FROM user_oauth_identities WHERE user_id = ?",
                                (existing_user_id,)).fetchone() is None
    finally:
        app.state.oauth_http_transport = None


def test_oauth_token_exchange_error_never_leaks_client_secret(monkeypatch):
    monkeypatch.setenv("BASELINEX_GOOGLE_CLIENT_ID", "g-client-leak-test")
    monkeypatch.setenv("BASELINEX_GOOGLE_CLIENT_SECRET", "SUPER_SECRET_DO_NOT_ECHO")

    def failing_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            json={
                "error": "invalid_client",
                "error_description": "Rejected secret SUPER_SECRET_DO_NOT_ECHO",
            },
        )

    app.state.oauth_http_transport = httpx.MockTransport(failing_handler)
    try:
        err_client = TestClient(app)
        err_client.cookies.set(OAUTH_STATE_COOKIE_NAME, "good-state")
        res = err_client.get(
            "/api/auth/oauth/google/callback?code=bad&state=good-state",
            headers={"Accept": "application/json"},
            follow_redirects=False,
        )
        assert res.status_code == 400
        body_text = res.text
        assert res.json()["auth_error"] == "token_exchange_failed"
        assert "SUPER_SECRET_DO_NOT_ECHO" not in body_text
    finally:
        app.state.oauth_http_transport = None
