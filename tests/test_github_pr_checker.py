import base64
import hashlib
import hmac
import json
from typing import Any
import httpx
import pytest

from app.core.auth import AUTH_ERROR_DETAIL
from app.main import app
from app.services import github_pr_checker, modernizer
from app.services.tracer import ExecutionTraceSummary
from app.services.github_pr_checker import (
    MAX_PR_CHANGED_FILES,
    CheckRunPublishResult,
    FetchedPrFilesBundle,
    GitHubPrCheckError,
    ParsedPullRequestEvent,
    PrChangedFile,
    evaluate_pull_request_files,
    fetch_pr_changed_files_from_github,
    parse_pull_request_webhook,
    publish_github_check_run,
    verify_github_webhook_signature,
)


def _unchanged_file(**kwargs):
    """Explicit identical base/head fixtures for parity-preserving PR cases."""
    kwargs.setdefault("baseline_source", kwargs.get("source_code", ""))
    return PrChangedFile(**kwargs)


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


def _sign_body(secret: str, raw_body: bytes) -> str:
    digest = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def _sample_pr_payload(
    *,
    action: str = "opened",
    repo: str = "acme/legacy-core",
    pr_number: int = 42,
    head_sha: str = "a1b2c3d4e5f67890",
    installation_id: int | None = 9001,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "action": action,
        "number": pr_number,
        "repository": {"full_name": repo},
        "pull_request": {
            "number": pr_number,
            "html_url": f"https://github.com/{repo}/pull/{pr_number}",
            "head": {"sha": head_sha, "ref": "feat/modernize"},
            "base": {"ref": "main", "sha": "1111111111111111111111111111111111111111"},
        },
    }
    if installation_id is not None:
        payload["installation"] = {"id": installation_id}
    return payload


def _b64_json(text: str) -> dict[str, Any]:
    return {
        "encoding": "base64",
        "size": len(text.encode("utf-8")),
        "content": base64.b64encode(text.encode("utf-8")).decode("ascii"),
    }


async def test_webhook_returns_503_when_secret_unset(client, monkeypatch):
    monkeypatch.delenv("BASELINEX_GITHUB_WEBHOOK_SECRET", raising=False)
    body = json.dumps(_sample_pr_payload()).encode("utf-8")

    with pytest.raises(GitHubPrCheckError) as exc_info:
        verify_github_webhook_signature(body, "sha256=" + "0" * 64)
    assert exc_info.value.status_code == 503

    res = await client.post(
        "/api/github/webhook",
        content=body,
        headers={
            "X-GitHub-Event": "pull_request",
            "X-Hub-Signature-256": "sha256=" + "0" * 64,
        },
    )
    assert res.status_code == 503


@pytest.mark.parametrize(
    "bad_sig",
    [
        None,
        "",
        "md5=1234",
        "sha256=short",
        "sha256=" + ("f" * 64),
    ],
)
async def test_webhook_rejects_invalid_or_missing_signature_with_401(
    client, monkeypatch, bad_sig: str | None
):
    monkeypatch.setenv("BASELINEX_GITHUB_WEBHOOK_SECRET", "top-secret-webhook")
    body = json.dumps(_sample_pr_payload()).encode("utf-8")
    headers = {"X-GitHub-Event": "pull_request"}
    if bad_sig is not None:
        headers["X-Hub-Signature-256"] = bad_sig

    res = await client.post("/api/github/webhook", content=body, headers=headers)
    assert res.status_code == 401
    assert "signature" in res.json()["detail"].lower()

    # Tampered payload fails HMAC verification
    valid_sig_for_other = _sign_body("top-secret-webhook", b"{}")
    tampered = await client.post(
        "/api/github/webhook",
        content=body,
        headers={
            "X-GitHub-Event": "pull_request",
            "X-Hub-Signature-256": valid_sig_for_other,
        },
    )
    assert tampered.status_code == 401


