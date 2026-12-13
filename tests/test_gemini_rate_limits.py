import json
from types import SimpleNamespace

import httpx
import pytest
from google.genai.errors import APIError

from app.services import modernizer


def _limited(delay="2s", quota_id="GenerateRequestsPerMinute"):
    return APIError(429, {"error": {"message": "Quota exceeded", "details": [
        {"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [{"quotaId": quota_id}]},
        {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": delay},
    ]}})


def _invoke(models):
    return modernizer._invoke_gemini_with_retry_sync(
        file_path="cli.py", api_key="test-only", model_id="test-model",
        system_instruction="test", user_prompt="test", client=SimpleNamespace(models=models),
    )


def test_transient_rate_limit_honors_provider_delay_and_recovers(monkeypatch):
    waits = []
    monkeypatch.setattr(modernizer.time, "sleep", waits.append)
    calls = []

    def generate_content(**_kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise _limited("2.5s")
        return SimpleNamespace(text=json.dumps({
            "module_summary": "CLI", "citations": [], "modernized_code": "print(1)",
            "characterization_tests": "", "migration_notes": [],
        }))

    assert _invoke(SimpleNamespace(generate_content=generate_content)).modernized_code == "print(1)"
    assert len(calls) == 2
    assert waits == [2.5]


@pytest.mark.parametrize("error", [_limited(quota_id="GenerateRequestsPerDay"), _limited("500s")])
def test_exhausted_or_long_quota_does_not_retry_or_leak_provider_details(monkeypatch, error):
    monkeypatch.setattr(modernizer.time, "sleep", lambda _: pytest.fail("must not wait"))
    def generate_content(**_kwargs):
        raise error
    with pytest.raises(modernizer.ModernizerServiceError) as caught:
        _invoke(SimpleNamespace(generate_content=generate_content))
    assert caught.value.status_code == 429
    assert "resume the queue" in caught.value.detail
    assert "test-only" not in caught.value.detail
    assert "quotaId" not in caught.value.detail


def test_repeated_rate_limits_have_a_bounded_retry_budget(monkeypatch):
    waits = []
    calls = []
    monkeypatch.setattr(modernizer.time, "sleep", waits.append)
    def generate_content(**_kwargs):
        calls.append(1)
        raise _limited("60s")
    with pytest.raises(modernizer.ModernizerServiceError):
        _invoke(SimpleNamespace(generate_content=generate_content))
    assert len(calls) == 3
    assert waits == [60, 60]


def test_retry_after_header_is_honored():
    error = APIError(429, {"error": {"message": "Rate limit"}}, httpx.Response(429, headers={"Retry-After": "3"}))
    assert modernizer._gemini_retry_delay(error, 0) == 3
