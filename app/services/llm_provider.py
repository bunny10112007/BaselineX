from __future__ import annotations

import json
import os
import re
from typing import Any, Literal
from urllib.parse import urlsplit
import httpx
from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, ValidationError

from app.core import is_cloud_mode
from app.services import runner_client
from app.services.security_gate import scrub_text_of_secrets

LLM_PROVIDER_HEADER = "X-BaseLineX-Llm-Provider"
LLM_API_KEY_HEADER = "X-BaseLineX-Llm-Api-Key"
LLM_MODEL_HEADER = "X-BaseLineX-Llm-Model"
LLM_BASE_URL_HEADER = "X-BaseLineX-Llm-Base-Url"

DEFAULT_GEMINI_MODEL = "gemini-4-hydrogen"
DEFAULT_OPENAI_MODEL = "gpt-4o-mini"
OPENAI_COMPAT_TIMEOUT_SECONDS = 30.0
SUPPORTED_LLM_PROVIDERS = ("gemini", "openai_compatible")
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")


class LlmProviderError(Exception):
    """Typed BYO-LLM configuration or upstream execution error mapped to HTTP status codes."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class LlmRuntimeConfig(BaseModel):
    """Ephemeral per-request LLM provider config; never persisted to audit logs or SQLite."""

    model_config = ConfigDict(strict=True, extra="forbid")

    provider: Literal["gemini", "openai_compatible"] = "gemini"
    api_key: str = ""
    model: str = DEFAULT_GEMINI_MODEL
    base_url: str = ""
    custom_model_override: bool = False
    custom_api_key_override: bool = False
    # Dispatch overrides include operator configuration; credential ownership is
    # tracked separately and stays out of response payloads and schemas.
    _api_key_source: Literal["operator", "request", "none"] | None = PrivateAttr(default=None)

    def clear_secret(self) -> None:
        """Wipe ephemeral credential material after a request completes."""
        object.__setattr__(self, "api_key", "")


def validate_llm_base_url(raw_url: str | None) -> str:
    """Strictly validate optional LLM base URL; requires http:// or https:// with non-empty host."""
    if raw_url is None:
        return ""
    cleaned = raw_url.strip()
    if not cleaned:
        return ""
    if _CONTROL_CHAR_RE.search(cleaned) or any(ch.isspace() for ch in cleaned):
        raise LlmProviderError(
            400,
            "Invalid LLM base URL: control characters and whitespace are not allowed.",
        )

    try:
        parsed = urlsplit(cleaned)
    except ValueError as exc:
        raise LlmProviderError(400, f"Invalid LLM base URL: {exc}") from exc

    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        raise LlmProviderError(
            400,
            "Invalid LLM base URL: scheme must be http:// or https://.",
        )
    if parsed.username is not None or parsed.password is not None:
        raise LlmProviderError(
            400,
            "Invalid LLM base URL: embedded credentials are not allowed; use X-BaseLineX-Llm-Api-Key.",
        )
    if parsed.query or parsed.fragment:
        raise LlmProviderError(
            400,
            "Invalid LLM base URL: query parameters and URL fragments are not allowed.",
        )
    try:
        port = parsed.port
    except ValueError as exc:
        raise LlmProviderError(400, f"Invalid LLM base URL port: {exc}") from exc
    if port is not None and not (1 <= port <= 65535):
        raise LlmProviderError(400, "Invalid LLM base URL port.")

    if not parsed.hostname or not parsed.netloc:
        raise LlmProviderError(400, "Invalid LLM base URL: hostname cannot be empty.")

    return cleaned.rstrip("/")


def normalize_llm_provider(raw_provider: str | None) -> Literal["gemini", "openai_compatible"]:
    if raw_provider is None or not raw_provider.strip():
        return "gemini"
    cleaned = raw_provider.strip().lower().replace("-", "_")
    if cleaned not in SUPPORTED_LLM_PROVIDERS:
        raise LlmProviderError(
            400,
            f"Unsupported LLM provider '{cleaned}'. Expected one of: gemini, openai_compatible.",
        )
    return cleaned  # type: ignore[return-value]


