from fastapi.testclient import TestClient

from app.main import app


def test_cloud_rejects_legacy_unscoped_keys(monkeypatch):
    monkeypatch.setenv("BASELINEX_CLOUD_MODE", "true")
    monkeypatch.setenv("BASELINEX_API_KEYS", "legacy-secret")
    assert TestClient(app).get("/api/usage", headers={"X-API-Key": "legacy-secret"}).status_code == 401


def test_scoped_key_cannot_override_tenant_or_actor(monkeypatch, configure_scoped_keys):
    monkeypatch.setenv("BASELINEX_CLOUD_MODE", "true")
    configure_scoped_keys(["key-a"], "org_a", "ws_a", "automation")
    c = TestClient(app)
    headers = {"X-API-Key": "key-a", "X-BaseLineX-Org-Id": "org_b",
               "X-BaseLineX-Workspace-Id": "ws_b", "X-BaseLineX-Actor": "forged"}
    res = c.get("/api/usage?org_id=org_b&workspace_id=ws_b", headers=headers)
    assert res.status_code == 200
    assert res.json()["org_id"] == "org_a"
    assert res.json()["workspace_id"] == "ws_a"
    audit = c.get("/api/audit/runs?org_id=org_b", headers=headers)
    assert audit.status_code == 200
    assert audit.json()["runs"] == []


def test_invalid_scoped_config_fails_closed(monkeypatch):
    monkeypatch.setenv("BASELINEX_SCOPED_API_KEYS", '{"invalid": {}}')
    assert TestClient(app).get("/api/usage", headers={"X-API-Key": "invalid"}).status_code == 401


def test_same_display_name_does_not_join_existing_tenant():
    clients = [TestClient(app), TestClient(app)]
    users = []
    for i, c in enumerate(clients):
        r = c.post("/api/auth/register", json={
            "email": f"user{i}@example.com", "password": "StrongPassword!123",
            "full_name": "Test User", "org_name": "Shared Name", "workspace_name": "Core",
        })
        assert r.status_code == 201
        users.append(r.json()["user"])
    assert users[0]["org_id"] != users[1]["org_id"]
    r = clients[1].get("/api/usage", params={"org_id": users[0]["org_id"]})
    assert r.status_code == 200
    assert r.json()["org_id"] == users[1]["org_id"]


def test_database_and_environment_keys_resolve_independent_tenants(monkeypatch, configure_scoped_keys):
    import hashlib
    from app.cloud.gcp_sync import _get_audit_db_path, _sqlite_session

    monkeypatch.setenv("BASELINEX_CLOUD_MODE", "true")
    configure_scoped_keys(["operator-key"], "org_env", "ws_env", "operator")
    token = "blx_live_test_fixture_with_sufficient_entropy"
    with _sqlite_session(_get_audit_db_path()) as conn, conn:
        conn.execute(
            "INSERT INTO api_keys (id, key_hash, key_prefix, label, org_id, workspace_id, created_by, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("key_test", hashlib.sha256(token.encode()).hexdigest(), "blx_live_", "test",
             "org_db", "ws_db", "tester", "2026-01-01"),
        )
    client = TestClient(app)
    for key, org in [(token, "org_db"), ("operator-key", "org_env")]:
        response = client.get("/api/usage", headers={"Authorization": f"Bearer {key}"})
        assert response.status_code == 200
        assert response.json()["org_id"] == org
    with _sqlite_session(_get_audit_db_path()) as conn, conn:
        conn.execute("UPDATE api_keys SET revoked = 1 WHERE id = ?", ("key_test",))
    assert client.get("/api/usage", headers={"X-API-Key": token}).status_code == 401
