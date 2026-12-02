from pathlib import Path
from types import SimpleNamespace
import subprocess
import sys
import httpx
import pytest
from google.genai import errors as genai_errors

from app.cloud.gcp_sync import sync_modernization_audit_to_gcp
from app.main import app
from app.services import modernizer
from app.services.modernizer import (
    LineCitation,
    ModernizationPlan,
    number_source_lines,
    validate_citations,
)


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


def test_number_source_lines_and_citation_bounds():
    code = "x = 1\ny = 2\nprint(x + y)\n"
    numbered, total = number_source_lines(code)
    assert total == 3
    assert "L0001: x = 1" in numbered
    assert "L0003: print(x + y)" in numbered

    valid, rejected = validate_citations(
        [
            LineCitation(file_path="wrong.py", start_line=1, end_line=2, finding="Valid span"),
            LineCitation(file_path="wrong.py", start_line=2, end_line=99, finding="Out of bounds"),
        ],
        expected_file="calc.py",
        max_line=total,
    )
    assert len(valid) == 1
    assert valid[0].file_path == "calc.py"
    assert len(rejected) == 1
    assert "L2-L99" in rejected[0]


def test_gcp_sync_reads_env_and_skips_when_project_blank(monkeypatch):
    monkeypatch.setenv("GCP_PROJECT_ID", "   ")
    monkeypatch.setenv("BASELINEX_GCS_BUCKET", "my-bucket")
    monkeypatch.setenv("BASELINEX_FIRESTORE_COLLECTION", "")

    res = sync_modernization_audit_to_gcp("run_1", {"file_path": "a.py"}, "diff")
    assert res == {"backend": "offline_local_only", "status": "skipped", "gcs_uri": ""}


def test_gcp_sync_uses_configured_bucket_and_default_collection(monkeypatch):
    captured: dict[str, str] = {}

    class FakeBlob:
        def upload_from_string(self, data: str, content_type: str = "") -> None:
            captured["diff"] = data
            captured["content_type"] = content_type

    class FakeBucket:
        def blob(self, name: str) -> FakeBlob:
            captured["blob_name"] = name
            return FakeBlob()

    class FakeStorageClient:
        def __init__(self, project: str) -> None:
            captured["storage_project"] = project

        def bucket(self, name: str) -> FakeBucket:
            captured["bucket_name"] = name
            return FakeBucket()

    class FakeDoc:
        def set(self, payload: dict) -> None:
            captured["doc_payload_id"] = payload["run_id"]

    class FakeCollection:
        def document(self, doc_id: str) -> FakeDoc:
            captured["doc_id"] = doc_id
            return FakeDoc()

    class FakeFirestoreClient:
        def __init__(self, project: str) -> None:
            captured["firestore_project"] = project

        def collection(self, name: str) -> FakeCollection:
            captured["collection_name"] = name
            return FakeCollection()

    import google.cloud.firestore as gc_firestore
    import google.cloud.storage as gc_storage

    monkeypatch.setattr(gc_storage, "Client", FakeStorageClient)
    monkeypatch.setattr(gc_firestore, "Client", FakeFirestoreClient)
    monkeypatch.setenv("GCP_PROJECT_ID", "demo-proj")
    monkeypatch.setenv("BASELINEX_GCS_BUCKET", "baselinex-diffs")
    monkeypatch.setenv("BASELINEX_FIRESTORE_COLLECTION", "   ")

    res = sync_modernization_audit_to_gcp(
        "run_99",
        {"file_path": "calc.py", "target_runtime": "Python 3.12", "status": "VERIFIED_PARITY"},
        "--- legacy\n+++ modern\n",
    )
    assert res["status"] == "synced"
    assert res["gcs_uri"] == "gs://baselinex-diffs/modernization-diffs/run_99.diff"
    assert captured["bucket_name"] == "baselinex-diffs"
    assert captured["collection_name"] == "modernization_runs"


async def test_sample_endpoint_returns_legacy_module(client):
    res = await client.get("/api/modernize/sample")
    assert res.status_code == 200
    body = res.json()
    assert body["file_path"] == "legacy_payroll_calc.py"
    assert "compute_net_salary" in body["legacy_code"]


