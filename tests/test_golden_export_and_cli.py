import base64
import json
import os
import subprocess
import sys
from pathlib import Path
import httpx
import pytest

from app.main import app
from app.services import modernizer, pr_exporter


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


def _baselinex_bin() -> list[str]:
    scripts_dir = Path(sys.executable).parent
    exe = scripts_dir / ("baselinex.exe" if os.name == "nt" else "baselinex")
    if exe.is_file():
        return [str(exe)]
    return [sys.executable, "-m", "app.cli"]


async def test_golden_test_filename_and_code_generated_and_runnable(tmp_path, monkeypatch):
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")

    py_report = await modernizer.modernize_and_verify_module(
        run_id="run_gold_py",
        file_path="legacy_payroll_calc.py",
        legacy_code=modernizer.SAMPLE_LEGACY_CODE,
        target_runtime="Python 3.12",
    )
    assert py_report.golden_test_filename == "tests/test_legacy_payroll_calc_parity.py"
    assert "test_golden_cli_output_parity" in py_report.golden_test_code
    assert "compute_net_salary" in py_report.golden_test_code

    # Prove the exported modernized source + golden suite run cleanly standalone via pytest
    (tmp_path / "legacy_payroll_calc.py").write_text(py_report.modernized_code, encoding="utf-8")
    golden_path = tmp_path / py_report.golden_test_filename
    golden_path.parent.mkdir(parents=True, exist_ok=True)
    golden_path.write_text(py_report.golden_test_code, encoding="utf-8")

    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", str(golden_path)],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert proc.returncode == 0, f"Standalone golden pytest failed:\n{proc.stdout}\n{proc.stderr}"

    js_report = await modernizer.modernize_and_verify_module(
        run_id="run_gold_js",
        file_path="legacy_invoice_service.js",
        legacy_code=modernizer.SAMPLE_LEGACY_JS_CODE,
        target_runtime="Node 22 + TypeScript",
    )
    assert js_report.golden_test_filename == "tests/legacy_invoice_service.parity.test.mjs"
    assert 'import test from "node:test"' in js_report.golden_test_code
    assert "modern_mod.js" in js_report.golden_test_code


async def test_export_pr_markdown_includes_golden_test_fields(client, monkeypatch):
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)

    run_resp = await client.post(
        "/api/modernize/run",
        json={
            "file_path": "legacy_payroll_calc.py",
            "legacy_code": modernizer.SAMPLE_LEGACY_CODE,
            "target_runtime": "Python 3.12",
        },
    )
    assert run_resp.status_code == 200
    report_payload = run_resp.json()

    export_resp = await client.post(
        "/api/modernize/export-pr-markdown",
        json={"report": report_payload},
    )
    assert export_resp.status_code == 200
    data = export_resp.json()
    assert data["golden_test_filename"] == "tests/test_legacy_payroll_calc_parity.py"
    assert "test_golden_cli_output_parity" in data["golden_test_code"]
    assert "tests/test_legacy_payroll_calc_parity.py" in data["markdown"]


