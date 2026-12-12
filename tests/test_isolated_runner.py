import asyncio
import json
import subprocess
import time
import httpx
import pytest
from fastapi import HTTPException

from app.main import app
from app import runner_gateway
from app.runner_gateway import (
    TenantConcurrencyLimiter,
    cleanup_orphan_containers,
    compute_hmac_signature,
    verify_hmac_signature,
)
from app.services import modernizer, runner_client
from app.services.runner_client import RunnerClientError, verify_response_signature


def test_runner_requires_operator_config(monkeypatch):
    with pytest.raises(runner_client.RunnerError):
        runner_client.runner_config()
    monkeypatch.setenv("BASELINEX_RUNNER_URL", "http://runner.example")
    monkeypatch.setenv("BASELINEX_RUNNER_TOKEN", "x" * 32)
    with pytest.raises(runner_client.RunnerError):
        runner_client.runner_config()


def test_docker_command_requires_gvisor_and_has_no_host_mounts():
    argv = runner_gateway._docker_command("test-job", "baselinex-runner:test", "org-1:ws-2")
    for flag in ("--runtime=runsc", "--network=none", "--read-only",
                 "--cap-drop=ALL", "--security-opt=no-new-privileges",
                 "--memory=768m", "--pids-limit=96", "--user=10001:10001",
                 "baselinex.runner=true", "baselinex.tenant=org-1:ws-2"):
        assert flag in argv
    assert "-v" not in argv
    assert "--privileged" not in argv
    assert "--env" not in argv
    assert "nofile=256:256" in argv
    assert "/tmp:rw,nosuid,nodev,size=128m,mode=1777" in argv
    # A finite file-size limit kills .NET's sparse W^X JIT mapping at startup.
    # Actual storage remains bounded by tmpfs and the read-only root above.
    assert not any(arg.startswith("fsize=") for arg in argv)


async def test_gateway_requires_token_and_hmac_before_running(monkeypatch):
    token = "x" * 32
    monkeypatch.setenv("BASELINEX_RUNNER_TOKEN", token)
    monkeypatch.setenv("BASELINEX_RUNNER_IMAGE", "baselinex-runner:test")
    monkeypatch.setattr(runner_gateway, "_execute", lambda *_: pytest.fail("must not execute"))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=runner_gateway.app),
                                 base_url="http://test") as client:
        # Missing Authorization header -> 401
        assert (await client.post("/v1/execute", json={})).status_code == 401
        # Valid Bearer token but missing HMAC signature headers -> 401
        assert (await client.post(
            "/v1/execute",
            content=b"{}",
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        )).status_code == 401
        # Valid Bearer token + valid HMAC signature on invalid RunnerRequest -> 422
        body = b"{}"
        ts = int(time.time())
        sig = compute_hmac_signature(token, ts, body)
        assert (await client.post(
            "/v1/execute",
            content=body,
            headers={
                "Authorization": "Bearer " + token,
                "Content-Type": "application/json",
                "X-BaseLineX-Timestamp": str(ts),
                "X-BaseLineX-Signature": sig,
            },
        )).status_code == 422


def test_hmac_signature_roundtrip_and_tamper_rejection():
    secret = "test-runner-signing-secret"
    body = b'{"language":"python","org_id":"org-1"}'
    now_ts = int(time.time())

    sig = compute_hmac_signature(secret, now_ts, body)
    assert verify_hmac_signature(secret, str(now_ts), sig, body, max_skew_s=60) is True
    assert verify_hmac_signature(secret, str(now_ts), sig, body + b" ", max_skew_s=60) is False
    assert verify_hmac_signature(secret, str(now_ts - 120), sig, body, max_skew_s=60) is False

    headers = httpx.Headers({
        "X-BaseLineX-Timestamp": str(now_ts),
        "X-BaseLineX-Signature": sig,
    })
    verify_response_signature(secret, headers, body, max_skew_s=60)

    with pytest.raises(RunnerClientError):
        verify_response_signature(secret, headers, b'{"tampered":true}', max_skew_s=60)
    with pytest.raises(RunnerClientError):
        verify_response_signature(secret, httpx.Headers({}), body, max_skew_s=60)
    stale_headers = httpx.Headers({
        "X-BaseLineX-Timestamp": str(now_ts - 120),
        "X-BaseLineX-Signature": compute_hmac_signature(secret, now_ts - 120, body),
    })
    with pytest.raises(RunnerClientError):
        verify_response_signature(secret, stale_headers, body, max_skew_s=60)


