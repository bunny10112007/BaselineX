import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace
import httpx
import pytest

from app.main import app
from app.services import llm_provider, modernizer
from app.services.llm_provider import (
    DEFAULT_GEMINI_MODEL,
    LlmProviderError,
    build_openai_chat_completions_url,
    call_openai_compatible_chat_sync,
    resolve_llm_config,
    validate_llm_base_url,
)
from app.services.modernizer import ModernizationPlan


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


def test_resolve_llm_config_defaults_env_fallback_and_header_precedence(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)

    default_cfg = resolve_llm_config()
    assert default_cfg.provider == "gemini"
    assert default_cfg.model == DEFAULT_GEMINI_MODEL
    assert default_cfg.api_key == ""
    assert default_cfg.base_url == ""

    monkeypatch.setenv("BASELINEX_LLM_PROVIDER", "openai_compatible")
    monkeypatch.setenv("BASELINEX_LLM_BASE_URL", "https://llm.internal/v1/")
    monkeypatch.setenv("BASELINEX_LLM_MODEL", "qwen2.5-coder")
    monkeypatch.setenv("BASELINEX_LLM_API_KEY", "env-key-123")

    env_cfg = resolve_llm_config()
    assert env_cfg.provider == "openai_compatible"
    assert env_cfg.base_url == "https://llm.internal/v1"
    assert env_cfg.model == "qwen2.5-coder"
    assert env_cfg.api_key == "env-key-123"

    hdr_cfg = resolve_llm_config(
        header_provider="gemini",
        header_base_url="https://alt.proxy.local",
        header_model="gemini-4-ultra",
        header_api_key="hdr-key-456",
    )
    assert hdr_cfg.provider == "gemini"
    assert hdr_cfg.base_url == "https://alt.proxy.local"
    assert hdr_cfg.model == "gemini-4-ultra"
    assert hdr_cfg.api_key == "hdr-key-456"
    assert hdr_cfg.custom_model_override is True
    assert hdr_cfg.custom_api_key_override is True


@pytest.mark.parametrize(
    "bad_url",
    [
        "file:///etc/passwd",
        "ftp://example.com/v1",
        "javascript:alert(1)",
        "http://",
        "https://user:pass@example.com/v1",
        "https://example.com/v1?secret=1",
        "https://example.com/v1#frag",
        "http://bad host/v1",
        "http://example.com/\nv1",
    ],
)
async def test_invalid_base_url_or_provider_rejected_with_400(client, bad_url: str):
    with pytest.raises(LlmProviderError) as exc_info:
        validate_llm_base_url(bad_url)
    assert exc_info.value.status_code == 400

    res = await client.post(
        "/api/modernize/run",
        headers={
            "X-BaseLineX-Llm-Provider": "openai_compatible",
            "X-BaseLineX-Llm-Base-Url": bad_url,
        },
        json={"file_path": "mod.py", "legacy_code": "print(1)\n"},
    )
    assert res.status_code == 400

    # Unsupported provider returns 400 on batch-stream too
    bad_provider = await client.post(
        "/api/modernize/batch-stream",
        headers={"X-BaseLineX-Llm-Provider": "unknown_vendor"},
        json={"files": [{"relative_path": "mod.py", "source_code": "print(1)\n"}]},
    )
    assert bad_provider.status_code == 400

    # openai_compatible without base URL returns 400
    missing_url = await client.post(
        "/api/modernize/run",
        headers={"X-BaseLineX-Llm-Provider": "openai_compatible"},
        json={"file_path": "mod.py", "legacy_code": "print(1)\n"},
    )
    assert missing_url.status_code == 400


def test_build_openai_chat_completions_url_variants():
    assert (
        build_openai_chat_completions_url("http://localhost:11434")
        == "http://localhost:11434/v1/chat/completions"
    )
    assert (
        build_openai_chat_completions_url("https://api.example.com/v1")
        == "https://api.example.com/v1/chat/completions"
    )
    assert (
        build_openai_chat_completions_url("https://proxy.example.com/openai/chat/completions")
        == "https://proxy.example.com/openai/chat/completions"
    )