def _validate_model_name(raw_model: str | None, fallback: str) -> tuple[str, bool]:
    if raw_model is None or not raw_model.strip():
        return fallback, False
    cleaned = raw_model.strip()
    if _CONTROL_CHAR_RE.search(cleaned) or len(cleaned) > 160:
        raise LlmProviderError(400, "Invalid LLM model identifier.")
    return cleaned, True


def resolve_llm_config(
    *,
    header_provider: str | None = None,
    header_api_key: str | None = None,
    header_model: str | None = None,
    header_base_url: str | None = None,
) -> LlmRuntimeConfig:
    """Resolve effective provider, model, base URL, and key with header precedence over env."""
    env_provider = os.getenv("BASELINEX_LLM_PROVIDER", "").strip()
    provider_raw = header_provider.strip() if header_provider and header_provider.strip() else env_provider
    provider = normalize_llm_provider(provider_raw)

    env_base_url = os.getenv("BASELINEX_LLM_BASE_URL", "").strip()
    raw_base_url = header_base_url.strip() if header_base_url and header_base_url.strip() else env_base_url
    base_url = validate_llm_base_url(raw_base_url)
    # Only operator-configured endpoints are trusted in cloud mode. Local
    # development may still use arbitrary URLs (e.g. an Ollama instance).
    configured_url = validate_llm_base_url(env_base_url)
    if is_cloud_mode() and provider == "openai_compatible":
        if not configured_url or base_url != configured_url:
            raise LlmProviderError(400, "Cloud LLM endpoint must match the administrator-configured BASELINEX_LLM_BASE_URL.")
        if urlsplit(base_url).scheme.lower() != "https":
            raise LlmProviderError(400, "Cloud LLM endpoints must use HTTPS.")

    header_key_clean = header_api_key.strip() if header_api_key and header_api_key.strip() else ""
    env_llm_key = os.getenv("BASELINEX_LLM_API_KEY", "").strip()
    env_gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    if header_key_clean:
        api_key = header_key_clean
        custom_key = True
    elif provider == "gemini":
        api_key = env_llm_key or env_gemini_key
        custom_key = bool(env_llm_key)
    else:
        # Never forward a server credential to a user-selected destination.
        api_key = env_llm_key if configured_url and base_url == configured_url else ""
        custom_key = False

    env_llm_model = os.getenv("BASELINEX_LLM_MODEL", "").strip()
    env_gemini_model = os.getenv("GEMINI_MODEL", "").strip()
    default_model = (
        env_llm_model or env_gemini_model or DEFAULT_GEMINI_MODEL
        if provider == "gemini"
        else env_llm_model or DEFAULT_OPENAI_MODEL
    )
    model, header_had_model = _validate_model_name(header_model, default_model)
    custom_model = header_had_model or (provider == "gemini" and bool(env_llm_model))

    if provider == "openai_compatible" and not base_url:
        raise LlmProviderError(
            400,
            "OpenAI-compatible provider requires X-BaseLineX-Llm-Base-Url or BASELINEX_LLM_BASE_URL.",
        )

    config = LlmRuntimeConfig(
        provider=provider,
        api_key=api_key,
        model=model,
        base_url=base_url,
        custom_model_override=custom_model,
        custom_api_key_override=custom_key,
    )
    config._api_key_source = "request" if header_key_clean else "operator" if api_key else "none"
    return config


def get_llm_config(request: Request) -> LlmRuntimeConfig:
    """FastAPI dependency resolving validated optional BYO-LLM headers cleanly."""
    try:
        return resolve_llm_config(
            header_provider=request.headers.get(LLM_PROVIDER_HEADER),
            header_api_key=request.headers.get(LLM_API_KEY_HEADER),
            header_model=request.headers.get(LLM_MODEL_HEADER),
            header_base_url=request.headers.get(LLM_BASE_URL_HEADER),
        )
    except LlmProviderError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


def build_openai_chat_completions_url(base_url: str) -> str:
    clean = base_url.rstrip("/")
    if clean.endswith("/chat/completions"):
        return clean
    if clean.endswith("/v1"):
        return f"{clean}/chat/completions"
    return f"{clean}/v1/chat/completions"


def _strip_json_code_fences(raw_text: str) -> str:
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].lstrip().startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    return cleaned


