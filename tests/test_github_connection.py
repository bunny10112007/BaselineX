import base64
from datetime import datetime, timedelta, timezone
import json
import sqlite3
from types import SimpleNamespace

from fastapi.testclient import TestClient
import httpx
import pytest

from app.core import db
from app.main import app
from app.services import github_connection


def _register_user(email: str, org_name: str, workspace_name: str) -> TestClient:
    tc = TestClient(app)
    res = tc.post(
        "/api/auth/register",
        json={
            "email": email,
            "password": "StrongPassword!123",
            "full_name": email.split("@")[0],
            "org_name": org_name,
            "workspace_name": workspace_name,
        },
    )
    assert res.status_code == 201, res.text
    return tc


def test_github_connection_requires_session_and_rejects_operator_api_keys(monkeypatch):
    monkeypatch.setenv("BASELINEX_API_KEYS", "operator-ci-key")

    anon = TestClient(app)
    assert anon.get("/api/github/connection").status_code == 401
    assert anon.post("/api/github/connection", json={"github_token": "ghp_x"}).status_code == 401
    assert anon.delete("/api/github/connection").status_code == 401
    assert anon.get("/api/github/repos/acme/app/access").status_code == 401

    # Operator API keys cannot act as user GitHub connections
    op_headers = {"X-API-Key": "operator-ci-key"}
    assert anon.get("/api/github/connection", headers=op_headers).status_code == 401
    assert anon.post("/api/github/connection", headers=op_headers, json={"github_token": "ghp_x"}).status_code == 401
    assert anon.get("/api/github/repos/acme/app/access", headers=op_headers).status_code == 401


def test_github_connection_lifecycle_encryption_and_repo_access(monkeypatch):
    secret_tok = "ghp_user_oauth_secret_token_98765"
    repo_perm_state = {"status": 200, "push": True}

    def _gh_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        auth = request.headers.get("authorization", "")
        if request.method == "GET" and path == "/user":
            if auth != f"Bearer {secret_tok}":
                return httpx.Response(401, json={"message": "Bad credentials"})
            return httpx.Response(200, json={"login": "octo-alice"}, headers={"X-OAuth-Scopes": "repo"})
        if request.method == "GET" and path == "/repos/acme/payroll":
            if auth != f"Bearer {secret_tok}":
                return httpx.Response(401, json={"message": "Bad credentials"})
            if repo_perm_state["status"] != 200:
                return httpx.Response(repo_perm_state["status"], json={"message": "Forbidden"})
            return httpx.Response(
                200,
                json={"full_name": "acme/payroll", "permissions": {"pull": True, "push": repo_perm_state["push"]}},
            )
        return httpx.Response(404, json={"message": "Not found"})

    app.state.github_http_transport = httpx.MockTransport(_gh_handler)
    try:
        alice = _register_user("alice@acme.io", "Acme", "Core")
        bob = _register_user("bob@beta.io", "Beta", "Pay")
        alice_user = alice.get("/api/auth/me").json()["user"]

        # Initial status: strictly {connected: False, login: None}
        init_res = alice.get("/api/github/connection")
        assert init_res.status_code == 200
        assert init_res.json() == {"connected": False, "login": None}

        # Repo access before connecting -> 409 with reconnect instruction
        missing_conn = alice.get("/api/github/repos/acme/payroll/access")
        assert missing_conn.status_code == 409
        assert "reconnect" in missing_conn.json()["detail"].lower()

        # Connect with invalid token -> 401, secret not leaked
        bad_conn = alice.post("/api/github/connection", json={"github_token": "ghp_wrong_secret"})
        assert bad_conn.status_code == 401
        assert "ghp_wrong_secret" not in bad_conn.text

        # Connect with valid token -> 200 strictly {connected: True, login: "octo-alice"}
        ok_conn = alice.post("/api/github/connection", json={"github_token": secret_tok})
        assert ok_conn.status_code == 200
        assert ok_conn.json() == {"connected": True, "login": "octo-alice"}
        assert secret_tok not in ok_conn.text

        # Verify DB stores encrypted ciphertext, never plaintext token
        with db.database_session(db._get_audit_db_path()) as conn:
            row = conn.execute("SELECT token_ciphertext, org_id, workspace_id FROM user_github_connections").fetchone()
            assert row is not None
            assert secret_tok not in str(row["token_ciphertext"])
            assert row["org_id"] == alice_user["org_id"]
            assert row["workspace_id"] == "core"

        # Forged tenant headers cannot access Alice's connection as Bob
        bob_status = bob.get(
            "/api/github/connection",
            headers={"X-BaseLineX-Org-Id": alice_user["org_id"], "X-BaseLineX-Workspace-Id": alice_user["workspace_id"]},
        )
        assert bob_status.status_code == 200
        assert bob_status.json() == {"connected": False, "login": None}

        # Live repo access check: 200 when authorized
        access_ok = alice.get("/api/github/repos/acme/payroll/access", params={"require_push": "true"})
        assert access_ok.status_code == 200
        assert access_ok.json() == {"repo_full_name": "acme/payroll", "authorized": True, "login": "octo-alice"}

        # Push permission revoked -> 403
        repo_perm_state["push"] = False
        no_push = alice.get("/api/github/repos/acme/payroll/access", params={"require_push": "true"})
        assert no_push.status_code == 403

        # Repo unauthorized -> 403
        repo_perm_state["status"] = 403
        repo_403 = alice.get("/api/github/repos/acme/payroll/access")
        assert repo_403.status_code == 403

        # Expired connection -> status is disconnected, repo access returns 409 reconnect
        past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        with db.database_session(db._get_audit_db_path()) as conn:
            conn.execute("UPDATE user_github_connections SET expires_at = ?", (past,))
        assert alice.get("/api/github/connection").json() == {"connected": False, "login": None}
        expired_access = alice.get("/api/github/repos/acme/payroll/access")
        assert expired_access.status_code == 409
        assert "reconnect" in expired_access.json()["detail"].lower()

        # Reconnect and disconnect cleanly
        assert alice.post("/api/github/connection", json={"github_token": secret_tok}).status_code == 200
        del_res = alice.delete("/api/github/connection")
        assert del_res.status_code == 200
        assert del_res.json() == {"connected": False, "login": None}
    finally:
        app.state.github_http_transport = None


