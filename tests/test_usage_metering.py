import hashlib
import hmac
import json
import sqlite3
from unittest.mock import AsyncMock, MagicMock
from pathlib import Path
import httpx
import pytest

from app.cloud.gcp_sync import _sqlite_session
from app.core.auth import AUTH_ERROR_DETAIL
from app.core.tenant import DEFAULT_ORG_ID, DEFAULT_WORKSPACE_ID
from app.main import app
from app.services.usage_meter import (
    QUOTA_EXCEEDED_DETAIL,
    UsagePeriodValidationError,
    current_billing_period,
    get_monthly_module_quota,
    normalize_billing_period,
    record_usage_event,
)


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


def _py_snippet(tag: str) -> str:
    return (
        f"def calc_{tag}(val: int) -> int:\n"
        "    return val + 1\n\n"
        'if __name__ == "__main__":\n'
        f"    print(calc_{tag}(10))\n"
    )


def _sign_webhook(secret: str, raw_body: bytes) -> str:
    digest = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def test_idempotent_schema_creation_on_existing_db_and_period_validation(tmp_path: Path):
    legacy_db = tmp_path / "legacy_audit.db"
    with sqlite3.connect(str(legacy_db)) as conn:
        conn.execute(
            """
            CREATE TABLE modernization_runs (
                run_id TEXT PRIMARY KEY,
                file_path TEXT NOT NULL,
                target_runtime TEXT NOT NULL,
                status TEXT NOT NULL,
                parity_verified INTEGER NOT NULL,
                attempts_used INTEGER NOT NULL,
                valid_citation_count INTEGER NOT NULL,
                rejected_citation_count INTEGER NOT NULL,
                duration_ms REAL NOT NULL,
                gcs_diff_uri TEXT NOT NULL,
                unified_diff TEXT NOT NULL,
                gcp_sync_status TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )

    # Opening existing DB idempotently initializes tenant_usage_monthly twice without errors
    for _ in range(2):
        with _sqlite_session(legacy_db) as conn:
            tables = {
                row["name"]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            assert "tenant_usage_monthly" in tables

    assert len(current_billing_period()) == 7
    assert normalize_billing_period(" 2026-05 ") == "2026-05"
    with pytest.raises(UsagePeriodValidationError):
        normalize_billing_period("2026-13")
    with pytest.raises(UsagePeriodValidationError):
        normalize_billing_period("bad-period")


def test_get_monthly_module_quota_handles_unlimited_and_positive(monkeypatch):
    monkeypatch.delenv("BASELINEX_MONTHLY_MODULE_QUOTA", raising=False)
    assert get_monthly_module_quota() is None

    for raw in ("", "   ", "0", "-3", "not-an-int"):
        monkeypatch.setenv("BASELINEX_MONTHLY_MODULE_QUOTA", raw)
        assert get_monthly_module_quota() is None

    monkeypatch.setenv("BASELINEX_MONTHLY_MODULE_QUOTA", " 25 ")
    assert get_monthly_module_quota() == 25


async def test_usage_metering_increments_and_isolates_across_tenants(client, monkeypatch):
    monkeypatch.setenv("BASELINEX_API_KEYS", "test-operator")
    client.headers["X-API-Key"] = "test-operator"
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")
    monkeypatch.delenv("BASELINEX_MONTHLY_MODULE_QUOTA", raising=False)
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    # 1) Default tenant single run
    r_def = await client.post(
        "/api/modernize/run",
        json={"file_path": "def.py", "legacy_code": _py_snippet("def"), "target_runtime": "Python 3.12"},
    )
    assert r_def.status_code == 200

    # 2) org_alpha / ws_1: 1 modernize run + 1 PR check covering 2 files
    r_a1 = await client.post(
        "/api/modernize/run",
        headers={"X-BaseLineX-Org-Id": "org_alpha", "X-BaseLineX-Workspace-Id": "ws_1"},
        json={"file_path": "a1.py", "legacy_code": _py_snippet("a1"), "target_runtime": "Python 3.12"},
    )
    assert r_a1.status_code == 200

    pr_res = await client.post(
        "/api/github/pr-check",
        headers={"X-BaseLineX-Org-Id": "org_alpha", "X-BaseLineX-Workspace-Id": "ws_1"},
        json={
            "repo_full_name": "acme/alpha",
            "pr_number": 12,
            "files": [
                {"filename": "mod_1.py", "source_code": _py_snippet("m1"), "baseline_source": _py_snippet("m1")},
                {"filename": "mod_2.py", "source_code": _py_snippet("m2"), "baseline_source": _py_snippet("m2")},
            ],
        },
    )
    assert pr_res.status_code == 200

    # 3) org_alpha / ws_2: 1 modernize run
    r_a2 = await client.post(
        "/api/modernize/run",
        headers={"X-BaseLineX-Org-Id": "org_alpha", "X-BaseLineX-Workspace-Id": "ws_2"},
        json={"file_path": "a2.py", "legacy_code": _py_snippet("a2"), "target_runtime": "Python 3.12"},
    )
    assert r_a2.status_code == 200

    # 4) org_beta / ws_edge: 1 batch-stream file
    stream_res = await client.post(
        "/api/modernize/batch-stream",
        headers={"X-BaseLineX-Org-Id": "org_beta", "X-BaseLineX-Workspace-Id": "ws_edge"},
        json={
            "files": [
                {
                    "relative_path": "edge.py",
                    "source_code": _py_snippet("edge"),
                    "target_runtime": "Python 3.12",
                }
            ]
        },
    )
    assert stream_res.status_code == 200

    # Check default tenant usage
    u_def = (await client.get("/api/usage")).json()
    assert u_def["org_id"] == DEFAULT_ORG_ID
    assert u_def["workspace_id"] == DEFAULT_WORKSPACE_ID
    assert u_def["period"] == current_billing_period()
    assert u_def["verified_modules"] == 1
    assert u_def["parity_runs"] == 1
    assert u_def["pr_checks"] == 0
    assert u_def["unlimited"] is True
    assert u_def["monthly_module_quota"] is None
    assert u_def["remaining_modules"] is None
    assert u_def["quota_exceeded"] is False

    # Check org_alpha / ws_1 scoped usage
    u_a1 = (
        await client.get(
            "/api/usage",
            headers={"X-BaseLineX-Org-Id": "org_alpha", "X-BaseLineX-Workspace-Id": "ws_1"},
        )
    ).json()
    assert u_a1["verified_modules"] == 3
    assert u_a1["parity_runs"] == 3
    assert u_a1["pr_checks"] == 1

    # Check org_alpha org-wide aggregate (?org_id=org_alpha)
    u_alpha_all = (await client.get("/api/usage", params={"org_id": "org_alpha"})).json()
    assert u_alpha_all["org_id"] == "org_alpha"
    assert u_alpha_all["workspace_id"] is None
    assert u_alpha_all["verified_modules"] == 4
    assert u_alpha_all["parity_runs"] == 4
    assert u_alpha_all["pr_checks"] == 1
    assert [w["workspace_id"] for w in u_alpha_all["workspaces"]] == ["ws_1", "ws_2"]

    # Check org_beta / ws_edge
    u_beta = (
        await client.get(
            "/api/usage",
            params={"org_id": "org_beta", "workspace_id": "ws_edge"},
        )
    ).json()
    assert u_beta["verified_modules"] == 1
    assert u_beta["parity_runs"] == 1

    # Prior billing period stays isolated from current month
    record_usage_event(
        org_id="org_alpha",
        workspace_id="ws_1",
        period="2024-01",
        verified_modules=99,
        parity_runs=99,
        pr_checks=10,
    )
    u_hist = (
        await client.get(
            "/api/usage",
            params={"org_id": "org_alpha", "workspace_id": "ws_1", "period": "2024-01"},
        )
    ).json()
    assert u_hist["verified_modules"] == 99
    assert (
        await client.get(
            "/api/usage",
            params={"org_id": "org_alpha", "workspace_id": "ws_1"},
        )
    ).json()["verified_modules"] == 3


async def test_quota_enforcement_returns_429_and_isolates_per_workspace(client, monkeypatch):
    monkeypatch.setenv("BASELINEX_API_KEYS", "test-operator")
    client.headers["X-API-Key"] = "test-operator"
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")
    monkeypatch.setenv("BASELINEX_MONTHLY_MODULE_QUOTA", "2")
    monkeypatch.setenv("BASELINEX_GITHUB_WEBHOOK_SECRET", "whsec_quota_test")
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    hdrs_a = {"X-BaseLineX-Org-Id": "org_quota", "X-BaseLineX-Workspace-Id": "ws_a"}
    hdrs_b = {"X-BaseLineX-Org-Id": "org_quota", "X-BaseLineX-Workspace-Id": "ws_b"}

    # Failed 422 request does NOT count against quota
    bad_req = await client.post(
        "/api/modernize/run",
        headers=hdrs_a,
        json={"file_path": "empty.py", "legacy_code": "   ", "target_runtime": "Python 3.12"},
    )
    assert bad_req.status_code == 422

    # Run 1 & 2 succeed cleanly
    for idx in (1, 2):
        res = await client.post(
            "/api/modernize/run",
            headers=hdrs_a,
            json={
                "file_path": f"m{idx}.py",
                "legacy_code": _py_snippet(f"q{idx}"),
                "target_runtime": "Python 3.12",
            },
        )
        assert res.status_code == 200

    usage_a = (await client.get("/api/usage", headers=hdrs_a)).json()
    assert usage_a["verified_modules"] == 2
    assert usage_a["monthly_module_quota"] == 2
    assert usage_a["remaining_modules"] == 0
    assert usage_a["quota_exceeded"] is True
    assert usage_a["unlimited"] is False

    expected_429 = {
        "detail": QUOTA_EXCEEDED_DETAIL,
        "org_id": "org_quota",
        "workspace_id": "ws_a",
        "used": 2,
        "quota": 2,
    }

    # 3rd /api/modernize/run -> structured HTTP 429
    blocked_run = await client.post(
        "/api/modernize/run",
        headers=hdrs_a,
        json={"file_path": "m3.py", "legacy_code": _py_snippet("q3"), "target_runtime": "Python 3.12"},
    )
    assert blocked_run.status_code == 429
    assert blocked_run.json() == expected_429

    # /api/modernize/batch-stream -> structured HTTP 429
    blocked_batch = await client.post(
        "/api/modernize/batch-stream",
        headers=hdrs_a,
        json={"files": [{"relative_path": "m3.py", "source_code": _py_snippet("q3"), "target_runtime": "Python 3.12"}]},
    )
    assert blocked_batch.status_code == 429
    assert blocked_batch.json() == expected_429

    # /api/github/pr-check -> structured HTTP 429
    blocked_pr = await client.post(
        "/api/github/pr-check",
        headers=hdrs_a,
        json={
            "repo_full_name": "acme/quota",
            "pr_number": 7,
            "files": [{"filename": "m3.py", "source_code": _py_snippet("q3"), "baseline_source": _py_snippet("q3")}],
        },
    )
    assert blocked_pr.status_code == 429
    assert blocked_pr.json() == expected_429

    monkeypatch.setenv("BASELINEX_GITHUB_REPOSITORIES", json.dumps({"org_quota/ws_a": ["acme/quota"]}))
    # /api/github/webhook -> structured HTTP 429
    wh_payload = json.dumps(
        {
            "action": "opened",
            "number": 7,
            "repository": {"full_name": "acme/quota"},
            "pull_request": {
                "number": 7,
                "head": {"sha": "abc1234", "ref": "feat/q"},
                "base": {"ref": "main"},
            },
        }
    ).encode("utf-8")
    blocked_wh = await client.post(
        "/api/github/webhook",
        content=wh_payload,
        headers={
            **hdrs_a,
            "X-GitHub-Event": "pull_request",
            "X-Hub-Signature-256": _sign_webhook("whsec_quota_test", wh_payload),
        },
    )
    assert blocked_wh.status_code == 429
    assert blocked_wh.json() == expected_429

    # Sibling workspace ws_b in the same org remains unblocked (isolated quota)
    ok_b = await client.post(
        "/api/modernize/run",
        headers=hdrs_b,
        json={"file_path": "b1.py", "legacy_code": _py_snippet("qb"), "target_runtime": "Python 3.12"},
    )
    assert ok_b.status_code == 200

    # Zero / negative quota disables blocking (unlimited mode)
    monkeypatch.setenv("BASELINEX_MONTHLY_MODULE_QUOTA", "0")
    unblocked_a = await client.post(
        "/api/modernize/run",
        headers=hdrs_a,
        json={"file_path": "m4.py", "legacy_code": _py_snippet("q4"), "target_runtime": "Python 3.12"},
    )
    assert unblocked_a.status_code == 200


async def test_usage_endpoint_enforces_api_key_and_validates_params(client, monkeypatch):
    monkeypatch.setenv("BASELINEX_API_KEYS", "usage-api-key")

    no_key = await client.get("/api/usage")
    assert no_key.status_code == 401
    assert no_key.json() == {"detail": AUTH_ERROR_DETAIL}

    bad_key = await client.get("/api/usage", headers={"X-API-Key": "wrong"})
    assert bad_key.status_code == 401

    ok_x_key = await client.get("/api/usage", headers={"X-API-Key": "usage-api-key"})
    assert ok_x_key.status_code == 200

    ok_bearer = await client.get(
        "/api/usage",
        headers={
            "Authorization": "Bearer usage-api-key",
            "X-BaseLineX-Org-Id": "org_billed",
            "X-BaseLineX-Workspace-Id": "ws_main",
        },
    )
    assert ok_bearer.status_code == 200
    assert ok_bearer.json()["org_id"] == "org_billed"
    assert ok_bearer.json()["workspace_id"] == "ws_main"

    bad_period = await client.get(
        "/api/usage",
        headers={"X-API-Key": "usage-api-key"},
        params={"period": "2026-99"},
    )
    assert bad_period.status_code == 400

@pytest.mark.parametrize("status,verified,expected", [
    ("PARITY_FAILED", False, 0),
    ("CITATION_ERROR", True, 0),
    ("VERIFIED_PARITY", True, 1),
])
async def test_only_verified_reports_consume_quota(monkeypatch, status, verified, expected):
    from app.routes import modernize

    report = MagicMock(status=status)
    report.parity.parity_verified = verified
    from app.services.usage_meter import metered_module
    report.policy_evaluation = None
    async def fake_verify(*args, **kwargs):
        return report
    monkeypatch.setattr(modernize, "modernize_and_verify_module", metered_module(fake_verify))
    monkeypatch.setattr(modernize, "sync_modernization_audit_to_gcp", lambda *args: {})
    await modernize._execute_and_record_run("worker.py", "pass", "Python 3.12")
    from app.services.usage_meter import fetch_usage_summary

    usage = fetch_usage_summary(org_id=DEFAULT_ORG_ID, workspace_id=DEFAULT_WORKSPACE_ID)
    assert usage.verified_modules == expected
    assert usage.parity_runs == 1
