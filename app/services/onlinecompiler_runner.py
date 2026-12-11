"""Opt-in external public-code verification using the free OnlineCompiler API."""
from __future__ import annotations

import os
import math
from typing import Any

import httpx

from app.services.runner_client import RunnerError
from app.services.security_gate import redact_secrets, truncate_output

BASE_URL = "https://api.onlinecompiler.io"
COMPILER = "python-3.14"
TEST_COMPILER = "python-3.14-tests"
MODE_NOTE = "OnlineCompiler Python 3.14: stdout and supplied pytest suite only; no fuzzing, trace, or proof of full equivalence."


def enabled() -> bool:
    return bool(os.getenv("BASELINEX_ONLINECOMPILER_API_KEY", "").strip())


def _post(path: str, payload: dict[str, Any]) -> dict[str, Any]:
    key = os.getenv("BASELINEX_ONLINECOMPILER_API_KEY", "").strip()
    if not key:
        raise RunnerError("OnlineCompiler API key is not configured.")
    try:
        with httpx.Client(timeout=70.0, follow_redirects=False, trust_env=False) as client:
            with client.stream("POST", BASE_URL + path, json=payload,
                               headers={"Authorization": key}) as response:
                if response.status_code != 200:
                    raise RunnerError(f"OnlineCompiler request failed (HTTP {response.status_code}); no local fallback.")
                data = bytearray()
                for chunk in response.iter_bytes():
                    data.extend(chunk)
                    if len(data) > 2 * 1024 * 1024:
                        raise RunnerError("OnlineCompiler response exceeded its size limit.")
        import json
        result = json.loads(data)
        if not isinstance(result, dict):
            raise RunnerError("Invalid OnlineCompiler response.")
        return result
    except (httpx.HTTPError, ValueError, UnicodeError) as exc:
        raise RunnerError("OnlineCompiler request failed; no local fallback.") from exc


def _checked_run(code: str) -> dict[str, Any]:
    result = _post("/api/run-code-sync/", {"compiler": COMPILER, "code": code, "time_limit": 15})
    if (type(result.get("exit_code")) is not int or
            not isinstance(result.get("output"), str) or
            type(result.get("truncated")) is not bool):
        raise RunnerError("Invalid OnlineCompiler execution result.")
    if result.get("status") not in {"success", "error", "failed"} and result["exit_code"] == 0:
        raise RunnerError("Unrecognized OnlineCompiler execution status.")
    return result


def _metric(value: Any, scale: float = 1.0) -> float:
    try:
        n = float(value) * scale
        return n if math.isfinite(n) and 0 <= n <= 1e12 else 0.0
    except (TypeError, ValueError, OverflowError):
        return 0.0


def verify_public_python(legacy: str, modernized: str, tests: str) -> dict[str, Any]:
    # Only single-file public source; reject recognized secrets, never restore them.
    for name, code in (("legacy.py", legacy), ("modern.py", modernized), ("test_parity.py", tests)):
        if len(code.encode("utf-8")) > 100_000:
            raise RunnerError("OnlineCompiler supports at most 100 KB per source file.")
        _, secrets, findings = redact_secrets(code, name)
        if secrets or findings:
            raise RunnerError("Public-code runner refuses detected credentials.")
    if not tests.strip():
        raise RunnerError("Characterization tests are required.")
    baseline = _checked_run(legacy)
    candidate = _checked_run(modernized)
    suite = _post("/api/run-tests/", {
        "compiler": TEST_COMPILER, "suite": {"preset": "pytest"}, "time_limit": 20,
        "files": [{"name": "legacy_mod.py", "content": legacy},
                  {"name": "modern_mod.py", "content": modernized},
                  {"name": "test_parity.py", "content": tests}],
    })
    run = suite.get("run")
    total, passed = suite.get("total"), suite.get("passed")
    if not isinstance(run, dict) or type(total) is not int or type(passed) is not int:
        raise RunnerError("Invalid OnlineCompiler test suite result.")
    stdout_match = (baseline["output"] == candidate["output"] and
                    not baseline["truncated"] and not candidate["truncated"])
    tests_ok = (suite.get("verdict") == "accepted" and suite.get("gradable") is True and
                suite.get("report_truncated") is False and run.get("truncated") is False and
                type(run.get("exit_code")) is int and run["exit_code"] == 0 and
                total > 0 and passed == total and
                suite.get("failed") == suite.get("errors") == suite.get("skipped") == 0)
    # Provider evidence is limited to actual successful executions and the supplied suite.
    verified = (baseline["exit_code"] == candidate["exit_code"] == 0 and
                baseline.get("status") == candidate.get("status") == "success" and
                stdout_match and tests_ok)
    return {
        "baseline_exit_code": baseline["exit_code"], "modernized_exit_code": candidate["exit_code"],
        "baseline_stdout": truncate_output(baseline["output"]), "modernized_stdout": truncate_output(candidate["output"]),
        "stdout_exact_match": stdout_match, "tests_passed": tests_ok, "parity_verified": verified,
        "runner_backend": "onlinecompiler_public_python",
        "test_output": MODE_NOTE + "\n" + f"Tests passed: {passed}/{total}.",
        "baseline_duration_ms": _metric(baseline.get("time"), 1000),
        "modernized_duration_ms": _metric(candidate.get("time"), 1000),
        "baseline_peak_kb": int(_metric(baseline.get("memory"))),
        "modernized_peak_kb": int(_metric(candidate.get("memory"))),
    }
