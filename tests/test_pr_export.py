import base64
import json
from types import SimpleNamespace
import httpx
import pytest

from app.main import app
from app.services import pr_exporter
from app.services.modernizer import (
    LineCitation,
    ModernizationReport,
    ParityAttempt,
    ParityCheckResult,
)
from app.services.security_gate import SecurityFinding


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


def _sample_report() -> ModernizationReport:
    return ModernizationReport(
        run_id="run_pr_01",
        file_path="billing/tax_calc.py",
        target_runtime="Python 3.12",
        module_summary="Migrated legacy tax calculator with strict type hints.",
        valid_citations=[
            LineCitation(
                file_path="billing/tax_calc.py",
                start_line=10,
                end_line=14,
                finding="Replaced % formatting | legacy float division",
            )
        ],
        rejected_citations=[],
        unified_diff="--- legacy/billing/tax_calc.py\n+++ modern/billing/tax_calc.py\n@@ -1 +1 @@\n-print('old')\n+print('new')\n",
        modernized_code="def compute_tax(amount: int) -> int:\n    return amount // 10\n",
        characterization_tests="def test_tax():\n    assert True\n",
        migration_notes=["Added int return annotation."],
        parity=ParityCheckResult(
            baseline_exit_code=0,
            modernized_exit_code=0,
            baseline_stdout="10",
            modernized_stdout="10",
            stdout_exact_match=True,
            tests_passed=True,
            parity_verified=True,
            runner_backend="local_isolated_subprocess",
            baseline_duration_ms=42.5,
            modernized_duration_ms=36.0,
            baseline_peak_kb=24,
            modernized_peak_kb=20,
        ),
        attempts=[
            ParityAttempt(
                attempt_number=1,
                parity_verified=False,
                stdout_diff="10 != 11",
                pytest_output="",
                self_heal_reason="Attempt 1 rounded up incorrectly.",
            ),
            ParityAttempt(
                attempt_number=2,
                parity_verified=True,
                stdout_diff="Exact stdout match.",
                pytest_output="1 passed",
                self_heal_reason="Attempt 2 restored exact integer truncation.",
            ),
        ],
        duration_ms=850.0,
        secrets_redacted_count=1,
        security_findings=[
            SecurityFinding(
                category="dangerous_sink",
                severity="HIGH",
                line=5,
                file_path="billing/tax_calc.py",
                rule_id="eval-sink",
                message="Dynamic eval() usage detected.",
            )
        ],
        gcp_sync_status="skipped",
        status="VERIFIED_PARITY",
    )


def test_build_pr_markdown_contains_verdict_citations_and_telemetry():
    report = _sample_report()
    # Conservative fallback: legacy report without a passing receipt is an Unverified Review Draft
    title = pr_exporter.build_pr_title(report)
    md = pr_exporter.build_pr_markdown(report)

    assert "billing/tax_calc.py" in title
    assert "[UNVERIFIED DRAFT]" in title
    assert "VERIFIED_PARITY" not in title
    assert "UNVERIFIED REVIEW DRAFT" in md
    assert "VERIFIED__PARITY" not in md
    assert "VERIFIED_PARITY" not in md
    assert "Source-Line Citations (Unverified Draft)" in md
    assert "run_pr_01" in md
    assert "Attempt 1 (FAILED)" in md
    assert "Attempt 2 (VERIFIED)" in md
    assert "42.50 ms" in md
    assert "36.00 ms" in md
    assert "-6.50 ms" in md
    assert "24 KB" in md and "20 KB" in md
    assert "0 secrets leaked" in md
    assert "1 secret(s) masked" in md
    assert "`L5` `eval-sink`" in md
    assert "Replaced % formatting \\| legacy float division" in md

    # With a passing VerificationReceipt, verified badge and receipt evidence are included
    from app.services.receipt_store import VerificationReceipt

    passing_receipt = VerificationReceipt(
        schema_version=1,
        receipt_id="rec_123",
        run_id=report.run_id,
        org_id="org_default",
        workspace_id="ws_default",
        file_path=report.file_path,
        source_sha256="a" * 64,
        display_candidate_sha256=pr_exporter._sha256_utf8(report.modernized_code),
        candidate_sha256=pr_exporter._sha256_utf8(report.modernized_code),
        runtime="python",
        verification_scope="independent_callable_cases",
        outcome="pass",
        cases_run=5,
        cases_passed=5,
        policy_passed=True,
        created_at="2026-12-11T00:00:00+00:00",
    )
    verified_title = pr_exporter.build_pr_title(report, receipt=passing_receipt)
    verified_md = pr_exporter.build_pr_markdown(report, receipt=passing_receipt)
    assert "(VERIFIED_PARITY)" in verified_title
    assert "VERIFIED_PARITY" in verified_md
    assert "rec_123" in verified_md
    assert "Verified Source-Line Citations" in verified_md
    for scope in ("structural_only", "sqlite_projection"):
        limited = passing_receipt.model_copy(update={"verification_scope": scope})
        assert not pr_exporter.is_trusted_pass_receipt(limited)
        assert "UNVERIFIED DRAFT" in pr_exporter.build_pr_title(report, receipt=limited)


