import pytest
from app.services import onlinecompiler_runner as runner


def test_public_runner_requires_real_success_and_nonempty_suite(monkeypatch):
    calls = []
    def post(path, payload):
        calls.append((path, payload))
        if path.endswith("run-code-sync/"):
            return {"status": "success", "exit_code": 0, "output": "1\n", "truncated": False}
        return {"verdict": "accepted", "gradable": True, "report_truncated": False,
                "total": 1, "passed": 1, "failed": 0, "errors": 0, "skipped": 0,
                "run": {"exit_code": 0, "truncated": False}}
    monkeypatch.setattr(runner, "_post", post)
    result = runner.verify_public_python("print(1)", "print(1)", "def test_ok(): assert 1 == 1")
    assert result["parity_verified"] is True
    assert len(calls) == 3
    assert calls[0][1]["compiler"] == "python-3.14"
    assert calls[2][1]["compiler"] == "python-3.14-tests"


def test_public_runner_rejects_truncated_output(monkeypatch):
    def post(path, payload):
        if path.endswith("run-code-sync/"):
            return {"status": "success", "exit_code": 0, "output": "1\n", "truncated": True}
        return {"verdict": "accepted", "gradable": True, "report_truncated": False,
                "total": 1, "passed": 1, "failed": 0, "errors": 0, "skipped": 0,
                "run": {"exit_code": 0, "truncated": False}}
    monkeypatch.setattr(runner, "_post", post)
    assert runner.verify_public_python("print(1)", "print(1)", "def test_ok(): assert 1 == 1")["parity_verified"] is False


def test_unconfigured_provider_fails_closed():
    with pytest.raises(runner.RunnerError):
        runner._post("/api/run-code-sync/", {})
