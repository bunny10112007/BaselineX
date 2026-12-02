import httpx
import pytest

from app.core.auth import (
    AUTH_ERROR_DETAIL,
    get_configured_api_keys,
    is_api_key_auth_enabled,
)
from app.main import app


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


def test_configured_api_keys_parses_whitespace_and_ignores_blanks(monkeypatch):
    monkeypatch.delenv("BASELINEX_API_KEYS", raising=False)
    assert get_configured_api_keys() == ()
    assert is_api_key_auth_enabled() is False

    monkeypatch.setenv("BASELINEX_API_KEYS", " ,   , \t ")
    assert get_configured_api_keys() == ()
    assert is_api_key_auth_enabled() is False

    monkeypatch.setenv("BASELINEX_API_KEYS", "  key_one , , key_two, key_one  ")
    assert get_configured_api_keys() == ("key_one", "key_two")
    assert is_api_key_auth_enabled() is True


async def test_open_dev_mode_allows_requests_and_resolves_tenant_context(client, monkeypatch):
    monkeypatch.setenv("BASELINEX_API_KEYS", " , ")
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")

    health_res = await client.get("/health")
    assert health_res.status_code == 200
    assert health_res.json()["auth_enabled"] is False

    run_res = await client.post(
        "/api/modernize/run",
        headers={
            "X-BaseLineX-Org-Id": "org_open",
            "X-BaseLineX-Workspace-Id": "ws_dev",
            "X-BaseLineX-Actor": "dev@local",
        },
        json={
            "file_path": "open_mod.py",
            "legacy_code": 'print("open-dev-ok")\n',
            "target_runtime": "Python 3.12",
        },
    )
    assert run_res.status_code == 200
    body = run_res.json()
    assert body["org_id"] == "org_open"
    assert body["workspace_id"] == "ws_dev"
    assert body["actor"] == "dev@local"

    audit_res = await client.get(
        "/api/audit/runs",
        headers={
            "X-BaseLineX-Org-Id": "org_open",
            "X-BaseLineX-Workspace-Id": "ws_dev",
        },
    )
    assert audit_res.status_code == 200
    assert len(audit_res.json()["runs"]) == 1


@pytest.mark.parametrize(
    "bad_headers",
    [
        {},
        {"X-API-Key": ""},
        {"X-API-Key": "wrong-secret"},
        {"Authorization": "Bearer wrong-secret"},
        {"Authorization": "Basic dXNlcjpwYXNz"},
        {"Authorization": "Bearer   "},
    ],
)
async def test_api_key_gate_rejects_missing_or_invalid_keys_with_401(
    client, monkeypatch, bad_headers: dict[str, str]
):
    monkeypatch.setenv("BASELINEX_API_KEYS", "alpha-key, beta-key ")
    monkeypatch.setenv("BASELINEX_CLOUD_MODE", "true")

    # Health endpoints remain accessible for readiness probes
    assert (await client.get("/health")).status_code == 200
    api_health = await client.get("/api/health")
    assert api_health.status_code == 200
    assert api_health.json()["auth_enabled"] is True

    # Protected /api/* endpoints fail closed with HTTP 401
    for method, url, kwargs in [
        ("GET", "/api/audit/runs", {}),
        ("GET", "/api/modernize/sample", {}),
        (
            "POST",
            "/api/modernize/run",
            {"json": {"file_path": "a.py", "legacy_code": "print(1)\n"}},
        ),
        (
            "POST",
            "/api/terminal/exec",
            {"json": {"session_id": "bx_auth", "command": "echo hi"}},
        ),
        ("GET", "/api/nonexistent-probe", {}),
    ]:
        res = await client.request(method, url, headers=bad_headers, **kwargs)
        assert res.status_code == 401
        assert res.json() == {"detail": AUTH_ERROR_DETAIL}
        assert res.headers.get("www-authenticate") == "Bearer"


async def test_api_key_gate_accepts_x_api_key_and_bearer_with_tenant_headers(
    client, monkeypatch, mock_isolated_runner, configure_scoped_keys
):
    configure_scoped_keys(["primary-key", "secondary-key"], "org_sec", "ws_prod", "secops")
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")
    monkeypatch.setenv("BASELINEX_CLOUD_MODE", "true")

    # 1. Authenticate via X-API-Key on modernize/run + tenant headers
    run_res = await client.post(
        "/api/modernize/run",
        headers={
            "X-API-Key": "primary-key",
            "X-BaseLineX-Org-Id": "org_sec",
            "X-BaseLineX-Workspace-Id": "ws_prod",
            "X-BaseLineX-Actor": "secops",
        },
        json={
            "file_path": "auth_ok.py",
            "legacy_code": 'print("auth-ok")\n',
            "target_runtime": "Python 3.12",
        },
    )
    assert run_res.status_code == 200
    assert run_res.json()["org_id"] == "org_sec"
    assert run_res.json()["workspace_id"] == "ws_prod"
    assert run_res.json()["actor"] == "secops"

    # 2. Authenticate via Authorization: Bearer <second_key> (case-insensitive scheme)
    audit_res = await client.get(
        "/api/audit/runs",
        headers={
            "Authorization": "bearer secondary-key",
            "X-BaseLineX-Org-Id": "org_sec",
            "X-BaseLineX-Workspace-Id": "ws_prod",
        },
    )
    assert audit_res.status_code == 200
    runs = audit_res.json()["runs"]
    assert len(runs) == 1
    assert runs[0]["file_path"] == "auth_ok.py"

    # 3. Authenticated request in cloud mode reaches cloud-mode 403 guard on /terminal/exec
    term_res = await client.post(
        "/api/terminal/exec",
        headers={"X-API-Key": "primary-key"},
        json={"session_id": "bx_cloud", "command": "echo hi"},
    )
    assert term_res.status_code == 403

    # 4. Authenticated request to unknown /api/* route reaches 404
    not_found = await client.get(
        "/api/nonexistent-probe",
        headers={"Authorization": "Bearer primary-key"},
    )
    assert not_found.status_code == 404
