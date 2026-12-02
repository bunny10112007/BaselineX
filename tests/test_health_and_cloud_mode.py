import httpx
import pytest

from app.main import app


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


async def test_root_health_endpoint_reports_model_and_cloud_mode(client, monkeypatch):
    monkeypatch.delenv("BASELINEX_CLOUD_MODE", raising=False)
    monkeypatch.setenv("GEMINI_MODEL", "gemini-4-hydrogen")

    res = await client.get("/health")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    assert body["model"] == "gemini-4-hydrogen"
    assert body["cloud_mode"] is False

    monkeypatch.setenv("BASELINEX_CLOUD_MODE", "true")
    res_cloud = await client.get("/health")
    assert res_cloud.status_code == 200
    assert res_cloud.json()["cloud_mode"] is True


async def test_cloud_mode_blocks_terminal_exec_but_keeps_parity_sandbox_active(client, monkeypatch):
    monkeypatch.setenv("BASELINEX_CLOUD_MODE", "true")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)
    monkeypatch.setenv("BASELINEX_API_KEYS", "cloud-test-key")
    client.headers["X-API-Key"] = "cloud-test-key"

    term_res = await client.post(
        "/api/terminal/exec",
        json={"session_id": "bx_cloud", "command": "echo hello"},
    )
    assert term_res.status_code == 403
    assert "cloud mode" in term_res.json()["detail"].lower()

    parity_res = await client.post(
        "/api/modernize/run",
        json={
            "file_path": "cloud_smoke.py",
            "legacy_code": 'print("cloud-parity-ok")\n',
            "target_runtime": "Python 3.12",
        },
    )
    assert parity_res.status_code == 200
    report = parity_res.json()
    assert report["status"] == "VERIFIED_PARITY"
    assert report["parity"]["parity_verified"] is True


@pytest.mark.parametrize("flag", ["TRUE", "1", "Yes"])
async def test_cloud_mode_case_insensitive_blocks_terminal(client, monkeypatch, flag: str):
    monkeypatch.setenv("BASELINEX_CLOUD_MODE", flag)
    monkeypatch.setenv("BASELINEX_API_KEYS", "cloud-test-key")
    client.headers["X-API-Key"] = "cloud-test-key"
    res = await client.post(
        "/api/terminal/exec",
        json={"session_id": "bx_case", "command": "echo hi"},
    )
    assert res.status_code == 403


def test_terminal_session_cwds_is_bounded(monkeypatch):
    from app.routes import terminal

    terminal._session_cwds.clear()
    for idx in range(terminal.MAX_SESSIONS + 25):
        terminal._resolve_cwd(f"sess_{idx}", None)

    assert len(terminal._session_cwds) == terminal.MAX_SESSIONS
    assert "sess_0" not in terminal._session_cwds
    assert f"sess_{terminal.MAX_SESSIONS + 24}" in terminal._session_cwds


async def test_cloud_mode_blocks_apply_endpoint_with_403(client, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BASELINEX_CLOUD_MODE", "true")
    monkeypatch.setenv("BASELINEX_API_KEYS", "cloud-test-key")
    client.headers["X-API-Key"] = "cloud-test-key"

    target = tmp_path / "module.py"
    target.write_text("print('before')\n", encoding="utf-8")

    res = await client.post(
        "/api/modernize/apply",
        json={"target_path": "module.py", "modernized_code": "print('after')\n"},
    )
    assert res.status_code == 403
    assert "cloud mode" in res.json()["detail"].lower()
    assert target.read_text(encoding="utf-8") == "print('before')\n"


@pytest.mark.parametrize("auth_flag", [None, "false", "invalid"])
async def test_cloud_mode_requires_auth_even_when_flag_is_disabled(client, monkeypatch, auth_flag):
    monkeypatch.setenv("BASELINEX_CLOUD_MODE", "true")
    if auth_flag is None:
        monkeypatch.delenv("BASELINEX_AUTH_REQUIRED", raising=False)
    else:
        monkeypatch.setenv("BASELINEX_AUTH_REQUIRED", auth_flag)
    assert (await client.get("/health")).json()["auth_required"] is True
    assert (await client.get("/api/auth/me")).status_code == 200
    assert (await client.get("/api/audit/runs")).status_code == 401
    assert (await client.post("/api/modernize/run", json={
        "file_path": "example.py", "legacy_code": "print(1)"
    })).status_code == 401