async def test_webhook_filters_non_pr_and_non_checkable_actions(client, monkeypatch):
    secret = "whsec_filter_test"
    monkeypatch.setenv("BASELINEX_GITHUB_WEBHOOK_SECRET", secret)

    # Ping event -> 200 ignored
    ping_body = json.dumps({"zen": "Keep it logically awesome."}).encode("utf-8")
    ping_res = await client.post(
        "/api/github/webhook",
        content=ping_body,
        headers={
            "X-GitHub-Event": "ping",
            "X-Hub-Signature-256": _sign_body(secret, ping_body),
        },
    )
    assert ping_res.status_code == 200
    assert ping_res.json()["ignored"] is True
    assert ping_res.json()["event"] == "ping"

    # pull_request with action=closed -> 200 ignored
    closed_body = json.dumps(_sample_pr_payload(action="closed")).encode("utf-8")
    closed_res = await client.post(
        "/api/github/webhook",
        content=closed_body,
        headers={
            "X-GitHub-Event": "pull_request",
            "X-Hub-Signature-256": _sign_body(secret, closed_body),
        },
    )
    assert closed_res.status_code == 200
    assert closed_res.json()["ignored"] is True
    assert closed_res.json()["action"] == "closed"


def test_parse_pull_request_webhook_extracts_fields_and_rejects_malformed():
    parsed = parse_pull_request_webhook(
        _sample_pr_payload(action="synchronize", repo="org/repo", pr_number=77, head_sha="deadbeef")
    )
    assert parsed.action == "synchronize"
    assert parsed.installation_id == 9001
    assert parsed.repo_full_name == "org/repo"
    assert parsed.pr_number == 77
    assert parsed.head_sha == "deadbeef"
    assert parsed.base_ref == "main"
    assert parsed.head_ref == "feat/modernize"

    with pytest.raises(GitHubPrCheckError) as exc_info:
        parse_pull_request_webhook(_sample_pr_payload(repo="acme/../escape"))
    assert exc_info.value.status_code == 422


async def test_fetch_pr_changed_files_uses_mock_transport_and_redacts_token_on_error(monkeypatch):
    seen_auth_headers: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_auth_headers.append(request.headers.get("authorization", ""))
        path = request.url.path
        if path == "/repos/acme/legacy-core/pulls/42/files":
            return httpx.Response(
                200,
                json=[
                    {"filename": "src/calc.py", "status": "modified"},
                    {"filename": "web/invoice.js", "status": "added"},
                    {"filename": "sql/report.sql", "status": "modified"},
                    {"filename": "deleted_legacy.py", "status": "removed"},
                    {"filename": "README.md", "status": "modified"},
                    {"filename": "../../etc/passwd.py", "status": "added"},
                ],
            )
        if path == "/repos/acme/legacy-core/contents/src/calc.py":
            return httpx.Response(
                200,
                json=_b64_json('def add(x, y):\n    return x + y\n\nif __name__ == "__main__":\n    print(add(2, 3))\n'),
            )
        if path == "/repos/acme/legacy-core/contents/web/invoice.js":
            return httpx.Response(
                200,
                json=_b64_json(
                    "function total(a, b) { return a + b; }\n"
                    "console.log(total(4, 5));\n"
                    "module.exports = { total };\n"
                ),
            )
        if path == "/repos/acme/legacy-core/contents/sql/report.sql":
            return httpx.Response(
                200,
                json=_b64_json("SELECT IFNULL(10, 0) AS amount;\n"),
            )
        if path == "/repos/acme/legacy-core/contents/.baselinex.yml":
            return httpx.Response(404, json={"message": "Not Found"})
        return httpx.Response(404, json={"message": "Unexpected path"})

    event = parse_pull_request_webhook(_sample_pr_payload())
    bundle = await fetch_pr_changed_files_from_github(
        event,
        token="ghp_super_secret_token",
        transport=httpx.MockTransport(handler),
    )
    assert all(h == "Bearer ghp_super_secret_token" for h in seen_auth_headers)
    assert [f.filename for f in bundle.files] == ["src/calc.py", "web/invoice.js", "sql/report.sql"]
    assert "../../etc/passwd.py" in bundle.skipped_files
    assert bundle.policy_yaml is None

    # Verify secret token is never leaked in HTTP error messages
    def fail_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"message": "Upstream error with ghp_leak_secret_123"})

    with pytest.raises(GitHubPrCheckError) as exc_info:
        await fetch_pr_changed_files_from_github(
            event,
            token="ghp_leak_secret_123",
            transport=httpx.MockTransport(fail_handler),
        )
    assert "ghp_leak_secret_123" not in exc_info.value.detail
    assert "[REDACTED]" in exc_info.value.detail