async def test_export_pr_markdown_endpoint_works_offline(client):
    report = _sample_report()
    resp = await client.post(
        "/api/modernize/export-pr-markdown",
        json={"report": report.model_dump()},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert set(data.keys()) == {
        "title",
        "markdown",
        "patch",
        "golden_test_filename",
        "golden_test_code",
    }
    assert "billing/tax_calc.py" in data["title"]
    assert "run_pr_01" in data["markdown"]
    assert data["patch"] == report.unified_diff


async def test_create_github_pr_mocks_rest_sequence_and_never_leaks_token(client, monkeypatch):
    report = _sample_report()
    recorded_requests: list[tuple[str, str, dict | None, str | None]] = []
    secret_pat = "ghp_super_secret_pat_value_999"

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        recorded_requests.append(
            (
                request.method,
                request.url.path,
                body,
                request.headers.get("authorization"),
            )
        )
        if request.method == "GET" and request.url.path.endswith("/git/ref/heads/main"):
            return httpx.Response(200, json={"object": {"sha": "abc123base"}})
        if request.method == "POST" and request.url.path.endswith("/git/refs"):
            return httpx.Response(201, json={"ref": body["ref"], "object": {"sha": body["sha"]}})
        if request.method == "GET" and "/contents/" in request.url.path:
            return httpx.Response(200, json={"sha": "existingfile999"})
        if request.method == "PUT" and "/contents/" in request.url.path:
            return httpx.Response(200, json={"content": {"sha": "newcommit777"}})
        if request.method == "POST" and request.url.path.endswith("/pulls"):
            return httpx.Response(
                201,
                json={"html_url": "https://github.com/acme/legacy-repo/pull/42", "number": 42},
            )
        return httpx.Response(404, json={"message": "Unexpected route"})

    real_async_client = httpx.AsyncClient
    mock_transport = httpx.MockTransport(_mock_handler)

    def _client_factory(*args, **kwargs):
        kwargs["transport"] = mock_transport
        return real_async_client(*args, **kwargs)

    monkeypatch.setattr(pr_exporter.httpx, "AsyncClient", _client_factory)

    resp = await client.post(
        "/api/modernize/create-github-pr",
        json={
            "report": report.model_dump(),
            "repo_full_name": "acme/legacy-repo",
            "base_branch": "main",
            "github_token": secret_pat,
        },
    )

    assert resp.status_code == 200
    payload = resp.json()
    assert payload["pr_url"] == "https://github.com/acme/legacy-repo/pull/42"
    assert payload["pr_number"] == 42
    assert payload["branch_name"].startswith("baselinex/modernize-")
    assert secret_pat not in resp.text

    assert [f"{m} {p}" for m, p, _, _ in recorded_requests] == [
        "GET /repos/acme/legacy-repo/git/ref/heads/main",
        "POST /repos/acme/legacy-repo/git/refs",
        "GET /repos/acme/legacy-repo/contents/billing/tax_calc.py",
        "PUT /repos/acme/legacy-repo/contents/billing/tax_calc.py",
        "POST /repos/acme/legacy-repo/pulls",
    ]
    assert all(auth == f"Bearer {secret_pat}" for _, _, _, auth in recorded_requests)
    put_body = recorded_requests[3][2]
    assert put_body is not None
    assert put_body["sha"] == "existingfile999"
    assert base64.b64decode(put_body["content"]).decode("utf-8") == report.modernized_code
    assert recorded_requests[-1][2]["draft"] is True

    # Confirm PAT is never stored in audit runs ledger
    audit_resp = await client.get("/api/audit/runs")
    assert audit_resp.status_code == 200
    assert secret_pat not in audit_resp.text


@pytest.mark.parametrize("github_status", [401, 403, 404, 422])
async def test_create_github_pr_maps_errors_and_redacts_token(client, monkeypatch, github_status):
    report = _sample_report()
    secret_pat = "ghp_secret_leak_check_000"

    def _error_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            github_status,
            json={"message": f"Denied with token {secret_pat}"},
        )

    real_async_client = httpx.AsyncClient
    mock_transport = httpx.MockTransport(_error_handler)
    monkeypatch.setattr(
        pr_exporter.httpx,
        "AsyncClient",
        lambda *args, **kwargs: real_async_client(*args, **{**kwargs, "transport": mock_transport}),
    )

    resp = await client.post(
        "/api/modernize/create-github-pr",
        json={
            "report": report.model_dump(),
            "repo_full_name": "acme/legacy-repo",
            "base_branch": "main",
            "github_token": secret_pat,
        },
    )

    assert resp.status_code == github_status
    assert secret_pat not in resp.text


