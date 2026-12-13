import json
import asyncio
import zipfile
from pathlib import Path
import httpx
import pytest

from app.main import app


async def test_provider_rate_limit_pauses_without_fabricating_a_parity_failure(client, monkeypatch):
    from app.routes import modernize as routes
    from app.services.modernizer import ModernizerServiceError

    async def limited(**kwargs):
        assert kwargs["file_path"] == "cli.py"
        raise ModernizerServiceError(429, "Provider quota reached; resume after reset.")

    monkeypatch.setattr(routes, "_execute_and_record_run", limited)
    response = await client.post("/api/modernize/batch-stream", json={
        "files": [{"relative_path": "cli.py", "source_code": "print(1)\n", "target_runtime": "Python 3.12"}],
        "stop_on_failure": True,
    })
    events = _parse_sse_events(response.text)
    assert [name for name, _ in events] == ["file_started", "batch_paused"]
    assert events[-1][1]["status"] == "PROVIDER_RATE_LIMITED"
    assert events[-1][1]["failed_count"] == 0
    assert "resume after reset" in events[-1][1]["detail"]


async def test_payroll_batch_keeps_verified_prefix_and_cli_can_resume(client, monkeypatch):
    from app.routes import modernize as routes
    from app.services.modernizer import ModernizerServiceError

    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")
    with zipfile.ZipFile(Path(__file__).parents[1] / "demo-repos/legacy_payroll_py.zip") as archive:
        sources = {name: archive.read(name).decode() for name in archive.namelist() if name.endswith(".py")}
    order = ["utils/brackets.py", "services/calculator.py", "cli.py"]
    files = [{"relative_path": path, "source_code": sources[path], "target_runtime": "Python 3.12"} for path in order]
    original = routes._execute_and_record_run

    async def pause_cli(**kwargs):
        if kwargs["file_path"] == "cli.py":
            raise ModernizerServiceError(429, "Provider quota reached.")
        return await original(**kwargs)

    monkeypatch.setattr(routes, "_execute_and_record_run", pause_cli)
    response = await client.post("/api/modernize/batch-stream", json={"files": files, "repo_files": sources})
    events = _parse_sse_events(response.text)
    completed = [data for name, data in events if name == "file_completed"]
    assert [data["relative_path"] for data in completed] == order[:2]
    assert all(data["parity_verified"] for data in completed)
    assert events[-1][1]["verified_count"] == 2
    assert events[-1][1]["failed_count"] == 0
    assert events[-1][1]["status"] == "PROVIDER_RATE_LIMITED"

    monkeypatch.setattr(routes, "_execute_and_record_run", original)
    resumed = await client.post("/api/modernize/batch-stream", json={"files": files[2:], "repo_files": sources})
    resumed_events = _parse_sse_events(resumed.text)
    assert [data["relative_path"] for name, data in resumed_events if name == "file_started"] == ["cli.py"]
    assert resumed_events[1][1]["parity_verified"] is True
    assert resumed_events[-1][0] == "batch_finished"


async def test_batch_sends_heartbeats_while_provider_is_waiting(client, monkeypatch):
    from app.routes import modernize as routes
    from app.services.modernizer import ModernizerServiceError
    original_wait = asyncio.wait
    calls = []

    async def delayed(**_kwargs):
        await asyncio.sleep(0.03)
        raise ModernizerServiceError(429, "Provider quota reached.")

    async def short_wait(tasks, *, timeout):
        calls.append(timeout)
        return await original_wait(tasks, timeout=0.001 if len(calls) == 1 else 1)

    monkeypatch.setattr(routes, "_execute_and_record_run", delayed)
    monkeypatch.setattr(routes.asyncio, "wait", short_wait)
    response = await client.post("/api/modernize/batch-stream", json={"files": [{
        "relative_path": "cli.py", "source_code": "print(1)", "target_runtime": "Python 3.12",
    }]})
    assert ": keep-alive\n\n" in response.text
    assert _parse_sse_events(response.text)[-1][1]["status"] == "PROVIDER_RATE_LIMITED"


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


def _parse_sse_events(raw_body: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    normalized = raw_body.replace("\r\n", "\n")
    for frame in normalized.split("\n\n"):
        if not frame.strip():
            continue
        event_name = "message"
        data_lines: list[str] = []
        for line in frame.split("\n"):
            if line.startswith("event:"):
                event_name = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].lstrip())
        if data_lines:
            events.append((event_name, json.loads("\n".join(data_lines))))
    return events