def call_openai_compatible_chat_sync(
    *,
    file_path: str,
    llm_config: LlmRuntimeConfig,
    system_instruction: str,
    user_prompt: str,
    plan_schema_cls: type[BaseModel],
    transport: httpx.BaseTransport | None = None,
) -> Any:
    """Call an OpenAI-compatible /chat/completions endpoint and return validated plan."""
    # Recheck at the outbound boundary even if a config was constructed directly.
    base_url = validate_llm_base_url(llm_config.base_url)
    if is_cloud_mode():
        configured_url = validate_llm_base_url(os.getenv("BASELINEX_LLM_BASE_URL"))
        if not configured_url or base_url != configured_url or urlsplit(base_url).scheme.lower() != "https":
            raise LlmProviderError(400, "Cloud LLM endpoint must match the administrator-configured HTTPS endpoint.")
    endpoint_url = build_openai_chat_completions_url(base_url)
    schema_hint = (
        '\nReturn ONLY valid JSON with exact keys: '
        '"module_summary" (string), '
        '"citations" (list of {"file_path", "start_line", "end_line", "finding"}), '
        '"modernized_code" (string), '
        '"characterization_tests" (string), '
        '"migration_notes" (list of strings).'
    )
    headers: dict[str, str] = {
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    if llm_config.api_key:
        headers["Authorization"] = f"Bearer {llm_config.api_key}"

    payload = {
        "model": llm_config.model,
        "temperature": 0.1,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": f"{system_instruction}{schema_hint}"},
            {"role": "user", "content": user_prompt},
        ],
    }
    secret_map = {"[REDACTED]": llm_config.api_key} if llm_config.api_key else {}

    try:
        with httpx.Client(
            timeout=OPENAI_COMPAT_TIMEOUT_SECONDS,
            transport=transport,
            follow_redirects=False,
            trust_env=False,
        ) as client:
            resp = client.post(endpoint_url, headers=headers, json=payload)
    except httpx.TimeoutException as exc:
        raise LlmProviderError(504, "LLM provider request timed out.") from exc
    except httpx.HTTPError as exc:
        safe_detail = scrub_text_of_secrets(
            f"OpenAI-compatible provider connection failed: {exc}",
            secret_map,
            file_path,
        )
        raise LlmProviderError(502, safe_detail) from exc

    if resp.status_code >= 400:
        raw_err = ""
        try:
            err_json = resp.json()
            if isinstance(err_json, dict):
                err_obj = err_json.get("error")
                if isinstance(err_obj, dict) and err_obj.get("message"):
                    raw_err = str(err_obj["message"])
                elif err_json.get("message"):
                    raw_err = str(err_json["message"])
        except ValueError:
            pass
        if not raw_err:
            raw_err = resp.text[:240]
        safe_err = scrub_text_of_secrets(
            f"LLM provider error ({resp.status_code}): {raw_err or 'request rejected'}",
            secret_map,
            file_path,
        )
        mapped_status = resp.status_code if resp.status_code in {400, 401, 403, 429} else 502
        raise LlmProviderError(mapped_status, safe_err)

    try:
        body = resp.json()
        choices = body["choices"]
        message_content = choices[0]["message"]["content"]
        if isinstance(message_content, list):
            parts = [
                str(block.get("text", ""))
                for block in message_content
                if isinstance(block, dict)
            ]
            raw_text = "".join(parts)
        else:
            raw_text = str(message_content or "")
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise LlmProviderError(
            502,
            "OpenAI-compatible provider returned malformed chat completion payload.",
        ) from exc

    cleaned_json = _strip_json_code_fences(raw_text)
    if not cleaned_json:
        raise LlmProviderError(502, "OpenAI-compatible provider returned empty content.")

    try:
        return plan_schema_cls.model_validate_json(cleaned_json)
    except (ValidationError, json.JSONDecodeError, ValueError) as exc:
        safe_parse_err = scrub_text_of_secrets(
            f"OpenAI-compatible provider returned invalid ModernizationPlan JSON: {exc}",
            secret_map,
            file_path,
        )
        raise LlmProviderError(502, safe_parse_err) from exc


LlmKeyMode = Literal["operator_provided", "byo_request_key", "offline_mode"]


