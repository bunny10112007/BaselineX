from datetime import datetime
import hashlib
import sqlite3
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from app.core import db
from app.core.tenant import TenantContext
from app.main import app
from app.services import modernizer
from app.services.modernizer import LineCitation, ModernizationPlan
from app.services.receipt_store import (
    ReceiptNotFoundError,
    ReceiptStorageUnavailableError,
    ReceiptTenantMismatchError,
    ReceiptValidationError,
    VerificationReceipt,
    get_receipt,
    save_receipt,
)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _base_receipt_dict(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "schema_version": 1,
        "run_id": "run_abc123",
        "file_path": "billing/calc.py",
        "repo_full_name": None,
        "base_commit_sha": None,
        "source_sha256": _sha256("def f():\n    return 1\n"),
        "display_candidate_sha256": _sha256("def f() -> int:\n    return 1\n"),
        "candidate_sha256": _sha256("def f() -> int:\n    return 1\n"),
        "tests_sha256": _sha256("def test_f():\n    assert f() == 1\n"),
        "baseline_snapshot_sha256": None,
        "candidate_snapshot_sha256": None,
        "runtime": "python",
        "verification_scope": "independent_callable_cases",
        "outcome": "pass",
        "cases_run": 10,
        "cases_passed": 10,
        "policy_passed": True,
        "runner_revision": None,
    }
    payload.update(overrides)
    return payload


def test_save_and_get_receipt_overrides_server_fields_and_roundtrips(tmp_path, monkeypatch):
    tenant = TenantContext(org_id="org_alpha", workspace_id="ws_core", actor="alice@alpha.io")

    # Client-supplied receipt_id, org_id, workspace_id, created_at must be ignored/overridden
    raw = _base_receipt_dict(
        receipt_id="client-forged-id",
        org_id="org_forged",
        workspace_id="ws_forged",
        created_at="1999-01-01T00:00:00Z",
    )
    receipt_id = save_receipt(tenant, raw)
    assert receipt_id != "client-forged-id"

    stored = get_receipt(tenant, receipt_id)
    assert isinstance(stored, VerificationReceipt)
    assert stored.schema_version == 1
    assert stored.receipt_id == receipt_id
    assert stored.org_id == "org_alpha"
    assert stored.workspace_id == "ws_core"
    assert stored.created_at != "1999-01-01T00:00:00Z"
    parsed_dt = datetime.fromisoformat(stored.created_at)
    assert parsed_dt.tzinfo is not None

    # Also accepts VerificationReceipt Pydantic model directly
    receipt_id_2 = save_receipt(tenant, stored)
    assert receipt_id_2 != receipt_id
    assert get_receipt(tenant, receipt_id_2).receipt_id == receipt_id_2


def test_save_receipt_enforces_fail_closed_invariants():
    tenant = TenantContext(org_id="org_inv", workspace_id="ws_inv")

    # cases_run == 0 with outcome="pass" downgrades to "insufficient"
    rid_zero = save_receipt(
        tenant,
        _base_receipt_dict(
            verification_scope="structural_only",
            outcome="pass",
            cases_run=0,
            cases_passed=0,
        ),
    )
    assert get_receipt(tenant, rid_zero).outcome == "insufficient"

    # cases_passed < cases_run with outcome="pass" downgrades to "fail"
    rid_partial = save_receipt(
        tenant,
        _base_receipt_dict(outcome="pass", cases_run=5, cases_passed=4),
    )
    assert get_receipt(tenant, rid_partial).outcome == "fail"

    # policy_passed=False with outcome="pass" downgrades to "fail"
    rid_policy = save_receipt(
        tenant,
        _base_receipt_dict(outcome="pass", cases_run=5, cases_passed=5, policy_passed=False),
    )
    assert get_receipt(tenant, rid_policy).outcome == "fail"

    # cases_passed > cases_run is rejected
    with pytest.raises(ReceiptValidationError):
        save_receipt(tenant, _base_receipt_dict(cases_run=3, cases_passed=4))


