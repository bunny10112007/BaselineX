import json
from pathlib import Path
import httpx
import pytest

from app import cli
from app.cloud.gcp_sync import sync_modernization_audit_to_gcp
from app.core.tenant import (
    DEFAULT_ACTOR,
    DEFAULT_ORG_ID,
    DEFAULT_WORKSPACE_ID,
    TenantContext,
    resolve_tenant_context,
    tenant_gcs_prefix,
)
from app.main import app


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


def _sample_python_module(tag: str) -> str:
    return (
        f"# Sample module for {tag}\n"
        "def compute_fee(amount):\n"
        "    return int((amount * 15) / 100)\n\n"
        'if __name__ == "__main__":\n'
        "    print(compute_fee(200))\n"
    )


def test_tenant_context_defaults_validation_and_prefix():
    default_ctx = TenantContext()
    assert default_ctx.org_id == DEFAULT_ORG_ID
    assert default_ctx.workspace_id == DEFAULT_WORKSPACE_ID
    assert default_ctx.actor == DEFAULT_ACTOR

    fallback_ctx = resolve_tenant_context(org_id="   ", workspace_id=None, actor="")
    assert fallback_ctx == default_ctx

    assert tenant_gcs_prefix(DEFAULT_ORG_ID, DEFAULT_WORKSPACE_ID) == "modernization-diffs"
    assert (
        tenant_gcs_prefix("org_acme", "ws_prod")
        == "tenants/org_acme/ws_prod/modernization-diffs"
    )

    with pytest.raises(ValueError):
        TenantContext(org_id="../escape")
    with pytest.raises(ValueError):
        TenantContext(workspace_id="ws/nested")
    with pytest.raises(ValueError):
        TenantContext(actor="bad actor with spaces")
    with pytest.raises(ValueError):
        TenantContext(org_id="org_ok", extra_field="forbidden")  # type: ignore[call-arg]


async def test_http_invalid_tenant_headers_and_query_return_400(client, monkeypatch):
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    bad_run = await client.post(
        "/api/modernize/run",
        headers={"X-BaseLineX-Org-Id": "../evil"},
        json={
            "file_path": "mod.py",
            "legacy_code": _sample_python_module("bad"),
            "target_runtime": "Python 3.12",
        },
    )
    assert bad_run.status_code == 400

    bad_runs_q = await client.get("/api/audit/runs", params={"org_id": "bad/org"})
    assert bad_runs_q.status_code == 400

    bad_metrics_q = await client.get(
        "/api/audit/metrics",
        params={"workspace_id": "ws with spaces"},
    )
    assert bad_metrics_q.status_code == 400


