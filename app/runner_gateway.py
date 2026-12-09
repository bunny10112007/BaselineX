"""Dedicated Linux runner gateway. Never deploy beside the public API or its secrets.

Requires a dedicated Docker host with the gVisor runsc runtime registered.
The gateway is trusted; the job container receives no gateway credentials or mounts.
"""
from __future__ import annotations

import asyncio
import hmac
import os
import selectors
import subprocess
import tempfile
import threading
import time
import uuid

from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import ValidationError

from app.services.runner_client import MAX_RUNNER_REQUEST, MAX_RUNNER_RESPONSE, RunnerRequest

app = FastAPI(title="BaseLineX isolated runner", docs_url=None, redoc_url=None, openapi_url=None)
_slots = threading.BoundedSemaphore(2)
JOB_TIMEOUT = 150.0


def _docker_command(name: str, image: str) -> list[str]:
    return [
        "docker", "run", "--rm", "--name", name, "--pull=never",
        "--runtime=runsc", "--network=none", "--read-only",
        "--cap-drop=ALL", "--security-opt=no-new-privileges",
        "--memory=768m", "--memory-swap=768m", "--cpus=1", "--pids-limit=96",
        "--ulimit", "nofile=256:256", "--ulimit", "fsize=16777216:16777216",
        "--tmpfs", "/tmp:rw,nosuid,nodev,size=128m,mode=1777",
        "--user=10001:10001", "--log-driver=none", "-i",
        image, "python", "-m", "app.services.runner_entrypoint",
    ]


def _execute(job: RunnerRequest, image: str) -> bytes:
    if not _slots.acquire(blocking=False):
        raise HTTPException(429, "Runner capacity exhausted.")
    name = "baselinex-job-" + uuid.uuid4().hex
    proc = None
    try:
        with tempfile.TemporaryFile() as source:
            source.write(job.model_dump_json().encode("utf-8"))
            source.seek(0)
            proc = subprocess.Popen(_docker_command(name, image), stdin=source,
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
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
                subprocess.run(["docker", "rm", "-f", name], timeout=10,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except (OSError, subprocess.TimeoutExpired):
                pass
        _slots.release()


@app.post("/v1/execute")
async def execute(request: Request) -> Response:
    expected = os.getenv("BASELINEX_RUNNER_TOKEN", "").strip()
    image = os.getenv("BASELINEX_RUNNER_IMAGE", "").strip()
    if len(expected) < 32 or not image or image.startswith("-"):
        raise HTTPException(503, "Runner not configured.")
    if not hmac.compare_digest(request.headers.get("Authorization", "").encode(),
                               ("Bearer " + expected).encode()):
        raise HTTPException(401, "Invalid runner credentials.")
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > MAX_RUNNER_REQUEST:
            raise HTTPException(413, "Execution request too large.")
    try:
        job = RunnerRequest.model_validate_json(raw)
    except ValidationError as exc:
        raise HTTPException(422, "Invalid execution request.") from exc
    output = await asyncio.to_thread(_execute, job, image)
    return Response(content=output, media_type="application/json")