async def test_webhook_full_pr_evaluation_with_mocked_fetcher_and_tenant_scoping(client, monkeypatch):
    secret = "whsec_end_to_end"
    monkeypatch.setenv("BASELINEX_GITHUB_WEBHOOK_SECRET", secret)
    monkeypatch.setenv("BASELINEX_GITHUB_REPOSITORIES", json.dumps({"org_github/ws_pr_checks": ["org/payroll"]}))
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    async def fake_fetcher(_event: ParsedPullRequestEvent) -> FetchedPrFilesBundle:
        return FetchedPrFilesBundle(
            files=[
                _unchanged_file(
                    filename="services/tax.py",
                    status="modified",
                    source_code=(
                        "def compute_tax(amount):\n"
                        "    return int((amount * 10) / 100)\n\n"
                        'if __name__ == "__main__":\n'
                        "    print(compute_tax(500))\n"
                    ),
                ),
                _unchanged_file(
                    filename="queries/ledger.sql",
                    status="added",
                    source_code="SELECT IFNULL(42, 0) AS val;\n",
                ),
            ],
            policy_yaml=(
                "max_complexity_increase_pct: 50.0\n"
                "min_maintainability_score: 40.0\n"
                "min_type_coverage_pct: 0.0\n"
                "block_high_severity_sinks: true\n"
                "require_zero_leaked_secrets: true\n"
            ),
        )

    monkeypatch.setattr(github_pr_checker, "fetch_pr_changed_files_from_github", fake_fetcher)

    raw_body = json.dumps(
        _sample_pr_payload(action="reopened", repo="org/payroll", pr_number=108, head_sha="cafebabe1234")
    ).encode("utf-8")
    res = await client.post(
        "/api/github/webhook",
        content=raw_body,
        headers={
            "X-GitHub-Event": "pull_request",
            "X-Hub-Signature-256": _sign_body(secret, raw_body),
            "X-BaseLineX-Org-Id": "org_github",
            "X-BaseLineX-Workspace-Id": "ws_pr_checks",
            "X-BaseLineX-Actor": "github-app",
        },
    )
    assert res.status_code == 200
    data = res.json()
    assert data["repo"] == "org/payroll"
    assert data["pr_number"] == 108
    assert data["head_sha"] == "cafebabe1234"
    assert data["org_id"] == "org_github"
    assert data["workspace_id"] == "ws_pr_checks"
    assert data["actor"] == "github_webhook"
    assert data["checked_files"] == 2
    assert data["passed_count"] == 2
    assert data["failed_count"] == 0
    assert data["policy_violations"] == []
    assert data["status"] == "PASSED"
    assert len(data["results"]) == 2

    # Confirm audit records landed in the isolated org_github / ws_pr_checks tenant only
    default_runs = (await client.get("/api/audit/runs")).json()["runs"]
    assert default_runs == []
    scoped_runs = (
        await client.get(
            "/api/audit/runs",
            params={"org_id": "org_github", "workspace_id": "ws_pr_checks"},
        )
    ).json()["runs"]
    assert {r["file_path"] for r in scoped_runs} == {"services/tax.py", "queries/ledger.sql"}


