import httpx
import pytest

from app.main import app
from app import runner_gateway
from app.services import runner_client, modernizer


def test_runner_requires_operator_config(monkeypatch):
    with pytest.raises(runner_client.RunnerError):
        runner_client.runner_config()
    monkeypatch.setenv("BASELINEX_RUNNER_URL", "http://runner.example")
    monkeypatch.setenv("BASELINEX_RUNNER_TOKEN", "x" * 32)
    with pytest.raises(runner_client.RunnerError):
        runner_client.runner_config()


def test_docker_command_requires_gvisor_and_has_no_host_mounts():
    argv = runner_gateway._docker_command("test-job", "baselinex-runner:test")
    for flag in ("--runtime=runsc", "--network=none", "--read-only",
                 "--cap-drop=ALL", "--security-opt=no-new-privileges",
                 "--memory=768m", "--pids-limit=96", "--user=10001:10001"):
        assert flag in argv
    assert "-v" not in argv
    assert "--privileged" not in argv
    assert "--env" not in argv


async def test_gateway_requires_token_before_running(monkeypatch):
    monkeypatch.setenv("BASELINEX_RUNNER_TOKEN", "x" * 32)
    monkeypatch.setenv("BASELINEX_RUNNER_IMAGE", "baselinex-runner:test")
    monkeypatch.setattr(runner_gateway, "_execute", lambda *_: pytest.fail("must not execute"))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=runner_gateway.app),
                                 base_url="http://test") as client:
        assert (await client.post("/v1/execute", json={})).status_code == 401
        assert (await client.post("/v1/execute", json={},
                                  headers={"Authorization": "Bearer " + "x" * 32})).status_code == 422


async def test_cloud_runner_failure_never_falls_back(monkeypatch, configure_scoped_keys):
    monkeypatch.setenv("BASELINEX_CLOUD_MODE", "true")
    monkeypatch.setenv("BASELINEX_RUNNER_URL", "https://runner.example")
    monkeypatch.setenv("BASELINEX_RUNNER_TOKEN", "x" * 32)
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")
    configure_scoped_keys(["test-key"])

    def unavailable(_job):
        raise runner_client.RunnerError("offline")

    def _execute_python_parity_sync(*_args):
        pytest.fail("Cloud must not execute submitted code locally")

    monkeypatch.setattr(runner_client, "run_remote", unavailable)
    monkeypatch.setattr(modernizer, "_execute_python_parity_sync", _execute_python_parity_sync)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as client:
        res = await client.post("/api/modernize/run", headers={"X-API-Key": "test-key"},
                                json={"file_path": "a.py", "legacy_code": "print(1)"})
    assert res.status_code == 503


async def test_cloud_dispatches_parity_and_trace_remotely(monkeypatch, mock_isolated_runner, configure_scoped_keys):
    monkeypatch.setenv("BASELINEX_CLOUD_MODE", "true")
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")
    configure_scoped_keys(["test-key"])
    original = runner_client.run_remote
    operations = []
    def record(job):
        operations.append(job.operation)
        return original(job)
    monkeypatch.setattr(runner_client, "run_remote", record)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as client:
        res = await client.post("/api/modernize/run", headers={"X-API-Key": "test-key"},
                                json={"file_path": "a.py", "legacy_code": "print(1)"})
    assert res.status_code == 200
    assert res.json()["parity"]["runner_backend"] == "remote_isolated_runner"
    assert operations == ["parity", "trace"]