def test_get_receipt_tenant_isolation_not_found_and_storage_failure(monkeypatch):
    alice = TenantContext(org_id="org_alice", workspace_id="ws_1")
    bob = TenantContext(org_id="org_bob", workspace_id="ws_1")
    alice_other_ws = TenantContext(org_id="org_alice", workspace_id="ws_2")

    rid = save_receipt(alice, _base_receipt_dict())

    with pytest.raises(ReceiptTenantMismatchError) as exc_bob:
        get_receipt(bob, rid)
    assert exc_bob.value.status_code == 403

    with pytest.raises(ReceiptTenantMismatchError):
        get_receipt(alice_other_ws, rid)

    with pytest.raises(ReceiptNotFoundError) as exc_missing:
        get_receipt(alice, "00000000-0000-0000-0000-000000000000")
    assert exc_missing.value.status_code == 404

    def _broken_db(*_args, **_kwargs):
        raise db.DatabaseConfigurationError("db down")

    monkeypatch.setattr("app.services.receipt_store.database_session", _broken_db)
    with pytest.raises(ReceiptStorageUnavailableError) as exc_save:
        save_receipt(alice, _base_receipt_dict())
    assert exc_save.value.status_code == 503

    with pytest.raises(ReceiptStorageUnavailableError) as exc_get:
        get_receipt(alice, rid)
    assert exc_get.value.status_code == 503


def test_receipt_store_works_with_postgres_stub(tmp_path, monkeypatch):
    from tests.test_db_persistence import PostgresStub

    monkeypatch.setenv("DATABASE_URL", "postgres://stub/test")
    driver = SimpleNamespace(
        connect=lambda *a, **kw: PostgresStub(tmp_path / "pg-receipts.db"),
        IntegrityError=sqlite3.IntegrityError,
        Error=sqlite3.Error,
        dict_row=dict,
    )
    monkeypatch.setattr(db, "import_module", lambda _name: driver)
    monkeypatch.setattr(db, "_initialized", set())

    tenant = TenantContext(org_id="org_pg", workspace_id="ws_pg")
    rid = save_receipt(tenant, _base_receipt_dict())
    loaded = get_receipt(tenant, rid)
    assert loaded.receipt_id == rid
    assert loaded.org_id == "org_pg"
    assert loaded.outcome == "pass"


@pytest.mark.parametrize("outcome", ["insufficient", "unavailable", "fail"])
def test_route_preserves_explicit_runner_outcome(outcome):
    from app.routes.modernize import _build_receipt_payload

    report = SimpleNamespace(
        run_id="run-real", file_path="module.py", modernized_code="print(1)\n",
        characterization_tests="assert True", status="VERIFIED_PARITY",
        cases_run=1, cases_passed=1, verification_scope="stdout_only", outcome=outcome,
        parity=SimpleNamespace(parity_verified=True),
    )
    assert _build_receipt_payload(report, "print(1)\n")["outcome"] == outcome


def test_route_legacy_fallback_does_not_invent_independent_cases():
    from app.routes.modernize import _build_receipt_payload

    report = SimpleNamespace(
        run_id="run-legacy", file_path="module.py", modernized_code="def f(): pass\n",
        characterization_tests="def test_import():\n    assert True\n", status="VERIFIED_PARITY",
        parity=SimpleNamespace(
            parity_verified=True, tests_passed=True, baseline_exit_code=0,
            modernized_exit_code=0, baseline_stdout="", stdout_exact_match=True,
            test_output="1 passed",
        ),
    )
    payload = _build_receipt_payload(report, "def f(): pass\n")
    assert payload["verification_scope"] == "structural_only"
    assert payload["cases_run"] == 0
    assert payload["outcome"] == "insufficient"
    report.parity.baseline_stdout = "real observed output"
    payload = _build_receipt_payload(report, "def f(): pass\n")
    assert payload["verification_scope"] == "stdout_only"
    assert payload["cases_run"] == 1


