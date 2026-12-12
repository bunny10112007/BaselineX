import json
from pathlib import Path

import httpx
import pytest

from app import cli
from app.cloud.gcp_sync import _normalize_audit_record, _save_to_sqlite
from app.main import app
from app.services.modernizer import (
    SAMPLE_LEGACY_CODE,
    SAMPLE_LEGACY_FILE,
    LineCitation,
    ModernizationReport,
    ParityCheckResult,
)
from app.services.policy_engine import (
    DEFAULT_BASELINE_POLICY_YAML,
    PolicyConfig,
    PolicyParseError,
    evaluate_policy,
    parse_policy_yaml,
)
from app.services.quality_metrics import QualityScorecard
from app.services.repo_scanner import DependencyEdge, RepoFileEntry, RepoScanResponse
from app.services.roi_estimator import compute_roi_estimate
from app.services.security_gate import SecurityFinding


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


def _make_sample_report(
    *,
    modernized_code: str = "def ok(x: int) -> int:\n    return x\n",
    scorecard: QualityScorecard | None = None,
    security_findings: list[SecurityFinding] | None = None,
    baseline_stdout: str = "42\n",
) -> ModernizationReport:
    return ModernizationReport(
        run_id="pol_test_1",
        file_path="sample.py",
        target_runtime="Python 3.12",
        module_summary="Modernized sample module.",
        valid_citations=[
            LineCitation(file_path="sample.py", start_line=1, end_line=2, finding="Clean fn")
        ],
        rejected_citations=[],
        unified_diff="",
        modernized_code=modernized_code,
        characterization_tests="def test_smoke():\n    assert True\n",
        migration_notes=["Clean migration"],
        parity=ParityCheckResult(
            baseline_exit_code=0,
            modernized_exit_code=0,
            baseline_stdout=baseline_stdout,
            modernized_stdout=baseline_stdout,
            stdout_exact_match=True,
            tests_passed=True,
            parity_verified=True,
            runner_backend="local_sandbox",
        ),
        attempts=[],
        security_findings=security_findings or [],
        quality_scorecard=scorecard
        or QualityScorecard(
            before_complexity=4,
            after_complexity=3,
            complexity_delta_pct=-25.0,
            before_type_coverage_pct=0.0,
            after_type_coverage_pct=100.0,
            before_maintainability=72.0,
            after_maintainability=84.5,
        ),
        gcp_sync_status="skipped",
        status="VERIFIED_PARITY",
    )