def test_create_github_pr_using_connected_session_without_pat_in_payload(monkeypatch):
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)
    secret_tok = "ghp_connected_pr_token_555"

    source_code = "def add(a, b):\n    return a + b\nprint(add(2, 3))\n"
    pr_requests: list[tuple[str, str, dict | None]] = []

    def _gh_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        pr_requests.append((request.method, path, body))
        if request.method == "GET" and path == "/user":
            return httpx.Response(200, json={"login": "octo-dev"})
        if request.method == "GET" and path == "/repos/acme/service":
            return httpx.Response(200, json={"full_name": "acme/service", "permissions": {"pull": True, "push": True}})
        if request.method == "GET" and path.endswith("/git/ref/heads/main"):
            return httpx.Response(200, json={"object": {"sha": "base_commit_01"}})
        if request.method == "GET" and path == "/repos/acme/service/contents/calc.py":
            if request.url.params.get("ref") == "base_commit_01":
                return httpx.Response(
                    200,
                    json={
                        "sha": "blob01",
                        "encoding": "base64",
                        "content": base64.b64encode(source_code.encode("utf-8")).decode("ascii"),
                    },
                )
            return httpx.Response(200, json={"sha": "blob01"})
        if request.method == "GET" and "/contents/" in path:
            return httpx.Response(404, json={"message": "Not Found"})
        if request.method == "POST" and path.endswith("/git/refs"):
            return httpx.Response(201, json={"ref": body["ref"], "object": {"sha": body["sha"]}})
        if request.method == "PUT" and "/contents/" in path:
            return httpx.Response(201, json={"content": {"sha": "commit99"}})
        if request.method == "POST" and path.endswith("/pulls"):
            return httpx.Response(201, json={"html_url": "https://github.com/acme/service/pull/7", "number": 7})
        return httpx.Response(404)

    app.state.github_http_transport = httpx.MockTransport(_gh_handler)
    try:
        alice = _register_user("dev@acme.io", "Acme", "Service")
        run_res = alice.post(
            "/api/modernize/run",
            json={
                "file_path": "calc.py",
                "legacy_code": source_code,
                "target_runtime": "Python 3.12",
            },
        )
        assert run_res.status_code == 200
        report = run_res.json()

        # Unauthenticated without PAT -> 401
        anon = TestClient(app)
        assert (
            anon.post(
                "/api/modernize/create-github-pr",
                json={"report": report, "repo_full_name": "acme/service", "base_branch": "main"},
            ).status_code
            == 401
        )

        # Authenticated without GitHub connection -> 409 reconnect
        no_conn = alice.post(
            "/api/modernize/create-github-pr",
            json={"report": report, "repo_full_name": "acme/service", "base_branch": "main"},
        )
        assert no_conn.status_code == 409
        assert "reconnect" in no_conn.json()["detail"].lower()

        # Connect GitHub account and open PR without passing PAT in request body
        assert alice.post("/api/github/connection", json={"github_token": secret_tok}).status_code == 200
        pr_res = alice.post(
            "/api/modernize/create-github-pr",
            json={"report": report, "repo_full_name": "acme/service", "base_branch": "main"},
        )
        assert pr_res.status_code == 200, pr_res.text
        assert pr_res.json()["pr_number"] == 7
        assert secret_tok not in pr_res.text
        pull_calls = [b for m, p, b in pr_requests if m == "POST" and p.endswith("/pulls")]
        assert len(pull_calls) == 1 and pull_calls[0] is not None
        assert "(VERIFIED_PARITY)" in pull_calls[0]["title"]
        assert report["receipt_id"] in pull_calls[0]["body"]
        assert secret_tok not in pull_calls[0]["body"]
    finally:
        app.state.github_http_transport = None


def test_github_connection_works_with_postgres_stub(tmp_path, monkeypatch):
    from tests.test_db_persistence import PostgresStub

    monkeypatch.setenv("DATABASE_URL", "postgres://stub/test")
    driver = SimpleNamespace(
        connect=lambda *a, **kw: PostgresStub(tmp_path / "pg-gh-conn.db"),
        IntegrityError=sqlite3.IntegrityError,
        Error=sqlite3.Error,
        dict_row=dict,
    )
    monkeypatch.setattr(db, "import_module", lambda _name: driver)
    monkeypatch.setattr(db, "_initialized", set())

    saved = github_connection.store_user_github_connection(
        user_id="usr_1",
        org_id="org_pg",
        workspace_id="ws_pg",
        github_token="ghp_pg_token_123",
        github_login="pg-octo",
    )
    assert saved.connected is True
    assert saved.login == "pg-octo"
    token, login = github_connection.get_user_github_token("usr_1", org_id="org_pg", workspace_id="ws_pg")
    assert token == "ghp_pg_token_123"
    assert login == "pg-octo"
