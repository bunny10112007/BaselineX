"""Dedicated Linux runner gateway. Never deploy beside the public API or its secrets.

Requires a dedicated Docker host with the gVisor runsc runtime registered.
The gateway is trusted; the job container receives no gateway credentials or mounts.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import hashlib
import hmac
import json
import os
import re
import selectors
import subprocess
import tempfile
import threading
import time
import uuid
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Request, Response
from pydantic import ValidationError

from app.services.runner_client import MAX_RUNNER_REQUEST, MAX_RUNNER_RESPONSE, RunnerRequest

_slots = threading.BoundedSemaphore(4)
JOB_TIMEOUT = 150.0
_SAFE_LABEL_RE = re.compile(r"[^A-Za-z0-9._:-]+")


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _container_bin() -> str:
    raw = os.getenv("BASELINEX_CONTAINER_BIN", "").strip()
    if not raw or raw.startswith("-") or any(ch.isspace() for ch in raw):
        return "docker"
    return raw


def _sanitize_label_value(raw: str, fallback: str = "org_default:ws_default") -> str:
    cleaned = _SAFE_LABEL_RE.sub("_", (raw or "").strip()).strip("_")
    return cleaned[:128] or fallback


def _signing_secret() -> str:
    return (
        os.getenv("BASELINEX_RUNNER_SIGNING_SECRET", "").strip()
        or os.getenv("BASELINEX_RUNNER_TOKEN", "").strip()
    )


def compute_hmac_signature(secret: str, timestamp_s: int, body: bytes) -> str:
    message = f"{timestamp_s}.".encode("utf-8") + body
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


def verify_hmac_signature(
    secret: str,
    timestamp_header: str | None,
    signature_header: str | None,
    body: bytes,
    max_skew_s: int = 60,
) -> bool:
    if not secret or not timestamp_header or not signature_header:
        return False
    try:
        ts = int(timestamp_header)
    except ValueError:
        return False
    skew_limit = max(1, int(max_skew_s))
    if abs(int(time.time()) - ts) > skew_limit:
        return False
    expected = compute_hmac_signature(secret, ts, body)
    return hmac.compare_digest(signature_header.strip(), expected)


def signed_json_response(payload: bytes | dict[str, Any], *, status_code: int = 200) -> Response:
    raw_body = (
        payload
        if isinstance(payload, bytes)
        else json.dumps(payload, separators=(",", ":")).encode("utf-8")
    )
    headers: dict[str, str] = {}
    secret = _signing_secret()
    if secret:
        ts = int(time.time())
        headers["X-BaseLineX-Timestamp"] = str(ts)
        headers["X-BaseLineX-Signature"] = compute_hmac_signature(secret, ts, raw_body)
    return Response(
        content=raw_body,
        status_code=status_code,
        media_type="application/json",
        headers=headers,
    )


def cleanup_orphan_containers(timeout_s: float = 15.0) -> list[str]:
    """Reclaim leftover baselinex.runner containers after crashes or restarts."""
    container_bin = _container_bin()
    try:
        ps_proc = subprocess.run(
            [container_bin, "ps", "-aq", "--filter", "label=baselinex.runner=true"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
        if ps_proc.returncode != 0:
            return []
        ids = [line.strip() for line in (ps_proc.stdout or "").splitlines() if line.strip()]
        if not ids:
            return []
        rm_proc = subprocess.run(
            [container_bin, "rm", "-f", *ids],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
        return ids if rm_proc.returncode == 0 else []
    except (FileNotFoundError, subprocess.SubprocessError, OSError):
        return []


class TenantConcurrencyLimiter:
    """Bounds concurrent isolated runner containers per org:workspace tenant."""

    def __init__(
        self,
        max_concurrency: int | None = None,
        acquire_timeout_s: float | None = None,
    ) -> None:
        self._fixed_max_concurrency = max_concurrency
        self._fixed_acquire_timeout_s = acquire_timeout_s
        self._semaphores: dict[tuple[int, str], tuple[int, asyncio.Semaphore]] = {}

    def _effective_limit(self) -> int:
        val = (
            self._fixed_max_concurrency
            if self._fixed_max_concurrency is not None
            else _env_int("BASELINEX_RUNNER_MAX_CONCURRENCY_PER_TENANT", 2)
        )
        return max(1, int(val))

    def _effective_timeout(self) -> float:
        val = (
            self._fixed_acquire_timeout_s
            if self._fixed_acquire_timeout_s is not None
            else _env_float("BASELINEX_RUNNER_ACQUIRE_TIMEOUT_S", 5.0)
        )
        return max(0.01, float(val))

    def _get_semaphore(self, tenant_key: str) -> asyncio.Semaphore:
        loop_id = id(asyncio.get_running_loop())
        limit = self._effective_limit()
        cache_key = (loop_id, tenant_key)
        entry = self._semaphores.get(cache_key)
        if entry is None or (entry[0] != limit and not entry[1].locked()):
            sem = asyncio.Semaphore(limit)
            self._semaphores[cache_key] = (limit, sem)
            return sem
        return entry[1]

    async def acquire(self, tenant_key: str) -> asyncio.Semaphore:
        sem = self._get_semaphore(tenant_key)
        timeout_s = self._effective_timeout()
        try:
            await asyncio.wait_for(sem.acquire(), timeout=timeout_s)
        except (TimeoutError, asyncio.TimeoutError) as exc:
            raise HTTPException(
                status_code=429,
                detail=f"Tenant concurrency limit reached for '{tenant_key}'.",
            ) from exc
        return sem


limiter = TenantConcurrencyLimiter()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await asyncio.to_thread(cleanup_orphan_containers)
    yield


app = FastAPI(
    title="BaseLineX isolated runner",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=lifespan,
)


def _docker_command(name: str, image: str, tenant_key: str = "org_default:ws_default") -> list[str]:
    safe_tenant = _sanitize_label_value(tenant_key)
    return [
        _container_bin(), "run", "--rm", "--name", name, "--pull=never",
        "--runtime=runsc", "--network=none", "--read-only",
        "--cap-drop=ALL", "--security-opt=no-new-privileges",
        "--memory=768m", "--memory-swap=768m", "--cpus=1", "--pids-limit=96",
        # .NET's W^X JIT reserves a sparse memfd larger than RLIMIT_FSIZE.
        # Bound actual writes with the read-only root, 128 MB tmpfs and cgroup
        # memory limit instead; keep W^X enabled in the guest runtime.
        "--ulimit", "nofile=256:256",
        "--tmpfs", "/tmp:rw,nosuid,nodev,size=128m,mode=1777",
        "--user=10001:10001", "--log-driver=none",
        "--label", "baselinex.runner=true",
        "--label", f"baselinex.tenant={safe_tenant}",
        "-i",
        image, "python", "-m", "app.services.runner_entrypoint",
    ]


def _execute_container(job: RunnerRequest, image: str, tenant_key: str = "org_default:ws_default") -> bytes:
    if not _slots.acquire(blocking=False):
        raise HTTPException(429, "Runner capacity exhausted.")
    name = "baselinex-job-" + uuid.uuid4().hex
    proc = None
    try:
        with tempfile.TemporaryFile() as source:
            source.write(job.model_dump_json().encode("utf-8"))
            source.seek(0)
            proc = subprocess.Popen(
                _docker_command(name, image, tenant_key),
                stdin=source,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            assert proc.stdout is not None
            data = bytearray()
            deadline = time.monotonic() + JOB_TIMEOUT
            with selectors.DefaultSelector() as sel:
                sel.register(proc.stdout, selectors.EVENT_READ)
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not sel.select(remaining):
                        raise HTTPException(504, "Isolated job timed out.")
                    chunk = os.read(proc.stdout.fileno(), 65536)
                    if not chunk:
                        break
                    data.extend(chunk)
                    if len(data) > MAX_RUNNER_RESPONSE:
                        raise HTTPException(502, "Isolated job output exceeded its limit.")
            if proc.wait(timeout=max(0.1, deadline - time.monotonic())) != 0:
                raise HTTPException(502, "Isolated job failed.")
            return bytes(data)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise HTTPException(503, "Isolated execution unavailable.") from exc
    finally:
        if proc is not None:
            if proc.poll() is None:
                proc.kill()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
            if proc.stdout is not None:
                proc.stdout.close()
            # Remove even when the Docker client exits before its container.
            try:
                subprocess.run(
                    [_container_bin(), "rm", "-f", name],
                    stdin=subprocess.DEVNULL,
                    timeout=10,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except (OSError, subprocess.TimeoutExpired):
                pass
        _slots.release()


def _execute(job: RunnerRequest, image: str, tenant_key: str = "org_default:ws_default") -> bytes:
    """Compare independent container observations outside submitted-code jobs."""
    if job.operation != "parity" or job.runtime not in {"python", "node"}:
        return _execute_container(job, image, tenant_key)
    from app.services.modernizer import ParityCheckResult
    def observed(source, context):
        siblings = dict(context or {})
        siblings[job.file_path] = source
        isolated = job.model_copy(update={"operation": "observe", "legacy_code": source, "modernized_code": source,
                                          "repo_files": siblings})
        return ParityCheckResult.model_validate_json(_execute_container(isolated, image, tenant_key))
    baseline = observed(job.legacy_code, job.baseline_repo_files if job.baseline_repo_files is not None else job.repo_files)
    candidate = observed(job.modernized_code, job.repo_files)
    suite = ParityCheckResult.model_validate_json(_execute_container(job, image, tenant_key))
    match = baseline.baseline_stdout == candidate.modernized_stdout
    complete = not any("...[truncated" in out for out in (baseline.baseline_stdout, candidate.modernized_stdout))
    verified = complete and match and baseline.baseline_exit_code == 0 and candidate.modernized_exit_code == 0 and baseline.stdout_exact_match and candidate.stdout_exact_match and suite.parity_verified
    result = suite.model_copy(update={
        "baseline_exit_code": baseline.baseline_exit_code,
        "modernized_exit_code": candidate.modernized_exit_code,
        "baseline_stdout": baseline.baseline_stdout,
        "modernized_stdout": candidate.modernized_stdout,
        "stdout_exact_match": match,
        "parity_verified": verified,
        "test_output": suite.test_output if verified else "Independent execution evidence failed. " + suite.test_output,
    })
    return result.model_dump_json().encode()


@app.post("/v1/execute")
async def execute(
    request: Request,
    authorization: str | None = Header(default=None),
    x_baselinex_timestamp: str | None = Header(default=None),
    x_baselinex_signature: str | None = Header(default=None),
) -> Response:
    expected = os.getenv("BASELINEX_RUNNER_TOKEN", "").strip()
    image = os.getenv("BASELINEX_RUNNER_IMAGE", "").strip()
    if len(expected) < 32 or not image or image.startswith("-"):
        raise HTTPException(503, "Runner not configured.")
    if not authorization or not hmac.compare_digest(
        authorization.strip().encode("utf-8"),
        ("Bearer " + expected).encode("utf-8"),
    ):
        raise HTTPException(401, "Invalid runner credentials.")

    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > MAX_RUNNER_REQUEST:
            raise HTTPException(413, "Execution request too large.")
    raw_bytes = bytes(raw)

    secret = _signing_secret()
    max_skew_s = _env_int("BASELINEX_RUNNER_SIGNATURE_MAX_SKEW_S", 60)
    if secret and not verify_hmac_signature(
        secret, x_baselinex_timestamp, x_baselinex_signature, raw_bytes, max_skew_s
    ):
        raise HTTPException(401, "Invalid or expired runner request signature.")

    try:
        job = RunnerRequest.model_validate_json(raw_bytes)
    except ValidationError as exc:
        raise HTTPException(422, "Invalid execution request.") from exc

    tenant_key = _sanitize_label_value(f"{job.org_id}:{job.workspace_id}")
    sem = await limiter.acquire(tenant_key)
    # Disconnecting a caller does not stop its container. Keep its slot reserved
    # until the worker actually finishes so cancellation cannot bypass limits.
    worker = asyncio.create_task(asyncio.to_thread(_execute, job, image, tenant_key))
    def release_slot(completed: asyncio.Task) -> None:
        sem.release()
        if not completed.cancelled():
            completed.exception()  # Retrieve errors after a disconnected caller.
    worker.add_done_callback(release_slot)
    output = await asyncio.shield(worker)
    # Identify the executing gateway revision, not the public API deployment.
    payload = json.loads(output)
    if job.operation in {"parity", "observe"}:
        payload["runner_revision"] = os.getenv("BASELINEX_RUNNER_REVISION", "").strip() or None
    return signed_json_response(json.dumps(payload).encode("utf-8"))
