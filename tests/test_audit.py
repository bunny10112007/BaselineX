from types import SimpleNamespace
import httpx
import pytest

from app.cloud.gcp_sync import sync_modernization_audit_to_gcp
from app.main import app
from app.services import modernizer
from app.services.modernizer import LineCitation, ModernizationPlan


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


async def test_audit_endpoints_handle_empty_sqlite_store(client, monkeypatch):
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)

    runs_res = await client.get("/api/audit/runs")
    assert runs_res.status_code == 200
    runs_body = runs_res.json()
    assert runs_body["runs"] == []
    assert runs_body["storage_backend"] == "local_sqlite_fallback"
    assert runs_body["gcp_configured"] is False

    metrics_res = await client.get("/api/audit/metrics")
    assert metrics_res.status_code == 200
    metrics = metrics_res.json()
    assert metrics["total_runs"] == 0
    assert metrics["parity_pass_rate"] == 0.0
    assert metrics["citation_accuracy_rate"] == 0.0
    assert metrics["regressions_caught_and_healed"] == 0
    assert metrics["avg_latency_ms"] == 0.0


async def test_audit_persists_runs_and_computes_metrics_accurately(client, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)

    # Run 1: Clean Python sample (Attempt 1 pass, 3 valid citations, 0 rejected)
    sample = (await client.get("/api/modernize/sample")).json()
    r1 = await client.post(
        "/api/modernize/run",
        json={
            "file_path": sample["file_path"],
            "legacy_code": sample["legacy_code"],
            "target_runtime": "Python 3.12",
        },
    )
    assert r1.status_code == 200

    # Run 2: Self-healed Python run (Attempt 1 fail -> Attempt 2 pass, 1 valid citation)
    r2 = await client.post(
        "/api/modernize/run",
        json={
            "file_path": "heal.py",
            "legacy_code": (
                "# baselinex:simulate-self-heal\n"
                "def compute_tax(amount, pct):\n"
                "    return int((amount * pct) / 100)\n\n"
                'if __name__ == "__main__":\n'
                "    print(compute_tax(155, 10))\n"
            ),
            "target_runtime": "Python 3.12",
        },
    )
    assert r2.status_code == 200

    # Run 3: Unhealed regression + 1 valid + 1 rejected citation
    bad_plan = ModernizationPlan(
        module_summary="Broken output and ghost line citation.",
        citations=[
            LineCitation(file_path="fail.py", start_line=1, end_line=1, finding="Real line"),
            LineCitation(file_path="fail.py", start_line=10, end_line=20, finding="Ghost line"),
        ],
        modernized_code='print("BAD")\n',
        characterization_tests="def test_smoke():\n    assert True\n",
        migration_notes=[],
    )
    monkeypatch.setattr(
        modernizer,
        "_call_gemini_modernizer_sync",
        lambda *_args, **_kwargs: bad_plan,
    )
    r3 = await client.post(
        "/api/modernize/run",
        json={
            "file_path": "fail.py",
            "legacy_code": 'print("GOOD")\n',
            "target_runtime": "Python 3.12",
        },
    )
    assert r3.status_code == 200
    assert r3.json()["status"] == "PARITY_FAILED"

    runs_res = await client.get("/api/audit/runs?limit=10")
    assert runs_res.status_code == 200
    runs = runs_res.json()["runs"]
    assert len(runs) == 3
    by_file = {r["file_path"]: r for r in runs}
    assert by_file["legacy_payroll_calc.py"]["attempts_used"] == 1
    assert by_file["heal.py"]["attempts_used"] == 2
    assert by_file["heal.py"]["parity_verified"] is True
    assert by_file["fail.py"]["parity_verified"] is False
    assert by_file["fail.py"]["rejected_citation_count"] == 1
    assert by_file["legacy_payroll_calc.py"]["duration_ms"] >= 0.0
    assert "--- legacy/legacy_payroll_calc.py" in by_file["legacy_payroll_calc.py"]["unified_diff"]

    metrics_res = await client.get("/api/audit/metrics")
    assert metrics_res.status_code == 200
    metrics = metrics_res.json()
    assert metrics["total_runs"] == 3
    # 2 of 3 verified (66.7%)
    assert metrics["parity_pass_rate"] == pytest.approx(66.7, abs=0.1)
    # Valid citations: 3 (Run 1) + 1 (Run 2) + 1 (Run 3) = 5; Rejected: 1 -> 5/6 = 83.3%
    assert metrics["citation_accuracy_rate"] == pytest.approx(83.3, abs=0.1)
    # Run 2 self-healed + Run 3 blocked = 2
    assert metrics["regressions_caught_and_healed"] == 2
    assert metrics["avg_latency_ms"] >= 0.0