def test_policy_yaml_parsing_and_all_five_hard_gates():
    cfg = parse_policy_yaml(DEFAULT_BASELINE_POLICY_YAML)
    assert cfg == PolicyConfig(
        max_complexity_increase_pct=0.0,
        min_maintainability_score=65.0,
        min_type_coverage_pct=50.0,
        block_high_severity_sinks=True,
        require_zero_leaked_secrets=True,
    )

    clean_eval = evaluate_policy(_make_sample_report(), cfg)
    assert clean_eval.passed is True
    assert clean_eval.violations == []

    # 1. Complexity increase gate
    cc_eval = evaluate_policy(
        _make_sample_report(
            scorecard=QualityScorecard(
                before_complexity=4,
                after_complexity=6,
                complexity_delta_pct=50.0,
                before_type_coverage_pct=100.0,
                after_type_coverage_pct=100.0,
                before_maintainability=80.0,
                after_maintainability=80.0,
            )
        ),
        cfg,
    )
    assert cc_eval.passed is False
    assert [v.rule for v in cc_eval.violations] == ["max_complexity_increase_pct"]

    # 2. Minimum maintainability gate
    mi_eval = evaluate_policy(
        _make_sample_report(
            scorecard=QualityScorecard(
                before_complexity=4,
                after_complexity=4,
                complexity_delta_pct=0.0,
                before_type_coverage_pct=100.0,
                after_type_coverage_pct=100.0,
                before_maintainability=60.0,
                after_maintainability=48.0,
            )
        ),
        cfg,
    )
    assert mi_eval.passed is False
    assert [v.rule for v in mi_eval.violations] == ["min_maintainability_score"]

    # 3. Minimum type coverage gate
    type_eval = evaluate_policy(
        _make_sample_report(
            scorecard=QualityScorecard(
                before_complexity=4,
                after_complexity=4,
                complexity_delta_pct=0.0,
                before_type_coverage_pct=0.0,
                after_type_coverage_pct=20.0,
                before_maintainability=80.0,
                after_maintainability=80.0,
            )
        ),
        cfg,
    )
    assert type_eval.passed is False
    assert [v.rule for v in type_eval.violations] == ["min_type_coverage_pct"]

    # 4. Block high-severity sinks gate
    sink_eval = evaluate_policy(
        _make_sample_report(
            modernized_code="def run_cmd(x: int) -> int:\n    return eval('x + 1')\n",
            security_findings=[
                SecurityFinding(
                    category="dangerous_sink",
                    severity="HIGH",
                    line=2,
                    file_path="sample.py",
                    rule_id="dangerous-eval",
                    message="eval() detected",
                )
            ],
        ),
        cfg,
    )
    assert sink_eval.passed is False
    assert [v.rule for v in sink_eval.violations] == ["block_high_severity_sinks"]

    # 5. Require zero leaked secrets gate
    secret_eval = evaluate_policy(
        _make_sample_report(
            modernized_code=('API_KEY: str = "' + "".join(("AKIA", "A" * 16)) + '"\ndef ok(x: int) -> int:\n    return x\n')
        ),
        cfg,
    )
    assert secret_eval.passed is False
    assert [v.rule for v in secret_eval.violations] == ["require_zero_leaked_secrets"]

    with pytest.raises(PolicyParseError):
        parse_policy_yaml("max_complexity_increase_pct: [unclosed")


@pytest.mark.parametrize(
    "bad_yaml",
    [
        "max_complexity_increase_pct: [unclosed",
        "- not_a_mapping",
        "unknown_gate: true",
        "min_maintainability_score: true",
        "",
    ],
)
async def test_api_rejects_invalid_policy_yaml_with_400(client, monkeypatch, bad_yaml: str):
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")

    run_res = await client.post(
        "/api/modernize/run",
        json={
            "file_path": SAMPLE_LEGACY_FILE,
            "legacy_code": SAMPLE_LEGACY_CODE,
            "target_runtime": "Python 3.12",
            "policy_yaml": bad_yaml,
        },
    )
    assert run_res.status_code == 400

    batch_res = await client.post(
        "/api/modernize/batch-stream",
        json={
            "files": [
                {
                    "relative_path": SAMPLE_LEGACY_FILE,
                    "source_code": SAMPLE_LEGACY_CODE,
                    "target_runtime": "Python 3.12",
                }
            ],
            "policy_yaml": bad_yaml,
        },
    )
    assert batch_res.status_code == 400


async def test_api_modernize_run_policy_gate_blocks_apply_and_cli_enforces_policy(
    client, tmp_path: Path, monkeypatch
):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")

    # Passing default policy on standard sample
    ok_res = await client.post(
        "/api/modernize/run",
        json={
            "file_path": SAMPLE_LEGACY_FILE,
            "legacy_code": SAMPLE_LEGACY_CODE,
            "target_runtime": "Python 3.12",
            "policy_yaml": DEFAULT_BASELINE_POLICY_YAML,
        },
    )
    assert ok_res.status_code == 200
    ok_body = ok_res.json()
    assert ok_body["status"] == "VERIFIED_PARITY"
    assert ok_body["policy_evaluation"]["passed"] is True
    assert ok_body["policy_evaluation"]["violations"] == []

    # Failing strict maintainability policy -> parity passes, policy fails, /apply rejects 409
    strict_yaml = (
        "max_complexity_increase_pct: 0.0\n"
        "min_maintainability_score: 99.0\n"
        "min_type_coverage_pct: 50.0\n"
        "block_high_severity_sinks: true\n"
        "require_zero_leaked_secrets: true\n"
    )
    fail_res = await client.post(
        "/api/modernize/run",
        json={
            "file_path": SAMPLE_LEGACY_FILE,
            "legacy_code": SAMPLE_LEGACY_CODE,
            "target_runtime": "Python 3.12",
            "policy_yaml": strict_yaml,
        },
    )
    assert fail_res.status_code == 200
    fail_body = fail_res.json()
    assert fail_body["status"] == "VERIFIED_PARITY"
    assert fail_body["policy_evaluation"]["passed"] is False
    assert fail_body["policy_evaluation"]["violations"][0]["rule"] == "min_maintainability_score"

    apply_res = await client.post(
        "/api/modernize/apply",
        json={
            "target_path": "scratch_blocked.py",
            "modernized_code": fail_body["modernized_code"],
            "policy_evaluation": fail_body["policy_evaluation"],
        },
    )
    assert apply_res.status_code == 409