def _register_and_client(email: str, org_name: str, workspace_name: str) -> TestClient:
    tc = TestClient(app)
    res = tc.post(
        "/api/auth/register",
        json={
            "email": email,
            "password": "StrongPassword!123",
            "full_name": email.split("@")[0],
            "org_name": org_name,
            "workspace_name": workspace_name,
        },
    )
    assert res.status_code == 201, res.text
    return tc


def test_http_receipt_endpoint_auth_tenant_isolation_and_exact_hashes(monkeypatch):
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)

    anon = TestClient(app)
    assert anon.get("/api/modernize/receipts/missing-id").status_code == 401

    alice = _register_and_client("alice@alpha.dev", "Alpha Corp", "Core")
    bob = _register_and_client("bob@beta.dev", "Beta Corp", "Payments")
    alice_user = alice.get("/api/auth/me").json()["user"]

    # Reject client attempts to supply or repair receipt fields
    tamper = alice.post(
        "/api/modernize/run",
        json={
            "file_path": "mod.py",
            "legacy_code": "print(1)\n",
            "target_runtime": "Python 3.12",
            "receipt_id": "forged",
        },
    )
    assert tamper.status_code == 422

    # Exact UTF-8 bytes including trailing spaces and CRLF must be hashed without normalization
    legacy_source = "def greet():\r\n    return 'hi'   \r\nprint(greet())\r\n"
    run_res = alice.post(
        "/api/modernize/run",
        headers={
            "X-BaseLineX-Org-Id": "beta-corp",
            "X-BaseLineX-Workspace-Id": "payments",
        },
        json={
            "file_path": "greet.py",
            "legacy_code": legacy_source,
            "target_runtime": "Python 3.12",
        },
    )
    assert run_res.status_code == 200, run_res.text
    run_body = run_res.json()
    assert run_body["status"] == "VERIFIED_PARITY"
    assert run_body["org_id"] == alice_user["org_id"]
    assert run_body["workspace_id"] == alice_user["workspace_id"]
    receipt_id = run_body["receipt_id"]
    assert isinstance(receipt_id, str) and len(receipt_id) >= 32

    # Alice fetches her receipt (headers still cannot override session tenant)
    get_alice = alice.get(
        f"/api/modernize/receipts/{receipt_id}",
        headers={
            "X-BaseLineX-Org-Id": "beta-corp",
            "X-BaseLineX-Workspace-Id": "payments",
        },
    )
    assert get_alice.status_code == 200, get_alice.text
    receipt = get_alice.json()
    assert receipt["receipt_id"] == receipt_id
    assert receipt["run_id"] == run_body["run_id"]
    assert receipt["org_id"] == alice_user["org_id"]
    assert receipt["workspace_id"] == alice_user["workspace_id"]
    assert receipt["source_sha256"] == _sha256(legacy_source)
    assert receipt["display_candidate_sha256"] == _sha256(run_body["modernized_code"])
    assert receipt["candidate_sha256"] == _sha256(run_body["modernized_code"])
    assert receipt["tests_sha256"] == _sha256(run_body["characterization_tests"])
    assert receipt["runtime"] == "python"
    assert receipt["verification_scope"] == "independent_callable_cases"
    assert receipt["outcome"] == "pass"
    assert receipt["cases_run"] >= 1
    assert receipt["cases_passed"] == receipt["cases_run"]
    assert receipt["policy_passed"] is True

    # Bob cannot fetch Alice's receipt even with forged tenant headers -> 403
    get_bob = bob.get(
        f"/api/modernize/receipts/{receipt_id}",
        headers={
            "X-BaseLineX-Org-Id": "alpha-corp",
            "X-BaseLineX-Workspace-Id": "core",
        },
    )
    assert get_bob.status_code == 403

    # Missing receipt returns 404
    assert alice.get("/api/modernize/receipts/nonexistent-receipt-id").status_code == 404