async def test_openai_compatible_end_to_end_with_mock_transport_and_zero_key_leakage(
    client, monkeypatch, tmp_path: Path
):
    db_file = tmp_path / "byo_audit.db"
    monkeypatch.setenv("BASELINEX_AUDIT_DB", str(db_file))
    monkeypatch.delenv("BASELINEX_OFFLINE_MODE", raising=False)
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    captured_requests: list[tuple[str, str, dict]] = []
    byo_secret = "byo_secret_token_999"

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured_requests.append(
            (str(request.url), request.headers.get("authorization", ""), body)
        )
        plan_json = json.dumps(
            {
                "module_summary": "Modernized cleanly via OpenAI-compatible vLLM endpoint.",
                "citations": [
                    {
                        "file_path": "calc.py",
                        "start_line": 1,
                        "end_line": 2,
                        "finding": "Added explicit Python 3.12 type annotations.",
                    }
                ],
                "modernized_code": (
                    "def add_nums(a: int, b: int) -> int:\n"
                    "    return a + b\n\n"
                    'if __name__ == "__main__":\n'
                    "    print(add_nums(2, 5))\n"
                ),
                "characterization_tests": (
                    "import legacy_mod\n"
                    "import modern_mod\n"
                    "def test_add_parity() -> None:\n"
                    "    assert modern_mod.add_nums(2, 5) == legacy_mod.add_nums(2, 5)\n"
                ),
                "migration_notes": ["Added PEP 484 type annotations."],
            }
        )
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-test-1",
                "choices": [{"message": {"role": "assistant", "content": f"```json\n{plan_json}\n```"}}],
            },
        )

    mock_transport = httpx.MockTransport(handler)
    real_httpx_client = httpx.Client

    def _mock_client_factory(*args, **kwargs):
        kwargs["transport"] = mock_transport
        return real_httpx_client(*args, **kwargs)

    monkeypatch.setattr(llm_provider.httpx, "Client", _mock_client_factory)

    legacy_src = (
        "def add_nums(a, b):\n"
        "    return a + b\n\n"
        'if __name__ == "__main__":\n'
        "    print(add_nums(2, 5))\n"
    )
    res = await client.post(
        "/api/modernize/run",
        headers={
            "X-BaseLineX-Org-Id": "org_byo",
            "X-BaseLineX-Workspace-Id": "ws_vllm",
            "X-BaseLineX-Llm-Provider": "openai_compatible",
            "X-BaseLineX-Llm-Base-Url": "http://mock-vllm.local:8000",
            "X-BaseLineX-Llm-Model": "llama-3.3-70b",
            "X-BaseLineX-Llm-Api-Key": byo_secret,
        },
        json={
            "file_path": "calc.py",
            "legacy_code": legacy_src,
            "target_runtime": "Python 3.12",
        },
    )
    assert res.status_code == 200
    assert byo_secret not in res.text
    report = res.json()
    assert report["status"] == "VERIFIED_PARITY"
    assert report["parity"]["parity_verified"] is True
    assert report["org_id"] == "org_byo"
    assert report["workspace_id"] == "ws_vllm"

    assert len(captured_requests) == 1
    req_url, auth_hdr, payload = captured_requests[0]
    assert req_url == "http://mock-vllm.local:8000/v1/chat/completions"
    assert auth_hdr == f"Bearer {byo_secret}"
    assert payload["model"] == "llama-3.3-70b"

    # Confirm batch-stream also works seamlessly with BYO headers across files
    batch_res = await client.post(
        "/api/modernize/batch-stream",
        headers={
            "X-BaseLineX-Org-Id": "org_byo",
            "X-BaseLineX-Workspace-Id": "ws_vllm",
            "X-BaseLineX-Llm-Provider": "openai_compatible",
            "X-BaseLineX-Llm-Base-Url": "http://mock-vllm.local:8000",
            "X-BaseLineX-Llm-Model": "llama-3.3-70b",
            "X-BaseLineX-Llm-Api-Key": byo_secret,
        },
        json={"files": [{"relative_path": "calc.py", "source_code": legacy_src, "target_runtime": "Python 3.12"}]},
    )
    assert batch_res.status_code == 200
    assert '"status": "VERIFIED_PARITY"' in batch_res.text
    assert byo_secret not in batch_res.text

    # Confirm zero key material persisted in SQLite audit database
    with sqlite3.connect(str(db_file)) as conn:
        rows = conn.execute("SELECT * FROM modernization_runs").fetchall()
        assert len(rows) == 2
        assert byo_secret not in repr(rows)


