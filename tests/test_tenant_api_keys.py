import json
from fastapi.testclient import TestClient

from app.core.db import _get_audit_db_path, database_session
from app.main import app
from app.services.auth_service import API_KEY_PREFIX, hash_api_key
from app.services.modernizer import SAMPLE_LEGACY_CODE


def test_api_keys_require_verified_auth_and_gate_blocks_unverified(monkeypatch):
    monkeypatch.setenv("BASELINEX_LOGIN_GATE_ENABLED", "true")

    anon = TestClient(app)
    assert anon.get("/api/auth/api-keys").status_code == 401
    assert anon.post("/api/auth/api-keys", json={"label": "Anon Key"}).status_code == 401
    assert anon.delete("/api/auth/api-keys/key_missing").status_code == 401

    browser = TestClient(app)
    reg = browser.post(
        "/api/auth/register",
        json={
            "email": "keys@acme.io",
            "password": "StrongKeyPassword!1",
            "full_name": "Key Owner",
            "org_name": "Acme Keys",
            "workspace_name": "CI",
        },
    )
    assert reg.status_code == 201
    assert reg.json()["login_verified"] is False

    # Unverified session cannot list/create/revoke keys when login gate is enabled
    assert browser.get("/api/auth/api-keys").status_code == 403
    assert browser.post("/api/auth/api-keys", json={"label": "Pending"}).status_code == 403

    # Verify login unlocks API key management
    verify = browser.post(
        "/api/auth/verify-login",
        json={"password": "StrongKeyPassword!1"},
    )
    assert verify.status_code == 200
    assert browser.get("/api/auth/api-keys").json()["api_keys"] == []