def test_http_structural_sqlite_fail_and_storage_503_mapping(monkeypatch):
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)

    alice = _register_and_client("scope@acme.dev", "Acme", "Verify")

    # 1) Structural-only Java offline fallback cannot claim executed behavioral parity.
    java_sample = alice.get("/api/modernize/sample", params={"lang": "java"}).json()
    java_res = alice.post("/api/modernize/run", json=java_sample)
    assert java_res.status_code == 200
    java_body = java_res.json()
    assert java_body["status"] == "PARITY_FAILED"
    java_receipt = alice.get(f"/api/modernize/receipts/{java_body['receipt_id']}").json()
    assert java_receipt["verification_scope"] == "structural_only"
    assert java_receipt["cases_run"] == 0
    assert java_receipt["outcome"] == "insufficient"

    # 2) SQLite projection -> verification_scope='sqlite_projection', outcome='pass'
    sql_sample = alice.get("/api/modernize/sample", params={"lang": "sql"}).json()
    sql_res = alice.post("/api/modernize/run", json=sql_sample)
    assert sql_res.status_code == 200
    sql_receipt = alice.get(f"/api/modernize/receipts/{sql_res.json()['receipt_id']}").json()
    assert sql_receipt["verification_scope"] == "sqlite_projection"
    assert sql_receipt["cases_run"] == 1
    assert sql_receipt["cases_passed"] == 1
    assert sql_receipt["outcome"] == "pass"

    # 3) Parity failure -> outcome='fail'
    broken_plan = ModernizationPlan(
        module_summary="Broken output",
        citations=[LineCitation(file_path="fail.py", start_line=1, end_line=1, finding="changed")],
        modernized_code='print("WRONG")\n',
        characterization_tests="def test_smoke():\n    assert True\n",
        migration_notes=[],
    )
    with monkeypatch.context() as mp:
        mp.setattr(
            modernizer,
            "_call_gemini_modernizer_sync",
            lambda *_a, **_kw: broken_plan,
        )
        fail_res = alice.post(
            "/api/modernize/run",
            json={
                "file_path": "fail.py",
                "legacy_code": 'print("RIGHT")\n',
                "target_runtime": "Python 3.12",
            },
        )
    assert fail_res.status_code == 200
    assert fail_res.json()["status"] == "PARITY_FAILED"
    fail_receipt = alice.get(f"/api/modernize/receipts/{fail_res.json()['receipt_id']}").json()
    assert fail_receipt["cases_run"] >= 1
    assert fail_receipt["outcome"] == "fail"

    # 4) Policy failure with VERIFIED_PARITY -> fail-closed outcome='fail'
    strict_policy_yaml = (
        "max_complexity_increase_pct: 0\n"
        "min_maintainability_score: 100\n"
        "min_type_coverage_pct: 100\n"
        "block_high_severity_sinks: true\n"
        "require_zero_leaked_secrets: true\n"
    )
    policy_res = alice.post(
        "/api/modernize/run",
        json={
            **sql_sample,
            "policy_yaml": strict_policy_yaml,
        },
    )
    assert policy_res.status_code == 200
    policy_body = policy_res.json()
    assert policy_body["policy_evaluation"]["passed"] is False
    policy_receipt = alice.get(f"/api/modernize/receipts/{policy_body['receipt_id']}").json()
    assert policy_receipt["policy_passed"] is False
    assert policy_receipt["outcome"] == "fail"

    # 5) Batch stream emits receipt_id on file_completed and persists server receipt
    batch_res = alice.post(
        "/api/modernize/batch-stream",
        json={
            "stop_on_failure": True,
            "files": [
                {
                    "relative_path": sql_sample["file_path"],
                    "source_code": sql_sample["legacy_code"],
                    "target_runtime": sql_sample["target_runtime"],
                }
            ],
        },
    )
    assert batch_res.status_code == 200
    assert '"receipt_id":' in batch_res.text

    # 6) Storage unavailable -> explicit HTTP 503 on both /run and /receipts/{id}
    def _fail_db(*_args, **_kwargs):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr("app.services.receipt_store.database_session", _fail_db)
    run_503 = alice.post("/api/modernize/run", json=sql_sample)
    assert run_503.status_code == 503
    get_503 = alice.get(f"/api/modernize/receipts/{sql_res.json()['receipt_id']}")
    assert get_503.status_code == 503