async def test_byo_error_and_gemini_override_scrub_keys_cleanly(client, monkeypatch):
    monkeypatch.delenv("BASELINEX_OFFLINE_MODE", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    # 1) OpenAI-compatible 401 echoing secret gets scrubbed to [REDACTED]
    leaked_tok = "byo_leak_guard_xyz"

    def err_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"message": f"Invalid token {leaked_tok}"}})

    cfg = resolve_llm_config(
        header_provider="openai_compatible",
        header_base_url="https://api.custom.local/v1",
        header_model="gpt-4o-mini",
        header_api_key=leaked_tok,
    )
    with pytest.raises(LlmProviderError) as exc_info:
        call_openai_compatible_chat_sync(
            file_path="a.py",
            llm_config=cfg,
            system_instruction="sys",
            user_prompt="usr",
            plan_schema_cls=ModernizationPlan,
            transport=httpx.MockTransport(err_handler),
        )
    assert exc_info.value.status_code == 401
    assert leaked_tok not in exc_info.value.detail
    assert "[REDACTED]" in exc_info.value.detail

    # 2) BYO Gemini headers override API key and model name
    seen: list[tuple[str, str]] = []

    class FakeModels:
        def generate_content(self, *, model: str, **_kwargs):
            seen.append(("model", model))
            return SimpleNamespace(
                text=json.dumps(
                    {
                        "module_summary": "Gemini BYO test",
                        "citations": [
                            {"file_path": "ok.py", "start_line": 1, "end_line": 1, "finding": "ok"}
                        ],
                        "modernized_code": 'print("gemini-byo")\n',
                        "characterization_tests": "def test_ok():\n    assert True\n",
                        "migration_notes": [],
                    }
                )
            )

    def _fake_gemini_client(*, api_key: str):
        seen.append(("api_key", api_key))
        return SimpleNamespace(models=FakeModels())

    monkeypatch.setattr(modernizer.genai, "Client", _fake_gemini_client)

    res = await client.post(
        "/api/modernize/run",
        headers={
            "X-BaseLineX-Llm-Provider": "gemini",
            "X-BaseLineX-Llm-Api-Key": "byo_gemini_key_777",
            "X-BaseLineX-Llm-Model": "gemini-custom-test",
        },
        json={"file_path": "ok.py", "legacy_code": 'print("gemini-byo")\n', "target_runtime": "Python 3.12"},
    )
    assert res.status_code == 200
    assert "byo_gemini_key_777" not in res.text
    assert ("api_key", "byo_gemini_key_777") in seen
    assert ("model", "gemini-custom-test") in seen


async def test_offline_mode_stays_deterministic_even_with_openai_compatible_headers(
    client, monkeypatch
):
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")
    monkeypatch.setattr(
        llm_provider,
        "call_openai_compatible_chat_sync",
        lambda **_kw: pytest.fail("Should not make live LLM call in offline mode"),
    )

    res = await client.post(
        "/api/modernize/run",
        headers={
            "X-BaseLineX-Llm-Provider": "openai_compatible",
            "X-BaseLineX-Llm-Base-Url": "https://offline.should.not.call/v1",
            "X-BaseLineX-Llm-Api-Key": "unused-in-offline",
        },
        json={"file_path": "ok.py", "legacy_code": 'print("offline")\n', "target_runtime": "Python 3.12"},
    )
    assert res.status_code == 200
    assert res.json()["status"] == "VERIFIED_PARITY"


@pytest.mark.parametrize("url", [
    "http://localhost:11434", "http://169.254.169.254",
    "https://untrusted.example/v1", "https://allowed.example/other",
])
def test_cloud_rejects_unconfigured_llm_endpoints(monkeypatch, url):
    monkeypatch.setenv("BASELINEX_CLOUD_MODE", "true")
    monkeypatch.setenv("BASELINEX_LLM_BASE_URL", "https://allowed.example/v1")
    with pytest.raises(LlmProviderError) as exc:
        resolve_llm_config(header_provider="openai_compatible", header_base_url=url)
    assert exc.value.status_code == 400


def test_cloud_allows_only_configured_https_llm_endpoint(monkeypatch):
    monkeypatch.setenv("BASELINEX_CLOUD_MODE", "true")
    monkeypatch.setenv("BASELINEX_LLM_BASE_URL", "https://allowed.example/v1")
    monkeypatch.setenv("BASELINEX_LLM_API_KEY", "test-server-key")
    cfg = resolve_llm_config(header_provider="openai_compatible",
                             header_base_url="https://allowed.example/v1/")
    assert cfg.api_key == "test-server-key"
    monkeypatch.setenv("BASELINEX_LLM_BASE_URL", "http://allowed.example/v1")
    with pytest.raises(LlmProviderError):
        resolve_llm_config(header_provider="openai_compatible")


