import ast
import io
import json
import subprocess
import sys
import threading
from types import SimpleNamespace
import urllib.request

import httpx
import pytest

from app.main import app
from app.services.sql_modernizer import (
    execute_sql_parity_sync,
    normalize_postgres_for_sqlite_exec,
)


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


async def test_sql_sample_and_offline_result_set_parity(client, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")

    sample_res = await client.get("/api/modernize/sample", params={"lang": "sql"})
    assert sample_res.status_code == 200
    sample = sample_res.json()
    assert sample["file_path"] == "legacy_billing_report.sql"
    assert sample["target_runtime"] == "PostgreSQL 16"
    assert "IFNULL" in sample["legacy_code"]
    assert "`customers`" in sample["legacy_code"]

    run_res = await client.post(
        "/api/modernize/run",
        json={
            "file_path": sample["file_path"],
            "legacy_code": sample["legacy_code"],
            "target_runtime": sample["target_runtime"],
        },
    )
    assert run_res.status_code == 200
    report = run_res.json()
    assert report["status"] == "VERIFIED_PARITY"
    assert report["target_runtime"] == "PostgreSQL 16"
    assert "`" not in report["modernized_code"]
    assert "COALESCE(" in report["modernized_code"]
    assert "INNER JOIN" in report["modernized_code"]
    assert len(report["attempts"]) == 1
    assert report["attempts"][0]["parity_verified"] is True

    # Confirm exact row-by-row canonical result-set parity against seeded tables
    parity = execute_sql_parity_sync(sample["legacy_code"], report["modernized_code"])
    assert parity["parity_verified"] is True
    assert parity["baseline_stdout"] == parity["modernized_stdout"]
    parsed = json.loads(parity["baseline_stdout"])
    assert parsed["columns"] == [
        "customer_id",
        "account_name",
        "tier",
        "issued_ts",
        "net_due_cents",
        "paid_cents",
    ]
    assert len(parsed["rows"]) == 3
    # Void invoice 1004 (customer 103) excluded; invoice 1002 NULL fields normalized
    assert [row[0] for row in parsed["rows"]] == [101, 101, 102]
    assert parsed["rows"][1] == [
        101,
        "Acme Freight LLC",
        "standard",
        "2026-02-01 14:15:00",
        84000,
        0,
    ]

    assert report["quality_scorecard"] is not None
    assert report["golden_test_filename"] == "tests/test_legacy_billing_report_parity.py"
    ast.parse(report["golden_test_code"])


def test_sql_parity_detects_result_set_mismatch_and_dialect_casts():
    pg_snippet = (
        "SELECT CAST(i.issued_at AS TIMESTAMP) AS ts, "
        "STRING_AGG(c.region, ',') AS regions, "
        "i.subtotal_cents::INTEGER AS sub "
        "FROM customers c INNER JOIN invoices i ON i.customer_id = c.id "
        "WHERE c.account_name ILIKE '%acme%' AND TRUE = TRUE "
        "ORDER BY i.id ASC NULLS LAST;"
    )
    projected = normalize_postgres_for_sqlite_exec(pg_snippet)
    assert "DATETIME(i.issued_at)" in projected
    assert "GROUP_CONCAT(" in projected
    assert "CAST(i.subtotal_cents AS INTEGER)" in projected
    assert " LIKE " in projected

    legacy_q = "SELECT id, status FROM invoices WHERE IFNULL(status, 'open') <> 'void' ORDER BY id;"
    broken_pg_q = "SELECT id, status FROM invoices ORDER BY id;"
    mismatch = execute_sql_parity_sync(legacy_q, broken_pg_q)
    assert mismatch["parity_verified"] is False
    assert mismatch["stdout_exact_match"] is False
    assert "Result-set parity mismatch" in mismatch["test_output"]


async def test_shadow_wrapper_generation_python_execution_and_mismatch_audit(
    client, monkeypatch
):
    legacy_py = "def calc_total(subtotal, tax_rate=0.1):\n    return round(subtotal * (1 + tax_rate), 2)\n"
    modern_py = "def calc_total(subtotal: float, tax_rate: float = 0.1) -> float:\n    return round(subtotal * (1.0 + tax_rate), 2)\n"

    res = await client.post(
        "/api/modernize/shadow-wrapper",
        json={
            "file_path": "billing/legacy_calc.py",
            "legacy_code": legacy_py,
            "modernized_code": modern_py,
            "target_runtime": "Python 3.12",
        },
    )
    assert res.status_code == 200
    bundle = res.json()
    assert bundle["filename"] == "shadow_legacy_calc.py"
    assert bundle["language"] == "python"
    ast.parse(bundle["wrapper_code"])

    ns: dict[str, object] = {}
    exec(bundle["wrapper_code"], ns)
    wire_fn = ns["wire_legacy_calc_shadow"]

    captured: list[dict] = []
    dispatched = threading.Event()

    class _FakeResp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def _fake_urlopen(req, timeout=2.0):
        captured.append(json.loads(req.data.decode("utf-8")))
        dispatched.set()
        return _FakeResp(b"{}")

    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)

    legacy_mod = SimpleNamespace(calc_total=lambda amount: amount * 10)
    divergent_modern = SimpleNamespace(calc_total=lambda amount: amount * 11)
    from concurrent.futures import ThreadPoolExecutor
    executor = ThreadPoolExecutor(max_workers=1)
    def submit(fn, args, kwargs):
        return executor.submit(fn, *args, **kwargs)
    proxied = wire_fn(legacy_mod, divergent_modern, shadow_submit=submit, audit_url="http://127.0.0.1:8000/api/audit/shadow-mismatch")

    result = proxied["calc_total"](5)
    assert result == 50  # Authoritative legacy output always returned
    assert dispatched.wait(timeout=3.0)
    assert len(captured) == 1
    assert captured[0]["file_path"] == "billing/legacy_calc.py"
    assert captured[0]["function_name"] == "calc_total"
    assert captured[0]["legacy_output"] == "50"
    assert captured[0]["modernized_output"] == "55"

    # Non-blocking even when modernized implementation raises an exception
    dispatched.clear()
    failing_modern = SimpleNamespace(calc_total=lambda _amount: 1 / 0)
    proxied_err = wire_fn(legacy_mod, failing_modern, shadow_submit=submit, audit_url="http://127.0.0.1:8000/api/audit/shadow-mismatch")
    assert proxied_err["calc_total"](7) == 70
    assert dispatched.wait(timeout=3.0)
    assert "ZeroDivisionError" in captured[-1]["error"]
    executor.shutdown(wait=True)