async def test_batch_stream_emits_topological_sse_events_in_order(client, monkeypatch):
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)

    payload = {
        "stop_on_failure": True,
        "files": [
            {
                "relative_path": "leaf.py",
                "source_code": "def add(a, b):\n    return a + b\nprint(add(2, 3))\n",
                "target_runtime": "Python 3.12",
            },
            {
                "relative_path": "caller.py",
                "source_code": "def mul(a, b):\n    return a * b\nprint(mul(4, 5))\n",
                "target_runtime": "Python 3.12",
            },
        ],
    }

    resp = await client.post("/api/modernize/batch-stream", json=payload)
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")

    events = _parse_sse_events(resp.text)
    names = [name for name, _ in events]
    assert names == [
        "file_started",
        "file_completed",
        "file_started",
        "file_completed",
        "batch_finished",
    ]

    assert events[0][1] == {"relative_path": "leaf.py", "index": 0, "total": 2}
    assert events[1][1]["relative_path"] == "leaf.py"
    assert events[1][1]["status"] == "VERIFIED_PARITY"
    assert events[1][1]["parity_verified"] is True
    assert events[1][1]["attempts_used"] == 1
    assert events[1][1]["report"]["file_path"] == "leaf.py"

    assert events[2][1] == {"relative_path": "caller.py", "index": 1, "total": 2}
    assert events[3][1]["relative_path"] == "caller.py"
    assert events[3][1]["status"] == "VERIFIED_PARITY"

    assert events[4][1] == {"verified_count": 2, "failed_count": 0, "total_files": 2}


async def test_batch_stream_pauses_on_failure_when_stop_on_failure_true(client, monkeypatch):
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)

    payload = {
        "stop_on_failure": True,
        "files": [
            {
                "relative_path": "broken_leaf.py",
                "source_code": "def broken(:\n    return 1\n",
                "target_runtime": "Python 3.12",
            },
            {
                "relative_path": "downstream.py",
                "source_code": "print('should stay skipped')\n",
                "target_runtime": "Python 3.12",
            },
        ],
    }

    resp = await client.post("/api/modernize/batch-stream", json=payload)
    assert resp.status_code == 200

    events = _parse_sse_events(resp.text)
    names = [name for name, _ in events]
    assert names == ["file_started", "file_completed", "batch_paused"]

    assert events[0][1] == {"relative_path": "broken_leaf.py", "index": 0, "total": 2}
    assert events[1][1]["relative_path"] == "broken_leaf.py"
    assert events[1][1]["status"] == "PARITY_FAILED"
    assert events[1][1]["parity_verified"] is False
    assert events[1][1]["attempts_used"] == 2
    assert events[2][1] == {
        "relative_path": "broken_leaf.py",
        "status": "PARITY_FAILED",
        "verified_count": 0,
        "failed_count": 1,
        "total_files": 2,
    }
    assert all(data.get("relative_path") != "downstream.py" for _, data in events)


async def test_batch_stream_continues_when_stop_on_failure_false(client, monkeypatch):
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)

    payload = {
        "stop_on_failure": False,
        "files": [
            {
                "relative_path": "broken_leaf.py",
                "source_code": "def broken(:\n    return 1\n",
                "target_runtime": "Python 3.12",
            },
            {
                "relative_path": "independent.py",
                "source_code": "print('ran cleanly')\n",
                "target_runtime": "Python 3.12",
            },
        ],
    }

    resp = await client.post("/api/modernize/batch-stream", json=payload)
    assert resp.status_code == 200

    events = _parse_sse_events(resp.text)
    names = [name for name, _ in events]
    assert names == [
        "file_started",
        "file_completed",
        "file_started",
        "file_completed",
        "batch_finished",
    ]
    assert events[1][1]["status"] == "PARITY_FAILED"
    assert events[3][1]["status"] == "VERIFIED_PARITY"
    assert events[4][1] == {"verified_count": 1, "failed_count": 1, "total_files": 2}


async def test_batch_stream_validates_strict_request_schema(client):
    empty_resp = await client.post(
        "/api/modernize/batch-stream",
        json={"files": [], "stop_on_failure": True},
    )
    assert empty_resp.status_code == 422

    extra_resp = await client.post(
        "/api/modernize/batch-stream",
        json={
            "files": [{"relative_path": "a.py", "source_code": "x = 1\n"}],
            "unexpected_flag": 1,
        },
    )
    assert extra_resp.status_code == 422