async def test_cross_workspace_and_org_isolation_across_modernize_and_audit(client, monkeypatch):
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")

    # 1) Default tenant (no headers)
    r_default = await client.post(
        "/api/modernize/run",
        json={
            "file_path": "default_mod.py",
            "legacy_code": _sample_python_module("default"),
            "target_runtime": "Python 3.12",
        },
    )
    assert r_default.status_code == 200
    d_body = r_default.json()
    assert d_body["org_id"] == DEFAULT_ORG_ID
    assert d_body["workspace_id"] == DEFAULT_WORKSPACE_ID
    assert d_body["actor"] == DEFAULT_ACTOR

    # 2) org_alpha / ws_billing
    r_billing = await client.post(
        "/api/modernize/run",
        headers={
            "X-BaseLineX-Org-Id": "org_alpha",
            "X-BaseLineX-Workspace-Id": "ws_billing",
            "X-BaseLineX-Actor": "alice@alpha.io",
        },
        json={
            "file_path": "billing.py",
            "legacy_code": _sample_python_module("billing"),
            "target_runtime": "Python 3.12",
        },
    )
    assert r_billing.status_code == 200
    assert r_billing.json()["org_id"] == "org_alpha"
    assert r_billing.json()["workspace_id"] == "ws_billing"
    assert r_billing.json()["actor"] == "alice@alpha.io"

    # 3) org_alpha / ws_payments
    r_payments = await client.post(
        "/api/modernize/run",
        headers={
            "X-BaseLineX-Org-Id": "org_alpha",
            "X-BaseLineX-Workspace-Id": "ws_payments",
            "X-BaseLineX-Actor": "bob@alpha.io",
        },
        json={
            "file_path": "payments.py",
            "legacy_code": _sample_python_module("payments"),
            "target_runtime": "Python 3.12",
        },
    )
    assert r_payments.status_code == 200

    # 4) org_beta / ws_prod
    r_beta = await client.post(
        "/api/modernize/run",
        headers={
            "X-BaseLineX-Org-Id": "org_beta",
            "X-BaseLineX-Workspace-Id": "ws_prod",
        },
        json={
            "file_path": "beta_worker.py",
            "legacy_code": _sample_python_module("beta"),
            "target_runtime": "Python 3.12",
        },
    )
    assert r_beta.status_code == 200

    # Default audit view only sees org_default / ws_default
    default_runs = (await client.get("/api/audit/runs")).json()["runs"]
    assert [r["file_path"] for r in default_runs] == ["default_mod.py"]

    default_metrics = (await client.get("/api/audit/metrics")).json()
    assert default_metrics["total_runs"] == 1

    # Workspace-scoped header query on org_alpha / ws_billing
    billing_runs = (
        await client.get(
            "/api/audit/runs",
            headers={
                "X-BaseLineX-Org-Id": "org_alpha",
                "X-BaseLineX-Workspace-Id": "ws_billing",
            },
        )
    ).json()["runs"]
    assert len(billing_runs) == 1
    assert billing_runs[0]["file_path"] == "billing.py"
    assert billing_runs[0]["actor"] == "alice@alpha.io"

    billing_metrics = (
        await client.get(
            "/api/audit/metrics",
            params={"org_id": "org_alpha", "workspace_id": "ws_billing"},
        )
    ).json()
    assert billing_metrics["total_runs"] == 1

    # Org-wide query (?org_id=org_alpha without workspace) sees both alpha workspaces only
    alpha_runs = (
        await client.get("/api/audit/runs", params={"org_id": "org_alpha"})
    ).json()["runs"]
    assert {r["file_path"] for r in alpha_runs} == {"billing.py", "payments.py"}

    alpha_metrics = (
        await client.get("/api/audit/metrics", params={"org_id": "org_alpha"})
    ).json()
    assert alpha_metrics["total_runs"] == 2

    # ROI telemetry reflects tenant isolation (0 runs in unused tenant vs 2 in org_alpha)
    empty_roi = (
        await client.post(
            "/api/audit/roi-estimate",
            params={"org_id": "org_empty", "workspace_id": "ws_none"},
            json=None,
        )
    ).json()
    assert empty_roi["total_loc_analyzed"] == 0
    assert empty_roi["telemetry_runs_sampled"] == 0

    alpha_roi = (
        await client.post(
            "/api/audit/roi-estimate",
            params={"org_id": "org_alpha"},
            json=None,
        )
    ).json()
    assert alpha_roi["total_loc_analyzed"] > 0


async def test_batch_stream_propagates_tenant_context(client, monkeypatch):
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")

    stream_res = await client.post(
        "/api/modernize/batch-stream",
        headers={
            "X-BaseLineX-Org-Id": "org_stream",
            "X-BaseLineX-Workspace-Id": "ws_edge",
            "X-BaseLineX-Actor": "ci-runner",
        },
        json={
            "files": [
                {
                    "relative_path": "edge_calc.py",
                    "source_code": _sample_python_module("stream"),
                    "target_runtime": "Python 3.12",
                }
            ]
        },
    )
    assert stream_res.status_code == 200
    assert '"org_id": "org_stream"' in stream_res.text
    assert '"workspace_id": "ws_edge"' in stream_res.text
    assert '"actor": "ci-runner"' in stream_res.text

    # Default audit stays empty while org_stream/ws_edge contains edge_calc.py
    assert (await client.get("/api/audit/runs")).json()["runs"] == []
    scoped_runs = (
        await client.get(
            "/api/audit/runs",
            params={"org_id": "org_stream", "workspace_id": "ws_edge"},
        )
    ).json()["runs"]
    assert [r["file_path"] for r in scoped_runs] == ["edge_calc.py"]


async def test_shadow_mismatches_isolated_by_tenant(client, monkeypatch):
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)

    res_a = await client.post(
        "/api/audit/shadow-mismatch",
        headers={
            "X-BaseLineX-Org-Id": "org_shadow",
            "X-BaseLineX-Workspace-Id": "ws_one",
            "X-BaseLineX-Actor": "shadow-agent-1",
        },
        json={
            "file_path": "pricing.py",
            "function_name": "calc_discount",
            "inputs_repr": "(100,)",
            "legacy_output": "10",
            "modernized_output": "12",
            "error": "",
        },
    )
    assert res_a.status_code == 200
    assert res_a.json()["org_id"] == "org_shadow"
    assert res_a.json()["workspace_id"] == "ws_one"
    assert res_a.json()["actor"] == "shadow-agent-1"

    res_b = await client.post(
        "/api/audit/shadow-mismatch",
        headers={
            "X-BaseLineX-Org-Id": "org_other",
            "X-BaseLineX-Workspace-Id": "ws_two",
        },
        json={
            "file_path": "tax.py",
            "function_name": "calc_tax",
            "inputs_repr": "(200,)",
            "legacy_output": "20",
            "modernized_output": "21",
            "error": "",
        },
    )
    assert res_b.status_code == 200

    assert (await client.get("/api/audit/shadow-mismatches")).json()["mismatches"] == []

    scoped = (
        await client.get(
            "/api/audit/shadow-mismatches",
            params={"org_id": "org_shadow", "workspace_id": "ws_one"},
        )
    ).json()["mismatches"]
    assert len(scoped) == 1
    assert scoped[0]["file_path"] == "pricing.py"


