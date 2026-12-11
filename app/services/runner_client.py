"""Trusted, operator-configured remote execution boundary for cloud verification."""
from __future__ import annotations

import os
from typing import Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field

MAX_RUNNER_REQUEST = 8 * 1024 * 1024
MAX_RUNNER_RESPONSE = 8 * 1024 * 1024
RUNNER_TIMEOUT = 510.0


class RunnerError(Exception):
    pass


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
    try:
        with httpx.Client(timeout=RUNNER_TIMEOUT, follow_redirects=False, trust_env=False) as client:
            with client.stream("POST", url + "/v1/execute",
                               headers={"Authorization": "Bearer " + token,
                                        "Content-Type": "application/json"},
                               content=body) as response:
                if response.status_code != 200:
                    raise RunnerError("Isolated runner rejected the job or is unavailable.")
                data = bytearray()
                for chunk in response.iter_bytes():
                    data.extend(chunk)
                    if len(data) > MAX_RUNNER_RESPONSE:
                        raise RunnerError("Isolated runner response exceeds the size limit.")
        import json
        result = json.loads(data)
        if not isinstance(result, dict):
            raise RunnerError("Invalid isolated runner response.")
        return result
    except (httpx.HTTPError, ValueError, UnicodeError) as exc:
        raise RunnerError("Isolated runner request failed; no local fallback was attempted.") from exc