async def test_audit_falls_back_to_sqlite_when_gcp_unreachable(client, monkeypatch):
    import google.cloud.firestore as gc_firestore

    def _broken_firestore(project: str):
        raise RuntimeError("Simulated offline Firestore outage")

    monkeypatch.setattr(gc_firestore, "Client", _broken_firestore)
    monkeypatch.setenv("GCP_PROJECT_ID", "offline-proj")
    monkeypatch.setenv("BASELINEX_GCS_BUCKET", "")

    sync_res = sync_modernization_audit_to_gcp(
        "run_offline_fb",
        {
            "file_path": "fallback.py",
            "target_runtime": "Python 3.12",
            "status": "VERIFIED_PARITY",
            "parity": {"parity_verified": True},
            "valid_citations": [{"file_path": "fallback.py", "start_line": 1, "end_line": 1, "finding": "ok"}],
            "rejected_citations": [],
            "attempts": [SimpleNamespace(attempt_number=1)],
            "duration_ms": 42.5,
        },
        "--- a\n+++ b\n",
    )
    assert sync_res["backend"] == "gcp_error_fallback"

    runs_res = await client.get("/api/audit/runs")
    assert runs_res.status_code == 200
    body = runs_res.json()
    assert body["storage_backend"] == "local_sqlite_fallback"
    assert body["gcp_configured"] is True
    assert len(body["runs"]) == 1
    assert body["runs"][0]["run_id"] == "run_offline_fb"


async def test_audit_empty_firestore_returns_gcp_firestore_not_sqlite_fallback(client, monkeypatch):
    import google.cloud.firestore as gc_firestore
    from app.cloud.gcp_sync import _normalize_audit_record, _save_to_sqlite

    # Seed local SQLite with a run to verify empty Firestore does not silently fall back to it
    _save_to_sqlite(
        _normalize_audit_record(
            run_id="local_only_1",
            report_payload={"file_path": "local.py", "status": "VERIFIED_PARITY", "parity": {"parity_verified": True}},
            diff_text="",
            gcs_uri="",
            gcp_sync_status="skipped",
            created_at="2026-12-01T00:00:00+00:00",
        )
    )

    class EmptyQuery:
        def order_by(self, *_args, **_kwargs):
            return self

        def limit(self, *_args, **_kwargs):
            return self

        def stream(self):
            return iter([])

    class EmptyFirestoreClient:
        def __init__(self, project: str) -> None:
            self.project = project

        def collection(self, _name: str):
            return EmptyQuery()

    monkeypatch.setattr(gc_firestore, "Client", EmptyFirestoreClient)
    monkeypatch.setenv("GCP_PROJECT_ID", "live-empty-proj")

    runs_res = await client.get("/api/audit/runs")
    assert runs_res.status_code == 200
    body = runs_res.json()
    assert body["runs"] == []
    assert body["storage_backend"] == "gcp_firestore"
    assert body["gcp_configured"] is True

    metrics_res = await client.get("/api/audit/metrics")
    assert metrics_res.status_code == 200
    m_body = metrics_res.json()
    assert m_body["total_runs"] == 0
    assert m_body["storage_backend"] == "gcp_firestore"


async def test_audit_metrics_aggregates_more_than_200_runs(client, monkeypatch):
    from app.cloud.gcp_sync import _normalize_audit_record, _save_to_sqlite

    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)
    for idx in range(205):
        _save_to_sqlite(
            _normalize_audit_record(
                run_id=f"run_{idx:03d}",
                report_payload={
                    "file_path": f"mod_{idx}.py",
                    "status": "VERIFIED_PARITY",
                    "parity": {"parity_verified": True},
                    "valid_citations": [{"file_path": f"mod_{idx}.py", "start_line": 1, "end_line": 1, "finding": "ok"}],
                    "rejected_citations": [],
                    "duration_ms": 10.0,
                },
                diff_text="",
                gcs_uri="",
                gcp_sync_status="skipped",
                created_at=f"2026-12-01T00:{idx // 60:02d}:{idx % 60:02d}+00:00",
            )
        )

    metrics_res = await client.get("/api/audit/metrics")
    assert metrics_res.status_code == 200
    assert metrics_res.json()["total_runs"] == 205


def test_gcp_sync_omits_unified_diff_from_firestore_when_gcs_uri_set(monkeypatch):
    import google.cloud.firestore as gc_firestore
    import google.cloud.storage as gc_storage

    captured_doc: dict = {}

    class FakeBlob:
        def upload_from_string(self, _data: str, content_type: str = "") -> None:
            pass

    class FakeBucket:
        def blob(self, _name: str):
            return FakeBlob()

    class FakeStorageClient:
        def __init__(self, project: str) -> None:
            pass

        def bucket(self, _name: str):
            return FakeBucket()

    class FakeDoc:
        def set(self, payload: dict) -> None:
            captured_doc.update(payload)

    class FakeCollection:
        def document(self, _doc_id: str):
            return FakeDoc()

    class FakeFirestoreClient:
        def __init__(self, project: str) -> None:
            pass

        def collection(self, _name: str):
            return FakeCollection()

    monkeypatch.setattr(gc_storage, "Client", FakeStorageClient)
    monkeypatch.setattr(gc_firestore, "Client", FakeFirestoreClient)
    monkeypatch.setenv("GCP_PROJECT_ID", "demo-proj")
    monkeypatch.setenv("BASELINEX_GCS_BUCKET", "baselinex-diffs")

    res = sync_modernization_audit_to_gcp(
        "run_compact",
        {"file_path": "a.py", "target_runtime": "Python 3.12", "status": "VERIFIED_PARITY"},
        "--- legacy\n+++ modern\n@@ -1 +1 @@\n-a\n+b\n",
    )
    assert res["status"] == "synced"
    assert captured_doc["gcs_diff_uri"] == "gs://baselinex-diffs/modernization-diffs/run_compact.diff"
    assert captured_doc.get("unified_diff", "") == ""