async def test_pr_checker_reports_policy_violations_and_caps_file_count(monkeypatch):
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    real_py_parity = modernizer._execute_python_parity_sync
    real_py_trace = modernizer.capture_python_execution_trace_sync

    def _fast_cap_parity(legacy_code, modernized_code, test_code, file_path="module.py", repo_files=None, baseline_repo_files=None):
        if file_path.startswith("mods/"):
            return modernizer.ParityCheckResult(
                baseline_exit_code=0,
                modernized_exit_code=0,
                baseline_stdout="ok\n",
                modernized_stdout="ok\n",
                stdout_exact_match=True,
                tests_passed=True,
                parity_verified=True,
                runner_backend="local_sandbox",
            )
        return real_py_parity(legacy_code, modernized_code, test_code, file_path, repo_files, baseline_repo_files)

    def _fast_cap_trace(legacy_code, modernized_code, *, env, parity_verified=False, file_path="module.py", repo_files=None, baseline_repo_files=None):
        if file_path.startswith("mods/"):
            return ExecutionTraceSummary()
        return real_py_trace(
            legacy_code,
            modernized_code,
            env=env,
            parity_verified=parity_verified,
            file_path=file_path,
            repo_files=repo_files,
        )

    monkeypatch.setattr(modernizer, "_execute_python_parity_sync", _fast_cap_parity)
    monkeypatch.setattr(modernizer, "capture_python_execution_trace_sync", _fast_cap_trace)

    event = parse_pull_request_webhook(_sample_pr_payload(repo="acme/risk-repo", pr_number=5))

    # Build 23 files to verify MAX_PR_CHANGED_FILES cap (20) + HIGH severity eval() policy failure
    many_files = [
        _unchanged_file(
            filename="unsafe_eval.py",
            source_code=(
                "def run_expr(expr):\n"
                "    return eval(expr)\n\n"
                'if __name__ == "__main__":\n'
                "    print(run_expr('2 + 3'))\n"
            ),
        )
    ] + [
        _unchanged_file(
            filename=f"mods/m_{idx:02d}.py",
            source_code=f"def fn_{idx}():\n    return {idx}\n\nif __name__ == '__main__':\n    print(fn_{idx}())\n",
        )
        for idx in range(MAX_PR_CHANGED_FILES + 2)
    ]

    summary = await evaluate_pull_request_files(
        event,
        policy_yaml=(
            "max_complexity_increase_pct: 50.0\n"
            "min_maintainability_score: 0.0\n"
            "min_type_coverage_pct: 0.0\n"
            "block_high_severity_sinks: true\n"
            "require_zero_leaked_secrets: true\n"
        ),
        file_fetcher=lambda _evt: many_files,
        record_audit=False,
    )
    assert summary.truncated is True
    assert summary.checked_files == MAX_PR_CHANGED_FILES
    assert summary.failed_count >= 1
    assert summary.status == "FAILED"
    assert any(
        v.file_path == "unsafe_eval.py" and v.rule == "block_high_severity_sinks"
        for v in summary.policy_violations
    )


async def test_manual_pr_check_enforces_api_key_auth_and_works_in_cloud_mode(client, monkeypatch, mock_isolated_runner, configure_scoped_keys):
    configure_scoped_keys(["pr-gate-secret"], "org_ci", "ws_main")
    monkeypatch.setenv("BASELINEX_GITHUB_WEBHOOK_SECRET", "whsec_active")
    monkeypatch.setenv("BASELINEX_CLOUD_MODE", "true")
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    request_payload = {
        "repo_full_name": "acme/cloud-svc",
        "pr_number": 9,
        "head_sha": "1234abcd",
        "policy_yaml": (
            "max_complexity_increase_pct: 50.0\n"
            "min_maintainability_score: 40.0\n"
            "min_type_coverage_pct: 0.0\n"
            "block_high_severity_sinks: true\n"
            "require_zero_leaked_secrets: true\n"
        ),
        "files": [
            {
                "filename": "handler.py",
                "baseline_source": "def ping():\n    return 'ok'\n\nif __name__ == '__main__':\n    print(ping())\n",
                "source_code": "def ping():\n    return 'ok'\n\nif __name__ == '__main__':\n    print(ping())\n",
            }
        ],
    }

    # Missing / invalid API key on /api/github/pr-check -> HTTP 401
    unauth = await client.post("/api/github/pr-check", json=request_payload)
    assert unauth.status_code == 401
    assert unauth.json() == {"detail": AUTH_ERROR_DETAIL}

    bad_key = await client.post(
        "/api/github/pr-check",
        headers={"X-API-Key": "wrong-key"},
        json=request_payload,
    )
    assert bad_key.status_code == 401

    # Valid Bearer API key succeeds even under BASELINEX_CLOUD_MODE=true
    auth_ok = await client.post(
        "/api/github/pr-check",
        headers={
            "Authorization": "Bearer pr-gate-secret",
            "X-BaseLineX-Org-Id": "org_ci",
            "X-BaseLineX-Workspace-Id": "ws_main",
        },
        json=request_payload,
    )
    assert auth_ok.status_code == 200
    body = auth_ok.json()
    assert body["repo"] == "acme/cloud-svc"
    assert body["pr_number"] == 9
    assert body["head_sha"] == "1234abcd"
    assert body["org_id"] == "org_ci"
    assert body["workspace_id"] == "ws_main"
    assert body["checked_files"] == 1
    assert body["passed_count"] == 1
    assert body["failed_count"] == 0
    assert body["status"] == "PASSED"

    # Webhook remains functional with valid HMAC signature even when BASELINEX_API_KEYS is enabled
    ping_body = json.dumps({"zen": "hmac works alongside api keys"}).encode("utf-8")
    wh_res = await client.post(
        "/api/github/webhook",
        content=ping_body,
        headers={
            "X-GitHub-Event": "ping",
            "X-Hub-Signature-256": _sign_body("whsec_active", ping_body),
        },
    )
    assert wh_res.status_code == 200
    assert wh_res.json()["ignored"] is True