def test_run_remote_signs_request_and_verifies_gateway_response(monkeypatch):
    token = "t" * 32
    signing_secret = "s" * 32
    monkeypatch.setenv("BASELINEX_RUNNER_URL", "https://runner.example")
    monkeypatch.setenv("BASELINEX_RUNNER_TOKEN", token)
    monkeypatch.setenv("BASELINEX_RUNNER_SIGNING_SECRET", signing_secret)
    monkeypatch.setenv("BASELINEX_RUNNER_IMAGE", "baselinex-runner:test")

    sample_result = {
        "baseline_exit_code": 0,
        "modernized_exit_code": 0,
        "baseline_stdout": "ok\n",
        "modernized_stdout": "ok\n",
        "stdout_exact_match": True,
        "tests_passed": True,
        "parity_verified": True,
        "runner_backend": "local_isolated_subprocess",
    }

    def fake_execute(job, _image, tenant_key="org_default:ws_default"):
        assert tenant_key == "org_acme:ws_prod"
        return json.dumps(sample_result).encode("utf-8")

    monkeypatch.setattr(runner_gateway, "_execute", fake_execute)

    captured_requests: list[httpx.Request] = []

    def asgi_bridge_handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)

        async def _call_gateway():
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=runner_gateway.app),
                base_url="https://runner.example",
            ) as async_client:
                return await async_client.post(
                    request.url.path,
                    content=request.content,
                    headers=dict(request.headers),
                )

        async_resp = asyncio.run(_call_gateway())
        return httpx.Response(
            status_code=async_resp.status_code,
            headers=async_resp.headers,
            content=async_resp.content,
        )

    real_httpx_client = httpx.Client

    def patched_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(asgi_bridge_handler)
        return real_httpx_client(*args, **kwargs)

    monkeypatch.setattr(runner_client.httpx, "Client", patched_client)

    req = runner_client.RunnerRequest(
        operation="parity",
        runtime="python",
        legacy_code="print('ok')",
        modernized_code="print('ok')",
        file_path="app.py",
        org_id="org_acme",
        workspace_id="ws_prod",
    )
    res = runner_client.run_remote(req)
    assert res == {**sample_result, "runner_revision": None}
    assert len(captured_requests) == 1
    assert "x-baselinex-timestamp" in captured_requests[0].headers
    assert "x-baselinex-signature" in captured_requests[0].headers

    # Tampered response from gateway must raise RunnerClientError (subclass of RunnerError)
    def tampered_handler(_request: httpx.Request) -> httpx.Response:
        resp_body = b'{"parity_verified":true}'
        ts = int(time.time())
        sig = compute_hmac_signature(signing_secret, ts, resp_body)
        return httpx.Response(
            200,
            content=b'{"parity_verified":false}',
            headers={
                "X-BaseLineX-Timestamp": str(ts),
                "X-BaseLineX-Signature": sig,
            },
        )

    def patched_tamper_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(tampered_handler)
        return real_httpx_client(*args, **kwargs)

    monkeypatch.setattr(runner_client.httpx, "Client", patched_tamper_client)
    with pytest.raises(RunnerClientError):
        runner_client.run_remote(req)


