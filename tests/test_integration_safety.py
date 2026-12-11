"""Integration failures must not create trusted evidence or free running slots."""

import asyncio
import hashlib
import hmac
import json
import threading
import time

import httpx
import pytest

from app import runner_gateway
from app.main import app
from app.services.github_pr_checker import (
    ParsedPullRequestEvent,
    PrChangedFile,
    evaluate_pull_request_files,
)
from app.services.runner_client import RunnerRequest


async def test_pr_checker_compares_base_behavior_and_separate_dependencies(monkeypatch):
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")
    event = ParsedPullRequestEvent(
        action="manual", repo_full_name="acme/demo", pr_number=1,
        head_sha="b" * 40, base_sha="a" * 40,
    )
    summary = await evaluate_pull_request_files(
        event,
        prefetched_files=[PrChangedFile(
            filename="maths.py", baseline_source="def f(x):\n    return x + 1\n",
            source_code="def f(x):\n    return x + 999\n",
        )], record_audit=False, publish_check_run=False,
    )
    assert summary.failed_count == 1
    assert not summary.results[0].parity_verified

    summary = await evaluate_pull_request_files(
        event,
        prefetched_files=[
            PrChangedFile(filename="main.py", baseline_source="import helper\nprint(helper.VALUE)\n",
                          source_code="import helper\nprint(helper.VALUE)\n"),
            PrChangedFile(filename="helper.py", baseline_source="VALUE = 1\n",
                          source_code="VALUE = 999\n"),
        ], record_audit=False, publish_check_run=False,
    )
    caller = next(result for result in summary.results if result.file_path == "main.py")
    assert not caller.passed


async def test_signed_webhook_cannot_select_unmapped_workspace(monkeypatch):
    secret = "webhook-secret"
    monkeypatch.setenv("BASELINEX_GITHUB_WEBHOOK_SECRET", secret)
    monkeypatch.setenv("BASELINEX_GITHUB_REPOSITORIES", '{"owner/workspace":["acme/demo"]}')
    body = json.dumps({
        "action": "opened", "repository": {"full_name": "acme/demo"},
        "number": 1, "pull_request": {"number": 1, "head": {"sha": "b" * 40, "ref": "feature"}, "base": {"sha": "a" * 40, "ref": "main"}},
    }).encode()
    signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        result = await client.post(
            "/api/github/webhook?org_id=victim&workspace_id=private", content=body,
            headers={"X-GitHub-Event": "pull_request", "X-Hub-Signature-256": signature},
        )
    assert result.status_code == 403


async def test_disconnecting_runner_caller_keeps_concurrency_slot(monkeypatch):
    token = "x" * 32
    monkeypatch.setenv("BASELINEX_RUNNER_TOKEN", token)
    monkeypatch.setenv("BASELINEX_RUNNER_IMAGE", "test-image")
    limiter = runner_gateway.TenantConcurrencyLimiter(max_concurrency=1, acquire_timeout_s=0.01)
    monkeypatch.setattr(runner_gateway, "limiter", limiter)
    started, release = threading.Event(), threading.Event()

    def execute(*_args):
        started.set()
        assert release.wait(5)
        return b'{}'

    monkeypatch.setattr(runner_gateway, "_execute", execute)
    job = RunnerRequest(operation="trace", runtime="python", file_path="a.py", legacy_code="", modernized_code="")
    body = job.model_dump_json().encode()
    timestamp = int(time.time())
    headers = {
        "Authorization": "Bearer " + token,
        "X-BaseLineX-Timestamp": str(timestamp),
        "X-BaseLineX-Signature": runner_gateway.compute_hmac_signature(token, timestamp, body),
    }
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=runner_gateway.app), base_url="http://test") as client:
        request = asyncio.create_task(client.post("/v1/execute", content=body, headers=headers))
        try:
            assert await asyncio.to_thread(started.wait, 2)
            request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await request
            blocked = await client.post("/v1/execute", content=body, headers=headers)
            assert blocked.status_code == 429
        finally:
            release.set()
        slot = await asyncio.wait_for(limiter.acquire("org_default:ws_default"), 2)
        slot.release()