async def test_check_run_skips_when_token_or_head_sha_missing(monkeypatch):
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("BASELINEX_GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)

    event_with_sha = ParsedPullRequestEvent(
        action="manual",
        repo_full_name="acme/svc",
        pr_number=11,
        head_sha="abcdef1234",
        base_ref="main",
        head_ref="feat/check",
    )
    res_no_tok = await evaluate_pull_request_files(
        event_with_sha,
        prefetched_files=[
            _unchanged_file(
                filename="ok.py",
                source_code="def f(x: int) -> int:\n    return x + 1\n\nif __name__ == '__main__':\n    print(f(1))\n",
            )
        ],
        record_audit=False,
    )
    assert res_no_tok.status == "PASSED"
    assert res_no_tok.check_run_status == "skipped_no_token"
    assert res_no_tok.check_run_conclusion is None

    # Missing head_sha skips even if token is configured
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_present_token")
    event_no_sha = ParsedPullRequestEvent(
        action="manual",
        repo_full_name="acme/svc",
        pr_number=12,
        head_sha="",
    )
    res_no_sha = await evaluate_pull_request_files(
        event_no_sha,
        prefetched_files=[
            _unchanged_file(
                filename="ok.py",
                source_code="def f(x: int) -> int:\n    return x + 1\n\nif __name__ == '__main__':\n    print(f(1))\n",
            )
        ],
        record_audit=False,
    )
    assert res_no_sha.status == "PASSED"
    assert res_no_sha.check_run_status == "skipped_missing_sha"
    assert res_no_sha.check_run_conclusion is None


async def test_check_run_publishes_success_and_failure_with_annotations_via_mock_transport(
    monkeypatch,
):
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")
    monkeypatch.setenv("BASELINEX_GITHUB_TOKEN", "ghp_check_publisher_secret")
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    posted_requests: list[tuple[str, str, dict[str, Any]]] = []
    pr_mode = {"kind": "clean"}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path == "/repos/acme/app/pulls/21/files":
            if pr_mode["kind"] == "clean":
                return httpx.Response(200, json=[{"filename": "clean.py", "status": "modified"}])
            return httpx.Response(200, json=[{"filename": "danger.py", "status": "modified"}])
        if request.method == "GET" and path == "/repos/acme/app/contents/clean.py":
            return httpx.Response(
                200,
                json=_b64_json("def greet():\n    return 'hi'\n\nif __name__ == '__main__':\n    print(greet())\n"),
            )
        if request.method == "GET" and path == "/repos/acme/app/contents/danger.py":
            return httpx.Response(
                200,
                json=_b64_json("def run_cmd(x):\n    return eval(x)\n\nif __name__ == '__main__':\n    print(run_cmd('1+1'))\n"),
            )
        if request.method == "GET" and path == "/repos/acme/app/contents/.baselinex.yml":
            return httpx.Response(
                200,
                json=_b64_json(
                    "max_complexity_increase_pct: 50.0\n"
                    "min_maintainability_score: 0.0\n"
                    "min_type_coverage_pct: 0.0\n"
                    "block_high_severity_sinks: true\n"
                    "require_zero_leaked_secrets: true\n"
                ),
            )
        if request.method == "POST" and path == "/repos/acme/app/check-runs":
            payload = json.loads(request.content.decode("utf-8"))
            posted_requests.append(
                (request.url.path, request.headers.get("authorization", ""), payload)
            )
            return httpx.Response(
                201,
                json={
                    "id": 778899,
                    "html_url": "https://github.com/acme/app/runs/778899",
                },
            )
        return httpx.Response(404, json={"message": "Not found"})

    transport = httpx.MockTransport(handler)
    event = parse_pull_request_webhook(
        _sample_pr_payload(repo="acme/app", pr_number=21, head_sha="deadbeef1234")
    )

    # 1) Webhook-verified passing run -> conclusion: success, empty annotations
    pass_summary = await evaluate_pull_request_files(
        event,
        transport=transport,
        record_audit=False,
    )
    assert pass_summary.check_run_status == "published"
    assert pass_summary.check_run_conclusion == "success"
    assert pass_summary.check_run_id == 778899
    assert pass_summary.check_run_url == "https://github.com/acme/app/runs/778899"
    assert len(posted_requests) == 1
    _, auth_hdr, pass_payload = posted_requests[0]
    assert auth_hdr == "Bearer ghp_check_publisher_secret"
    assert pass_payload["head_sha"] == "deadbeef1234"
    assert pass_payload["status"] == "completed"
    assert pass_payload["conclusion"] == "success"
    assert pass_payload["output"]["annotations"] == []
    assert "clean.py" in pass_payload["output"]["summary"]

    # 2) Failing policy violation -> conclusion: failure + file/policy annotations
    pr_mode["kind"] = "danger"
    fail_summary = await evaluate_pull_request_files(
        event,
        transport=transport,
        record_audit=False,
    )
    assert fail_summary.status == "FAILED"
    assert fail_summary.check_run_status == "published"
    assert fail_summary.check_run_conclusion == "failure"
    assert len(posted_requests) == 2
    _, _, fail_payload = posted_requests[1]
    assert fail_payload["conclusion"] == "failure"
    anns = fail_payload["output"]["annotations"]
    assert len(anns) >= 1
    assert anns[0]["path"] == "danger.py"
    assert anns[0]["annotation_level"] == "failure"
    assert "block_high_severity_sinks" in anns[0]["title"]


async def test_check_run_publisher_hook_and_error_redacts_token():
    from app.services.receipt_store import VerificationReceipt

    # Caller-supplied prefetched_files without a validated receipt cannot spoof a Check Run
    captured: list[dict[str, Any]] = []

    async def fake_hook(_summary, payload: dict[str, Any]) -> CheckRunPublishResult:
        captured.append(payload)
        return CheckRunPublishResult(
            status="published",
            conclusion=payload["conclusion"],
            check_run_id=555,
            html_url="https://github.com/acme/repo/runs/555",
            annotations_count=len(payload["output"]["annotations"]),
            detail="Published via hook.",
        )

    event = parse_pull_request_webhook(
        _sample_pr_payload(repo="acme/hook", pr_number=3, head_sha="cafe1234")
    )
    blocked_summary = await evaluate_pull_request_files(
        event,
        policy_yaml=(
            "max_complexity_increase_pct: 50.0\n"
            "min_maintainability_score: 0.0\n"
            "min_type_coverage_pct: 0.0\n"
            "block_high_severity_sinks: true\n"
            "require_zero_leaked_secrets: true\n"
        ),
        prefetched_files=[
            _unchanged_file(
                filename="clean.py",
                source_code="def greet() -> str:\n    return 'hi'\n\nif __name__ == '__main__':\n    print(greet())\n",
            )
        ],
        github_token="ghp_hook_token",
        check_run_publisher=fake_hook,
        record_audit=False,
    )
    assert blocked_summary.status == "PASSED"
    assert blocked_summary.check_run_status == "blocked_unverified"
    assert blocked_summary.check_run_conclusion is None
    assert len(captured) == 0

    # Structural-only (cases_run == 0) cannot publish a trusted Check Run either
    structural_receipt = VerificationReceipt(
        schema_version=1,
        receipt_id="rec_struct",
        run_id="run_struct",
        org_id="org_default",
        workspace_id="ws_default",
        file_path="Ledger.java",
        repo_full_name="acme/hook",
        base_commit_sha="cafe1234",
        source_sha256="a" * 64,
        display_candidate_sha256="b" * 64,
        candidate_sha256="b" * 64,
        runtime="java",
        verification_scope="structural_only",
        outcome="insufficient",
        cases_run=0,
        cases_passed=0,
        policy_passed=True,
        created_at="2026-12-11T00:00:00+00:00",
    )
    blocked_struct = await publish_github_check_run(
        blocked_summary,
        token="ghp_hook_token",
        allow_trusted_success=True,
        base_commit_sha="cafe1234",
        trusted_receipts=[structural_receipt],
        check_run_publisher=fake_hook,
    )
    assert blocked_struct.status == "blocked_unverified"
    assert blocked_struct.conclusion is None
    assert len(captured) == 0

    # Valid passing receipt permits publishing and never leaks token on HTTP errors
    passing_receipt = VerificationReceipt(
        schema_version=1,
        receipt_id="rec_pass",
        run_id="run_pass",
        org_id="org_default",
        workspace_id="ws_default",
        file_path="clean.py",
        repo_full_name="acme/hook",
        base_commit_sha="cafe1234",
        source_sha256="a" * 64,
        display_candidate_sha256="b" * 64,
        candidate_sha256="b" * 64,
        runtime="python",
        verification_scope="independent_callable_cases",
        outcome="pass",
        cases_run=5,
        cases_passed=5,
        policy_passed=True,
        created_at="2026-12-11T00:00:00+00:00",
    )
    hook_ok = await publish_github_check_run(
        blocked_summary,
        token="ghp_hook_token",
        allow_trusted_success=True,
        base_commit_sha="cafe1234",
        trusted_receipts=[passing_receipt],
        check_run_publisher=fake_hook,
    )
    assert hook_ok.status == "published"
    assert hook_ok.check_run_id == 555
    assert len(captured) == 1

    # Raw token is never leaked if Check Run endpoint returns error mentioning token
    def fail_transport(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"message": "Forbidden with ghp_secret_leak_check"})

    failed_res = await publish_github_check_run(
        blocked_summary,
        token="ghp_secret_leak_check",
        allow_trusted_success=True,
        base_commit_sha="cafe1234",
        trusted_receipts=[passing_receipt],
        transport=httpx.MockTransport(fail_transport),
    )
    assert failed_res.status == "failed"
    assert "ghp_secret_leak_check" not in failed_res.detail
    assert "[REDACTED]" in failed_res.detail


async def test_manual_pr_check_omitting_head_sha_skips_check_run_gracefully(client, monkeypatch):
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_present_but_no_sha")
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    res = await client.post(
        "/api/github/pr-check",
        json={
            "repo_full_name": "acme/panel-test",
            "pr_number": 55,
            "files": [
                {
                    "filename": "app.py",
                    "baseline_source": "def ok(val: int) -> int:\n    return val + 2\n\nif __name__ == '__main__':\n    print(ok(3))\n",
                    "source_code": "def ok(val: int) -> int:\n    return val + 2\n\nif __name__ == '__main__':\n    print(ok(3))\n",
                }
            ],
        },
    )
    assert res.status_code == 200
    data = res.json()
    assert data["head_sha"] == ""
    assert data["status"] == "PASSED"
    assert data["check_run_status"] == "skipped_missing_sha"
    assert data["check_run_conclusion"] is None