async def test_create_github_pr_unique_branch_names_and_cleans_up_on_failure(monkeypatch):
    monkeypatch.setattr(pr_exporter.time, "time", lambda: 1700000000)

    seen_branches: list[str] = []
    deleted_refs: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path.endswith("/git/ref/heads/main"):
            return httpx.Response(200, json={"object": {"sha": "abc123"}})
        if request.method == "POST" and path.endswith("/git/refs"):
            payload = json.loads(request.content.decode("utf-8"))
            seen_branches.append(payload["ref"])
            return httpx.Response(201, json={"ref": payload["ref"]})
        if request.method == "GET" and "/contents/" in path:
            return httpx.Response(404, json={"message": "Not Found"})
        if request.method == "PUT" and "/contents/" in path:
            if len(seen_branches) == 2:
                return httpx.Response(422, json={"message": "Commit rejected"})
            return httpx.Response(201, json={"commit": {"sha": "def456"}})
        if request.method == "POST" and path.endswith("/pulls"):
            return httpx.Response(201, json={"html_url": "https://github.com/acme/repo/pull/1", "number": 1})
        if request.method == "DELETE" and "/git/refs/heads/" in path:
            deleted_refs.append(path)
            return httpx.Response(204)
        return httpx.Response(500)

    transport = httpx.MockTransport(_handler)
    report = _sample_report()

    res1 = await pr_exporter.create_github_pr(
        repo_full_name="acme/repo",
        base_branch="main",
        github_token="ghp_test_token_123456",
        file_path=report.file_path,
        modernized_code=report.modernized_code,
        pr_body="body",
        transport=transport,
    )
    assert res1.pr_number == 1

    with pytest.raises(pr_exporter.PrExporterError):
        await pr_exporter.create_github_pr(
            repo_full_name="acme/repo",
            base_branch="main",
            github_token="ghp_test_token_123456",
            file_path=report.file_path,
            modernized_code=report.modernized_code,
            pr_body="body",
            transport=transport,
        )

    assert len(seen_branches) == 2
    assert seen_branches[0] != seen_branches[1]
    assert len(deleted_refs) == 1
    assert seen_branches[1].removeprefix("refs/") in deleted_refs[0]


