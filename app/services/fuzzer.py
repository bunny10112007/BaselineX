import ast
import os
import json
import random
import subprocess
import sys
import shutil
import tempfile
from pathlib import Path
from pydantic import BaseModel, ConfigDict, Field

from app.services.security_gate import (
    build_safe_sandbox_env,
    redact_secrets,
    scrub_text_of_secrets,
    truncate_output,
)

MAX_FUZZ_MISMATCHES = 5
DEFAULT_CASES_PER_FUNCTION = 50
FUZZ_TIMEOUT_SECONDS = 15.0
MAX_FUZZ_TIMEOUT_SECONDS = 30.0
MAX_FUZZ_OUT_BYTES = 1_048_576
MAX_FUZZ_FIELD_CHARS = 512

_UNSAFE_IO_CALLS = {
    "open",
    "input",
    "eval",
    "exec",
    "compile",
    "exit",
    "quit",
    "__import__",
}
_UNSAFE_IO_ROOTS = {
    "os",
    "sys",
    "subprocess",
    "socket",
    "shutil",
    "urllib",
    "requests",
    "httpx",
    "sqlite3",
    "pathlib",
}


class FuzzMismatch(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    function_name: str
    inputs_repr: str
    legacy_output: str
    modernized_output: str


class FuzzSummary(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    worker_failed: bool = False
    fuzz_cases_run: int = Field(ge=0)
    fuzz_cases_passed: int = Field(ge=0)
    fuzz_mismatches: list[FuzzMismatch] = Field(default_factory=list)


_FUZZ_RUNNER_SCRIPT = r"""import asyncio
import contextlib
import copy
import importlib.util
import inspect
import json
import math
import os
import sys
from pathlib import Path

source_path, vectors_path, output_path = map(Path, sys.argv[1:4])

def encode(value):
    if value is None: return ["none"]
    if type(value) is bool: return ["bool", value]
    if type(value) is int: return ["number", value]
    if type(value) is float: return ["number", value] if math.isfinite(value) else ["float", repr(value)]
    if type(value) is str: return ["str", value]
    if type(value) in (list, tuple): return [type(value).__name__, [encode(x) for x in value]]
    if type(value) is dict:
        pairs = [[encode(k), encode(v)] for k, v in value.items()]
        return ["dict", sorted(pairs, key=lambda pair: json.dumps(pair[0], sort_keys=True))]
    raise TypeError("Unsupported observation type")

spec = importlib.util.spec_from_file_location("observed_mod", source_path)
module = importlib.util.module_from_spec(spec)
sys.modules["observed_mod"] = module
results = []
with open(os.devnull, "w") as sink, contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
    spec.loader.exec_module(module)
    for name, cases in json.loads(vectors_path.read_text()).items():
        fn = getattr(module, name, None)
        for args in cases:
            if not callable(fn):
                results.append({"kind": "missing", "value": None})
                continue
            try:
                value = fn(*copy.deepcopy(args))
                if inspect.isawaitable(value): value = asyncio.run(value)
            except Exception as exc:
                results.append({"kind": "exception", "value": type(exc).__module__ + "." + type(exc).__qualname__})
            else:
                results.append({"kind": "value", "value": encode(value)})
output_path.write_text(json.dumps(results), encoding="utf-8")
"""


def _is_pure_function(fn_node: ast.FunctionDef) -> bool:
    for node in ast.walk(fn_node):
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in _UNSAFE_IO_CALLS:
                return False
            if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
                if node.func.value.id in _UNSAFE_IO_ROOTS:
                    return False
    return True


def _infer_param_usage(fn_node: ast.FunctionDef, param_name: str) -> set[str]:
    hints: set[str] = set()
    for node in ast.walk(fn_node):
        if isinstance(node, ast.BinOp) and (
            isinstance(node.left, ast.Name) and node.left.id == param_name
            or isinstance(node.right, ast.Name) and node.right.id == param_name
        ):
            if isinstance(node.op, (ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod)):
                hints.add("num")
        elif isinstance(node, ast.Compare):
            names = [
                c.id
                for c in [node.left, *node.comparators]
                if isinstance(c, ast.Name)
            ]
            if param_name in names and any(
                isinstance(op, (ast.Lt, ast.LtE, ast.Gt, ast.GtE)) for op in node.ops
            ):
                hints.add("num")
        elif isinstance(node, ast.Call):
            if (
                isinstance(node.func, ast.Name)
                and node.func.id in {"sum", "len"}
                and node.args
                and isinstance(node.args[0], ast.Name)
                and node.args[0].id == param_name
            ):
                if node.func.id == "sum":
                    hints.add("list_num")
                else:
                    hints.add("seq")
            elif isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
                if node.func.value.id == param_name and node.func.attr in {
                    "strip",
                    "split",
                    "lower",
                    "upper",
                    "startswith",
                    "endswith",
                    "replace",
                }:
                    hints.add("str")
    return hints


def _candidate_pool_for_param(
    param_name: str,
    annotation_str: str,
    has_default: bool,
    default_val: object,
    usage_hints: set[str],
) -> list[object]:
    name = param_name.lower()
    ann = annotation_str.lower()

    include_none = "optional" in ann or "none" in ann or (has_default and default_val is None)

    if (
        (has_default and isinstance(default_val, (list, tuple)))
        or "list" in ann
        or "sequence" in ann
        or "list_num" in usage_hints
        or name in {"items", "deductions", "values", "records", "nums", "scores", "brackets"}
    ):
        pool: list[object] = [[], [0], [1, -1], [50000, 12000], [10**6]]
    elif (has_default and isinstance(default_val, bool)) or "bool" in ann or name.startswith(
        ("is_", "has_", "use_", "allow_", "flag")
    ):
        pool = [False, True]
    elif "float" in ann or (has_default and isinstance(default_val, float)) or name in {
        "rate",
        "pct",
        "ratio",
        "discount",
        "fee",
        "price",
        "tax",
        "weight",
        "factor",
    }:
        pool = [0.0, 0.005, -1.0, 1.0, 100.0, 1e6, -1e6, 0, -1, 1]
    elif "int" in ann or (has_default and isinstance(default_val, int)):
        pool = [0, -1, 1, 10**6, -10**6, 250000, 500000, 1000000]
    elif "str" in ann or (has_default and isinstance(default_val, str)) or any(
        tok in name for tok in ("id", "name", "str", "text", "msg", "label", "code", "key", "emp")
    ) or "str" in usage_hints:
        pool = ["", "   ", "café", "0", "EMP-101", "sample"]
    elif "num" in usage_hints or any(
        tok in name for tok in ("amount", "gross", "salary", "count", "qty", "num", "total", "limit", "age", "year", "pct")
    ) or name in {"x", "y", "a", "b", "n", "k"}:
        pool = [0, -1, 1, 10**6, -10**6, 0.0, 0.005, 42, -42]
    else:
        pool = [0, -1, 1, 10**6, -10**6, 0.0, 0.005, "", "   ", "café", [], [0], None]

    if include_none and None not in pool:
        pool = [*pool, None]
    return pool


def build_fuzz_vectors(
    legacy_code: str,
    *,
    seed: int = 42,
    cases_per_function: int = DEFAULT_CASES_PER_FUNCTION,
) -> dict[str, list[list[object]]]:
    """Inspect top-level pure Python functions and build deterministic boundary test vectors."""
    try:
        tree = ast.parse(legacy_code)
    except SyntaxError:
        return {}

    rng = random.Random(seed)
    vectors_by_fn: dict[str, list[list[object]]] = {}

    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) or node.name.startswith("_"):
            continue
        if node.args.vararg is not None or node.args.kwarg is not None:
            continue
        if any(d is None for d in node.args.kw_defaults):
            continue
        if not _is_pure_function(node):
            continue

        pos_args = list(node.args.posonlyargs) + list(node.args.args)
        num_pos = len(pos_args)
        defaults = node.args.defaults
        first_default_idx = num_pos - len(defaults)

        pools: list[list[object]] = []
        for idx, arg in enumerate(pos_args):
            ann_str = ast.unparse(arg.annotation) if arg.annotation is not None else ""
            has_default = idx >= first_default_idx
            default_val: object = None
            if has_default:
                try:
                    default_val = ast.literal_eval(defaults[idx - first_default_idx])
                except (ValueError, TypeError):
                    has_default = False
            hints = _infer_param_usage(node, arg.arg)
            pools.append(_candidate_pool_for_param(arg.arg, ann_str, has_default, default_val, hints))

        cases: list[list[object]] = []
        if num_pos == 0:
            cases = [[] for _ in range(cases_per_function)]
        else:
            max_pool = max(len(p) for p in pools)
            for i in range(min(max_pool, cases_per_function)):
                cases.append([pool[i % len(pool)] for pool in pools])
            # Exercise optional-argument call shapes cleanly when defaults exist
            if first_default_idx < num_pos and len(cases) < cases_per_function:
                cases.append([pools[j][0] for j in range(first_default_idx)])
            while len(cases) < cases_per_function:
                cases.append([rng.choice(pool) for pool in pools])

        vectors_by_fn[node.name] = cases[:cases_per_function]

    return vectors_by_fn


def run_python_boundary_fuzz_sync(
    sandbox_root: Path,
    legacy_file: Path,
    modern_file: Path,
    legacy_code: str,
    *,
    env: dict[str, str],
    seed: int = 42,
    cases_per_function: int = DEFAULT_CASES_PER_FUNCTION,
    timeout: float = FUZZ_TIMEOUT_SECONDS,
    baseline_repo_files: dict[str, str] | None = None,
) -> FuzzSummary:
    """Execute deterministic boundary vectors across legacy_mod and modern_mod inside an isolated sandbox."""
    vectors = build_fuzz_vectors(
        legacy_code, seed=seed, cases_per_function=cases_per_function
    )
    if not vectors:
        return FuzzSummary(fuzz_cases_run=0, fuzz_cases_passed=0, fuzz_mismatches=[])

    safe_timeout = max(1.0, min(float(timeout), MAX_FUZZ_TIMEOUT_SECONDS))
    safe_extra = {
        key: env[key]
        for key in ("PYTHONPATH", "PYTHONUTF8", "PYTHONIOENCODING")
        if env.get(key)
    }
    safe_env = build_safe_sandbox_env(base_env=env, extra=safe_extra)

    local_secret_map: dict[str, str] = {}
    try:
        _, local_secret_map, _ = redact_secrets(legacy_code, legacy_file.name)
        expected = sum(len(cases) for cases in vectors.values())
        observations = []
        # Each version sees a fresh snapshot and a separate interpreter. The
        # supervisor reads the baseline result before starting candidate code.
        for source_file, peer in ((legacy_file, modern_file), (modern_file, legacy_file)):
            with tempfile.TemporaryDirectory(prefix="baselinex_observation_") as temporary:
                root = Path(temporary) / "repo"
                if source_file == legacy_file and baseline_repo_files is not None:
                    root.mkdir()
                else:
                    shutil.copytree(sandbox_root, root, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", "_baseline_snapshot"))
                (root / peer.relative_to(sandbox_root)).unlink(missing_ok=True)
                if source_file == legacy_file and baseline_repo_files is not None:
                    for relative, content in baseline_repo_files.items():
                        dest = (root / relative).resolve()
                        if not dest.is_relative_to(root.resolve()):
                            raise ValueError("Baseline path escapes snapshot")
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        dest.write_text(content, encoding="utf-8")
                target = root / source_file.relative_to(sandbox_root)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(source_file.read_text(encoding="utf-8"), encoding="utf-8")
                runner_file = root / "_bx_observe.py"
                vectors_file = root / "_bx_vectors.json"
                out_file = root / "_bx_observations.json"
                runner_file.write_text(_FUZZ_RUNNER_SCRIPT, encoding="utf-8")
                vectors_file.write_text(json.dumps(vectors), encoding="utf-8")
                run_env = {**safe_env, "PYTHONPATH": os.pathsep.join((str(root), str(target.parent), safe_env.get("PYTHONPATH", "").replace(str(sandbox_root), str(root))))}
                proc = subprocess.run([sys.executable, str(runner_file), str(target), str(vectors_file), str(out_file)],
                    cwd=str(target.parent), capture_output=True, text=True, encoding="utf-8", errors="replace",
                    env=run_env, timeout=safe_timeout, shell=False)
                if proc.returncode != 0 or not out_file.is_file() or out_file.stat().st_size > MAX_FUZZ_OUT_BYTES:
                    raise ValueError("Observation worker failed")
                data = json.loads(out_file.read_text(encoding="utf-8"))
                if not isinstance(data, list) or len(data) != expected:
                    raise ValueError("Incomplete observation evidence")
                for item in data:
                    if not isinstance(item, dict) or set(item) != {"kind", "value"} or item["kind"] not in {"value", "exception", "missing"}:
                        raise ValueError("Invalid observation evidence")
                observations.append(data)
        passed = 0
        mismatches = []
        index = 0
        for name, cases in vectors.items():
            for args in cases:
                baseline, candidate = observations[0][index], observations[1][index]
                index += 1
                if baseline == candidate and baseline["kind"] != "missing":
                    passed += 1
                elif len(mismatches) < MAX_FUZZ_MISMATCHES:
                    mismatches.append(FuzzMismatch(function_name=name, inputs_repr=repr(args),
                        legacy_output=json.dumps(baseline, ensure_ascii=False), modernized_output=json.dumps(candidate, ensure_ascii=False)))
        summary = FuzzSummary(worker_failed=any(item["kind"] == "missing" for side in observations for item in side), fuzz_cases_run=expected, fuzz_cases_passed=passed, fuzz_mismatches=mismatches)
        if not summary.fuzz_mismatches:
            return summary
        clean_mismatches = [
            FuzzMismatch(
                function_name=m.function_name,
                inputs_repr=truncate_output(
                    scrub_text_of_secrets(m.inputs_repr, local_secret_map, legacy_file.name),
                    MAX_FUZZ_FIELD_CHARS,
                ),
                legacy_output=truncate_output(
                    scrub_text_of_secrets(m.legacy_output, local_secret_map, legacy_file.name),
                    MAX_FUZZ_FIELD_CHARS,
                ),
                modernized_output=truncate_output(
                    scrub_text_of_secrets(m.modernized_output, local_secret_map, legacy_file.name),
                    MAX_FUZZ_FIELD_CHARS,
                ),
            )
            for m in summary.fuzz_mismatches[:MAX_FUZZ_MISMATCHES]
        ]
        return summary.model_copy(update={"fuzz_mismatches": clean_mismatches})
    except (subprocess.TimeoutExpired, OSError, ValueError):
        return FuzzSummary(worker_failed=True, fuzz_cases_run=0, fuzz_cases_passed=0, fuzz_mismatches=[])
    finally:
        local_secret_map.clear()