def test_cli_policy_enforcement(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")

    strict_yaml = (
        "max_complexity_increase_pct: 0.0\n"
        "min_maintainability_score: 99.0\n"
        "min_type_coverage_pct: 50.0\n"
        "block_high_severity_sinks: true\n"
        "require_zero_leaked_secrets: true\n"
    )
    sample_dir = tmp_path / "repo"
    sample_dir.mkdir()
    (sample_dir / SAMPLE_LEGACY_FILE).write_text(SAMPLE_LEGACY_CODE, encoding="utf-8")
    strict_file = tmp_path / ".baselinex.strict.yml"
    strict_file.write_text(strict_yaml, encoding="utf-8")
    pass_file = tmp_path / ".baselinex.yml"
    pass_file.write_text(DEFAULT_BASELINE_POLICY_YAML, encoding="utf-8")
    cli_json = tmp_path / "cli_report.json"

    fail_exit = cli.main(
        [
            "scan",
            str(sample_dir),
            "--verify",
            "--offline",
            "--policy",
            str(strict_file),
            "--json-out",
            str(cli_json),
        ]
    )
    assert fail_exit == 1
    cli_payload = json.loads(cli_json.read_text(encoding="utf-8"))
    assert cli_payload["reports"][0]["policy_evaluation"]["passed"] is False

    pass_exit = cli.main(
        [
            "scan",
            str(sample_dir),
            "--verify",
            "--offline",
            "--policy",
            str(pass_file),
        ]
    )
    assert pass_exit == 0


async def test_roi_estimator_and_audit_endpoint_deterministic_calculations(client, monkeypatch):
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)

    scan = RepoScanResponse(
        repo_id="finops1",
        total_files=6,
        files=[
            RepoFileEntry(
                relative_path="leaf_db.py",
                language="python",
                line_count=90,
                imports=[],
                dependencies=[],
                risk_score=4,
                risk_findings=["legacy db"],
                modernization_order=1,
                source_code="x = 1\n",
            ),
            RepoFileEntry(
                relative_path="utils.py",
                language="python",
                line_count=45,
                imports=[],
                dependencies=[],
                risk_score=2,
                risk_findings=["% fmt"],
                modernization_order=2,
                source_code="x = 1\n",
            ),
            RepoFileEntry(
                relative_path="service_a.py",
                language="python",
                line_count=90,
                imports=["leaf_db", "utils"],
                dependencies=["leaf_db.py", "utils.py"],
                risk_score=5,
                risk_findings=["mutable default"],
                modernization_order=3,
                source_code="x = 1\n",
            ),
            RepoFileEntry(
                relative_path="service_b.py",
                language="python",
                line_count=45,
                imports=["leaf_db", "utils"],
                dependencies=["leaf_db.py", "utils.py"],
                risk_score=1,
                risk_findings=[],
                modernization_order=4,
                source_code="x = 1\n",
            ),
            RepoFileEntry(
                relative_path="worker.py",
                language="python",
                line_count=45,
                imports=["leaf_db"],
                dependencies=["leaf_db.py"],
                risk_score=1,
                risk_findings=[],
                modernization_order=5,
                source_code="x = 1\n",
            ),
            RepoFileEntry(
                relative_path="api.py",
                language="python",
                line_count=45,
                imports=["service_a"],
                dependencies=["service_a.py"],
                risk_score=1,
                risk_findings=[],
                modernization_order=6,
                source_code="x = 1\n",
            ),
        ],
        dependency_edges=[
            DependencyEdge(source="service_a.py", target="leaf_db.py"),
            DependencyEdge(source="service_b.py", target="leaf_db.py"),
            DependencyEdge(source="worker.py", target="leaf_db.py"),
            DependencyEdge(source="service_a.py", target="utils.py"),
            DependencyEdge(source="service_b.py", target="utils.py"),
            DependencyEdge(source="api.py", target="service_a.py"),
        ],
    )

    # Direct formula check:
    # total_loc=360, total_risk=14, total_fan_in=6 => 360/45 + 14*0.6 + 6*0.45 = 19.1 hrs
    # blast radius: leaf_db (3*4=12), service_a (1*5=5), utils (2*2=4)
    direct = compute_roi_estimate(repo_scan=scan)
    assert direct.estimated_manual_hours_saved == pytest.approx(19.1)
    assert direct.estimated_engineering_cost_saved_usd == pytest.approx(1814.5)
    assert [m.relative_path for m in direct.top_blast_radius_modules] == [
        "leaf_db.py",
        "service_a.py",
        "utils.py",
    ]
    assert [m.blast_radius_score for m in direct.top_blast_radius_modules] == [12, 5, 4]

    # Empty audit history endpoint check
    empty_res = await client.post("/api/audit/roi-estimate", json={})
    assert empty_res.status_code == 200
    assert empty_res.json()["estimated_manual_hours_saved"] == 0.0
    assert empty_res.json()["top_blast_radius_modules"] == []

    # Direct RepoScanResponse accepted cleanly on POST /api/audit/roi-estimate
    scan_res = await client.post("/api/audit/roi-estimate", json=scan.model_dump())
    assert scan_res.status_code == 200
    scan_roi = scan_res.json()
    assert scan_roi["estimated_manual_hours_saved"] == pytest.approx(19.1)
    assert scan_roi["estimated_engineering_cost_saved_usd"] == pytest.approx(1814.5)
    assert scan_roi["top_blast_radius_modules"][0]["relative_path"] == "leaf_db.py"

    # Custom hourly rate via RoiEstimateRequest
    custom_res = await client.post(
        "/api/audit/roi-estimate",
        json={"repo_scan": scan.model_dump(), "hourly_rate_usd": 120.0},
    )
    assert custom_res.status_code == 200
    assert custom_res.json()["estimated_engineering_cost_saved_usd"] == pytest.approx(2292.0)

    # Persisted audit telemetry computes projected_compute_delta_pct + hours/cost saved
    _save_to_sqlite(
        _normalize_audit_record(
            run_id="roi_run_1",
            report_payload={
                "file_path": "billing.py",
                "target_runtime": "Python 3.12",
                "status": "VERIFIED_PARITY",
                "parity": {
                    "parity_verified": True,
                    "baseline_duration_ms": 100.0,
                    "modernized_duration_ms": 75.0,
                },
                "attempts": [{"attempt_number": 1}, {"attempt_number": 2}],
                "valid_citations": [
                    {"file_path": "billing.py", "start_line": 1, "end_line": 2, "finding": "ok"}
                ],
                "rejected_citations": [],
                "modernized_code": "\n".join("x = 1" for _ in range(90)),
                "duration_ms": 120.0,
            },
            diff_text="",
            gcs_uri="",
            gcp_sync_status="skipped",
            created_at="2026-12-02T00:00:00+00:00",
        )
    )

    hist_res = await client.post("/api/audit/roi-estimate", json={})
    assert hist_res.status_code == 200
    hist = hist_res.json()
    assert hist["source"] == "audit_history"
    assert hist["projected_compute_delta_pct"] == pytest.approx(-25.0)
    assert hist["telemetry_runs_sampled"] == 1
    assert hist["estimated_manual_hours_saved"] == pytest.approx(2.9)  # 90/45 + 1*0.15 + 1*0.75
    assert hist["estimated_engineering_cost_saved_usd"] == pytest.approx(275.5)