async def test_shadow_wrapper_generation_javascript_and_sql_rejection(client):
    js_legacy = "function calculateInvoice(amount) { return amount * 1.1; }"
    js_modern = "export function calculateInvoice(amount: number): number { return amount * 1.1; }"

    js_res = await client.post(
        "/api/modernize/shadow-wrapper",
        json={
            "file_path": "src/invoice_service.js",
            "legacy_code": js_legacy,
            "modernized_code": js_modern,
            "target_runtime": "Node 22 + TypeScript",
        },
    )
    assert js_res.status_code == 200
    js_bundle = js_res.json()
    assert js_bundle["filename"] == "shadow_invoice_service.mts"
    assert js_bundle["language"] == "javascript"
    assert "createShadowProxy" in js_bundle["wrapper_code"]
    assert "createShadowExpressMiddleware" in js_bundle["wrapper_code"]
    assert "wireInvoiceServiceShadow" in js_bundle["wrapper_code"]
    assert "calculateInvoice: createShadowProxy(" in js_bundle["wrapper_code"]
    assert "/api/audit/shadow-mismatch" in js_bundle["wrapper_code"]

    sql_res = await client.post(
        "/api/modernize/shadow-wrapper",
        json={
            "file_path": "legacy_billing_report.sql",
            "legacy_code": "SELECT 1;",
            "modernized_code": "SELECT 1;",
            "target_runtime": "PostgreSQL 16",
        },
    )
    assert sql_res.status_code == 422


async def test_shadow_mismatch_audit_persistence(client, monkeypatch):
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)

    empty_res = await client.get("/api/audit/shadow-mismatches")
    assert empty_res.status_code == 200
    assert empty_res.json()["mismatches"] == []

    post_res = await client.post(
        "/api/audit/shadow-mismatch",
        json={
            "file_path": "billing/legacy_calc.py",
            "function_name": "calc_total",
            "inputs_repr": "args=(100,), kwargs={}",
            "legacy_output": "110",
            "modernized_output": "112",
            "error": "",
        },
    )
    assert post_res.status_code == 200
    created = post_res.json()
    assert created["file_path"] == "billing/legacy_calc.py"
    assert created["function_name"] == "calc_total"
    assert created["legacy_output"] == "110"
    assert created["modernized_output"] == "112"
    assert created["mismatch_id"]

    list_res = await client.get("/api/audit/shadow-mismatches")
    assert list_res.status_code == 200
    listed = list_res.json()
    assert listed["storage_backend"] == "local_sqlite_fallback"
    assert listed["gcp_configured"] is False
    assert len(listed["mismatches"]) == 1
    assert listed["mismatches"][0]["mismatch_id"] == created["mismatch_id"]

def test_write_parity_and_standalone_sql_export(tmp_path):
    from app.services.modernizer import build_golden_test_code

    legacy = "CREATE TABLE counts(n INTEGER); INSERT INTO counts VALUES(1);"
    different = legacy.replace("VALUES(1)", "VALUES(2)")
    assert not execute_sql_parity_sync(legacy, different)["parity_verified"]
    modern = legacy.replace("VALUES(1)", "VALUES(1::INTEGER)")
    parity = execute_sql_parity_sync(legacy, modern)
    assert parity["parity_verified"]
    code = build_golden_test_code("counts.sql", "", SimpleNamespace(**parity), False, True)
    suite = tmp_path / "tests" / "test_counts.py"
    suite.parent.mkdir()
    suite.write_text(code + "\ntest_golden_sql_result_set_parity()\n", encoding="utf-8")
    target = tmp_path / "counts.sql"
    target.write_text(modern, encoding="utf-8")
    command = [sys.executable, "-I", "-S", str(suite)]
    subprocess.run(command, cwd=tmp_path, check=True)
    target.write_text(different, encoding="utf-8")
    assert subprocess.run(command, cwd=tmp_path, capture_output=True).returncode != 0
