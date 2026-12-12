import json
import httpx
import pytest

from app.main import app


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


async def test_readiness_and_health_report_key_mode_without_leaking_secrets(client, monkeypatch, configure_scoped_keys):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("BASELINEX_LLM_API_KEY", raising=False)
    monkeypatch.delenv("BASELINEX_OFFLINE_MODE", raising=False)
    monkeypatch.delenv("BASELINEX_CLOUD_MODE", raising=False)

    # 1) Offline mode when no AI key is configured
    r_offline = await client.get("/api/modernize/readiness")
    assert r_offline.status_code == 200
    b_offline = r_offline.json()
    assert b_offline["key_mode"] == "offline_mode"
    assert b_offline["key_mode_label"] == "Offline mode"
    assert b_offline["ai_configured"] is False
    assert b_offline["runner_ready"] is True

    # 2) Operator-provided AI key
    op_secret = "AIzaSyOperatorSecretShouldNotLeak999"
    monkeypatch.setenv("GEMINI_API_KEY", op_secret)
    r_op = await client.get("/api/modernize/readiness")
    assert r_op.status_code == 200
    assert r_op.json()["key_mode"] == "operator_provided"
    assert r_op.json()["key_mode_label"] == "Operator-provided AI key"
    assert r_op.json()["ai_configured"] is True
    assert op_secret not in r_op.text

    h_op = await client.get("/api/health")
    assert h_op.status_code == 200
    assert h_op.json()["key_mode_label"] == "Operator-provided AI key"
    assert op_secret not in h_op.text

    # 3) BYO request key overrides operator key without exposing secret
    byo_secret = "sk-byo-user-secret-000"
    r_byo = await client.get(
        "/api/modernize/readiness",
        headers={"X-BaseLineX-Llm-Api-Key": byo_secret},
    )
    assert r_byo.status_code == 200
    assert r_byo.json()["key_mode"] == "byo_request_key"
    assert r_byo.json()["key_mode_label"] == "BYO request key"
    assert byo_secret not in r_byo.text

    # 4) Cloud mode without isolated runner surfaces runner_ready=False
    monkeypatch.setenv("BASELINEX_CLOUD_MODE", "true")
    configure_scoped_keys(["cloud-readiness-key"])
    h_cloud = await client.get("/api/health")
    assert h_cloud.status_code == 200
    assert h_cloud.json()["runner_ready"] is False
    assert any("runner" in w.lower() for w in h_cloud.json()["readiness_warnings"])

    r_cloud = await client.get(
        "/api/modernize/readiness",
        headers={"X-API-Key": "cloud-readiness-key"},
    )
    assert r_cloud.status_code == 200
    assert r_cloud.json()["runner_ready"] is False
    assert any("runner" in w.lower() for w in r_cloud.json()["warnings"])


async def test_require_ai_key_returns_503_instead_of_simulated_pass(client, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("BASELINEX_LLM_API_KEY", raising=False)
    monkeypatch.delenv("BASELINEX_OFFLINE_MODE", raising=False)
    monkeypatch.setenv("BASELINEX_REQUIRE_AI_KEY", "true")

    res = await client.post(
        "/api/modernize/run",
        json={
            "file_path": "mod.py",
            "legacy_code": "print(1)\n",
            "target_runtime": "Python 3.12",
        },
    )
    assert res.status_code == 503
    assert "provider key" in res.json()["detail"].lower()


async def test_empty_single_file_returns_422_while_batch_handles_empty_files(client, monkeypatch):
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)

    # Single-file empty source -> 422
    single_empty = await client.post(
        "/api/modernize/run",
        json={"file_path": "empty.py", "legacy_code": "   \n", "target_runtime": "Python 3.12"},
    )
    assert single_empty.status_code == 422

    # Repository batch containing empty __init__.py + valid calc.py succeeds without 422
    batch_res = await client.post(
        "/api/modernize/batch-stream",
        json={
            "stop_on_failure": True,
            "repo_files": {"pkg/__init__.py": "", "pkg/calc.py": "print(42)\n"},
            "files": [
                {"relative_path": "pkg/__init__.py", "source_code": "", "target_runtime": "Python 3.12"},
                {
                    "relative_path": "pkg/calc.py",
                    "source_code": "print(42)\n",
                    "target_runtime": "Python 3.12",
                },
            ],
        },
    )
    assert batch_res.status_code == 200
    assert "event: batch_finished" in batch_res.text
    assert "event: batch_paused" not in batch_res.text
    assert '"skipped_empty": true' in batch_res.text
    assert '"verified_count": 1' in batch_res.text