async def test_modernize_endpoint_verifies_executable_parity_offline(client, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)

    sample = (await client.get("/api/modernize/sample")).json()
    res = await client.post(
        "/api/modernize/run",
        json={
            "file_path": sample["file_path"],
            "legacy_code": sample["legacy_code"],
            "target_runtime": "Python 3.12",
        },
    )
    assert res.status_code == 200
    report = res.json()
    assert report["status"] == "VERIFIED_PARITY"
    assert report["parity"]["parity_verified"] is True
    assert report["parity"]["stdout_exact_match"] is True
    assert report["parity"]["tests_passed"] is True
    assert len(report["valid_citations"]) >= 1
    assert "--- legacy/legacy_payroll_calc.py" in report["unified_diff"]


async def test_modernize_endpoint_preserves_utf8_output_on_windows(client, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)

    res = await client.post(
        "/api/modernize/run",
        json={
            "file_path": "utf8_demo.py",
            "legacy_code": 'print("₹530,100 · verified")\n',
            "target_runtime": "Python 3.12",
        },
    )
    assert res.status_code == 200
    report = res.json()
    assert report["parity"]["parity_verified"] is True
    assert "₹530,100 · verified" in report["parity"]["baseline_stdout"]


async def test_modernize_endpoint_catches_behavioral_regression(client, monkeypatch):
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)

    broken_plan = ModernizationPlan(
        module_summary="Introduced an intentional rounding bug to test parity gate.",
        citations=[
            LineCitation(
                file_path="calc.py",
                start_line=1,
                end_line=2,
                finding="Modified calculation logic.",
            )
        ],
        modernized_code='print("WRONG_OUTPUT")\n',
        characterization_tests="def test_smoke():\n    assert True\n",
        migration_notes=[],
    )
    monkeypatch.setattr(
        modernizer,
        "_call_gemini_modernizer_sync",
        lambda *_args, **_kwargs: broken_plan,
    )

    res = await client.post(
        "/api/modernize/run",
        json={
            "file_path": "calc.py",
            "legacy_code": '# calc\nprint("EXPECTED_OUTPUT")\n',
            "target_runtime": "Python 3.12",
        },
    )
    assert res.status_code == 200
    report = res.json()
    assert report["status"] == "PARITY_FAILED"
    assert report["parity"]["parity_verified"] is False
    assert report["parity"]["stdout_exact_match"] is False


async def test_modernize_endpoint_handles_gemini_api_errors_and_invalid_json(client, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "fake-key")
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)

    class RateLimitedModels:
        def generate_content(self, **_kwargs):
            raise genai_errors.APIError(429, {"error": {"message": "Quota exceeded"}})

    monkeypatch.setattr(
        modernizer.genai,
        "Client",
        lambda api_key: SimpleNamespace(models=RateLimitedModels()),
    )
    res_429 = await client.post(
        "/api/modernize/run",
        json={"file_path": "a.py", "legacy_code": "print(1)\n"},
    )
    assert res_429.status_code == 429

    class InvalidJsonModels:
        def generate_content(self, **_kwargs):
            return SimpleNamespace(text="{not valid json")

    monkeypatch.setattr(
        modernizer.genai,
        "Client",
        lambda api_key: SimpleNamespace(models=InvalidJsonModels()),
    )
    res_502 = await client.post(
        "/api/modernize/run",
        json={"file_path": "a.py", "legacy_code": "print(1)\n"},
    )
    assert res_502.status_code == 502

    class TimeoutModels:
        def generate_content(self, **_kwargs):
            raise TimeoutError("timed out")

    monkeypatch.setattr(
        modernizer.genai,
        "Client",
        lambda api_key: SimpleNamespace(models=TimeoutModels()),
    )
    res_504 = await client.post(
        "/api/modernize/run",
        json={"file_path": "a.py", "legacy_code": "print(1)\n"},
    )
    assert res_504.status_code == 504