async def test_pr_export_and_creation_enforce_receipt_hashes_stale_base_and_draft_fallback(
    client, monkeypatch
):
    from app.core.tenant import TenantContext
    from app.services.receipt_store import save_receipt

    report = _sample_report()
    source_code = "def compute_tax(amount):\n    return int(amount / 10)\n"
    tenant = TenantContext()
    golden_code = "def test_tax_parity():\n    assert 10 == 10\n"
    passing_rid = save_receipt(
        tenant,
        {
            "run_id": report.run_id,
            "file_path": report.file_path,
            "repo_full_name": "acme/legacy-repo",
            "base_commit_sha": "base_sha_111",
            "source_sha256": pr_exporter._sha256_utf8(source_code),
            "display_candidate_sha256": pr_exporter._sha256_utf8(report.modernized_code),
            "candidate_sha256": pr_exporter._sha256_utf8(report.modernized_code),
            "tests_sha256": pr_exporter._sha256_utf8(report.characterization_tests),
            "runtime": "python",
            "verification_scope": "independent_callable_cases",
            "outcome": "pass",
            "cases_run": 10,
            "cases_passed": 10,
            "policy_passed": True,
        },
    )
    insufficient_rid = save_receipt(
        tenant,
        {
            "run_id": report.run_id,
            "file_path": report.file_path,
            "repo_full_name": "acme/legacy-repo",
            "base_commit_sha": "base_sha_111",
            "source_sha256": pr_exporter._sha256_utf8(source_code),
            "display_candidate_sha256": pr_exporter._sha256_utf8(report.modernized_code),
            "candidate_sha256": pr_exporter._sha256_utf8(report.modernized_code),
            "runtime": "python",
            "verification_scope": "structural_only",
            "outcome": "insufficient",
            "cases_run": 0,
            "cases_passed": 0,
            "policy_passed": True,
        },
    )

    report_with_pass = {**report.model_dump(), "receipt_id": passing_rid, "golden_test_code": golden_code}
    report_with_insuff = {**report.model_dump(), "receipt_id": insufficient_rid, "golden_test_code": golden_code}

    # 1) Insufficient receipt downgrades export to unverified draft (no verified badge)
    insuff_export = await client.post(
        "/api/modernize/export-pr-markdown",
        json={"report": report_with_insuff},
    )
    assert insuff_export.status_code == 200
    assert "[UNVERIFIED DRAFT]" in insuff_export.json()["title"]
    assert "VERIFIED_PARITY" not in insuff_export.json()["markdown"]

    # 2) Tampered candidate rejected with HTTP 409
    tampered = {**report_with_pass, "modernized_code": report.modernized_code + " "}
    assert (
        await client.post("/api/modernize/export-pr-markdown", json={"report": tampered})
    ).status_code == 409
    assert (
        await client.post(
            "/api/modernize/create-github-pr",
            json={
                "report": tampered,
                "repo_full_name": "acme/legacy-repo",
                "base_branch": "main",
                "github_token": "ghp_valid_token_abc",
            },
        )
    ).status_code == 409

    # 3) Missing or cross-tenant receipt -> 404 / 403
    assert (
        await client.post(
            "/api/modernize/export-pr-markdown",
            json={"report": {**report.model_dump(), "receipt_id": "missing-id"}},
        )
    ).status_code == 404
    assert (
        await client.post(
            "/api/modernize/export-pr-markdown",
            headers={"X-BaseLineX-Org-Id": "org_other", "X-BaseLineX-Workspace-Id": "ws_other"},
            json={"report": report_with_pass},
        )
    ).status_code == 403

    # 4) Stale base commit SHA or modified base file bytes -> HTTP 409 before branch creation
    live_base_sha = "base_sha_111"
    live_source = source_code
    branch_creates: list[str] = []
    published_files: dict[str, str] = {}
    pull_bodies: list[dict] = []

    def _github_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path.endswith("/git/ref/heads/main"):
            return httpx.Response(200, json={"object": {"sha": live_base_sha}})
        if request.method == "GET" and "/contents/billing/tax_calc.py" in path:
            return httpx.Response(
                200,
                json={
                    "sha": "blob1",
                    "encoding": "base64",
                    "content": base64.b64encode(live_source.encode("utf-8")).decode("ascii"),
                },
            )
        if request.method == "POST" and path.endswith("/git/refs"):
            branch_creates.append(path)
            return httpx.Response(201, json={"ref": "refs/heads/b"})
        if request.method == "GET" and "/contents/" in path:
            return httpx.Response(404, json={"message": "Not Found"})
        if request.method == "PUT" and "/contents/" in path:
            published_files[path] = base64.b64decode(json.loads(request.content)["content"]).decode("utf-8")
            return httpx.Response(201, json={"content": {"sha": "c1"}})
        if request.method == "POST" and path.endswith("/pulls"):
            pull_bodies.append(json.loads(request.content))
            return httpx.Response(
                201,
                json={"html_url": "https://github.com/acme/legacy-repo/pull/99", "number": 99},
            )
        return httpx.Response(404)

    real_async_client = httpx.AsyncClient
    mock_transport = httpx.MockTransport(_github_handler)
    monkeypatch.setattr(
        pr_exporter.httpx,
        "AsyncClient",
        lambda *args, **kwargs: real_async_client(*args, **{**kwargs, "transport": mock_transport}),
    )

    # Moved base branch SHA -> 409, no branch created
    live_base_sha = "base_sha_moved_999"
    stale_sha_res = await client.post(
        "/api/modernize/create-github-pr",
        json={
            "report": report_with_pass,
            "repo_full_name": "acme/legacy-repo",
            "base_branch": "main",
            "github_token": "ghp_valid_token_abc",
        },
    )
    assert stale_sha_res.status_code == 409
    assert "moved" in stale_sha_res.json()["detail"].lower()
    assert branch_creates == []

    # Concurrent human edit on base file (even whitespace/newline difference) -> 409
    live_base_sha = "base_sha_111"
    live_source = source_code + "# human edit\n"
    stale_file_res = await client.post(
        "/api/modernize/create-github-pr",
        json={
            "report": report_with_pass,
            "repo_full_name": "acme/legacy-repo",
            "base_branch": "main",
            "github_token": "ghp_valid_token_abc",
        },
    )
    assert stale_file_res.status_code == 409
    assert "changed after verification" in stale_file_res.json()["detail"].lower()
    assert branch_creates == []

    # Tampering with the receipt-bound executed tests rejects before branch creation.
    commented_tests = {**report_with_pass, "characterization_tests": "# assert 10 == 10\n"}
    live_source = source_code
    stripped_test_res = await client.post(
        "/api/modernize/create-github-pr",
        json={
            "report": commented_tests,
            "repo_full_name": "acme/legacy-repo",
            "base_branch": "main",
            "github_token": "ghp_valid_token_abc",
        },
    )
    assert stripped_test_res.status_code == 409
    assert branch_creates == []

    # Client-supplied golden wrapper/path cannot replace the verified assertions.
    report_with_pass["golden_test_code"] = "def test_swapped():\n    assert True\n"
    report_with_pass["golden_test_filename"] = ".github/workflows/swapped.yml"
    ok_res = await client.post(
        "/api/modernize/create-github-pr",
        json={
            "report": report_with_pass,
            "repo_full_name": "acme/legacy-repo",
            "base_branch": "main",
            "github_token": "ghp_valid_token_abc",
        },
    )
    assert ok_res.status_code == 200
    assert ok_res.json()["pr_number"] == 99
    assert len(branch_creates) == 1
    golden_path = "/repos/acme/legacy-repo/contents/tests/test_tax_calc_parity.py"
    assert report.characterization_tests.strip() in published_files[golden_path]
    assert "test_swapped" not in published_files[golden_path]
    assert not any("workflows" in path for path in published_files)
    assert pull_bodies[-1]["draft"] is False


