import ast
import json
import re
from pathlib import Path, PurePosixPath
from typing import Literal
from pydantic import BaseModel, ConfigDict


class ShadowWrapperBundle(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    filename: str
    wrapper_code: str
    language: Literal["python", "javascript"]


_JS_EXPORT_FN_RE = re.compile(
    r"\b(?:export\s+(?:default\s+)?)?(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\("
)
_JS_CONST_FN_RE = re.compile(
    r"\b(?:export\s+)?const\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s+)?\("
)
_JS_IDENT_RE = re.compile(r"^[A-Za-z_$][\w$]*$")


def _sanitize_banner_text(value: str) -> str:
    """Prevent newlines or quotes from breaking out of generated Python/JS banner comments."""
    cleaned = re.sub(r"[\r\n\x00-\x1f]+", " ", value).replace('"""', "'''").strip()
    return cleaned or "module"


def _extract_python_functions(code: str) -> list[str]:
    names: list[str] = []
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return names
    for node in tree.body:
        if (
            isinstance(node, ast.FunctionDef)
            and not node.name.startswith("_")
            and node.name.isidentifier()
            and node.name not in names
        ):
            names.append(node.name)
    return names


def _extract_js_functions(code: str) -> list[str]:
    names: list[str] = []
    for pattern in (_JS_EXPORT_FN_RE, _JS_CONST_FN_RE):
        for match in pattern.finditer(code):
            fn = match.group(1)
            if fn and not fn.startswith("_") and _JS_IDENT_RE.match(fn) and fn not in names:
                names.append(fn)
    return names


def _build_python_shadow_wrapper(
    file_path: str,
    safe_stem: str,
    fn_names: list[str],
) -> str:
    banner_path = _sanitize_banner_text(file_path)
    bindings = "\n".join(
        f"        {fn!r}: shadow_proxy(getattr(legacy_mod, {fn!r}), getattr(modern_mod, {fn!r}), function_name={fn!r}, file_path={file_path!r}, audit_url=audit_url, shadow_submit=shadow_submit),"
        for fn in fn_names
    )
    return f'''"""Auto-generated BaseLineX Strangler-Fig shadow-traffic proxy for {banner_path}."""
from __future__ import annotations

import copy
import os
import functools
import json
import re
import threading
import urllib.request
from typing import Any, Callable, TypeVar

T = TypeVar("T")
_shadow_slots = threading.BoundedSemaphore(4)

DEFAULT_AUDIT_URL = "http://127.0.0.1:8000/api/audit/shadow-mismatch"
_SECRET_TELEMETRY_RE = re.compile(
    r"\\b(?:AKIA[0-9A-Z]{{16}}|AIza[0-9A-Za-z\\-_]{{20,}}|AQ\\.[A-Za-z0-9\\-_]{{20,}}|(?:github_pat|ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{{20,}}|sk[-_][A-Za-z0-9\\-_]{{16,}})\\b"
)


def _scrub_telemetry(text: str, limit: int) -> str:
    return _SECRET_TELEMETRY_RE.sub("[REDACTED_SECRET]", text)[:limit]


def _post_shadow_mismatch_async(audit_url: str, payload: dict[str, Any]) -> None:
    """Dispatch mismatch telemetry on a daemon thread without blocking production responses."""
    body = json.dumps(payload).encode("utf-8")

    def _send() -> None:
        req = urllib.request.Request(
            audit_url,
            data=body,
            headers={{"Content-Type": "application/json", **({{"X-API-Key": os.environ["BASELINEX_SHADOW_API_KEY"]}} if os.environ.get("BASELINEX_SHADOW_API_KEY") else {{}})}},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=2.0):
                pass
        except Exception:
            return

    threading.Thread(target=_send, name="baselinex-shadow-report", daemon=True).start()


def shadow_proxy(
    legacy_fn: Callable[..., T],
    modern_fn: Callable[..., T],
    *,
    function_name: str,
    file_path: str = {file_path!r},
    audit_url: str = DEFAULT_AUDIT_URL,
    shadow_submit: Callable[..., Any] | None = None,
) -> Callable[..., T]:
    """Return authoritative legacy_fn output while executing modern_fn in a non-blocking shadow path."""

    @functools.wraps(legacy_fn)
    def _wrapped(*args: Any, **kwargs: Any) -> T:
        try:
            shadow_args = copy.deepcopy(args)
            shadow_kwargs = copy.deepcopy(kwargs)
        except Exception:
            return legacy_fn(*args, **kwargs)
        authoritative_result = legacy_fn(*args, **kwargs)
        if shadow_submit is None:
            return authoritative_result

        def evaluate() -> None:
          try:
            candidate_result = shadow_submit(modern_fn, shadow_args, shadow_kwargs).result(timeout=5)
            if candidate_result != authoritative_result:
                _post_shadow_mismatch_async(
                    audit_url,
                    {{
                        "file_path": file_path,
                        "function_name": function_name,
                        "inputs_repr": _scrub_telemetry(f"args={{args!r}}, kwargs={{kwargs!r}}", 500),
                        "legacy_output": _scrub_telemetry(repr(authoritative_result), 1000),
                        "modernized_output": _scrub_telemetry(repr(candidate_result), 1000),
                        "error": "",
                    }},
                )
          except Exception as exc:
            _post_shadow_mismatch_async(
                audit_url,
                {{
                    "file_path": file_path,
                    "function_name": function_name,
                    "inputs_repr": _scrub_telemetry(f"args={{args!r}}, kwargs={{kwargs!r}}", 500),
                    "legacy_output": _scrub_telemetry(repr(authoritative_result), 1000),
                    "modernized_output": "",
                    "error": _scrub_telemetry(f"{{type(exc).__name__}}: {{exc}}", 500),
                }},
            )

        if _shadow_slots.acquire(blocking=False):
            def run_shadow():
                try:
                    evaluate()
                finally:
                    _shadow_slots.release()
            threading.Thread(target=run_shadow, daemon=True).start()
        return authoritative_result

    return _wrapped


def wire_{safe_stem}_shadow(
    legacy_mod: Any,
    modern_mod: Any,
    *,
    audit_url: str = DEFAULT_AUDIT_URL,
    shadow_submit: Callable[..., Any] | None = None,
) -> dict[str, Callable[..., Any]]:
    """Bind Strangler-Fig shadow proxies for all discovered public module functions."""
    return {{
{bindings}
    }}
'''


def _build_js_shadow_wrapper(
    file_path: str,
    safe_stem: str,
    fn_names: list[str],
) -> str:
    banner_path = _sanitize_banner_text(file_path)
    bindings = "\n".join(
        f"    {fn}: createShadowProxy(legacyMod.{fn}, modernMod.{fn}, {{ functionName: {json.dumps(fn)}, filePath: {json.dumps(file_path)}, auditUrl }}),"
        for fn in fn_names
    )
    return f'''// Auto-generated BaseLineX Strangler-Fig shadow-traffic proxy for {banner_path}
export interface ShadowMismatchEvent {{
  file_path: string;
  function_name: string;
  inputs_repr: string;
  legacy_output: string;
  modernized_output: string;
  error: string;
}}

export interface ShadowProxyOptions {{
  functionName: string;
  filePath?: string;
  auditUrl?: string;
  apiKey?: string;
  evaluateShadow?: (args: unknown[]) => Promise<unknown>;
}}

const DEFAULT_AUDIT_URL = "http://127.0.0.1:8000/api/audit/shadow-mismatch";
const SECRET_TELEMETRY_RE = /\\b(?:AKIA[0-9A-Z]{{16}}|AIza[0-9A-Za-z\\-_]{{20,}}|AQ\\.[A-Za-z0-9\\-_]{{20,}}|(?:github_pat|ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{{20,}}|sk[-_][A-Za-z0-9\\-_]{{16,}})\\b/g;

function scrubTelemetry(value: string, limit: number): string {{
  return value.replace(SECRET_TELEMETRY_RE, "[REDACTED_SECRET]").slice(0, limit);
}}

function dispatchMismatch(auditUrl: string, payload: ShadowMismatchEvent, apiKey?: string): void {{
  queueMicrotask(() => {{
    void fetch(auditUrl, {{
      method: "POST",
      headers: {{ "Content-Type": "application/json", ...(apiKey ? {{ "X-API-Key": apiKey }} : {{}}) }},
      body: JSON.stringify(payload),
      signal: typeof AbortSignal !== "undefined" && typeof AbortSignal.timeout === "function" ? AbortSignal.timeout(2000) : undefined,
    }}).catch(() => undefined);
  }});
}}

function serializeSafe(value: unknown): string {{
  try {{
    return JSON.stringify(value) ?? String(value);
  }} catch {{
    return String(value);
  }}
}}

export function createShadowProxy<TArgs extends unknown[], TResult>(
  legacyFn: (...args: TArgs) => TResult,
  modernFn: (...args: TArgs) => TResult,
  options: ShadowProxyOptions,
): (...args: TArgs) => TResult {{
  const filePath = options.filePath ?? {json.dumps(file_path)};
  const auditUrl = options.auditUrl ?? DEFAULT_AUDIT_URL;

  return (...args: TArgs): TResult => {{
    let snapshot: unknown[];
    try {{ snapshot = structuredClone(args); }} catch {{ return legacyFn(...args); }}
    const authoritative = legacyFn(...args);
    if (!options.evaluateShadow) return authoritative;
    void (async () => {{
    try {{
      const candidate = await options.evaluateShadow!(snapshot);
      const legacyJson = serializeSafe(authoritative);
      const modernJson = serializeSafe(candidate);
      if (legacyJson !== modernJson) {{
        dispatchMismatch(auditUrl, {{
          file_path: filePath,
          function_name: options.functionName,
          inputs_repr: scrubTelemetry(serializeSafe(args), 500),
          legacy_output: scrubTelemetry(legacyJson, 1000),
          modernized_output: scrubTelemetry(modernJson, 1000),
          error: "",
        }}, options.apiKey);
      }}
    }} catch (err) {{
      const errText = err instanceof Error ? `${{err.name}}: ${{err.message}}` : String(err);
      dispatchMismatch(auditUrl, {{
        file_path: filePath,
        function_name: options.functionName,
        inputs_repr: scrubTelemetry(serializeSafe(args), 500),
        legacy_output: scrubTelemetry(serializeSafe(authoritative), 1000),
        modernized_output: "",
        error: scrubTelemetry(errText, 500),
      }}, options.apiKey);
    }}
    }})();
    return authoritative;
  }};
}}

export function createShadowExpressMiddleware(
  legacyHandler: (req: unknown, res: unknown, next?: unknown) => unknown,
  modernHandler: (req: unknown, res: unknown, next?: unknown) => unknown,
  options: Omit<ShadowProxyOptions, "functionName"> & {{ functionName?: string }} = {{}},
) {{
  return createShadowProxy(legacyHandler, modernHandler, {{
    functionName: options.functionName ?? "expressMiddleware",
    filePath: options.filePath ?? {json.dumps(file_path)},
    auditUrl: options.auditUrl,
  }});
}}

export function wire{safe_stem.title().replace("_", "")}Shadow(
  legacyMod: Record<string, (...args: never[]) => unknown>,
  modernMod: Record<string, (...args: never[]) => unknown>,
  auditUrl = DEFAULT_AUDIT_URL,
): Record<string, (...args: never[]) => unknown> {{
  return {{
{bindings}
  }};
}}
'''


def generate_shadow_wrapper(
    file_path: str,
    legacy_code: str,
    modernized_code: str,
    is_js: bool,
) -> ShadowWrapperBundle:
    """Generate a Strangler-Fig shadow-traffic proxy module returning authoritative legacy output."""
    normalized = file_path.strip().replace("\\", "/") or "module.py"
    raw_stem = PurePosixPath(normalized).stem
    safe_stem = re.sub(r"[^A-Za-z0-9_]+", "_", raw_stem).strip("_") or "module"

    if is_js:
        fn_names = _extract_js_functions(modernized_code) or _extract_js_functions(legacy_code) or ["handler"]
        return ShadowWrapperBundle(
            filename=f"shadow_{safe_stem}.mts",
            wrapper_code=_build_js_shadow_wrapper(normalized, safe_stem, fn_names),
            language="javascript",
        )

    fn_names = _extract_python_functions(modernized_code) or _extract_python_functions(legacy_code) or ["handler"]
    return ShadowWrapperBundle(
        filename=f"shadow_{safe_stem}.py",
        wrapper_code=_build_python_shadow_wrapper(normalized, safe_stem, fn_names),
        language="python",
    )
