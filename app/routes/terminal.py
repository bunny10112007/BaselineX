import asyncio
import os
import subprocess
import sys
from collections import OrderedDict
from pathlib import Path
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core import is_cloud_mode
from app.core.safety_filter import check_command_safety

router = APIRouter(prefix="/api/terminal", tags=["terminal"])

MAX_SESSIONS = 100
_session_cwds: OrderedDict[str, str] = OrderedDict()


def _set_session_cwd(session_id: str, cwd: str) -> None:
    if session_id in _session_cwds:
        _session_cwds.move_to_end(session_id)
    _session_cwds[session_id] = cwd
    while len(_session_cwds) > MAX_SESSIONS:
        _session_cwds.popitem(last=False)


class TerminalExecRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    session_id: str = Field(min_length=2, max_length=64)
    command: str = Field(min_length=1, max_length=1000)
    cwd: str | None = Field(default=None, max_length=400)

    @field_validator("session_id")
    @classmethod
    def _validate_session_id(cls, value: str) -> str:
        trimmed = value.strip()
        if len(trimmed) < 2:
            raise ValueError("session_id must be at least 2 non-space characters.")
        return trimmed

    @field_validator("command")
    @classmethod
    def _validate_command(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("command must not be empty.")
        return value


class TerminalExecResponse(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    command: str
    cwd: str
    stdout: str
    stderr: str
    exit_code: int
    blocked: bool = False
    filter_reason: str | None = None


def _resolve_cwd(session_id: str, requested_cwd: str | None) -> str:
    if requested_cwd and requested_cwd.strip():
        try:
            p = Path(requested_cwd.strip()).resolve()
            if p.is_dir():
                _set_session_cwd(session_id, str(p))
                return str(p)
        except (OSError, ValueError):
            pass
    if session_id in _session_cwds and Path(_session_cwds[session_id]).is_dir():
        _session_cwds.move_to_end(session_id)
        return _session_cwds[session_id]
    default_dir = os.getcwd()
    _set_session_cwd(session_id, default_dir)
    return default_dir


@router.post("/exec", response_model=TerminalExecResponse)
async def execute_terminal_command(req: TerminalExecRequest) -> TerminalExecResponse:
    if is_cloud_mode():
        raise HTTPException(
            status_code=403,
            detail="Host shell access (/api/terminal/exec) is disabled in public cloud mode (BASELINEX_CLOUD_MODE=true). Isolated parity sandboxes remain active.",
        )

    active_cwd = _resolve_cwd(req.session_id, req.cwd)

    safety = check_command_safety(req.command)
    if not safety.allowed:
        return TerminalExecResponse(
            command=req.command,
            cwd=active_cwd,
            stdout="",
            stderr=f"[BaseLineX Safety Filter] {safety.reason}",
            exit_code=403,
            blocked=True,
            filter_reason=safety.reason,
        )

    cmd_trimmed = req.command.strip()

    if cmd_trimmed.lower() == "cd":
        return TerminalExecResponse(
            command=cmd_trimmed,
            cwd=active_cwd,
            stdout=active_cwd,
            stderr="",
            exit_code=0,
        )

    if cmd_trimmed.lower().startswith("cd "):
        target_raw = cmd_trimmed[3:].strip().strip('"').strip("'")
        try:
            target = (Path(active_cwd) / target_raw).resolve()
            is_valid_dir = target.is_dir()
        except (OSError, ValueError):
            target = Path(active_cwd)
            is_valid_dir = False

        if is_valid_dir:
            _set_session_cwd(req.session_id, str(target))
            return TerminalExecResponse(
                command=cmd_trimmed,
                cwd=str(target),
                stdout="",
                stderr="",
                exit_code=0,
            )
        return TerminalExecResponse(
            command=cmd_trimmed,
            cwd=active_cwd,
            stdout="",
            stderr=f"Directory not found: {target_raw}",
            exit_code=1,
        )

    if sys.platform == "win32":
        argv = [
            "powershell.exe",
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            cmd_trimmed,
        ]
    else:
        argv = ["/bin/sh", "-c", cmd_trimmed]

    env = {
        **os.environ,
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
    }

    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=active_cwd,
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        raw_out, raw_err = await asyncio.wait_for(proc.communicate(), timeout=30.0)
        return TerminalExecResponse(
            command=cmd_trimmed,
            cwd=active_cwd,
            stdout=raw_out.decode("utf-8", errors="replace").strip(),
            stderr=raw_err.decode("utf-8", errors="replace").strip(),
            exit_code=proc.returncode or 0,
        )
    except asyncio.TimeoutError:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            try:
                await proc.wait()
            except Exception:
                pass
        return TerminalExecResponse(
            command=cmd_trimmed,
            cwd=active_cwd,
            stdout="",
            stderr="Command timed out after 30 seconds.",
            exit_code=124,
        )
    except OSError as exc:
        return TerminalExecResponse(
            command=cmd_trimmed,
            cwd=active_cwd,
            stdout="",
            stderr=f"Failed to start shell process: {exc}",
            exit_code=127,
        )
