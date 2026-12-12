import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field

from app.services.security_gate import (
    build_safe_sandbox_env,
    redact_secrets,
    scrub_text_of_secrets,
)

MAX_TRACE_EVENTS = 200
TRACE_TIMEOUT_SECONDS = 10.0
MAX_TRACE_TIMEOUT_SECONDS = 20.0
MAX_TRACE_OUT_BYTES = 524_288


class TraceEvent(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    line_no: int = Field(ge=1)
    function_name: str
    event_type: Literal["call", "line", "return", "exception"]
    locals_snapshot: dict[str, str] = Field(default_factory=dict)


class TraceDivergence(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    step_index: int = Field(ge=0)
    function_name: str
    baseline_line: int = Field(ge=0)
    modernized_line: int = Field(ge=0)
    baseline_locals: dict[str, str] = Field(default_factory=dict)
    modernized_locals: dict[str, str] = Field(default_factory=dict)
    reason: str


class ExecutionTraceSummary(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    baseline_events: list[TraceEvent] = Field(default_factory=list)
    modernized_events: list[TraceEvent] = Field(default_factory=list)
    first_divergence: TraceDivergence | None = None
    attempt_1_divergence: TraceDivergence | None = None
    truncated: bool = False


_TRACE_WRAPPER_SCRIPT = """import contextlib
import json
import os
import runpy
import sys
from pathlib import Path

target = sys.argv[1]
out_path = Path(sys.argv[2])
limit = int(sys.argv[3])
target_norm = os.path.normcase(str(Path(target).resolve()))

events = []
truncated = False

def _snapshot_locals(frame_locals, event, arg):
    snap = {}
    count = 0
    for k, v in frame_locals.items():
        if k.startswith("__") or callable(v) or type(v).__name__ == "module":
            continue
        try:
            snap[str(k)] = repr(v)[:80]
        except Exception:
            snap[str(k)] = "<unrepr>"
        count += 1
        if count >= 6:
            break
    if event == "return":
        try:
            snap["__return__"] = repr(arg)[:80]
        except Exception:
            snap["__return__"] = "<unrepr>"
    elif event == "exception" and isinstance(arg, tuple) and arg:
        exc_type = getattr(arg[0], "__name__", "Exception")
        snap["__exception__"] = exc_type
    return snap

def _tracer(frame, event, arg):
    global truncated
    if event not in {"call", "line", "return", "exception"}:
        return _tracer
    raw_filename = str(frame.f_code.co_filename or "")
    if "<frozen" in raw_filename:
        return _tracer
    try:
        frame_file = os.path.normcase(str(Path(raw_filename).resolve()))
    except OSError:
        return _tracer
    if frame_file != target_norm:
        return _tracer
    fn_name = str(frame.f_code.co_name or "<module>")
    # Skip Python class-definition, PEP 649 __annotate__, and comprehension/genexpr frames
    if fn_name != "<module>" and (
        fn_name in {"<genexpr>", "<listcomp>", "<dictcomp>", "<setcomp>", "__annotate__"}
        or ("__module__" in frame.f_locals and "__qualname__" in frame.f_locals)
    ):
        return _tracer
    if len(events) >= limit:
        truncated = True
        sys.settrace(None)
        return None
    events.append(
        {
            "line_no": max(1, int(frame.f_lineno)),
            "function_name": fn_name,
            "event_type": event,
            "locals_snapshot": _snapshot_locals(frame.f_locals, event, arg),
        }
    )
    return _tracer

sys.argv = [target]
sys.settrace(_tracer)
try:
    with open(os.devnull, "w", encoding="utf-8") as sink:
        with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
            runpy.run_path(target, run_name="__main__")
except BaseException:
    pass
finally:
    sys.settrace(None)
    out_path.write_text(
        json.dumps({"events": events[:limit], "truncated": truncated}),
        encoding="utf-8",
    )
"""


def _safe_rel_dest(root: Path, rel_path: str) -> Path | None:
    raw = (rel_path or "").strip()
    if not raw or "\x00" in raw or raw.startswith(("/", "\\")):
        return None
    if PureWindowsPath(raw).drive or (len(raw) >= 2 and raw[1] == ":"):
        return None
    norm = raw.replace("\\", "/")
    if any(part == ".." for part in PurePosixPath(norm).parts):
        return None
    root_res = root.resolve()
    dest = (root_res / norm).resolve()
    if dest != root_res and root_res not in dest.parents:
        return None
    return dest


def _run_trace_subprocess(
    wrapper_file: Path,
    target_file: Path,
    out_file: Path,
    *,
    cwd: str,
    env: dict[str, str],
    timeout: float = TRACE_TIMEOUT_SECONDS,
) -> tuple[list[TraceEvent], bool]:
    safe_timeout = max(1.0, min(float(timeout), MAX_TRACE_TIMEOUT_SECONDS))
    try:
        proc = subprocess.run(
            [sys.executable, str(wrapper_file), str(target_file), str(out_file), str(MAX_TRACE_EVENTS)],
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=safe_timeout,
            shell=False,
        )
        if (
            proc.returncode != 0
            or not out_file.is_file()
            or out_file.stat().st_size > MAX_TRACE_OUT_BYTES
        ):
            return [], False
        raw = json.loads(out_file.read_text(encoding="utf-8"))
        events = [TraceEvent.model_validate(item) for item in raw.get("events", [])[:MAX_TRACE_EVENTS]]
        truncated = bool(raw.get("truncated", False))
        return events, truncated
    except (subprocess.TimeoutExpired, OSError, ValueError):
        return [], False


def compute_first_divergence(
    baseline_events: list[TraceEvent],
    modernized_events: list[TraceEvent],
    *,
    parity_verified: bool = False,
) -> TraceDivergence | None:
    """Identify the first execution return/local divergence between baseline and modernized runs."""
    base_exc = [e for e in baseline_events if e.event_type == "exception"]
    mod_exc = [e for e in modernized_events if e.event_type == "exception"]
    if bool(base_exc) != bool(mod_exc):
        ev = mod_exc[0] if mod_exc else base_exc[0]
        base_exc_name = base_exc[0].locals_snapshot.get("__exception__", "none") if base_exc else "none"
        mod_exc_name = mod_exc[0].locals_snapshot.get("__exception__", "none") if mod_exc else "none"
        return TraceDivergence(
            step_index=0,
            function_name=ev.function_name,
            baseline_line=base_exc[0].line_no if base_exc else 0,
            modernized_line=mod_exc[0].line_no if mod_exc else 0,
            baseline_locals=base_exc[0].locals_snapshot if base_exc else {},
            modernized_locals=mod_exc[0].locals_snapshot if mod_exc else {},
            reason=(
                f"Unhandled exception diverged in {ev.function_name}: "
                f"baseline={base_exc_name} vs modernized={mod_exc_name}"
            ),
        )

    base_returns = [
        ev
        for ev in baseline_events
        if ev.event_type == "return" and ev.function_name != "<module>"
    ]
    mod_returns = [
        ev
        for ev in modernized_events
        if ev.event_type == "return" and ev.function_name != "<module>"
    ]
    shared_fn_names = {ev.function_name for ev in base_returns} & {
        ev.function_name for ev in mod_returns
    }
    base_shared = [ev for ev in base_returns if ev.function_name in shared_fn_names]
    mod_shared = [ev for ev in mod_returns if ev.function_name in shared_fn_names]

    for step_idx, (b_ev, m_ev) in enumerate(zip(base_shared, mod_shared)):
        if b_ev.function_name != m_ev.function_name:
            if not parity_verified:
                return TraceDivergence(
                    step_index=step_idx,
                    function_name=b_ev.function_name,
                    baseline_line=b_ev.line_no,
                    modernized_line=m_ev.line_no,
                    baseline_locals=b_ev.locals_snapshot,
                    modernized_locals=m_ev.locals_snapshot,
                    reason=(
                        f"Function return order diverged at step {step_idx}: "
                        f"baseline={b_ev.function_name} vs modernized={m_ev.function_name}"
                    ),
                )
            continue
        b_ret = b_ev.locals_snapshot.get("__return__")
        m_ret = m_ev.locals_snapshot.get("__return__")
        if b_ret != m_ret:
            return TraceDivergence(
                step_index=step_idx,
                function_name=b_ev.function_name,
                baseline_line=b_ev.line_no,
                modernized_line=m_ev.line_no,
                baseline_locals=b_ev.locals_snapshot,
                modernized_locals=m_ev.locals_snapshot,
                reason=f"Return value diverged in {b_ev.function_name}: baseline {b_ret} vs modernized {m_ret}",
            )
        shared_keys = (set(b_ev.locals_snapshot) & set(m_ev.locals_snapshot)) - {"__return__"}
        for key in sorted(shared_keys):
            if b_ev.locals_snapshot[key] != m_ev.locals_snapshot[key] and not parity_verified:
                return TraceDivergence(
                    step_index=step_idx,
                    function_name=b_ev.function_name,
                    baseline_line=b_ev.line_no,
                    modernized_line=m_ev.line_no,
                    baseline_locals=b_ev.locals_snapshot,
                    modernized_locals=m_ev.locals_snapshot,
                    reason=(
                        f"Local `{key}` diverged in {b_ev.function_name}: "
                        f"baseline {b_ev.locals_snapshot[key]} vs modernized {m_ev.locals_snapshot[key]}"
                    ),
                )

    if not parity_verified and len(base_shared) != len(mod_shared):
        last_b = base_shared[-1] if base_shared else None
        last_m = mod_shared[-1] if mod_shared else None
        return TraceDivergence(
            step_index=min(len(base_shared), len(mod_shared)),
            function_name=(last_b or last_m).function_name if (last_b or last_m) else "<module>",
            baseline_line=last_b.line_no if last_b else 0,
            modernized_line=last_m.line_no if last_m else 0,
            baseline_locals=last_b.locals_snapshot if last_b else {},
            modernized_locals=last_m.locals_snapshot if last_m else {},
            reason=(
                f"Call trace count diverged: baseline={len(base_shared)} returns vs "
                f"modernized={len(mod_shared)} returns"
            ),
        )

    if not parity_verified and (baseline_events or modernized_events):
        b_last = baseline_events[-1] if baseline_events else None
        m_last = modernized_events[-1] if modernized_events else None
        return TraceDivergence(
            step_index=0,
            function_name=(b_last or m_last).function_name if (b_last or m_last) else "<module>",
            baseline_line=b_last.line_no if b_last else 0,
            modernized_line=m_last.line_no if m_last else 0,
            baseline_locals=b_last.locals_snapshot if b_last else {},
            modernized_locals=m_last.locals_snapshot if m_last else {},
            reason="Module output diverged at top-level execution.",
        )

    return None


def capture_python_execution_trace_sync(
    legacy_code: str,
    modernized_code: str,
    *,
    env: dict[str, str],
    parity_verified: bool = False,
    file_path: str = "module.py",
    repo_files: dict[str, str] | None = None,
    timeout: float = TRACE_TIMEOUT_SECONDS,
) -> ExecutionTraceSummary:
    """Execute legacy and modernized Python modules under sys.settrace inside an allowlisted sandbox."""
    temp_secret_map: dict[str, str] = {}
    try:
        _, temp_secret_map, _ = redact_secrets(
            f"{legacy_code}\n{modernized_code}", file_path=file_path
        )
        with tempfile.TemporaryDirectory(prefix="baselinex_trace_") as tmp:
            root = Path(tmp).resolve()
            if repo_files:
                for rel_path, sibling_source in repo_files.items():
                    dest = _safe_rel_dest(root, rel_path)
                    if dest is None or dest == root:
                        continue
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_text(sibling_source, encoding="utf-8")

            py_paths = [str(root)]
            target_dest = _safe_rel_dest(root, file_path)
            if target_dest is not None and target_dest.parent != root:
                py_paths.append(str(target_dest.parent))
            trace_env = build_safe_sandbox_env(
                base_env=env,
                extra={
                    "PYTHONUTF8": "1",
                    "PYTHONIOENCODING": "utf-8",
                    "PYTHONPATH": os.pathsep.join(py_paths),
                },
            )

            wrapper_file = root / "_bx_trace_py.py"
            legacy_file = root / "legacy_mod.py"
            modern_file = root / "modern_mod.py"
            base_out = root / "_bx_base_trace.json"
            mod_out = root / "_bx_mod_trace.json"

            wrapper_file.write_text(_TRACE_WRAPPER_SCRIPT, encoding="utf-8")
            legacy_file.write_text(legacy_code, encoding="utf-8")
            modern_file.write_text(modernized_code, encoding="utf-8")

            base_events, base_trunc = _run_trace_subprocess(
                wrapper_file, legacy_file, base_out, cwd=str(root), env=trace_env, timeout=timeout
            )
            mod_events, mod_trunc = _run_trace_subprocess(
                wrapper_file, modern_file, mod_out, cwd=str(root), env=trace_env, timeout=timeout
            )

        def _scrub_snap(snap: dict[str, str]) -> dict[str, str]:
            return {
                k: scrub_text_of_secrets(v, temp_secret_map, file_path)
                for k, v in snap.items()
            }

        clean_base_events = [
            ev.model_copy(update={"locals_snapshot": _scrub_snap(ev.locals_snapshot)})
            for ev in base_events
        ]
        clean_mod_events = [
            ev.model_copy(update={"locals_snapshot": _scrub_snap(ev.locals_snapshot)})
            for ev in mod_events
        ]
        divergence = compute_first_divergence(
            clean_base_events, clean_mod_events, parity_verified=parity_verified
        )
        if divergence is not None:
            divergence = divergence.model_copy(
                update={
                    "baseline_locals": _scrub_snap(divergence.baseline_locals),
                    "modernized_locals": _scrub_snap(divergence.modernized_locals),
                    "reason": scrub_text_of_secrets(divergence.reason, temp_secret_map, file_path),
                }
            )
        return ExecutionTraceSummary(
            baseline_events=clean_base_events,
            modernized_events=clean_mod_events,
            first_divergence=divergence,
            truncated=base_trunc or mod_trunc,
        )
    finally:
        temp_secret_map.clear()