def test_local_custom_endpoint_never_inherits_server_key(monkeypatch):
    monkeypatch.setenv("BASELINEX_CLOUD_MODE", "false")
    monkeypatch.setenv("BASELINEX_LLM_BASE_URL", "https://allowed.example/v1")
    monkeypatch.setenv("BASELINEX_LLM_API_KEY", "test-server-key")
    cfg = resolve_llm_config(header_provider="openai_compatible",
                             header_base_url="http://localhost:11434")
    assert cfg.api_key == ""
    cfg = resolve_llm_config(header_provider="openai_compatible",
                             header_base_url="http://localhost:11434", header_api_key="user-key")
    assert cfg.api_key == "user-key"


def test_cloud_rechecks_endpoint_before_outbound_request(monkeypatch):
    from app.services.llm_provider import LlmRuntimeConfig
    monkeypatch.setenv("BASELINEX_CLOUD_MODE", "true")
    monkeypatch.setenv("BASELINEX_LLM_BASE_URL", "https://allowed.example/v1")
    cfg = LlmRuntimeConfig(provider="openai_compatible", base_url="https://untrusted.example/v1")
    with pytest.raises(LlmProviderError):
        call_openai_compatible_chat_sync(
            file_path="a.py", llm_config=cfg, system_instruction="sys",
            user_prompt="usr", plan_schema_cls=ModernizationPlan,
            transport=httpx.MockTransport(lambda _: pytest.fail("Outbound call must be blocked")),
        )


@pytest.mark.parametrize("provider", ["gemini", "openai_compatible"])
def test_readiness_tracks_operator_key_independently_of_model_overrides(monkeypatch, provider):
    monkeypatch.delenv("BASELINEX_OFFLINE_MODE", raising=False)
    monkeypatch.setenv("BASELINEX_LLM_PROVIDER", provider)
    monkeypatch.setenv("BASELINEX_LLM_BASE_URL", "https://llm.example/v1")
    monkeypatch.setenv("BASELINEX_LLM_API_KEY", "operator-secret")
    for header_model in (None, "user-selected-model"):
        config = resolve_llm_config(header_model=header_model)
        readiness = llm_provider.get_llm_readiness_status(config)
        assert readiness["key_mode"] == "operator_provided"
        assert readiness["ai_configured"] is True
        assert "operator-secret" not in json.dumps(readiness)
        assert "_api_key_source" not in config.model_dump()
    # Even an identical key explicitly supplied by the user is a request key.
    byo_config = resolve_llm_config(header_api_key="operator-secret")
    assert llm_provider.get_llm_readiness_status(byo_config)["key_mode"] == "byo_request_key"


@pytest.mark.parametrize(
    "runner_url, token, valid",
    [
        ("", "", False),
        ("http://runner.example", "x" * 32, False),
        ("https://runner.example", "short", False),
        ("https://runner.example/jobs", "x" * 32, False),
        ("https://runner.example?token=secret", "x" * 32, False),
        ("https://user:secret@runner.example", "x" * 32, False),
        ("https://runner.example:443", "x" * 32, True),
    ],
)
def test_readiness_uses_execution_runner_validation(monkeypatch, runner_url, token, valid):
    monkeypatch.setenv("BASELINEX_CLOUD_MODE", "true")
    monkeypatch.setenv("BASELINEX_RUNNER_URL", runner_url)
    monkeypatch.setenv("BASELINEX_RUNNER_TOKEN", token)
    readiness = llm_provider.get_llm_readiness_status(resolve_llm_config())
    assert readiness["runner_ready"] is valid
    assert readiness["dedicated_runner_configured"] is valid
    assert any("runner" in warning.lower() for warning in readiness["warnings"]) is (not valid)
    assert "secret" not in json.dumps(readiness)


def test_readiness_distinguishes_operator_and_user_keyless_endpoints(monkeypatch):
    monkeypatch.delenv("BASELINEX_OFFLINE_MODE", raising=False)
    monkeypatch.setenv("BASELINEX_LLM_PROVIDER", "openai_compatible")
    monkeypatch.setenv("BASELINEX_LLM_BASE_URL", "https://operator.example/v1")
    operator = llm_provider.get_llm_readiness_status(resolve_llm_config(header_model="user-model"))
    assert operator["key_mode"] == "operator_provided"
    assert operator["key_mode_label"] == "Operator-provided AI endpoint"
    user = llm_provider.get_llm_readiness_status(resolve_llm_config(header_base_url="http://localhost:11434/v1"))
    assert user["key_mode"] == "byo_request_key"
    assert user["key_mode_label"] == "User-provided AI endpoint"