def test_tenant_blx_live_api_key_lifecycle_isolation_and_revocation(monkeypatch, caplog):
    monkeypatch.setenv("BASELINEX_AUTH_REQUIRED", "true")
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")
    monkeypatch.setenv("BASELINEX_API_KEYS", "operator-ci-static-key")

    alice = TestClient(app)
    assert (
        alice.post(
            "/api/auth/register",
            json={
                "email": "alice@alpha.dev",
                "password": "AlicePassword!1",
                "full_name": "Alice Alpha",
                "org_name": "Alpha Org",
                "workspace_name": "Core",
            },
        ).status_code
        == 201
    )
    assert (
        alice.post(
            "/api/auth/login",
            json={"email": "alice@alpha.dev", "password": "AlicePassword!1"},
        ).status_code
        == 200
    )

    bob = TestClient(app)
    assert (
        bob.post(
            "/api/auth/register",
            json={
                "email": "bob@beta.dev",
                "password": "BobPassword!2",
                "full_name": "Bob Beta",
                "org_name": "Beta Org",
                "workspace_name": "Payments",
            },
        ).status_code
        == 201
    )
    assert (
        bob.post(
            "/api/auth/login",
            json={"email": "bob@beta.dev", "password": "BobPassword!2"},
        ).status_code
        == 200
    )

    alice_user = alice.get("/api/auth/me").json()["user"]
    bob_user = bob.get("/api/auth/me").json()["user"]
    assert alice_user["org_id"] != bob_user["org_id"]

    # Validation rejects blank label
    assert alice.post("/api/auth/api-keys", json={"label": "   "}).status_code == 400

    # Create blx_live_ key for Alice
    created = alice.post("/api/auth/api-keys", json={"label": "GitHub Actions CI"})
    assert created.status_code == 201, created.text
    created_body = created.json()
    raw_key = created_body["raw_key"]
    key_meta = created_body["api_key"]
    assert raw_key.startswith(API_KEY_PREFIX)
    assert key_meta["key_prefix"].startswith(API_KEY_PREFIX)
    assert raw_key not in key_meta["key_prefix"]
    assert key_meta["org_id"] == alice_user["org_id"]
    assert key_meta["workspace_id"] == "core"
    assert key_meta["revoked"] is False
    assert "key_hash" not in json.dumps(created_body)

    # DB stores SHA-256 hash only, never plaintext key
    with database_session(_get_audit_db_path()) as conn:
        db_row = conn.execute(
            "SELECT key_hash, key_prefix, org_id, workspace_id, revoked FROM api_keys WHERE id = ?",
            (key_meta["id"],),
        ).fetchone()
        assert db_row is not None
        assert db_row["key_hash"] == hash_api_key(raw_key)
        assert db_row["key_hash"] != raw_key
        assert raw_key not in str(db_row["key_prefix"])

    # List endpoint omits raw_key and key_hash
    listed = alice.get("/api/auth/api-keys")
    assert listed.status_code == 200
    assert len(listed.json()["api_keys"]) == 1
    assert raw_key not in listed.text
    assert "key_hash" not in listed.text

    # Authenticate via X-API-Key and Authorization: Bearer; locked to alpha-org/core even when spoofing headers/query
    machine = TestClient(app)
    mod_res = machine.post(
        "/api/modernize/run",
        headers={
            "X-API-Key": raw_key,
            "X-BaseLineX-Org-Id": bob_user["org_id"],
            "X-BaseLineX-Workspace-Id": "payments",
        },
        json={
            "file_path": "payroll.py",
            "legacy_code": SAMPLE_LEGACY_CODE,
            "target_runtime": "Python 3.12",
        },
    )
    assert mod_res.status_code == 200, mod_res.text
    assert mod_res.json()["org_id"] == alice_user["org_id"]
    assert mod_res.json()["workspace_id"] == "core"
    assert mod_res.json()["actor"] == f"api_key:{key_meta['id']}"

    usage_res = machine.get(
        f"/api/usage?org_id={bob_user['org_id']}&workspace_id={bob_user['workspace_id']}",
        headers={
            "Authorization": f"Bearer {raw_key}",
            "X-BaseLineX-Org-Id": bob_user["org_id"],
            "X-BaseLineX-Workspace-Id": "payments",
        },
    )
    assert usage_res.status_code == 200
    assert usage_res.json()["org_id"] == alice_user["org_id"]
    assert usage_res.json()["workspace_id"] == "core"
    assert usage_res.json()["verified_modules"] == 1
    assert raw_key not in usage_res.text

    # Static BASELINEX_API_KEYS operator key still works and honors explicit tenant headers
    op_usage = machine.get(
        "/api/usage",
        headers={
            "X-API-Key": "operator-ci-static-key",
            "X-BaseLineX-Org-Id": bob_user["org_id"],
            "X-BaseLineX-Workspace-Id": "payments",
        },
    )
    assert op_usage.status_code == 200
    assert op_usage.json()["org_id"] == bob_user["org_id"]
    assert op_usage.json()["workspace_id"] == "payments"
    assert op_usage.json()["verified_modules"] == 0

    # Cross-tenant isolation: Bob sees empty key list and cannot revoke Alice's key
    assert bob.get("/api/auth/api-keys").json()["api_keys"] == []
    cross_revoke = bob.delete(f"/api/auth/api-keys/{key_meta['id']}")
    assert cross_revoke.status_code == 404
    assert machine.get("/api/usage", headers={"X-API-Key": raw_key}).status_code == 200

    # Alice revokes her key -> subsequent usage fails with 401 even if auth flags disabled
    revoked = alice.delete(f"/api/auth/api-keys/{key_meta['id']}")
    assert revoked.status_code == 200
    assert revoked.json()["revoked"] is True

    listed_after = alice.get("/api/auth/api-keys").json()["api_keys"]
    assert listed_after[0]["revoked"] is True

    assert machine.get("/api/usage", headers={"X-API-Key": raw_key}).status_code == 401
    monkeypatch.delenv("BASELINEX_AUTH_REQUIRED", raising=False)
    monkeypatch.delenv("BASELINEX_API_KEYS", raising=False)
    assert machine.get("/api/usage", headers={"X-API-Key": raw_key}).status_code == 401
    assert raw_key not in caplog.text