@pytest.mark.parametrize("base_response", [
    httpx.Response(404),
    httpx.Response(200, json={"sha": "blob", "encoding": "none"}),
    httpx.Response(200, json={"encoding": "base64", "content": "@@invalid@@"}),
])
async def test_unbound_receipt_rejects_unreadable_base_before_writes(base_response):
    report = _sample_report()
    receipt = SimpleNamespace(
        file_path=report.file_path, repo_full_name=None, base_commit_sha=None,
        source_sha256=pr_exporter._sha256_utf8("original"),
        display_candidate_sha256=pr_exporter._sha256_utf8(report.modernized_code),
        candidate_sha256=pr_exporter._sha256_utf8(report.modernized_code),
        tests_sha256=None, outcome="pass", policy_passed=True,
        cases_run=1, cases_passed=1, verification_scope="stdout_only",
    )
    writes = []

    def handler(request):
        if request.method != "GET":
            writes.append(request.url.path)
        if "/git/ref/" in request.url.path:
            return httpx.Response(200, json={"object": {"sha": "immutable-base"}})
        return base_response

    with pytest.raises(pr_exporter.PrExporterError) as error:
        await pr_exporter.create_github_pr(
            repo_full_name="acme/repo", github_token="test-token", file_path=report.file_path,
            modernized_code=report.modernized_code, pr_body="body", receipt=receipt,
            include_golden_test=False, transport=httpx.MockTransport(handler),
        )
    assert error.value.status_code == 409
    assert writes == []


