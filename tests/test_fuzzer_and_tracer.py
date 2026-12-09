from app.services import modernizer
from app.services.modernizer import LineCitation, ModernizationPlan
from app.services.tracer import capture_python_execution_trace_sync


async def test_fuzzer_runs_50_boundary_cases_on_payroll_and_passes(monkeypatch):
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")

    report = await modernizer.modernize_and_verify_module(
        run_id="run_fuzz_payroll",
        file_path="legacy_payroll_calc.py",
        legacy_code=modernizer.SAMPLE_LEGACY_CODE,
        target_runtime="Python 3.12",
    )

    assert report.status == "VERIFIED_PARITY"
    fuzz = report.parity.fuzz_summary
    assert fuzz is not None
    assert fuzz.fuzz_cases_run == 50
    assert fuzz.fuzz_cases_passed == 50
    assert fuzz.fuzz_mismatches == []
    assert report.execution_trace is not None
    assert len(report.execution_trace.baseline_events) > 0
    assert report.execution_trace.first_divergence is None


def test_fuzzer_catches_negative_edge_case_regression_under_matching_stdout():
    legacy = (
        "def clamp_double(n):\n"
        "    return n * 2\n\n"
        'if __name__ == "__main__":\n'
        "    print(clamp_double(5))\n"
    )
    buggy_modern = (
        "def clamp_double(n: int) -> int:\n"
        "    if n < 0:\n"
        "        return 0\n"
        "    return n * 2\n\n"
        'if __name__ == "__main__":\n'
        "    print(clamp_double(5))\n"
    )
    smoke_test = "def test_smoke():\n    assert True\n"

    parity = modernizer._execute_python_parity_sync(legacy, buggy_modern, smoke_test)
    assert parity.stdout_exact_match is True
    assert parity.tests_passed is True
    assert parity.parity_verified is False
    fuzz = parity.fuzz_summary
    assert fuzz is not None
    assert fuzz.fuzz_cases_run == 50
    assert fuzz.fuzz_cases_passed < 50
    assert 1 <= len(fuzz.fuzz_mismatches) <= 5
    assert all(m.function_name == "clamp_double" for m in fuzz.fuzz_mismatches)
    assert any("-" in m.inputs_repr for m in fuzz.fuzz_mismatches)


async def test_execution_trace_200_cap_and_attempt_1_divergence(monkeypatch):
    # Subtest A: strict 200-event cap when loop executes many steps
    loop_code = (
        "def accumulate(n):\n"
        "    total = 0\n"
        "    for i in range(n):\n"
        "        total += i\n"
        "    return total\n"
        "print(accumulate(300))\n"
    )
    capped_trace = capture_python_execution_trace_sync(
        loop_code,
        loop_code,
        env=modernizer._build_safe_sandbox_env({"PYTHONUTF8": "1"}),
        parity_verified=True,
    )
    assert len(capped_trace.baseline_events) == 200
    assert len(capped_trace.modernized_events) == 200
    assert capped_trace.truncated is True
    assert capped_trace.first_divergence is None

    # Subtest B: Attempt 1 divergence captured + surfaced cleanly across self-heal or persistent failure
    monkeypatch.delenv("BASELINEX_OFFLINE_MODE", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "mock-trace-key")

    legacy_tax = (
        "def compute_tax(amount, pct):\n"
        "    return int((amount * pct) / 100)\n\n"
        'if __name__ == "__main__":\n'
        "    print(compute_tax(155, 10))\n"
    )

    def _always_wrong_round(
        file_path: str,
        *_args,
        **_kwargs,
    ) -> ModernizationPlan:
        return ModernizationPlan(
            module_summary="Introduced rounding bug.",
            citations=[LineCitation(file_path=file_path, start_line=1, end_line=5, finding="tax")],
            modernized_code=(
                "def compute_tax(amount: int, pct: int) -> int:\n"
                "    return round((amount * pct) / 100)\n\n"
                'if __name__ == "__main__":\n'
                "    print(compute_tax(155, 10))\n"
            ),
            characterization_tests="def test_smoke():\n    assert True\n",
            migration_notes=["rounding"],
        )

    monkeypatch.setattr(modernizer, "_call_gemini_modernizer_sync", _always_wrong_round)
    failed_report = await modernizer.modernize_and_verify_module(
        run_id="run_trace_div",
        file_path="tax_trace.py",
        legacy_code=legacy_tax,
        target_runtime="Python 3.12",
    )
    assert failed_report.status == "PARITY_FAILED"
    assert failed_report.execution_trace is not None
    div = failed_report.execution_trace.first_divergence
    assert div is not None
    assert div.function_name == "compute_tax"
    assert "15" in div.reason and "16" in div.reason


def test_fuzzer_and_tracer_isolate_sandbox_env_secrets(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "secret-gemini-canary-999")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_secret_canary_999")

    code = (
        "import os\n"
        "def peek_env(key):\n"
        "    return os.environ.get(key, 'MISSING')\n"
        "print(peek_env('GEMINI_API_KEY'))\n"
    )
    parity = modernizer._execute_python_parity_sync(
        code, code, "def test_ok():\n    assert True\n"
    )
    assert parity.baseline_stdout == "MISSING"
    fuzz_json = parity.fuzz_summary.model_dump_json() if parity.fuzz_summary else ""
    assert "secret-gemini-canary-999" not in fuzz_json
    assert "ghp_secret_canary_999" not in fuzz_json

    trace = capture_python_execution_trace_sync(
        code,
        code,
        env=modernizer._build_safe_sandbox_env({"PYTHONUTF8": "1"}),
        parity_verified=True,
    )
    trace_json = trace.model_dump_json()
    assert "secret-gemini-canary-999" not in trace_json
    assert "ghp_secret_canary_999" not in trace_json


def test_tracer_filters_pep649_annotate_and_frozen_frames():
    legacy = (
        "def compute(x):\n"
        "    return {'val': x + 1}\n"
        "print(compute(10)['val'])\n"
    )
    modern = (
        "from typing import TypedDict\n\n"
        "class ResultBox(TypedDict):\n"
        "    val: int\n\n"
        "def compute(x: int) -> ResultBox:\n"
        "    return {'val': x + 1}\n\n"
        "print(compute(10)['val'])\n"
    )
    trace = capture_python_execution_trace_sync(
        legacy,
        modern,
        env=modernizer._build_safe_sandbox_env({"PYTHONUTF8": "1"}),
        parity_verified=True,
    )
    mod_funcs = {ev.function_name for ev in trace.modernized_events}
    mod_events = {ev.event_type for ev in trace.modernized_events}
    assert "__annotate__" not in mod_funcs
    assert "exception" not in mod_events
    assert trace.first_divergence is None


def test_incomplete_fuzz_worker_blocks_verification(monkeypatch):
    source = "def add(a, b): return a + b"
    monkeypatch.setattr(modernizer, "_run_subprocess", lambda *a, **kw: (0, "", "", ""))
    result = modernizer._execute_python_parity_sync(source, "pass", "assert True")
    assert result.fuzz_summary.worker_failed
    assert not result.parity_verified
