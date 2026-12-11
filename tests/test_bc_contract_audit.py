import base64
import hashlib
import json
from pathlib import Path
import subprocess
import sys

from fastapi.testclient import TestClient
import httpx

from app.main import app


def _register(email: str, org_name: str, workspace_name: str) -> TestClient:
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


def test_http_manual_pr_check_with_fake_sha_and_prefetched_files_blocks_check_run(monkeypatch):
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    check_run_calls: list[str] = []

    def _gh_handler(request: httpx.Request) -> httpx.Response:
        check_run_calls.append(f"{request.method} {request.url.path}")
        return httpx.Response(201, json={"id": 999, "html_url": "https://github.com/x/y/runs/999"})

    app.state.github_http_transport = httpx.MockTransport(_gh_handler)
    try:
        tc = TestClient(app)
        res = tc.post(
            "/api/github/pr-check",
            json={
                "repo_full_name": "acme/spoof-test",
                "pr_number": 12,
                "head_sha": "deadbeef1234567890",
                "github_token": "ghp_manual_spoof_attempt",
                "files": [
                    {
                        "filename": "clean.py",
                        "source_code": (
                            "def greet(name: str) -> str:\n"
                            "    return f'hi {name}'\n\n"
                            "if __name__ == '__main__':\n"
                            "    print(greet('world'))\n"
                        ),
                    }
                ],
            },
        )
        assert res.status_code == 200
        body = res.json()
        assert body["check_run_status"] == "blocked_unverified"
        assert body["check_run_conclusion"] is None
        assert check_run_calls == []
    finally:
        app.state.github_http_transport = None


def test_cross_tenant_pr_creation_blocks_receipt_and_github_connection_reuse(monkeypatch):
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)

    alice_tok = "ghp_alice_isolated_token_111"

    def _gh_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/user":
            return httpx.Response(200, json={"login": "alice-gh"})
        return httpx.Response(404)

    app.state.github_http_transport = httpx.MockTransport(_gh_handler)
    try:
        alice = _register("alice@org1.test", "OrgOne", "Main")
        bob = _register("bob@org2.test", "OrgTwo", "Main")

        assert alice.post("/api/github/connection", json={"github_token": alice_tok}).status_code == 200

        run_res = alice.post(
            "/api/modernize/run",
            json={
                "file_path": "calc.py",
                "legacy_code": "def f(x):\n    return x + 1\nprint(f(2))\n",
                "target_runtime": "Python 3.12",
            },
        )
        assert run_res.status_code == 200
        alice_report = run_res.json()

        # Bob cannot publish using Alice's receipt_id (even with explicit PAT & forged tenant headers) -> 403
        cross_receipt = bob.post(
            "/api/modernize/create-github-pr",
            headers={"X-BaseLineX-Org-Id": "orgone", "X-BaseLineX-Workspace-Id": "main"},
            json={
                "report": alice_report,
                "repo_full_name": "acme/repo",
                "base_branch": "main",
                "github_token": "ghp_bob_pat_123",
            },
        )
        assert cross_receipt.status_code == 403

        # Bob cannot use Alice's connected GitHub token without his own connection -> 409
        cross_conn = bob.post(
            "/api/modernize/create-github-pr",
            headers={"X-BaseLineX-Org-Id": "orgone", "X-BaseLineX-Workspace-Id": "main"},
            json={
                "report": {**alice_report, "receipt_id": None},
                "repo_full_name": "acme/repo",
                "base_branch": "main",
            },
        )
        assert cross_conn.status_code == 409
        assert "reconnect" in cross_conn.json()["detail"].lower()
    finally:
        app.state.github_http_transport = None