async def test_redacted_display_restores_and_binds_deployable_source_and_executed_tests():
    from app.services.security_gate import redact_secrets

    original = 'secret_key = "secret-original-value-123456"\nprint(secret_key)\n'
    candidate = original + "# modernized\n"
    tests = 'def test_secret():\n    assert "secret-original-value-123456"\n'
    display, mapping, _ = redact_secrets(candidate)
    display_tests = tests.replace(next(iter(mapping.values())), next(iter(mapping)))
    report = _sample_report()
    receipt = SimpleNamespace(
        file_path="module.py", repo_full_name=None, base_commit_sha=None,
        source_sha256=pr_exporter._sha256_utf8(original),
        display_candidate_sha256=pr_exporter._sha256_utf8(display),
        candidate_sha256=pr_exporter._sha256_utf8(candidate),
        tests_sha256=pr_exporter._sha256_utf8(tests), runtime="python",
        outcome="pass", policy_passed=True, cases_run=1, cases_passed=1,
        verification_scope="independent_callable_cases",
    )
    writes = {}

    def handler(request):
        path = request.url.path
        if request.method == "GET" and "/git/ref/" in path:
            return httpx.Response(200, json={"object": {"sha": "base"}})
        if request.method == "GET" and path.endswith("contents/module.py"):
            return httpx.Response(200, json={"sha": "blob", "encoding": "base64", "content": base64.b64encode(original.encode()).decode()})
        if request.method == "GET":
            return httpx.Response(404)
        if request.method == "PUT":
            writes[path] = base64.b64decode(json.loads(request.content)["content"]).decode()
        if path.endswith("/pulls"):
            return httpx.Response(201, json={"html_url": "https://github.com/acme/repo/pull/1", "number": 1})
        return httpx.Response(201, json={})

    await pr_exporter.create_github_pr(
        repo_full_name="acme/repo", github_token="test-token", file_path="module.py",
        modernized_code=display, pr_body="body", receipt=receipt,
        characterization_tests=display_tests, parity_result=report.parity,
        golden_test_code="def test_swapped(): assert True", transport=httpx.MockTransport(handler),
    )
    assert writes["/repos/acme/repo/contents/module.py"] == candidate
    golden = writes["/repos/acme/repo/contents/tests/test_module_parity.py"]
    assert tests.strip() in golden
    assert "__BASELINEX_SECRET_" not in golden