def test_cleanup_orphan_containers_removes_tagged_ids_and_handles_missing_cli(monkeypatch):
    calls: list[list[str]] = []
    seen_kwargs: list[dict] = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        seen_kwargs.append(kwargs)
        if cmd[1] == "ps":
            return subprocess.CompletedProcess(cmd, 0, stdout="cid_101\ncid_202\n", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    removed = cleanup_orphan_containers(timeout_s=5.0)
    assert removed == ["cid_101", "cid_202"]
    assert calls[0][:4] == ["docker", "ps", "-aq", "--filter"]
    assert calls[0][4] == "label=baselinex.runner=true"
    assert calls[1] == ["docker", "rm", "-f", "cid_101", "cid_202"]
    assert all(kw.get("stdin") is subprocess.DEVNULL and kw.get("timeout") == 5.0 for kw in seen_kwargs)

    def raise_missing(*_args, **_kwargs):
        raise FileNotFoundError("docker not installed")

    monkeypatch.setattr(subprocess, "run", raise_missing)
    assert cleanup_orphan_containers(timeout_s=2.0) == []

    def raise_timeout(cmd, **_kwargs):
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=2.0)

    monkeypatch.setattr(subprocess, "run", raise_timeout)
    assert cleanup_orphan_containers(timeout_s=2.0) == []


async def test_tenant_concurrency_limiter_enforces_429_without_blocking_other_tenants():
    test_limiter = TenantConcurrencyLimiter(max_concurrency=2, acquire_timeout_s=0.05)

    sem_a1 = await test_limiter.acquire("org-a:ws-1")
    sem_a2 = await test_limiter.acquire("org-a:ws-1")

    with pytest.raises(HTTPException) as exc_info:
        await test_limiter.acquire("org-a:ws-1")
    assert exc_info.value.status_code == 429

    # Different tenant remains unblocked
    sem_b1 = await test_limiter.acquire("org-b:ws-1")
    sem_b1.release()

    sem_a1.release()
    sem_a3 = await test_limiter.acquire("org-a:ws-1")
    sem_a3.release()
    sem_a2.release()


async def test_gateway_returns_429_when_tenant_concurrency_saturated(monkeypatch):
    token = "k" * 32
    monkeypatch.setenv("BASELINEX_RUNNER_TOKEN", token)
    monkeypatch.setenv("BASELINEX_RUNNER_IMAGE", "baselinex-runner:test")
    monkeypatch.setenv("BASELINEX_RUNNER_MAX_CONCURRENCY_PER_TENANT", "1")
    monkeypatch.setenv("BASELINEX_RUNNER_ACQUIRE_TIMEOUT_S", "0.05")

    entered = asyncio.Event()
    release_exec = asyncio.Event()
    loop = asyncio.get_running_loop()

    def slow_execute(_job, _image, _tenant_key="org_default:ws_default"):
        loop.call_soon_threadsafe(entered.set)
        fut = asyncio.run_coroutine_threadsafe(release_exec.wait(), loop)
        fut.result(timeout=5.0)
        return b'{"ok":true}'

    monkeypatch.setattr(runner_gateway, "_execute", slow_execute)

    def signed_headers(body: bytes) -> dict[str, str]:
        ts = int(time.time())
        return {
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
            "X-BaseLineX-Timestamp": str(ts),
            "X-BaseLineX-Signature": compute_hmac_signature(token, ts, body),
        }

    payload_a = json.dumps({
        "operation": "parity",
        "runtime": "python",
        "legacy_code": "print(1)",
        "modernized_code": "print(1)",
        "file_path": "a.py",
        "org_id": "org-sat",
        "workspace_id": "ws-1",
    }).encode("utf-8")

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=runner_gateway.app),
        base_url="http://test",
    ) as client:
        first_task = asyncio.create_task(
            client.post("/v1/execute", content=payload_a, headers=signed_headers(payload_a))
        )
        await entered.wait()
        second_res = await client.post(
            "/v1/execute", content=payload_a, headers=signed_headers(payload_a)
        )
        assert second_res.status_code == 429
        release_exec.set()
        first_res = await first_task
        assert first_res.status_code == 200
        assert "x-baselinex-signature" in first_res.headers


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
