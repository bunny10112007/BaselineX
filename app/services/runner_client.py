"""Trusted, operator-configured remote execution boundary for cloud verification."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
from typing import Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field

MAX_RUNNER_REQUEST = 8 * 1024 * 1024
MAX_RUNNER_RESPONSE = 8 * 1024 * 1024
RUNNER_TIMEOUT = 510.0


class RunnerError(Exception):
    pass


class RunnerClientError(RunnerError):
    """Raised when cloud runner execution fails or payload integrity check fails."""


class RunnerRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    operation: Literal["parity", "trace", "observe"]
    runtime: Literal["python", "node", "sql", "java", "dotnet"]
    legacy_code: str
    modernized_code: str
    test_code: str = ""
    file_path: str = Field(min_length=1, max_length=400)
    repo_files: dict[str, str] | None = None
    baseline_repo_files: dict[str, str] | None = None
    parity_verified: bool = False
    org_id: str = Field(default="org_default", min_length=1, max_length=128)
    workspace_id: str = Field(default="ws_default", min_length=1, max_length=128)


def _signing_secret() -> str:
    return (
        os.getenv("BASELINEX_RUNNER_SIGNING_SECRET", "").strip()
        or os.getenv("BASELINEX_RUNNER_TOKEN", "").strip()
    )


def _max_skew_seconds() -> int:
    raw = os.getenv("BASELINEX_RUNNER_SIGNATURE_MAX_SKEW_S", "").strip()
    if not raw:
        return 60
    try:
        return max(5, int(raw))
    except ValueError:
        return 60


def compute_hmac_signature(secret: str, timestamp_s: int, body: bytes) -> str:
    message = f"{timestamp_s}.".encode("utf-8") + body
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


def verify_response_signature(
    secret: str,
    headers: httpx.Headers,
    body: bytes,
    max_skew_s: int | None = None,
) -> None:
    if not secret:
        return
    skew_limit = _max_skew_seconds() if max_skew_s is None else max_skew_s
    ts_hdr = headers.get("x-baselinex-timestamp")
    sig_hdr = headers.get("x-baselinex-signature")
    if not ts_hdr or not sig_hdr:
        raise RunnerClientError("Missing HMAC signature headers on runner response.")
    try:
        ts = int(ts_hdr)
    except ValueError as exc:
        raise RunnerClientError("Invalid timestamp header on runner response.") from exc
    if abs(int(time.time()) - ts) > skew_limit:
        raise RunnerClientError("Stale or skewed timestamp on runner response.")
    expected = compute_hmac_signature(secret, ts, body)
    if not hmac.compare_digest(sig_hdr.strip(), expected):
        raise RunnerClientError("Invalid HMAC signature on runner response.")


def runner_config() -> tuple[str, str]:
    url = os.getenv("BASELINEX_RUNNER_URL", "").strip().rstrip("/")
    token = os.getenv("BASELINEX_RUNNER_TOKEN", "").strip()
    try:
        parts = urlsplit(url)
        valid = (
            parts.scheme == "https" and bool(parts.hostname)
            and not parts.username and not parts.password
            and not parts.query and not parts.fragment
            and not parts.path and not any(ch.isspace() for ch in url)
            and (parts.port is None or 1 <= parts.port <= 65535)
        )
    except ValueError:
        valid = False
    if not valid or len(token) < 32:
        raise RunnerError("Isolated cloud execution is unavailable: configure the trusted HTTPS runner and service token.")
    return url, token


def run_remote(request: RunnerRequest) -> dict:
    url, token = runner_config()
    body = request.model_dump_json().encode("utf-8")
    if len(body) > MAX_RUNNER_REQUEST:
        raise RunnerError("Execution request exceeds the isolated runner size limit.")

    secret = _signing_secret()
    headers = {
        "Authorization": "Bearer " + token,
        "Content-Type": "application/json",
    }
    if secret:
        ts = int(time.time())
        headers["X-BaseLineX-Timestamp"] = str(ts)
        headers["X-BaseLineX-Signature"] = compute_hmac_signature(secret, ts, body)

    try:
        with httpx.Client(timeout=RUNNER_TIMEOUT, follow_redirects=False, trust_env=False) as client:
            with client.stream("POST", url + "/v1/execute", headers=headers, content=body) as response:
                if response.status_code != 200:
                    raise RunnerError("Isolated runner rejected the job or is unavailable.")
                data = bytearray()
                for chunk in response.iter_bytes():
                    data.extend(chunk)
                    if len(data) > MAX_RUNNER_RESPONSE:
                        raise RunnerError("Isolated runner response exceeds the size limit.")
                raw_response = bytes(data)
                verify_response_signature(secret, response.headers, raw_response)
        result = json.loads(raw_response)
        if not isinstance(result, dict):
            raise RunnerError("Invalid isolated runner response.")
        return result
    except RunnerClientError:
        raise
    except (httpx.HTTPError, ValueError, UnicodeError) as exc:
        raise RunnerError("Isolated runner request failed; no local fallback was attempted.") from exc