def test_exported_pr_commits_exact_verified_artifacts_no_automerge_and_test_catches_broken_impl(
    tmp_path: Path, monkeypatch, caplog
):
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)

    secret_tok = "ghp_contract_audit_secret_777"
    source_code = "def add(a, b):\n    return a + b\nprint(add(3, 4))\n"
    recorded: list[tuple[str, str, dict | None]] = []

    def _gh_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        recorded.append((request.method, path, body))
        if request.method == "GET" and path == "/user":
            return httpx.Response(200, json={"login": "audit-dev"})
        if request.method == "GET" and path == "/repos/acme/audit-repo":
            return httpx.Response(200, json={"full_name": "acme/audit-repo", "permissions": {"pull": True, "push": True}})
        if request.method == "GET" and path.endswith("/git/ref/heads/main"):
            return httpx.Response(200, json={"object": {"sha": "base_sha_audit"}})
        if request.method == "GET" and path == "/repos/acme/audit-repo/contents/calc.py":
            if request.url.params.get("ref") == "base_sha_audit":
                return httpx.Response(
                    200,
                    json={
                        "sha": "blob_old",
                        "encoding": "base64",
                        "content": base64.b64encode(source_code.encode("utf-8")).decode("ascii"),
                    },
                )
            return httpx.Response(200, json={"sha": "blob_old"})
        if request.method == "GET" and "/contents/" in path:
            return httpx.Response(404, json={"message": "Not Found"})
        if request.method == "POST" and path.endswith("/git/refs"):
            return httpx.Response(201, json={"ref": body["ref"], "object": {"sha": body["sha"]}})
        if request.method == "PUT" and "/contents/" in path:
            return httpx.Response(201, json={"content": {"sha": "blob_new"}})
        if request.method == "POST" and path.endswith("/pulls"):
            return httpx.Response(201, json={"html_url": "https://github.com/acme/audit-repo/pull/5", "number": 5})
        return httpx.Response(404)

    app.state.github_http_transport = httpx.MockTransport(_gh_handler)
    try:
        alice = _register("audit@acme.test", "AcmeAudit", "Prod")
        assert alice.post("/api/github/connection", json={"github_token": secret_tok}).status_code == 200

        run_res = alice.post(
            "/api/modernize/run",
            json={
                "file_path": "calc.py",
                "legacy_code": source_code,
                "target_runtime": "Python 3.12",
            },
        )
        assert run_res.status_code == 200
        report = run_res.json()

        pr_res = alice.post(
            "/api/modernize/create-github-pr",
            json={
                "report": report,
                "repo_full_name": "acme/audit-repo",
                "base_branch": "main",
                "include_golden_test": True,
            },
        )
        assert pr_res.status_code == 200, pr_res.text

        # Zero auto-merge requests & zero token leaks in PR body / response / logs
        assert not any("merge" in p for _, p, _ in recorded)
        assert secret_tok not in pr_res.text
        assert secret_tok not in caplog.text

        put_calls = [(p, b) for m, p, b in recorded if m == "PUT" and b is not None]
        assert len(put_calls) == 2
        committed_mod = base64.b64decode(put_calls[0][1]["content"]).decode("utf-8")
        committed_test = base64.b64decode(put_calls[1][1]["content"]).decode("utf-8")
        assert hashlib.sha256(committed_mod.encode("utf-8")).hexdigest() == report["candidate_sha256"]
        assert committed_test == report["golden_test_code"]

        # Verify exported golden test passes on verified code and FAILS when implementation is broken
        repo_dir = tmp_path / "repo"
        (repo_dir / "tests").mkdir(parents=True)
        (repo_dir / "calc.py").write_text(committed_mod, encoding="utf-8")
        test_path = repo_dir / report["golden_test_filename"]
        test_path.parent.mkdir(parents=True, exist_ok=True)
        test_path.write_text(committed_test, encoding="utf-8")

        pass_proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(test_path)],
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert pass_proc.returncode == 0, pass_proc.stdout + pass_proc.stderr

        # Break the target implementation -> exported behavioral test MUST fail
        (repo_dir / "calc.py").write_text("print('BROKEN_OUTPUT')\n", encoding="utf-8")
        fail_proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(test_path)],
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert fail_proc.returncode != 0

        # Conservative fallback: creating PR without receipt_id emits UNVERIFIED REVIEW DRAFT
        recorded.clear()
        draft_res = alice.post(
            "/api/modernize/create-github-pr",
            json={
                "report": {**report, "receipt_id": None},
                "repo_full_name": "acme/audit-repo",
                "base_branch": "main",
            },
        )
        assert draft_res.status_code == 200
        pr_call = [b for m, p, b in recorded if m == "POST" and p.endswith("/pulls")][0]
        assert "[UNVERIFIED DRAFT]" in pr_call["title"]
        assert "UNVERIFIED REVIEW DRAFT" in pr_call["body"]
        assert "VERIFIED_PARITY" not in pr_call["body"]
        assert "VERIFIED__PARITY" not in pr_call["body"]
    finally:
        app.state.github_http_transport = None


def test_openapi_contract_snapshot_matches_live_app_without_drift():
    snapshot_path = Path("docs/contracts/api-v1.json")
    assert snapshot_path.is_file(), "Missing docs/contracts/api-v1.json contract snapshot."
    snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
    live = json.loads(json.dumps(app.openapi()))
    assert snapshot == live