async def test_modernize_endpoint_handles_whitespace_and_subprocess_timeout(client, monkeypatch):
    bad_res = await client.post(
        "/api/modernize/run",
        json={"file_path": "a.py", "legacy_code": "   \n  "},
    )
    assert bad_res.status_code == 422

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    def _timeout_run(*_args, **_kwargs):
        raise subprocess.TimeoutExpired(cmd=[sys.executable], timeout=15.0)

    monkeypatch.setattr(modernizer.subprocess, "run", _timeout_run)
    res = await client.post(
        "/api/modernize/run",
        json={"file_path": "loop.py", "legacy_code": "print(1)\n"},
    )
    assert res.status_code == 200
    report = res.json()
    assert report["status"] == "PARITY_FAILED"
    assert report["parity"]["baseline_exit_code"] == 124
    assert "timed out" in report["parity"]["baseline_stdout"].lower()


async def test_apply_endpoint_creates_backup_and_blocks_traversal_and_dirs(client, tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    target = tmp_path / "module.py"
    target.write_text("print('legacy')\n", encoding="utf-8")
    (tmp_path / "subdir").mkdir()

    ok_res = await client.post(
        "/api/modernize/apply",
        json={"target_path": "module.py", "modernized_code": "print('modern')\n"},
    )
    assert ok_res.status_code == 200
    assert target.read_text(encoding="utf-8") == "print('modern')\n"
    assert (tmp_path / "module.py.baselinex.bak").read_text(encoding="utf-8") == "print('legacy')\n"

    bad_res = await client.post(
        "/api/modernize/apply",
        json={"target_path": "../outside.py", "modernized_code": "print('bad')\n"},
    )
    assert bad_res.status_code == 403

    dir_res = await client.post(
        "/api/modernize/apply",
        json={"target_path": "subdir", "modernized_code": "print('bad')\n"},
    )
    assert dir_res.status_code == 400

    blank_res = await client.post(
        "/api/modernize/apply",
        json={"target_path": "   ", "modernized_code": "print('bad')\n"},
    )
    assert blank_res.status_code == 422


async def test_terminal_exec_blocks_unsafe_commands_and_syncs_cwd(client, tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    sub = tmp_path / "nested"
    sub.mkdir()

    health = await client.get("/api/health")
    assert health.status_code == 200
    assert health.json()["cwd"] == str(tmp_path)

    cd_res = await client.post(
        "/api/terminal/exec",
        json={"session_id": "bx_cwd", "command": "cd nested"},
    )
    assert cd_res.status_code == 200
    assert cd_res.json()["cwd"] == str(sub.resolve())
    assert cd_res.json()["exit_code"] == 0

    blocked_res = await client.post(
        "/api/terminal/exec",
        json={"session_id": "bx_test", "command": 'setx PATH "%PATH%;C:\\Tools"'},
    )
    assert blocked_res.status_code == 200
    body = blocked_res.json()
    assert body["blocked"] is True
    assert body["exit_code"] == 403


async def test_self_healing_parity_loop_recovers_on_attempt_2(client, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)

    legacy_code = (
        "# baselinex:simulate-self-heal\n"
        "def compute_tax(amount, pct):\n"
        "    return int((amount * pct) / 100)\n\n"
        'if __name__ == "__main__":\n'
        "    print(compute_tax(155, 10))\n"
    )

    res = await client.post(
        "/api/modernize/run",
        json={
            "file_path": "tax_heal.py",
            "legacy_code": legacy_code,
            "target_runtime": "Python 3.12",
        },
    )
    assert res.status_code == 200
    report = res.json()
    assert report["status"] == "VERIFIED_PARITY"
    assert report["parity"]["parity_verified"] is True
    assert len(report["attempts"]) == 2
    assert report["attempts"][0]["attempt_number"] == 1
    assert report["attempts"][0]["parity_verified"] is False
    assert "-15" in report["attempts"][0]["stdout_diff"]
    assert "+16" in report["attempts"][0]["stdout_diff"]
    assert report["attempts"][1]["attempt_number"] == 2
    assert report["attempts"][1]["parity_verified"] is True
    assert "self-healed" in report["attempts"][1]["self_heal_reason"].lower()


async def test_js_sample_endpoint_and_node_ts_parity_verification(client, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)

    sample_res = await client.get("/api/modernize/sample?lang=js")
    assert sample_res.status_code == 200
    sample = sample_res.json()
    assert sample["file_path"] == "legacy_invoice_service.js"
    assert sample["target_runtime"] == "Node 22 + TypeScript"
    assert "module.exports" in sample["legacy_code"]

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
    assert report["parity"]["parity_verified"] is True
    assert report["parity"]["stdout_exact_match"] is True
    assert report["parity"]["tests_passed"] is True
    assert "INV-201|subtotal=10400|discount=1040|total=9360" in report["parity"]["baseline_stdout"]
    assert "export interface InvoiceResult" in report["modernized_code"]
    assert len(report["attempts"]) == 1
    assert report["attempts"][0]["parity_verified"] is True


async def test_modernizer_reuses_single_client_and_caps_noisy_stdout(client, monkeypatch):
    import json

    monkeypatch.setenv("GEMINI_API_KEY", "fake-key")
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)

    created_clients = 0
    call_count = 0

    class TwoPassModels:
        def generate_content(self, **_kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                plan = {
                    "module_summary": "Attempt 1 mismatch",
                    "citations": [{"file_path": "noisy.py", "start_line": 1, "end_line": 1, "finding": "ok"}],
                    "modernized_code": 'print("WRONG")\n',
                    "characterization_tests": "def test_ok():\n    assert True\n",
                    "migration_notes": [],
                }
            else:
                plan = {
                    "module_summary": "Attempt 2 match",
                    "citations": [{"file_path": "noisy.py", "start_line": 1, "end_line": 1, "finding": "ok"}],
                    "modernized_code": 'print("X" * 80000)\n',
                    "characterization_tests": "def test_ok():\n    assert True\n",
                    "migration_notes": [],
                }
            return SimpleNamespace(text=json.dumps(plan))

    def _fake_client(api_key: str):
        nonlocal created_clients
        created_clients += 1
        return SimpleNamespace(models=TwoPassModels())

    monkeypatch.setattr(modernizer.genai, "Client", _fake_client)

    res = await client.post(
        "/api/modernize/run",
        json={
            "file_path": "noisy.py",
            "legacy_code": 'print("X" * 80000)\n',
            "target_runtime": "Python 3.12",
        },
    )
    assert res.status_code == 200
    report = res.json()
    assert created_clients == 1
    assert len(report["attempts"]) == 2
    assert report["status"] == "VERIFIED_PARITY"
    assert len(report["parity"]["baseline_stdout"]) <= modernizer.MAX_CAPTURED_OUTPUT_CHARS
    assert "[truncated to 64 KB]" in report["parity"]["baseline_stdout"]


async def test_modernize_endpoint_handles_syntax_error_cleanly(client, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)

    res = await client.post(
        "/api/modernize/run",
        json={
            "file_path": "broken_syntax.py",
            "legacy_code": "def broken(:\n    pass\n",
            "target_runtime": "Python 3.12",
        },
    )
    assert res.status_code == 200
    report = res.json()
    assert report["status"] == "PARITY_FAILED"
    assert report["parity"]["parity_verified"] is False
    assert report["parity"]["baseline_exit_code"] != 0


async def test_modernizer_retries_transient_503_and_succeeds(client, monkeypatch):
    import json

    monkeypatch.setenv("GEMINI_API_KEY", "fake-key")
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)
    monkeypatch.setattr(modernizer.time, "sleep", lambda _sec: None)

    calls = 0

    class Transient503Models:
        def generate_content(self, **_kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise genai_errors.APIError(503, {"error": {"message": "High demand"}})
            return SimpleNamespace(
                text=json.dumps(
                    {
                        "module_summary": "Recovered after 503",
                        "citations": [
                            {"file_path": "ok.py", "start_line": 1, "end_line": 1, "finding": "ok"}
                        ],
                        "modernized_code": 'print("ok")\n',
                        "characterization_tests": "def test_ok():\n    assert True\n",
                        "migration_notes": [],
                    }
                )
            )

    monkeypatch.setattr(
        modernizer.genai,
        "Client",
        lambda api_key: SimpleNamespace(models=Transient503Models()),
    )

    res = await client.post(
        "/api/modernize/run",
        json={"file_path": "ok.py", "legacy_code": 'print("ok")\n', "target_runtime": "Python 3.12"},
    )
    assert res.status_code == 200
    assert calls == 2
    assert res.json()["status"] == "VERIFIED_PARITY"


@pytest.mark.parametrize(
    "internal_path",
    [
        "app/main.py",
        "App/routes/modernize.py",
        "frontend/dist/index.html",
        ".env",
        ".env.production",
        ".venv/pyvenv.cfg",
        ".baselinex-artifacts/audit.db",
        "Dockerfile",
        "pyproject.toml",
    ],
)
async def test_apply_endpoint_blocks_baselinex_internal_paths(
    client, tmp_path: Path, monkeypatch, internal_path: str
):
    monkeypatch.delenv("BASELINEX_CLOUD_MODE", raising=False)
    monkeypatch.chdir(tmp_path)

    res = await client.post(
        "/api/modernize/apply",
        json={"target_path": internal_path, "modernized_code": "print('pwn')\n"},
    )
    assert res.status_code == 400


def test_command_safety_blocks_reversed_destructive_flags():
    from app.core.safety_filter import check_command_safety

    for bad_cmd in [
        "rm -fr /tmp/demo",
        "rm -r -f /tmp/demo",
        "rm -f -r /tmp/demo",
        "rm --force --recursive /tmp/demo",
        "Remove-Item -Force -Recurse C:\\Temp\\Demo",
        "Remove-Item C:\\Temp\\Demo -Force -Recurse",
    ]:
        res = check_command_safety(bad_cmd)
        assert res.allowed is False, f"Expected blocked: {bad_cmd}"

    for safe_cmd in ["rm -f single.txt", "Remove-Item single.txt"]:
        assert check_command_safety(safe_cmd).allowed is True


async def test_terminal_exec_kills_process_on_timeout(client, tmp_path: Path, monkeypatch):
    import asyncio
    from app.routes import terminal

    monkeypatch.delenv("BASELINEX_CLOUD_MODE", raising=False)
    monkeypatch.chdir(tmp_path)

    killed = False
    waited = False

    class HangingProc:
        returncode = None

        async def communicate(self):
            return b"", b""

        def kill(self):
            nonlocal killed
            killed = True
            self.returncode = -9

        async def wait(self):
            nonlocal waited
            waited = True
            return -9

    async def _fake_exec(*_args, **_kwargs):
        return HangingProc()

    async def _fake_wait_for(coro, timeout=None):
        coro.close()
        raise asyncio.TimeoutError()

    monkeypatch.setattr(terminal.asyncio, "create_subprocess_exec", _fake_exec)
    monkeypatch.setattr(terminal.asyncio, "wait_for", _fake_wait_for)

    res = await client.post(
        "/api/terminal/exec",
        json={"session_id": "bx_timeout", "command": "Start-Sleep 60"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["exit_code"] == 124
    assert killed is True
    assert waited is True


async def test_parity_checks_raw_stdout_runtime_validation_and_runner_backend(client, monkeypatch):
    monkeypatch.setenv("GCP_PROJECT_ID", "demo-proj")
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")

    # 1. Runtime/extension mismatch returns 422
    mismatch_py = await client.post(
        "/api/modernize/run",
        json={"file_path": "calc.py", "legacy_code": "print(1)\n", "target_runtime": "Node 22 + TypeScript"},
    )
    assert mismatch_py.status_code == 422

    mismatch_js = await client.post(
        "/api/modernize/run",
        json={"file_path": "calc.js", "legacy_code": "console.log(1);\n", "target_runtime": "Python 3.12"},
    )
    assert mismatch_js.status_code == 422

    # 2. stderr must not fold into stdout to fake parity, and whitespace drift must fail
    stderr_vs_stdout = modernizer._execute_python_parity_sync(
        "import sys\nsys.stderr.write('SAME\\n')\n",
        "print('SAME')\n",
        "def test_ok():\n    assert True\n",
    )
    assert stderr_vs_stdout.stdout_exact_match is False
    assert stderr_vs_stdout.parity_verified is False
    assert stderr_vs_stdout.runner_backend == "local_sandbox"

    whitespace_drift = modernizer._execute_python_parity_sync(
        "print('ok ')\n",
        "print('ok')\n",
        "def test_ok():\n    assert True\n",
    )
    assert whitespace_drift.stdout_exact_match is False
    assert whitespace_drift.parity_verified is False