@pytest.mark.parametrize("include_golden_test", [True, False])
async def test_create_github_pr_respects_include_golden_test_flag(
    client, monkeypatch, include_golden_test
):
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)

    run_resp = await client.post(
        "/api/modernize/run",
        json={
            "file_path": "legacy_payroll_calc.py",
            "legacy_code": modernizer.SAMPLE_LEGACY_CODE,
            "target_runtime": "Python 3.12",
        },
    )
    assert run_resp.status_code == 200
    report_payload = run_resp.json()

    recorded: list[tuple[str, str, dict | None]] = []
    secret_pat = "ghp_golden_test_token_12345"

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        recorded.append((request.method, request.url.path, body))
        if request.method == "GET" and request.url.path.endswith("/git/ref/heads/main"):
            return httpx.Response(200, json={"object": {"sha": "base999"}})
        if request.method == "POST" and request.url.path.endswith("/git/refs"):
            return httpx.Response(201, json={"ref": body["ref"], "object": {"sha": body["sha"]}})
        if request.method == "GET" and request.url.path.endswith("/contents/legacy_payroll_calc.py"):
            return httpx.Response(200, json={
                "sha": "source-blob", "encoding": "base64",
                "content": base64.b64encode(modernizer.SAMPLE_LEGACY_CODE.encode("utf-8")).decode("ascii"),
            })
        if request.method == "GET" and "/contents/" in request.url.path:
            return httpx.Response(404, json={"message": "Not Found"})
        if request.method == "PUT" and "/contents/" in request.url.path:
            return httpx.Response(201, json={"content": {"sha": "commit111"}})
        if request.method == "POST" and request.url.path.endswith("/pulls"):
            return httpx.Response(
                201,
                json={"html_url": "https://github.com/acme/payroll/pull/77", "number": 77},
            )
        return httpx.Response(404, json={"message": "Not found"})

    real_async_client = httpx.AsyncClient
    mock_transport = httpx.MockTransport(_mock_handler)
    monkeypatch.setattr(
        pr_exporter.httpx,
        "AsyncClient",
        lambda *args, **kwargs: real_async_client(*args, **{**kwargs, "transport": mock_transport}),
    )

    resp = await client.post(
        "/api/modernize/create-github-pr",
        json={
            "report": report_payload,
            "repo_full_name": "acme/payroll",
            "base_branch": "main",
            "github_token": secret_pat,
            "include_golden_test": include_golden_test,
        },
    )
    assert resp.status_code == 200
    assert secret_pat not in resp.text

    put_paths = [path for method, path, _ in recorded if method == "PUT"]
    pr_calls = [body for method, path, body in recorded if method == "POST" and path.endswith("/pulls")]
    assert len(pr_calls) == 1 and pr_calls[0] is not None

    if include_golden_test:
        assert put_paths == [
            "/repos/acme/payroll/contents/legacy_payroll_calc.py",
            "/repos/acme/payroll/contents/tests/test_legacy_payroll_calc_parity.py",
        ]
        put_golden = [body for m, p, body in recorded if m == "PUT" and "test_legacy_payroll_calc_parity" in p][0]
        assert base64.b64decode(put_golden["content"]).decode("utf-8") == report_payload["golden_test_code"]
        assert "tests/test_legacy_payroll_calc_parity.py" in pr_calls[0]["body"]
    else:
        assert put_paths == ["/repos/acme/payroll/contents/legacy_payroll_calc.py"]
        assert "Golden Characterization Test Suite" not in pr_calls[0]["body"]


def test_cli_scan_verify_offline_exits_0_and_1_and_writes_json(tmp_path):
    passing_dir = tmp_path / "passing_repo"
    passing_dir.mkdir()
    (passing_dir / "helper.py").write_text(
        "def double(n):\n    return n * 2\nprint(double(21))\n",
        encoding="utf-8",
    )
    (passing_dir / "main_mod.py").write_text(
        "import helper\nprint('sum=%s' % helper.double(5))\n",
        encoding="utf-8",
    )

    json_out = tmp_path / "out" / "baselinex_report.json"
    cmd_base = _baselinex_bin()

    pass_proc = subprocess.run(
        [*cmd_base, "scan", str(passing_dir), "--verify", "--offline", "--json-out", str(json_out)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert pass_proc.returncode == 0, f"Expected exit 0:\n{pass_proc.stdout}\n{pass_proc.stderr}"
    assert "VERIFIED_PARITY" in pass_proc.stdout
    assert "complexity_delta=" in pass_proc.stdout
    assert json_out.is_file()

    report_data = json.loads(json_out.read_text(encoding="utf-8"))
    assert report_data["total_files"] == 2
    assert report_data["verified_count"] == 2
    assert report_data["failed_count"] == 0
    assert len(report_data["reports"]) == 2

    failing_dir = tmp_path / "failing_repo"
    failing_dir.mkdir()
    (failing_dir / "broken.py").write_text("def broken(:\n    pass\n", encoding="utf-8")

    fail_proc = subprocess.run(
        [*cmd_base, "scan", str(failing_dir), "--verify", "--offline"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert fail_proc.returncode == 1
    assert "PARITY_FAILED" in fail_proc.stdout
