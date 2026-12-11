import io
import json
import shutil
import zipfile
from types import SimpleNamespace

import httpx
import pytest

from app import cli
from app.main import app
from app.services import enterprise_modernizer
from app.services.enterprise_modernizer import (
    SAMPLE_LEGACY_CSHARP_CODE,
    SAMPLE_LEGACY_CSHARP_FILE,
    SAMPLE_LEGACY_JAVA_CODE,
    SAMPLE_LEGACY_JAVA_FILE,
    execute_enterprise_parity_sync,
)


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


async def test_java21_sample_and_offline_modernization_api(client, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")

    sample_res = await client.get("/api/modernize/sample", params={"lang": "java"})
    assert sample_res.status_code == 200
    sample = sample_res.json()
    assert sample["file_path"] == SAMPLE_LEGACY_JAVA_FILE
    assert sample["target_runtime"] == "java21"
    assert "SimpleDateFormat" in sample["legacy_code"]
    assert "Vector<" in sample["legacy_code"]

    run_res = await client.post(
        "/api/modernize/run",
        headers={
            "X-BaseLineX-Org-Id": "org_ent",
            "X-BaseLineX-Workspace-Id": "ws_java",
        },
        json={
            "file_path": sample["file_path"],
            "legacy_code": sample["legacy_code"],
            "target_runtime": "java21",
        },
    )
    assert run_res.status_code == 200
    report = run_res.json()
    assert report["status"] == "PARITY_FAILED"
    assert report["target_runtime"] == "java21"
    assert report["org_id"] == "org_ent"
    assert report["workspace_id"] == "ws_java"
    assert "record LedgerEntry" in report["modernized_code"]
    assert "DateTimeFormatter" in report["modernized_code"]
    assert "List<LedgerEntry>" in report["modernized_code"]
    assert "Map<String, Integer>" in report["modernized_code"]
    assert "Comparator.comparingInt" in report["modernized_code"]
    assert "structural_offline_fallback" in report["parity"]["test_output"]
    assert any("Verification mode:" in note for note in report["migration_notes"])
    assert report["golden_test_filename"] == "tests/LegacyLedgerServiceParityTest.java"
    assert report["quality_scorecard"] is not None
    assert report["quality_scorecard"]["after_type_coverage_pct"] >= 90.0

    usage_res = await client.get(
        "/api/usage",
        headers={"X-BaseLineX-Org-Id": "org_ent", "X-BaseLineX-Workspace-Id": "ws_java"},
    )
    assert usage_res.status_code == 200
    usage = usage_res.json()
    assert usage["verified_modules"] == 0
    assert usage["parity_runs"] == 1


async def test_dotnet8_sample_and_offline_modernization_api(client, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")

    sample_res = await client.get("/api/modernize/sample", params={"lang": "cs"})
    assert sample_res.status_code == 200
    sample = sample_res.json()
    assert sample["file_path"] == SAMPLE_LEGACY_CSHARP_FILE
    assert sample["target_runtime"] == "dotnet8"
    assert "ArrayList" in sample["legacy_code"]
    assert "WebClient" in sample["legacy_code"]

    run_res = await client.post(
        "/api/modernize/run",
        headers={
            "X-BaseLineX-Org-Id": "org_ent",
            "X-BaseLineX-Workspace-Id": "ws_dotnet",
        },
        json={
            "file_path": sample["file_path"],
            "legacy_code": sample["legacy_code"],
            "target_runtime": "dotnet8",
        },
    )
    assert run_res.status_code == 200
    report = run_res.json()
    assert report["status"] == "PARITY_FAILED"
    assert report["target_runtime"] == "dotnet8"
    assert "namespace LegacyFinance;" in report["modernized_code"]
    assert "HttpClient" in report["modernized_code"]
    assert "List<decimal>" in report["modernized_code"]
    assert "Dictionary<string, decimal>" in report["modernized_code"]
    assert "await FetchRateTagAsync" in report["modernized_code"]
    assert ".Result" not in report["modernized_code"]
    assert ".Wait()" not in report["modernized_code"]
    assert "structural_offline_fallback" in report["parity"]["test_output"]
    assert any("Verification mode:" in note for note in report["migration_notes"])
    assert report["golden_test_filename"] == "tests/LegacyTaxServiceParityTests.cs"
    assert report["quality_scorecard"] is not None
    assert report["quality_scorecard"]["after_type_coverage_pct"] >= 90.0


def test_missing_toolchain_fallback_without_offline_flag(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "false")
    monkeypatch.setattr(shutil, "which", lambda _name: None)

    java_parity = execute_enterprise_parity_sync(
        SAMPLE_LEGACY_JAVA_CODE,
        enterprise_modernizer.build_offline_enterprise_modernization(
            SAMPLE_LEGACY_JAVA_FILE, SAMPLE_LEGACY_JAVA_CODE, "java21"
        )["modernized_code"],
        file_path=SAMPLE_LEGACY_JAVA_FILE,
        target_runtime="java21",
    )
    assert java_parity["parity_verified"] is False
    assert java_parity["stdout_exact_match"] is True
    assert "structural_offline_fallback" in java_parity["test_output"]
    assert "unavailable" in java_parity["test_output"]

    cs_parity = execute_enterprise_parity_sync(
        SAMPLE_LEGACY_CSHARP_CODE,
        enterprise_modernizer.build_offline_enterprise_modernization(
            SAMPLE_LEGACY_CSHARP_FILE, SAMPLE_LEGACY_CSHARP_CODE, "dotnet8"
        )["modernized_code"],
        file_path=SAMPLE_LEGACY_CSHARP_FILE,
        target_runtime="dotnet8",
    )
    assert cs_parity["parity_verified"] is False
    assert cs_parity["stdout_exact_match"] is True
    assert "structural_offline_fallback" in cs_parity["test_output"]
    assert "unavailable" in cs_parity["test_output"]


async def test_enterprise_toolchain_execution_sandbox_env_and_zero_secret_leakage(
    client, monkeypatch
):
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "false")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("ELEVENLABS_API_KEY", "el-secret-do-not-leak")
    monkeypatch.setenv("BASELINEX_API_KEYS", "bx-key-do-not-leak")
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", "C:/secret/gcp-sa.json")

    captured_envs: list[dict[str, str]] = []
    captured_cmds: list[list[str]] = []

    def _fake_which(name: str):
        if name in {"javac", "java", "dotnet"}:
            return f"/usr/bin/{name}"
        return None

    def _fake_subprocess_run(args, **kwargs):
        captured_cmds.append(list(args))
        captured_envs.append(dict(kwargs.get("env") or {}))
        bin_name = str(args[0])
        if bin_name.endswith("javac"):
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if bin_name.endswith("java"):
            return SimpleNamespace(
                returncode=0,
                stdout="LEDGER|ok|secret=ghp_1234567890abcdefghij123456\n",
                stderr="",
            )
        if bin_name.endswith("dotnet"):
            return SimpleNamespace(returncode=0, stdout="TAX|OK\n", stderr="")
        return SimpleNamespace(returncode=1, stdout="", stderr="unexpected")

    monkeypatch.setattr(shutil, "which", _fake_which)
    monkeypatch.setattr(enterprise_modernizer.subprocess, "run", _fake_subprocess_run)

    # Inject a hardcoded GitHub token literal inside legacy Java source to test scrubbing
    java_with_secret = (
        'public class SecretLedger {\n'
        '    public static void main(String[] args) {\n'
        '        String apiToken = "ghp_1234567890abcdefghij123456";\n'
        '        System.out.println("LEDGER|ok|secret=" + apiToken);\n'
        '    }\n'
        '}\n'
    )
    run_java = await client.post(
        "/api/modernize/run",
        headers={"X-API-Key": "bx-key-do-not-leak"},
        json={
            "file_path": "SecretLedger.java",
            "legacy_code": java_with_secret,
            "target_runtime": "java21",
        },
    )
    assert run_java.status_code == 200
    j_report = run_java.json()
    assert j_report["status"] == "PARITY_FAILED"
    assert j_report["parity"]["tests_passed"] is False
    assert "executable_toolchain (javac + java)" in j_report["parity"]["test_output"]
    assert j_report["secrets_redacted_count"] == 1
    assert "ghp_1234567890abcdefghij123456" not in json.dumps(j_report)
    assert "__BASELINEX_SECRET_1__" in j_report["modernized_code"]

    # Also exercise dotnet toolchain path
    dotnet_res = execute_enterprise_parity_sync(
        SAMPLE_LEGACY_CSHARP_CODE,
        SAMPLE_LEGACY_CSHARP_CODE,
        file_path=SAMPLE_LEGACY_CSHARP_FILE,
        target_runtime="dotnet8",
    )
    assert dotnet_res["parity_verified"] is False
    assert dotnet_res["tests_passed"] is False
    assert "executable_toolchain (dotnet)" in dotnet_res["test_output"]

    # Every child subprocess env must strip cloud/API secrets and enforce shell=False arg vectors
    assert len(captured_envs) >= 6
    for env in captured_envs:
        assert "ELEVENLABS_API_KEY" not in env
        assert "BASELINEX_API_KEYS" not in env
        assert "GOOGLE_APPLICATION_CREDENTIALS" not in env
        assert "GEMINI_API_KEY" not in env

    # Verify traversal guard blocks '..' in repo_files sibling paths
    with pytest.raises(ValueError):
        enterprise_modernizer._resolve_sandbox_relpath(
            enterprise_modernizer.Path(".").resolve(), "../escape.java"
        )


async def test_runtime_extension_compatibility_validation(client, monkeypatch):
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")

    r1 = await client.post(
        "/api/modernize/run",
        json={
            "file_path": "LegacyLedgerService.java",
            "legacy_code": SAMPLE_LEGACY_JAVA_CODE,
            "target_runtime": "Python 3.12",
        },
    )
    assert r1.status_code == 422

    r2 = await client.post(
        "/api/modernize/run",
        json={
            "file_path": "LegacyTaxService.cs",
            "legacy_code": SAMPLE_LEGACY_CSHARP_CODE,
            "target_runtime": "java21",
        },
    )
    assert r2.status_code == 422

    r3 = await client.post(
        "/api/modernize/run",
        json={
            "file_path": "payroll.py",
            "legacy_code": "print('ok')\n",
            "target_runtime": "dotnet8",
        },
    )
    assert r3.status_code == 422

    sw = await client.post(
        "/api/modernize/shadow-wrapper",
        json={
            "file_path": "LegacyLedgerService.java",
            "legacy_code": SAMPLE_LEGACY_JAVA_CODE,
            "modernized_code": SAMPLE_LEGACY_JAVA_CODE,
            "target_runtime": "java21",
        },
    )
    assert sw.status_code == 422


async def test_enterprise_self_heal_loop_on_attempt_1_drift(client, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")

    java_drift = f"// baselinex:simulate-self-heal\n{SAMPLE_LEGACY_JAVA_CODE}"
    res = await client.post(
        "/api/modernize/run",
        json={
            "file_path": SAMPLE_LEGACY_JAVA_FILE,
            "legacy_code": java_drift,
            "target_runtime": "java21",
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "PARITY_FAILED"
    assert len(body["attempts"]) == 2
    assert body["attempts"][0]["parity_verified"] is False
    assert body["attempts"][1]["parity_verified"] is False


async def test_enterprise_zip_repo_scanner_dependencies_and_topological_order(client):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "src/com/acme/model/Money.java",
            "package com.acme.model;\n"
            "import java.util.Date;\n"
            "public class Money {\n"
            "    public static int cents(int val) { return val; }\n"
            "    public static Date now() { return new Date(); }\n"
            "}\n",
        )
        zf.writestr(
            "src/com/acme/service/LedgerApp.java",
            "package com.acme.service;\n"
            "import com.acme.model.Money;\n"
            "import java.util.Vector;\n"
            "public class LedgerApp {\n"
            "    public static void main(String[] args) {\n"
            "        Vector<Integer> v = new Vector<Integer>();\n"
            "        System.out.println(Money.cents(100));\n"
            "    }\n"
            "}\n",
        )
        zf.writestr(
            "dotnet/Rates.cs",
            "using System;\n"
            "using System.Collections;\n"
            "namespace Acme.Domain {\n"
            "    public class Rates { public static ArrayList ListRates() { return new ArrayList(); } }\n"
            "}\n",
        )
        zf.writestr(
            "dotnet/TaxEngine.cs",
            "using System;\n"
            "using System.Net;\n"
            "using Acme.Domain;\n"
            "namespace Acme.App {\n"
            "    public class TaxEngine { public static void Run() { new WebClient(); } }\n"
            "}\n",
        )

    res = await client.post(
        "/api/modernize/upload-zip",
        files={"file": ("enterprise_repo.zip", buf.getvalue(), "application/zip")},
    )
    assert res.status_code == 200
    scan = res.json()
    assert scan["total_files"] == 4

    by_path = {entry["relative_path"]: entry for entry in scan["files"]}
    money = by_path["src/com/acme/model/Money.java"]
    ledger = by_path["src/com/acme/service/LedgerApp.java"]
    rates = by_path["dotnet/Rates.cs"]
    tax_engine = by_path["dotnet/TaxEngine.cs"]

    assert money["language"] == "java"
    assert ledger["language"] == "java"
    assert rates["language"] == "csharp"
    assert tax_engine["language"] == "csharp"

    assert money["dependencies"] == []
    assert ledger["dependencies"] == ["src/com/acme/model/Money.java"]
    assert rates["dependencies"] == []
    assert tax_engine["dependencies"] == ["dotnet/Rates.cs"]

    assert money["modernization_order"] < ledger["modernization_order"]
    assert rates["modernization_order"] < tax_engine["modernization_order"]
    assert ledger["risk_score"] >= 1
    assert tax_engine["risk_score"] >= 2

    edge_pairs = {(e["source"], e["target"]) for e in scan["dependency_edges"]}
    assert ("src/com/acme/service/LedgerApp.java", "src/com/acme/model/Money.java") in edge_pairs
    assert ("dotnet/TaxEngine.cs", "dotnet/Rates.cs") in edge_pairs


async def test_enterprise_github_pr_gate_and_tenant_metering(client, monkeypatch):
    monkeypatch.setenv("BASELINEX_API_KEYS", "test-operator")
    client.headers["X-API-Key"] = "test-operator"
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")

    pr_res = await client.post(
        "/api/github/pr-check",
        headers={
            "X-BaseLineX-Org-Id": "org_pr",
            "X-BaseLineX-Workspace-Id": "ws_enterprise",
        },
        json={
            "repo_full_name": "acme/core-banking",
            "pr_number": 42,
            "head_sha": "abc1234",
            "policy_yaml": (
                "max_complexity_increase_pct: 10.0\n"
                "min_maintainability_score: 50.0\n"
                "min_type_coverage_pct: 50.0\n"
                "block_high_severity_sinks: true\n"
                "require_zero_leaked_secrets: true\n"
            ),
            "files": [
                {
                    "filename": SAMPLE_LEGACY_JAVA_FILE,
                    "source_code": SAMPLE_LEGACY_JAVA_CODE, "baseline_source": SAMPLE_LEGACY_JAVA_CODE,
                },
                {
                    "filename": SAMPLE_LEGACY_CSHARP_FILE,
                    "source_code": SAMPLE_LEGACY_CSHARP_CODE, "baseline_source": SAMPLE_LEGACY_CSHARP_CODE,
                },
            ],
        },
    )
    assert pr_res.status_code == 200
    summary = pr_res.json()
    assert summary["status"] == "FAILED"
    assert summary["checked_files"] == 2
    assert summary["passed_count"] == 0
    assert summary["failed_count"] == 2
    runtimes = {r["file_path"]: r["target_runtime"] for r in summary["results"]}
    assert runtimes[SAMPLE_LEGACY_JAVA_FILE] == "java21"
    assert runtimes[SAMPLE_LEGACY_CSHARP_FILE] == "dotnet8"

    usage_res = await client.get(
        "/api/usage",
        headers={"X-BaseLineX-Org-Id": "org_pr", "X-BaseLineX-Workspace-Id": "ws_enterprise"},
    )
    assert usage_res.status_code == 200
    usage = usage_res.json()
    assert usage["pr_checks"] == 1
    assert usage["verified_modules"] == 0
    assert usage["parity_runs"] == 2

    # Confirm default workspace remained isolated
    default_usage = (await client.get("/api/usage")).json()
    assert default_usage["verified_modules"] == 0


def test_cli_scan_and_verify_java_and_csharp_repo(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    repo_dir = tmp_path / "ent_repo"
    repo_dir.mkdir(parents=True, exist_ok=True)
    (repo_dir / SAMPLE_LEGACY_JAVA_FILE).write_text(SAMPLE_LEGACY_JAVA_CODE, encoding="utf-8")
    (repo_dir / SAMPLE_LEGACY_CSHARP_FILE).write_text(SAMPLE_LEGACY_CSHARP_CODE, encoding="utf-8")
    json_out = tmp_path / "cli_enterprise_report.json"

    rc = cli.main(
        [
            "scan",
            str(repo_dir),
            "--verify",
            "--offline",
            "--org-id",
            "org_cli",
            "--workspace-id",
            "ws_ent",
            "--json-out",
            str(json_out),
        ]
    )
    assert rc == 1
    assert json_out.is_file()
    payload = json.loads(json_out.read_text(encoding="utf-8"))
    assert payload["total_files"] == 2
    assert payload["verified_count"] == 0
    assert payload["failed_count"] == 2
    langs = {f["relative_path"]: f["language"] for f in payload["scan"]["files"]}
    assert langs[SAMPLE_LEGACY_JAVA_FILE] == "java"
    assert langs[SAMPLE_LEGACY_CSHARP_FILE] == "csharp"
    assert all(r["status"] == "PARITY_FAILED" for r in payload["reports"])


def test_enterprise_toolchain_timeout_and_bounded_output(monkeypatch):
    import subprocess as stdlib_subprocess

    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "false")
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name: f"/usr/bin/{name}" if name in {"javac", "java", "dotnet"} else None,
    )

    def _timeout_run(args, **kwargs):
        if str(args[0]).endswith("javac"):
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        raise stdlib_subprocess.TimeoutExpired(cmd=args, timeout=15)

    monkeypatch.setattr(enterprise_modernizer.subprocess, "run", _timeout_run)
    res_timeout = execute_enterprise_parity_sync(
        SAMPLE_LEGACY_JAVA_CODE,
        SAMPLE_LEGACY_JAVA_CODE,
        file_path=SAMPLE_LEGACY_JAVA_FILE,
        target_runtime="java21",
    )
    assert res_timeout["parity_verified"] is False
    assert res_timeout["baseline_exit_code"] == 124
    assert "timed out" in res_timeout["baseline_stdout"].lower()

    huge_line = "X" * 80_000

    def _huge_output_run(args, **kwargs):
        return SimpleNamespace(returncode=0, stdout=huge_line, stderr="")

    monkeypatch.setattr(enterprise_modernizer.subprocess, "run", _huge_output_run)
    res_bounded = execute_enterprise_parity_sync(
        SAMPLE_LEGACY_CSHARP_CODE,
        SAMPLE_LEGACY_CSHARP_CODE,
        file_path=SAMPLE_LEGACY_CSHARP_FILE,
        target_runtime="dotnet8",
    )
    assert res_bounded["parity_verified"] is False
    assert res_bounded["tests_passed"] is False
    assert len(res_bounded["baseline_stdout"]) <= 65_536
    assert "truncated to 64 KB" in res_bounded["baseline_stdout"]