async def test_batch_stream_pauses_on_citation_error_when_stop_on_failure_true(client, monkeypatch):
    from app.services import modernizer
    from app.services.modernizer import LineCitation, ModernizationPlan

    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "fake-key")

    bad_cite_plan = ModernizationPlan(
        module_summary="Valid output but hallucinated line citation.",
        citations=[
            LineCitation(file_path="bad_cite.py", start_line=50, end_line=60, finding="Out of bounds"),
        ],
        modernized_code='print("ok")\n',
        characterization_tests="def test_ok():\n    assert True\n",
        migration_notes=[],
    )
    monkeypatch.setattr(
        modernizer,
        "_call_gemini_modernizer_sync",
        lambda *_args, **_kwargs: bad_cite_plan,
    )

    resp = await client.post(
        "/api/modernize/batch-stream",
        json={
            "stop_on_failure": True,
            "files": [
                {"relative_path": "bad_cite.py", "source_code": 'print("ok")\n', "target_runtime": "Python 3.12"},
                {"relative_path": "next_file.py", "source_code": 'print("skip")\n', "target_runtime": "Python 3.12"},
            ],
        },
    )
    assert resp.status_code == 200
    events = _parse_sse_events(resp.text)
    names = [name for name, _ in events]
    assert names == ["file_started", "file_completed", "batch_paused"]
    assert events[1][1]["status"] == "CITATION_ERROR"
    assert events[2][1]["status"] == "CITATION_ERROR"
    assert all(data.get("relative_path") != "next_file.py" for _, data in events)


@pytest.mark.parametrize(
    "zip_name",
    [
        "legacy_payroll_py.zip",
        "legacy_invoice_js.zip",
        "legacy_etl_pipeline.zip",
    ],
)
async def test_demo_repos_upload_and_batch_stream_verify_all_modules(
    client, monkeypatch, zip_name: str
):
    from pathlib import Path

    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)

    zip_bytes = Path("demo-repos", zip_name).read_bytes()
    scan_res = await client.post(
        "/api/modernize/upload-zip",
        files={"file": (zip_name, zip_bytes, "application/zip")},
    )
    assert scan_res.status_code == 200
    scan = scan_res.json()
    assert scan["total_files"] >= 2

    repo_files = {entry["relative_path"]: entry["source_code"] for entry in scan["files"]}
    batch_payload = {
        "stop_on_failure": True,
        "repo_files": repo_files,
        "files": [
            {
                "relative_path": entry["relative_path"],
                "source_code": entry["source_code"],
                "target_runtime": (
                    "Node 22 + TypeScript" if entry["language"] == "javascript" else "Python 3.12"
                ),
            }
            for entry in scan["files"]
        ],
    }

    batch_res = await client.post("/api/modernize/batch-stream", json=batch_payload)
    assert batch_res.status_code == 200
    events = _parse_sse_events(batch_res.text)
    names = [name for name, _ in events]
    if zip_name == "legacy_invoice_js.zip":
        # Library-only offline JS currently has no independent callable cases.
        # Import success must pause as insufficient rather than certify behavior.
        assert names[-1] == "batch_paused"
        completed = [data for name, data in events if name == "file_completed"]
        assert completed[0]["parity_verified"] is False
        assert "INSUFFICIENT_EVIDENCE" in completed[0]["report"]["parity"]["test_output"]
        return
    assert "batch_paused" not in names
    assert names[-1] == "batch_finished"

    completed = [data for name, data in events if name == "file_completed"]
    assert len(completed) == scan["total_files"]
    for item in completed:
        assert item["status"] == "VERIFIED_PARITY"
        assert item["parity_verified"] is True
        assert item["report"]["parity"]["stdout_exact_match"] is True
        assert item["report"]["parity"]["tests_passed"] is True

    finished = events[-1][1]
    assert finished["verified_count"] == scan["total_files"]
    assert finished["failed_count"] == 0


async def test_single_run_with_repo_files_verifies_non_leaf_modules(client, monkeypatch):
    from pathlib import Path
    from app.services.repo_scanner import scan_zip_archive_sync

    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)

    py_scan = scan_zip_archive_sync(Path("demo-repos/legacy_payroll_py.zip").read_bytes())
    py_repo_files = {f.relative_path: f.source_code for f in py_scan.files}
    calc = next(f for f in py_scan.files if f.relative_path == "services/calculator.py")

    py_res = await client.post(
        "/api/modernize/run",
        json={
            "file_path": calc.relative_path,
            "legacy_code": calc.source_code,
            "target_runtime": "Python 3.12",
            "repo_files": py_repo_files,
        },
    )
    assert py_res.status_code == 200
    assert py_res.json()["status"] == "VERIFIED_PARITY"

    js_scan = scan_zip_archive_sync(Path("demo-repos/legacy_invoice_js.zip").read_bytes())
    js_repo_files = {f.relative_path: f.source_code for f in js_scan.files}
    inv = next(f for f in js_scan.files if f.relative_path == "invoice_service.js")

    js_res = await client.post(
        "/api/modernize/run",
        json={
            "file_path": inv.relative_path,
            "legacy_code": inv.source_code,
            "target_runtime": "Node 22 + TypeScript",
            "repo_files": js_repo_files,
        },
    )
    assert js_res.status_code == 200
    assert js_res.json()["status"] == "VERIFIED_PARITY"
    assert "INV-301|subtotal=10600|tax=1717.2|total=11257.2" in js_res.json()["parity"]["baseline_stdout"]
