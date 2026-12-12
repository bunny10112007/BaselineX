"""Receipts describe the exact restored artifacts and real behavioral cases."""

import hashlib

from app.services import modernizer
from app.services.modernizer import LineCitation, ModernizationPlan
from app.services.security_gate import redact_secrets


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


async def test_receipt_metadata_hashes_exact_executed_artifacts_and_real_case_counts(monkeypatch):
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")
    monkeypatch.setenv("BASELINEX_RUNNER_REVISION", "test-runner-revision")
    source = (
        'secret_key = "original-secret-value-123456"\r\n'
        "def double(value):\r\n    return value * 2   \r\n"
    )
    redacted, secrets, _ = redact_secrets(source)
    candidate = redacted.replace("def double(value):", "def double(value: int) -> int:")
    placeholder = next(iter(secrets))
    tests = (
        "import legacy_mod\nimport modern_mod\n\n"
        "def test_double():\n"
        "    assert modern_mod.double(7) == legacy_mod.double(7) == 14\n"
        f'    assert modern_mod.secret_key == "{placeholder}"\n'
    )
    plan = ModernizationPlan(
        module_summary="Preserve callable behavior while adding types.",
        citations=[LineCitation(file_path="module.py", start_line=2, end_line=3, finding="Typed callable")],
        modernized_code=candidate, characterization_tests=tests, migration_notes=[],
    )
    monkeypatch.setattr(modernizer, "_call_gemini_modernizer_sync", lambda *_a, **_kw: plan)
    real_runner = modernizer._execute_python_parity_sync
    observed = {}

    def capture_runner(original, deployable, executed_tests, *args, **kwargs):
        observed.update(original=original, deployable=deployable, tests=executed_tests)
        result = real_runner(original, deployable, executed_tests, *args, **kwargs)
        observed["parity"] = result
        return result

    monkeypatch.setattr(modernizer, "_execute_python_parity_sync", capture_runner)
    report = await modernizer.modernize_and_verify_module(
        "metadata-real", "module.py", source, "Python 3.12",
        repo_full_name="acme/project", base_commit_sha="a" * 40,
    )
    assert report.status == "VERIFIED_PARITY"
    assert report.outcome == "pass"
    assert report.source_sha256 == digest(source) == digest(observed["original"])
    assert report.source_sha256 != digest(source.strip())
    assert report.candidate_sha256 == digest(observed["deployable"])
    assert report.display_candidate_sha256 == digest(report.modernized_code)
    assert report.display_candidate_sha256 != report.candidate_sha256
    assert report.tests_sha256 == digest(observed["tests"])
    assert report.tests_sha256 != digest(report.characterization_tests)
    assert "original-secret-value-123456" not in report.model_dump_json()
    assert report.verification_scope == "independent_callable_cases"
    assert report.cases_run == observed["parity"].fuzz_summary.fuzz_cases_run > 0
    assert report.cases_passed == observed["parity"].fuzz_summary.fuzz_cases_passed
    assert report.repo_full_name == "acme/project"
    assert report.base_commit_sha == "a" * 40
    assert report.runner_revision == "test-runner-revision"
    assert report.baseline_snapshot_sha256 != report.candidate_snapshot_sha256


async def test_empty_stdout_import_only_run_is_insufficient(monkeypatch):
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")
    source = "value = 7\n"
    monkeypatch.setattr(
        modernizer, "_call_gemini_modernizer_sync",
        lambda *_a, **_kw: ModernizationPlan(
            module_summary="Module without callable behavior or output.",
            citations=[LineCitation(file_path="module.py", start_line=1, end_line=1, finding="Preserved constant")],
            modernized_code=source, characterization_tests="def test_import_only():\n    import modern_mod\n",
            migration_notes=[],
        ),
    )
    report = await modernizer.modernize_and_verify_module("metadata-empty", "module.py", source, "Python 3.12")
    assert report.outcome == "insufficient"
    assert report.cases_run == report.cases_passed == 0