def test_gcs_diff_prefix_and_firestore_query_isolated_by_tenant(monkeypatch):
    import google.cloud.firestore as gc_firestore
    import google.cloud.storage as gc_storage

    uploaded_blobs: list[str] = []
    docs_store: dict[str, dict] = {}

    class FakeBlob:
        def __init__(self, name: str) -> None:
            self.name = name

        def upload_from_string(self, _data: str, content_type: str = "") -> None:
            uploaded_blobs.append(self.name)

    class FakeBucket:
        def blob(self, name: str):
            return FakeBlob(name)

    class FakeStorageClient:
        def __init__(self, project: str) -> None:
            pass

        def bucket(self, _name: str):
            return FakeBucket()

    class FakeDocRef:
        def __init__(self, doc_id: str, data: dict | None = None) -> None:
            self.id = doc_id
            self._data = data

        def set(self, payload: dict) -> None:
            docs_store[self.id] = dict(payload)

        def to_dict(self) -> dict:
            return dict(self._data or {})

    class FakeCollection:
        def document(self, doc_id: str):
            return FakeDocRef(doc_id)

        def __init__(self):
            self.filters = {}
            self.row_limit = None

        def where(self, *, filter):
            self.filters[filter.field_path] = filter.value
            return self

        def order_by(self, *_args, **_kwargs):
            return self

        def limit(self, n: int):
            self.row_limit = n
            return self

        def stream(self):
            return [FakeDocRef(k, v) for k, v in docs_store.items()
                    if all(v.get(field) == value for field, value in self.filters.items())][:self.row_limit]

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
        "run_tenant",
        {
            "org_id": "org_acme",
            "workspace_id": "ws_core",
            "actor": "release-bot",
            "file_path": "core.py",
            "target_runtime": "Python 3.12",
            "status": "VERIFIED_PARITY",
        },
        "--- a\n+++ b\n@@ -1 +1 @@\n-x\n+y\n",
    )
    assert res["status"] == "synced"
    assert uploaded_blobs == ["tenants/org_acme/ws_core/modernization-diffs/run_tenant.diff"]
    assert (
        docs_store["run_tenant"]["gcs_diff_uri"]
        == "gs://baselinex-diffs/tenants/org_acme/ws_core/modernization-diffs/run_tenant.diff"
    )

    from app.cloud.gcp_sync import fetch_audit_runs

    default_runs, backend, _ = fetch_audit_runs(
        limit=10,
        org_id=DEFAULT_ORG_ID,
        workspace_id=DEFAULT_WORKSPACE_ID,
    )
    assert backend == "gcp_firestore"
    assert default_runs == []

    newest_other_runs = {
        f"other_{i}": {"org_id": "another_org", "workspace_id": "other"}
        for i in range(300)
    }
    newest_other_runs.update(docs_store)
    docs_store.clear()
    docs_store.update(newest_other_runs)

    acme_runs, _, _ = fetch_audit_runs(
        limit=10,
        org_id="org_acme",
        workspace_id="ws_core",
    )
    assert [r["run_id"] for r in acme_runs] == ["run_tenant"]


def test_cli_scan_verify_propagates_tenant_flags(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    repo_dir = tmp_path / "legacy_repo"
    repo_dir.mkdir()
    (repo_dir / "worker.py").write_text(_sample_python_module("cli"), encoding="utf-8")

    out_json = tmp_path / "cli_report.json"
    exit_code = cli.main(
        [
            "scan",
            str(repo_dir),
            "--verify",
            "--offline",
            "--org-id",
            "org_cli",
            "--workspace-id",
            "ws_ci",
            "--actor",
            "gh-actions",
            "--json-out",
            str(out_json),
        ]
    )
    assert exit_code == 0

    payload = json.loads(out_json.read_text(encoding="utf-8"))
    assert payload["org_id"] == "org_cli"
    assert payload["workspace_id"] == "ws_ci"
    assert payload["actor"] == "gh-actions"
    assert len(payload["reports"]) == 1
    assert payload["reports"][0]["org_id"] == "org_cli"
    assert payload["reports"][0]["workspace_id"] == "ws_ci"
    assert payload["reports"][0]["actor"] == "gh-actions"

    bad_exit = cli.main(["scan", str(repo_dir), "--org-id", "../evil"])
    assert bad_exit == 2