def get_llm_readiness_status(llm_config: LlmRuntimeConfig | None = None) -> dict[str, Any]:
    """Report non-secret configuration readiness, without claiming live connectivity."""
    cfg = llm_config if llm_config is not None else resolve_llm_config()
    offline_flag = os.getenv("BASELINEX_OFFLINE_MODE", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    require_ai_key = os.getenv("BASELINEX_REQUIRE_AI_KEY", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }

    has_openai_endpoint = cfg.provider == "openai_compatible" and bool(cfg.base_url)
    if offline_flag:
        key_mode: LlmKeyMode = "offline_mode"
        key_mode_label = "Offline mode"
        ai_configured = False
    elif cfg.api_key and (
        cfg._api_key_source == "request"
        or (cfg._api_key_source is None and cfg.custom_api_key_override)
    ):
        key_mode = "byo_request_key"
        key_mode_label = "BYO request key"
        ai_configured = True
    elif has_openai_endpoint and not cfg.api_key and cfg.base_url != os.getenv("BASELINEX_LLM_BASE_URL", "").strip().rstrip("/"):
        key_mode = "byo_request_key"
        key_mode_label = "User-provided AI endpoint"
        ai_configured = True
    elif cfg.api_key or has_openai_endpoint:
        key_mode = "operator_provided"
        key_mode_label = "Operator-provided AI key" if cfg.api_key else "Operator-provided AI endpoint"
        ai_configured = True
    else:
        key_mode = "offline_mode"
        key_mode_label = "Offline mode"
        ai_configured = False

    try:
        runner_client.runner_config()
        dedicated_runner_configured = True
    except runner_client.RunnerError:
        dedicated_runner_configured = False
    public_compiler_configured = bool(os.getenv("BASELINEX_ONLINECOMPILER_API_KEY", "").strip())
    cloud = is_cloud_mode()
    runner_ready = (not cloud) or dedicated_runner_configured

    warnings: list[str] = []
    if cloud and not dedicated_runner_configured:
        if public_compiler_configured:
            warnings.append(
                "Dedicated isolated runner configuration is missing or invalid (trusted HTTPS origin and service token of at least 32 characters required). "
                "Single-file Python 3.14 public compiler opt-in is available, or configure an isolated runner."
            )
        else:
            warnings.append(
                "Isolated runner configuration is missing or invalid (set BASELINEX_RUNNER_URL to a trusted HTTPS origin and BASELINEX_RUNNER_TOKEN to at least 32 characters)."
            )
    if not ai_configured:
        if require_ai_key:
            warnings.append(
                "Required AI provider key is missing. Configure GEMINI_API_KEY / BASELINEX_LLM_API_KEY "
                "or supply a BYO request key in Usage & LLM settings."
            )
        else:
            warnings.append(
                "Active key mode is Offline mode (deterministic rules only). Provide an operator AI key or BYO request key for live LLM synthesis."
            )

    return {
        "key_mode": key_mode,
        "key_mode_label": key_mode_label,
        "provider": cfg.provider,
        "model": cfg.model,
        "ai_configured": ai_configured,
        "offline_mode": not ai_configured,
        "runner_ready": runner_ready,
        "dedicated_runner_configured": dedicated_runner_configured,
        "public_compiler_configured": public_compiler_configured,
        "warnings": warnings,
    }


def enforce_ai_readiness_if_required(llm_config: LlmRuntimeConfig) -> None:
    """Fail explicitly with HTTP 503 when BASELINEX_REQUIRE_AI_KEY is enabled and no AI key/endpoint exists."""
    require_ai_key = os.getenv("BASELINEX_REQUIRE_AI_KEY", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    if not require_ai_key:
        return
    offline_flag = os.getenv("BASELINEX_OFFLINE_MODE", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    if offline_flag:
        return
    has_openai_endpoint = llm_config.provider == "openai_compatible" and bool(llm_config.base_url)
    if not llm_config.api_key and not has_openai_endpoint:
        raise LlmProviderError(
            503,
            "AI provider key is required but not configured. Set GEMINI_API_KEY / BASELINEX_LLM_API_KEY "
            "or supply a BYO request key via X-BaseLineX-Llm-Api-Key.",
        )
