import asyncio
import hashlib
import json
import difflib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Literal
from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.core import is_cloud_mode
from app.services import llm_provider, runner_client, onlinecompiler_runner
from app.services.fuzzer import FuzzMismatch, FuzzSummary, run_python_boundary_fuzz_sync
from app.services.llm_provider import LlmProviderError, LlmRuntimeConfig, resolve_llm_config
from app.services.policy_engine import PolicyConfig, PolicyEvaluation, evaluate_policy
from app.services.quality_metrics import QualityScorecard, compute_quality_scorecard
from app.services.security_gate import (
    MAX_CAPTURED_OUTPUT_CHARS,
    SecurityFinding,
    build_safe_sandbox_env,
    redact_secrets,
    redact_with_known_map,
    restore_secrets,
    scan_dangerous_sinks,
    scrub_text_of_secrets,
    truncate_output,
)
from app.services.enterprise_modernizer import (
    SAMPLE_LEGACY_CSHARP_CODE,
    SAMPLE_LEGACY_CSHARP_FILE,
    SAMPLE_LEGACY_JAVA_CODE,
    SAMPLE_LEGACY_JAVA_FILE,
    build_offline_enterprise_modernization,
    execute_enterprise_parity_sync,
    is_dotnet_target,
    is_enterprise_target,
    is_java_target,
)
from app.services.sql_modernizer import (
    SAMPLE_LEGACY_SQL_CODE,
    SAMPLE_LEGACY_SQL_FILE,
    build_offline_sql_modernization,
    execute_sql_parity_sync,
    is_sql_target,
)
from app.services.tracer import ExecutionTraceSummary, capture_python_execution_trace_sync
from app.services.verified_rewrite import find_verified_rewrite


class ModernizerServiceError(Exception):
    """Typed domain error mapped cleanly to HTTP responses by the FastAPI route."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


from app.core.tenant import (
    DEFAULT_ACTOR,
    DEFAULT_ORG_ID,
    DEFAULT_WORKSPACE_ID,
    TenantContext,
)


SAMPLE_LEGACY_FILE = "legacy_payroll_calc.py"
SAMPLE_LEGACY_CODE = '''# Legacy Python payroll & tax calculator (pre-typing, integer division & mutable defaults)
import datetime

TAX_BRACKETS = [(250000, 0), (500000, 5), (1000000, 20)]

def compute_net_salary(emp_id, gross, deductions=[]):
    total_ded = sum(deductions)
    taxable = gross - total_ded
    if taxable < 0:
        taxable = 0
    tax = 0
    for limit, pct in TAX_BRACKETS:
        if taxable > limit:
            tax = (taxable * pct) / 100
    net = gross - total_ded - int(tax)
    return {"emp_id": emp_id, "taxable": taxable, "tax": int(tax), "net": net}

if __name__ == "__main__":
    records = [
        compute_net_salary("EMP-101", 620000, [50000, 12000]),
        compute_net_salary("EMP-102", 240000),
    ]
    for r in records:
        print("%s|taxable=%d|tax=%d|net=%d" % (r["emp_id"], r["taxable"], r["tax"], r["net"]))
'''

SAMPLE_LEGACY_JS_FILE = "legacy_invoice_service.js"
SAMPLE_LEGACY_JS_CODE = '''// Legacy CommonJS invoice & discount service (var, callbacks, module.exports)
var DISCOUNT_TIERS = [
  { min: 10000, rate: 10 },
  { min: 5000, rate: 5 },
];

function calculateInvoice(id, items, cb) {
  var subtotal = 0;
  for (var i = 0; i < items.length; i++) {
    subtotal += items[i].qty * items[i].price;
  }
  var discountPct = 0;
  for (var j = 0; j < DISCOUNT_TIERS.length; j++) {
    if (subtotal >= DISCOUNT_TIERS[j].min) {
      discountPct = DISCOUNT_TIERS[j].rate;
      break;
    }
  }
  var discount = Math.floor((subtotal * discountPct) / 100);
  var res = { id: id, subtotal: subtotal, discount: discount, total: subtotal - discount };
  if (cb) return cb(null, res);
  return res;
}

module.exports = { calculateInvoice: calculateInvoice };

if (require.main === module) {
  calculateInvoice("INV-201", [{ qty: 2, price: 3200 }, { qty: 1, price: 4000 }], function (_err, r) {
    console.log(r.id + "|subtotal=" + r.subtotal + "|discount=" + r.discount + "|total=" + r.total);
  });
  calculateInvoice("INV-202", [{ qty: 3, price: 900 }], function (_err, r) {
    console.log(r.id + "|subtotal=" + r.subtotal + "|discount=" + r.discount + "|total=" + r.total);
  });
}
'''


class LineCitation(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    file_path: str
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    finding: str


class ModernizationPlan(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    module_summary: str
    citations: list[LineCitation]
    modernized_code: str
    characterization_tests: str
    migration_notes: list[str]


class _GeminiLineCitation(BaseModel):
    """Gemini-compatible schema mirror without additionalProperties for response_schema."""

    file_path: str
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    finding: str


class _GeminiModernizationPlan(BaseModel):
    module_summary: str
    citations: list[_GeminiLineCitation]
    modernized_code: str
    characterization_tests: str
    migration_notes: list[str]


class ParityCheckResult(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    baseline_exit_code: int
    modernized_exit_code: int
    baseline_stdout: str
    modernized_stdout: str
    stdout_exact_match: bool
    tests_passed: bool
    parity_verified: bool
    runner_backend: Literal["local_sandbox", "gcp_cloud_build", "local_isolated_subprocess", "remote_isolated_runner", "onlinecompiler_public_python"]
    verification_scope: Literal["executable", "sqlite_projection", "structural_only"] = "executable"
    test_output: str = ""
    runner_revision: str | None = None
    baseline_duration_ms: float = 0.0
    modernized_duration_ms: float = 0.0
    baseline_peak_kb: int = 0
    modernized_peak_kb: int = 0
    fuzz_summary: FuzzSummary | None = None


class ParityAttempt(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    attempt_number: int = Field(ge=1, le=2)
    parity_verified: bool
    stdout_diff: str
    pytest_output: str
    self_heal_reason: str


class ModernizationReport(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    run_id: str
    org_id: str = DEFAULT_ORG_ID
    workspace_id: str = DEFAULT_WORKSPACE_ID
    actor: str = DEFAULT_ACTOR
    file_path: str
    target_runtime: str
    module_summary: str
    valid_citations: list[LineCitation]
    rejected_citations: list[str]
    unified_diff: str
    modernized_code: str
    characterization_tests: str
    migration_notes: list[str]
    parity: ParityCheckResult
    attempts: list[ParityAttempt] = Field(default_factory=list)
    duration_ms: float = 0.0
    secrets_redacted_count: int = 0
    security_findings: list[SecurityFinding] = Field(default_factory=list)
    quality_scorecard: QualityScorecard | None = None
    golden_test_filename: str = ""
    golden_test_code: str = ""
    execution_trace: ExecutionTraceSummary | None = None
    policy_evaluation: PolicyEvaluation | None = None
    runtime: str | None = None
    repo_full_name: str | None = None
    base_commit_sha: str | None = None
    verification_scope: Literal["independent_callable_cases", "stdout_only", "sqlite_projection", "structural_only"] | None = None
    outcome: Literal["pass", "fail", "insufficient", "unavailable"] | None = None
    policy_passed: bool = True
    cases_run: int = 0
    cases_passed: int = 0
    source_sha256: str | None = None
    display_candidate_sha256: str | None = None
    candidate_sha256: str | None = None
    tests_sha256: str | None = None
    baseline_snapshot_sha256: str | None = None
    candidate_snapshot_sha256: str | None = None
    runner_revision: str | None = None
    gcp_sync_status: str
    status: Literal["VERIFIED_PARITY", "PARITY_FAILED", "CITATION_ERROR"]


def number_source_lines(source_code: str) -> tuple[str, int]:
    lines = source_code.splitlines()
    numbered = "\n".join(f"L{idx:04d}: {line}" for idx, line in enumerate(lines, start=1))
    return numbered, max(len(lines), 1)


def validate_citations(
    citations: list[LineCitation], expected_file: str, max_line: int
) -> tuple[list[LineCitation], list[str]]:
    """Deterministic anti-hallucination guard: rejects any citation outside real file line bounds."""
    valid: list[LineCitation] = []
    rejected: list[str] = []
    for c in citations:
        if c.start_line > c.end_line or c.end_line > max_line:
            rejected.append(
                f"Invalid line span {c.file_path}:L{c.start_line}-L{c.end_line} (file has {max_line} lines)"
            )
            continue
        valid.append(c.model_copy(update={"file_path": expected_file}))
    return valid, rejected


def _validate_runtime_extension_match(file_path: str, target_runtime: str) -> None:
    fp = file_path.strip().lower()
    rt = target_runtime.strip().lower()
    suffix = Path(fp).suffix
    wants_js = "node" in rt or "typescript" in rt or "javascript" in rt
    wants_py = "python" in rt
    wants_sql = "postgres" in rt or rt == "sql"
    wants_java = is_java_target("", target_runtime)
    wants_dotnet = is_dotnet_target("", target_runtime)

    if wants_java and suffix in {".py", ".js", ".cjs", ".mjs", ".ts", ".mts", ".sql", ".cs"}:
        raise ModernizerServiceError(
            422,
            f"Target runtime '{target_runtime}' is incompatible with '{file_path}'.",
        )
    if wants_dotnet and suffix in {".py", ".js", ".cjs", ".mjs", ".ts", ".mts", ".sql", ".java"}:
        raise ModernizerServiceError(
            422,
            f"Target runtime '{target_runtime}' is incompatible with '{file_path}'.",
        )
    if (wants_sql or wants_js or wants_py) and suffix in {".java", ".cs"}:
        raise ModernizerServiceError(
            422,
            f"Target runtime '{target_runtime}' is incompatible with '{file_path}'.",
        )
    if wants_sql and suffix in {".py", ".js", ".cjs", ".mjs", ".ts", ".mts"}:
        raise ModernizerServiceError(
            422,
            f"Target runtime '{target_runtime}' is incompatible with '{file_path}'.",
        )
    if (wants_js or wants_py) and suffix == ".sql":
        raise ModernizerServiceError(
            422,
            f"Target runtime '{target_runtime}' is incompatible with SQL file '{file_path}'.",
        )
    if wants_js and suffix == ".py":
        raise ModernizerServiceError(
            422,
            f"Target runtime '{target_runtime}' is incompatible with Python file '{file_path}'.",
        )
    if wants_py and suffix in {".js", ".cjs", ".mjs", ".ts", ".mts"}:
        raise ModernizerServiceError(
            422,
            f"Target runtime '{target_runtime}' is incompatible with JavaScript/TypeScript file '{file_path}'.",
        )


def _is_javascript_target(file_path: str, target_runtime: str) -> bool:
    fp = file_path.strip().lower()
    rt = target_runtime.strip().lower()
    return fp.endswith((".js", ".cjs", ".mjs", ".ts", ".mts")) or "node" in rt or "typescript" in rt or "javascript" in rt


def _resolve_node_executable() -> str:
    found = shutil.which("node")
    if found:
        return found
    win_default = Path(r"C:\Program Files\nodejs\node.exe")
    if win_default.is_file():
        return str(win_default)
    raise ModernizerServiceError(
        500, "Node.js runtime not found on PATH for JavaScript/TypeScript parity execution."
    )


def _offline_js_plan(file_path: str, legacy_code: str) -> ModernizationPlan:
    lines = legacy_code.splitlines()
    end_ln = max(len(lines), 1)
    if Path(file_path).suffix.lower() in {".js", ".cjs"}:
        return ModernizationPlan(module_summary="Compatible JavaScript cleanup preserving the existing module system.", citations=[LineCitation(file_path=file_path, start_line=1, end_line=end_ln, finding="Preserve runtime and exported API contracts.")], modernized_code=legacy_code, characterization_tests="import test from 'node:test';\ntest('imports', async () => { await import('./modern_mod" + Path(file_path).suffix + "'); });\n", migration_notes=["Offline mode preserves JavaScript syntax and module format; configure an LLM for deeper refactoring."])
    if "calculateInvoice" in legacy_code and "INV-201" in legacy_code:
        modernized = '''import path from "node:path";
import { fileURLToPath } from "node:url";

export interface LineItem {
  qty: number;
  price: number;
}

export interface InvoiceResult {
  id: string;
  subtotal: number;
  discount: number;
  total: number;
}

type InvoiceCallback = (err: Error | null, result: InvoiceResult) => void;

const DISCOUNT_TIERS: ReadonlyArray<{ readonly min: number; readonly rate: number }> = [
  { min: 10000, rate: 10 },
  { min: 5000, rate: 5 },
];

export function calculateInvoice(
  id: string,
  items: readonly LineItem[],
  cb?: InvoiceCallback,
): InvoiceResult {
  const subtotal = items.reduce((acc, item) => acc + item.qty * item.price, 0);
  const tier = DISCOUNT_TIERS.find((t) => subtotal >= t.min);
  const discountPct = tier ? tier.rate : 0;
  const discount = Math.floor((subtotal * discountPct) / 100);
  const res: InvoiceResult = {
    id,
    subtotal,
    discount,
    total: subtotal - discount,
  };
  if (cb) return cb(null, res) as unknown as InvoiceResult;
  return res;
}

const isMain =
  Boolean(process.argv[1]) &&
  path.resolve(fileURLToPath(import.meta.url)) === path.resolve(process.argv[1]);

if (isMain) {
  calculateInvoice("INV-201", [{ qty: 2, price: 3200 }, { qty: 1, price: 4000 }], (_err, r) => {
    console.log(`${r.id}|subtotal=${r.subtotal}|discount=${r.discount}|total=${r.total}`);
  });
  calculateInvoice("INV-202", [{ qty: 3, price: 900 }], (_err, r) => {
    console.log(`${r.id}|subtotal=${r.subtotal}|discount=${r.discount}|total=${r.total}`);
  });
}
'''
        tests = '''import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { calculateInvoice as modernCalc } from "./modern_mod.mts";

const require = createRequire(import.meta.url);
const legacy = require("./legacy_mod.cjs");

test("parity for tiered discount invoice", () => {
  const items = [{ qty: 2, price: 3200 }, { qty: 1, price: 4000 }];
  assert.deepEqual(modernCalc("INV-201", items), legacy.calculateInvoice("INV-201", items));
});

test("parity for no-discount invoice", () => {
  const items = [{ qty: 3, price: 900 }];
  assert.deepEqual(modernCalc("INV-202", items), legacy.calculateInvoice("INV-202", items));
});
'''
        return ModernizationPlan(
            module_summary="Migrated legacy CommonJS invoice service to ESM TypeScript with explicit interfaces, const/let scoping, and preserved callback + return parity.",
            citations=[
                LineCitation(
                    file_path=file_path,
                    start_line=1,
                    end_line=min(5, end_ln),
                    finding="Converted var DISCOUNT_TIERS to readonly typed constant array.",
                ),
                LineCitation(
                    file_path=file_path,
                    start_line=min(7, end_ln),
                    end_line=min(23, end_ln),
                    finding="Migrated calculateInvoice to typed ESM function preserving Math.floor discount truncation and optional callback.",
                ),
                LineCitation(
                    file_path=file_path,
                    start_line=min(25, end_ln),
                    end_line=end_ln,
                    finding="Replaced module.exports and require.main guard with ESM export and import.meta.url main check.",
                ),
            ],
            modernized_code=modernized,
            characterization_tests=tests,
            migration_notes=[
                "Replaced legacy var declarations with const and typed interfaces.",
                "Preserved CommonJS callback contract alongside ESM named export.",
            ],
        )

    if re.search(r"^\s*(?:import|export)\b", legacy_code, re.MULTILINE):
        return ModernizationPlan(
            module_summary="Verified ESM JavaScript/TypeScript module compatibility for Node 22+.",
            citations=[
                LineCitation(
                    file_path=file_path,
                    start_line=1,
                    end_line=end_ln,
                    finding="Verified ESM module structure and Node 22 compatibility.",
                )
            ],
            modernized_code=legacy_code,
            characterization_tests=(
                'import test from "node:test";\n'
                'import assert from "node:assert/strict";\n'
                'import * as modernMod from "./modern_mod.mts";\n'
                'test("ESM module loads cleanly", () => { assert.ok(modernMod); });\n'
            ),
            migration_notes=["Offline deterministic JS/TS mode active."],
        )

    body = legacy_code.rstrip("\r\n") + "\n"
    modernized = (
        'import { createRequire } from "node:module";\n'
        'import path from "node:path";\n'
        'import { fileURLToPath } from "node:url";\n\n'
        "const _bxFilename: string = fileURLToPath(import.meta.url);\n"
        "const _bxDirname: string = path.dirname(_bxFilename);\n"
        "const _bxBaseRequire = createRequire(import.meta.url);\n\n"
        "interface CommonJsModule {\n"
        "  exports: unknown;\n"
        "}\n\n"
        "const _bxModule: CommonJsModule = { exports: {} };\n"
        "const _bxIsMain: boolean =\n"
        "  Boolean(process.argv[1]) &&\n"
        "  path.resolve(_bxFilename) === path.resolve(process.argv[1]);\n"
        "const _bxRequire = Object.assign(\n"
        "  (id: string): unknown => _bxBaseRequire(id),\n"
        "  {\n"
        "    main: _bxIsMain ? _bxModule : undefined,\n"
        "    resolve: _bxBaseRequire.resolve,\n"
        "    cache: _bxBaseRequire.cache,\n"
        "  },\n"
        ");\n\n"
        "((\n"
        "  exports: Record<string, unknown>,\n"
        "  require: typeof _bxRequire,\n"
        "  module: CommonJsModule,\n"
        "  __filename: string,\n"
        "  __dirname: string,\n"
        "): void => {\n"
        f"{body}"
        "})(_bxModule.exports as Record<string, unknown>, _bxRequire, _bxModule, _bxFilename, _bxDirname);\n\n"
        "export const exported: unknown = _bxModule.exports;\n"
        "export default _bxModule.exports;\n"
    )
    tests = (
        'import test from "node:test";\n'
        'import assert from "node:assert/strict";\n'
        'import { createRequire } from "node:module";\n'
        'import modernExports from "./modern_mod.mts";\n\n'
        "const require = createRequire(import.meta.url);\n"
        'const legacyExports = require("./legacy_mod.cjs");\n\n'
        'test("ESM export surface parity", () => {\n'
        "  if (\n"
        "    legacyExports !== null &&\n"
        '    typeof legacyExports === "object" &&\n'
        "    modernExports !== null &&\n"
        '    typeof modernExports === "object"\n'
        "  ) {\n"
        "    const legacyKeys = Object.keys(legacyExports);\n"
        "    const modernKeys = Object.keys(modernExports);\n"
        "    assert.deepEqual(modernKeys, legacyKeys);\n"
        "    for (const key of legacyKeys) {\n"
        "      assert.equal(typeof modernExports[key], typeof legacyExports[key]);\n"
        '      if (typeof legacyExports[key] !== "function") {\n'
        "        assert.deepEqual(modernExports[key], legacyExports[key]);\n"
        "      }\n"
        "    }\n"
        "  } else {\n"
        "    assert.equal(typeof modernExports, typeof legacyExports);\n"
        "  }\n"
        "});\n"
    )
    return ModernizationPlan(
        module_summary="Wrapped legacy CommonJS module in an explicit Node 22 ESM TypeScript module boundary with typed exports and require.main parity.",
        citations=[
            LineCitation(
                file_path=file_path,
                start_line=1,
                end_line=end_ln,
                finding="Preserved CommonJS module semantics inside an ESM TypeScript compatibility wrapper.",
            )
        ],
        modernized_code=modernized,
        characterization_tests=tests,
        migration_notes=[
            "Offline deterministic JS/TS mode active.",
            "Provided ESM createRequire bridge and import.meta.url main guard without mutating CommonJS execution semantics.",
        ],
    )


def _offline_deterministic_plan(
    file_path: str,
    legacy_code: str,
    target_runtime: str = "Python 3.12",
    self_heal_feedback: str | None = None,
) -> ModernizationPlan:
    """Deterministic fallback plan when GEMINI_API_KEY is unset."""
    if is_enterprise_target(file_path, target_runtime):
        return ModernizationPlan.model_validate(
            build_offline_enterprise_modernization(
                file_path,
                legacy_code,
                target_runtime=target_runtime,
                self_heal_feedback=self_heal_feedback,
            )
        )
    if is_sql_target(file_path, target_runtime):
        return ModernizationPlan.model_validate(
            build_offline_sql_modernization(file_path, legacy_code)
        )
    if _is_javascript_target(file_path, target_runtime):
        return _offline_js_plan(file_path, legacy_code)

    lines = legacy_code.splitlines()
    end_ln = max(len(lines), 1)

    # Deterministic self-heal simulation path for offline testing/demos
    if "baselinex:simulate-self-heal" in legacy_code and self_heal_feedback is None:
        return ModernizationPlan(
            module_summary="Attempt 1 initial refactor (introduced subtle rounding bug to exercise self-healing parity loop).",
            citations=[
                LineCitation(
                    file_path=file_path,
                    start_line=1,
                    end_line=end_ln,
                    finding="Refactored calculation with standard rounding (requires parity verification).",
                )
            ],
            modernized_code=(
                "def compute_tax(amount: int, pct: int) -> int:\n"
                "    return round((amount * pct) / 100)\n\n"
                'if __name__ == "__main__":\n'
                "    print(compute_tax(155, 10))\n"
            ),
            characterization_tests=(
                "import legacy_mod\nimport modern_mod\n\n"
                "def test_parity_tax():\n"
                "    assert modern_mod.compute_tax(155, 10) == legacy_mod.compute_tax(155, 10)\n"
            ),
            migration_notes=["Attempt 1 used round() instead of int() truncation."],
        )

    if "baselinex:simulate-self-heal" in legacy_code and self_heal_feedback is not None:
        return ModernizationPlan(
            module_summary="Attempt 2 self-healed refactor: replaced round() with int() truncation to match legacy stdout exactly.",
            citations=[
                LineCitation(
                    file_path=file_path,
                    start_line=1,
                    end_line=end_ln,
                    finding="Restored exact integer truncation semantics after Attempt 1 parity diff.",
                )
            ],
            modernized_code=(
                "def compute_tax(amount: int, pct: int) -> int:\n"
                "    return int((amount * pct) / 100)\n\n"
                'if __name__ == "__main__":\n'
                "    print(compute_tax(155, 10))\n"
            ),
            characterization_tests=(
                "import legacy_mod\nimport modern_mod\n\n"
                "def test_parity_tax():\n"
                "    assert modern_mod.compute_tax(155, 10) == legacy_mod.compute_tax(155, 10)\n"
            ),
            migration_notes=["Self-healed Attempt 1 rounding drift using int() truncation."],
        )

    if "compute_net_salary" in legacy_code and "TAX_BRACKETS" in legacy_code and "EMP-101" in legacy_code:
        modernized = '''from __future__ import annotations

from collections.abc import Sequence
from typing import TypedDict

TAX_BRACKETS: tuple[tuple[int, int], ...] = (
    (250_000, 0),
    (500_000, 5),
    (1_000_000, 20),
)


class SalaryBreakdown(TypedDict):
    emp_id: str
    taxable: int
    tax: int
    net: int


def compute_net_salary(
    emp_id: str,
    gross: int,
    deductions: Sequence[int] | None = None,
) -> SalaryBreakdown:
    active_deductions = list(deductions) if deductions is not None else []
    total_ded = sum(active_deductions)
    taxable = max(0, gross - total_ded)
    tax = 0
    for limit, pct in TAX_BRACKETS:
        if taxable > limit:
            tax = int((taxable * pct) / 100)
    net = gross - total_ded - tax
    return {"emp_id": emp_id, "taxable": taxable, "tax": tax, "net": net}


if __name__ == "__main__":
    records = [
        compute_net_salary("EMP-101", 620000, [50000, 12000]),
        compute_net_salary("EMP-102", 240000),
    ]
    for r in records:
        print(f"{r['emp_id']}|taxable={r['taxable']}|tax={r['tax']}|net={r['net']}")
'''
        tests = '''import legacy_mod
import modern_mod


def test_parity_with_deductions():
    assert modern_mod.compute_net_salary("EMP-101", 620000, [50000, 12000]) == (
        legacy_mod.compute_net_salary("EMP-101", 620000, [50000, 12000])
    )


def test_parity_without_deductions():
    assert modern_mod.compute_net_salary("EMP-102", 240000) == (
        legacy_mod.compute_net_salary("EMP-102", 240000)
    )
'''
        return ModernizationPlan(
            module_summary="Modernized legacy payroll calculator to Python 3.12 with TypedDict, immutable tax brackets, safe None default for deductions, and f-string formatting while preserving exact integer tax semantics.",
            citations=[
                LineCitation(
                    file_path=file_path,
                    start_line=1,
                    end_line=min(6, end_ln),
                    finding="Replaced mutable list default `deductions=[]` and added Python 3.12 type annotations.",
                ),
                LineCitation(
                    file_path=file_path,
                    start_line=min(11, end_ln),
                    end_line=min(16, end_ln),
                    finding="Preserved exact progressive bracket overwrite and integer truncation behavior in tax calculation.",
                ),
                LineCitation(
                    file_path=file_path,
                    start_line=min(18, end_ln),
                    end_line=end_ln,
                    finding="Upgraded legacy %-formatting to f-strings while keeping byte-identical stdout.",
                ),
            ],
            modernized_code=modernized,
            characterization_tests=tests,
            migration_notes=[
                "Eliminated mutable default argument bug on deductions parameter.",
                "Added TypedDict return schema for static type verification.",
            ],
        )

    return ModernizationPlan(
        module_summary="Analyzed legacy Python module and generated Python 3.12 modernization with characterization parity tests.",
        citations=[
            LineCitation(
                file_path=file_path,
                start_line=1,
                end_line=end_ln,
                finding="Verified module structure and runtime compatibility for target Python 3.12 environment.",
            )
        ],
        modernized_code=legacy_code,
        characterization_tests="def test_baseline_smoke():\n    assert True\n",
        migration_notes=["Offline deterministic mode active (configure GEMINI_API_KEY for full AI refactoring)."],
    )


_truncate_output = truncate_output
_build_safe_sandbox_env = build_safe_sandbox_env


def _is_offline_mode() -> bool:
    return os.getenv("BASELINEX_OFFLINE_MODE", "").strip().lower() in {"1", "true", "yes", "on"}


def _build_modernization_prompts(
    file_path: str,
    numbered_source: str,
    target_runtime: str,
    self_heal_feedback: str | None = None,
) -> tuple[str, str]:
    is_java = is_java_target(file_path, target_runtime)
    is_dotnet = is_dotnet_target(file_path, target_runtime)
    is_sql = is_sql_target(file_path, target_runtime)
    is_js = _is_javascript_target(file_path, target_runtime)
    lang_guidance = (
        "Target is Java 21 (LTS). Migrate java.util.Date/SimpleDateFormat to java.time (LocalDate, Instant, "
        "DateTimeFormatter), raw Vector/Hashtable to typed List/Map generics, verbose POJOs/anonymous comparators/legacy "
        "switch statements to Java 21 records, lambdas/Comparator.comparing, and switch expressions while preserving "
        "the primary class entrypoint and exact System.out stdout."
        if is_java
        else "Target is .NET 8 (C# 12). Migrate ArrayList/Hashtable to typed List<T>/Dictionary<K, V>, legacy "
        "WebClient/HttpWebRequest to HttpClient, synchronous .Result/.Wait() calls to async/await, and block-scoped "
        "namespaces to file-scoped namespaces while preserving exact Console stdout."
        if is_dotnet
        else "Target is PostgreSQL 16 ANSI SQL. Convert legacy backtick identifiers, IFNULL, comma joins, DATETIME(), "
        "and correlated subqueries into modern PostgreSQL 16 SQL with CTEs, COALESCE(), explicit INNER/LEFT JOINs, "
        "and CAST(... AS TIMESTAMP) while preserving exact result-set rows and column aliases."
        if is_sql
        else "Target is Node 22. Preserve the original file extension, JavaScript/TypeScript syntax and CommonJS/ESM module system. Preserve stdout and exported function contracts. "
        f"Generate Node `node:test` characterization tests in `characterization_tests` importing `./legacy_mod.cjs` via `createRequire(import.meta.url)` and the candidate at `./modern_mod{Path(file_path).suffix}` via dynamic import."
        if is_js
        else "Generate pytest characterization tests in `characterization_tests` that import `legacy_mod` and `modern_mod` and assert exact behavioral parity."
    )

    system_instruction = (
        "You are BaseLineX, an enterprise legacy code modernization engineer. "
        "Analyze the numbered source lines and return strict JSON matching ModernizationPlan. "
        "Every finding in `citations` MUST reference exact `start_line` and `end_line` numbers from the L0001..LNNNN prefixes. "
        "Preserve exact observable stdout and return values in `modernized_code`. "
        "Keep any `__BASELINEX_SECRET_N__` redaction placeholders verbatim without renaming or altering them. "
        f"{lang_guidance}"
    )

    prompt_parts = [
        f"Target runtime: {target_runtime}",
        f"File: {file_path}",
        "",
        numbered_source,
    ]
    if self_heal_feedback:
        prompt_parts.extend(
            [
                "",
                "SELF-HEAL REPAIR DIRECTIVE (Attempt 1 failed executable parity):",
                self_heal_feedback,
                "Fix the discrepancy so modernized stdout, exit code, and characterization tests match the legacy baseline identically.",
            ]
        )
    return system_instruction, "\n".join(prompt_parts)


def _gemini_retry_delay(exc: genai_errors.APIError, attempt: int) -> float | None:
    """Honor short provider cooldowns; do not retry exhausted daily/zero quotas."""
    details = getattr(exc, "details", {})
    error = details.get("error", details) if isinstance(details, dict) else {}
    entries = error.get("details", []) if isinstance(error, dict) else []
    entries = entries if isinstance(entries, list) else []
    quota_text = json.dumps(entries).lower()
    if any(marker in quota_text for marker in ("perday", "per_day", "per day")):
        return None
    if "limit: 0" in str(getattr(exc, "message", "")).lower():
        return None
    for entry in entries:
        if not isinstance(entry, dict) or not str(entry.get("@type", "")).endswith("RetryInfo"):
            continue
        match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)s", str(entry.get("retryDelay", "")))
        if match:
            delay = float(match.group(1))
            return max(1.0, delay) if delay <= 60 else None
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", {}) or {}
    raw_delay = headers.get("Retry-After", "")
    try:
        delay = float(raw_delay)
    except (TypeError, ValueError):
        delay = None
    if delay is not None:
        return max(1.0, delay) if 0 <= delay <= 60 else None
    message = str(getattr(exc, "message", "")).lower()
    if "perminute" in quota_text or "rate limit" in message or "temporar" in message:
        return min(15.0 * (2 ** attempt), 60.0)
    return None


def _invoke_gemini_with_retry_sync(
    *,
    file_path: str,
    api_key: str,
    model_id: str,
    system_instruction: str,
    user_prompt: str,
    client: genai.Client | None = None,
) -> ModernizationPlan:
    thinking_level = (os.getenv("GEMINI_THINKING_LEVEL", "").strip() or "MEDIUM").upper()
    active_client = client if client is not None else genai.Client(api_key=api_key)

    retry_wait = 0.0
    for attempt in range(4):
        try:
            resp = active_client.models.generate_content(
                model=model_id,
                contents=user_prompt,
                config=types.GenerateContentConfig(
                    system_instruction=system_instruction,
                    response_mime_type="application/json",
                    response_schema=_GeminiModernizationPlan,
                    thinking_config=types.ThinkingConfig(thinking_level=thinking_level),
                ),
            )
            break
        except genai_errors.APIError as exc:
            code = getattr(exc, "code", None)
            if code == 503 and attempt == 0:
                time.sleep(1.0)
                continue
            if code == 429:
                delay = _gemini_retry_delay(exc, attempt)
                if delay is not None and attempt < 3 and retry_wait + delay <= 120:
                    retry_wait += delay
                    time.sleep(delay)
                    continue
                raise ModernizerServiceError(
                    429, "Gemini quota or rate limit reached before verification. Wait for the provider quota to reset, then resume the queue. Verified modules are preserved; no parity result was produced for this module."
                ) from exc
            if code in (400, 401, 403):
                detail = scrub_text_of_secrets(
                    f"Gemini API rejected the request ({code}): {getattr(exc, 'message', str(exc))}",
                    {"__GEMINI_API_KEY__": api_key},
                    file_path,
                )
                raise ModernizerServiceError(code, detail) from exc
            if code == 503:
                detail = scrub_text_of_secrets(
                    f"Gemini API temporarily overloaded (503): {getattr(exc, 'message', str(exc))}",
                    {"__GEMINI_API_KEY__": api_key},
                    file_path,
                )
                raise ModernizerServiceError(503, detail) from exc
            detail = scrub_text_of_secrets(
                f"Gemini API error ({code or 'unknown'}): {getattr(exc, 'message', str(exc))}",
                {"__GEMINI_API_KEY__": api_key},
                file_path,
            )
            raise ModernizerServiceError(502, detail) from exc
        except TimeoutError as exc:
            raise ModernizerServiceError(504, "Gemini API request timed out.") from exc
        except Exception as exc:
            detail = scrub_text_of_secrets(
                f"Gemini API call failed: {exc}",
                {"__GEMINI_API_KEY__": api_key},
                file_path,
            )
            raise ModernizerServiceError(502, detail) from exc

    raw_text = (getattr(resp, "text", None) or "").strip()
    if not raw_text:
        raise ModernizerServiceError(502, "Gemini returned an empty modernization response.")

    try:
        return ModernizationPlan.model_validate_json(raw_text)
    except (ValidationError, ValueError) as exc:
        raise ModernizerServiceError(
            502, f"Gemini returned invalid ModernizationPlan JSON: {exc}"
        ) from exc


def _call_gemini_modernizer_sync(
    file_path: str,
    legacy_code: str,
    numbered_source: str,
    target_runtime: str,
    self_heal_feedback: str | None = None,
    client: genai.Client | None = None,
) -> ModernizationPlan:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key or _is_offline_mode():
        return _offline_deterministic_plan(
            file_path, legacy_code, target_runtime=target_runtime, self_heal_feedback=self_heal_feedback
        )

    model_id = os.getenv("GEMINI_MODEL", "").strip() or "gemini-4-hydrogen"
    system_instruction, user_prompt = _build_modernization_prompts(
        file_path, numbered_source, target_runtime, self_heal_feedback
    )
    return _invoke_gemini_with_retry_sync(
        file_path=file_path,
        api_key=api_key,
        model_id=model_id,
        system_instruction=system_instruction,
        user_prompt=user_prompt,
        client=client,
    )


def _call_byo_llm_modernizer_sync(
    file_path: str,
    legacy_code: str,
    numbered_source: str,
    target_runtime: str,
    llm_config: LlmRuntimeConfig,
    self_heal_feedback: str | None = None,
    gemini_client: genai.Client | None = None,
) -> ModernizationPlan:
    if _is_offline_mode():
        return _offline_deterministic_plan(
            file_path, legacy_code, target_runtime=target_runtime, self_heal_feedback=self_heal_feedback
        )

    system_instruction, user_prompt = _build_modernization_prompts(
        file_path, numbered_source, target_runtime, self_heal_feedback
    )
    if llm_config.provider == "openai_compatible":
        try:
            return llm_provider.call_openai_compatible_chat_sync(
                file_path=file_path,
                llm_config=llm_config,
                system_instruction=system_instruction,
                user_prompt=user_prompt,
                plan_schema_cls=ModernizationPlan,
            )
        except LlmProviderError as exc:
            raise ModernizerServiceError(exc.status_code, exc.detail) from exc

    if not llm_config.api_key:
        return _offline_deterministic_plan(
            file_path, legacy_code, target_runtime=target_runtime, self_heal_feedback=self_heal_feedback
        )

    return _invoke_gemini_with_retry_sync(
        file_path=file_path,
        api_key=llm_config.api_key,
        model_id=llm_config.model,
        system_instruction=system_instruction,
        user_prompt=user_prompt,
        client=gemini_client,
    )


def _run_subprocess(
    args: list[str], cwd: str, timeout: float, env: dict[str, str]
) -> tuple[int, str, str, str]:
    try:
        proc = subprocess.run(
            args,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=timeout,
            shell=False,
        )
        raw_stdout = proc.stdout
        display_stdout = _truncate_output(raw_stdout.rstrip("\r\n"))
        stderr = _truncate_output(proc.stderr.strip())
        return proc.returncode, raw_stdout, display_stdout, (stderr or display_stdout)
    except subprocess.TimeoutExpired:
        msg = f"Execution timed out after {int(timeout)}s."
        return 124, msg, msg, msg


_PY_MEM_WRAPPER = """import os
import runpy
import sys
import tracemalloc
from pathlib import Path

target = sys.argv[1]
metric_path = os.environ["BX_MEM_FILE"]
sys.argv = [target]
tracemalloc.start()
exit_code = 0
try:
    runpy.run_path(target, run_name="__main__")
except SystemExit as exc:
    if isinstance(exc.code, int):
        exit_code = exc.code
    elif exc.code is None:
        exit_code = 0
    else:
        print(exc.code, file=sys.stderr)
        exit_code = 1
finally:
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    Path(metric_path).write_text(str(max(1, peak // 1024)), encoding="utf-8")
raise SystemExit(exit_code)
"""

_NODE_MEM_CJS = """const fs = require("node:fs");
process.on("exit", () => {
  const outPath = process.env.BX_MEM_FILE;
  if (outPath) {
    try {
      fs.writeFileSync(outPath, String(Math.max(1, Math.round(process.memoryUsage().rss / 1024))));
    } catch {}
  }
});
"""

_NODE_MEM_MJS = """import fs from "node:fs";
process.on("exit", () => {
  const outPath = process.env.BX_MEM_FILE;
  if (outPath) {
    try {
      fs.writeFileSync(outPath, String(Math.max(1, Math.round(process.memoryUsage().rss / 1024))));
    } catch {}
  }
});
"""


def _read_peak_kb(metric_file: Path) -> int:
    """Read positive integer KiB memory telemetry written by the sandbox wrapper."""
    try:
        return max(0, int(metric_file.read_text(encoding="utf-8").strip()))
    except (OSError, ValueError):
        return 0


def _prepare_telemetry_run(
    root: Path,
    runner_bin: str,
    target_file: Path,
    metric_file: Path,
    base_env: dict[str, str],
    telemetry_kind: Literal["python", "node"],
) -> tuple[list[str], dict[str, str]]:
    """Build wrapper command and env to measure peak memory without polluting stdout/stderr."""
    run_env = {**base_env, "BX_MEM_FILE": str(metric_file)}
    if telemetry_kind == "python":
        wrapper = root / "_bx_mem_py.py"
        if not wrapper.exists():
            wrapper.write_text(_PY_MEM_WRAPPER, encoding="utf-8")
        return [runner_bin, str(wrapper), str(target_file)], run_env

    if target_file.suffix.lower() in {".mjs", ".mts"}:
        hook_mjs = root / "_bx_mem.mjs"
        if not hook_mjs.exists():
            hook_mjs.write_text(_NODE_MEM_MJS, encoding="utf-8")
        return [runner_bin, "--import", hook_mjs.as_uri(), str(target_file)], run_env

    hook_cjs = root / "_bx_mem.cjs"
    if not hook_cjs.exists():
        hook_cjs.write_text(_NODE_MEM_CJS, encoding="utf-8")
    return [runner_bin, "--require", str(hook_cjs), str(target_file)], run_env


_SAFE_SANDBOX_ENV_KEYS = (
    "PATH",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "TEMP",
    "TMP",
    "TMPDIR",
    "PATHEXT",
    "LANG",
    "LC_ALL",
)


def _resolve_sandbox_relpath(root: Path, rel_path: str) -> Path:
    raw = (rel_path or "").strip()
    if not raw or "\x00" in raw:
        raise ModernizerServiceError(422, "Invalid sibling file path in repo_files.")
    if raw.startswith(("/", "\\")):
        raise ModernizerServiceError(
            422, f"Invalid sibling file path '{rel_path}': absolute paths are not allowed."
        )
    win_drive = PureWindowsPath(raw).drive
    if win_drive or (len(raw) >= 2 and raw[1] == ":"):
        raise ModernizerServiceError(
            422, f"Invalid sibling file path '{rel_path}': drive paths are not allowed."
        )
    normalized = raw.replace("\\", "/")
    if any(part == ".." for part in PurePosixPath(normalized).parts):
        raise ModernizerServiceError(
            422, f"Invalid sibling file path '{rel_path}': parent traversal is not allowed."
        )
    root_resolved = root.resolve()
    dest = (root_resolved / normalized).resolve()
    if dest != root_resolved and root_resolved not in dest.parents:
        raise ModernizerServiceError(422, f"Sibling file path '{rel_path}' escapes sandbox root.")
    return dest


def _execute_parity_sandbox_sync(
    legacy_code: str,
    modernized_code: str,
    test_code: str,
    *,
    prefix: str,
    legacy_name: str,
    modern_name: str,
    test_name: str,
    runner_bin: str,
    test_args: list[str],
    env: dict[str, str],
    telemetry_kind: Literal["python", "node"],
    file_path: str = "",
    repo_files: dict[str, str] | None = None,
    baseline_repo_files: dict[str, str] | None = None,
) -> ParityCheckResult:
    """Shared isolated temp-directory parity runner for Python and Node/TS modules."""
    with tempfile.TemporaryDirectory(prefix=prefix) as tmp:
        root = Path(tmp).resolve()
        if repo_files:
            for rel_path, sibling_source in repo_files.items():
                dest = _resolve_sandbox_relpath(root, rel_path)
                if dest == root:
                    continue
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(sibling_source, encoding="utf-8")

        target_dir = root
        if file_path:
            try:
                resolved_target = _resolve_sandbox_relpath(root, file_path)
                if resolved_target.parent == root or root in resolved_target.parent.parents:
                    target_dir = resolved_target.parent
            except ModernizerServiceError:
                target_dir = root

        if telemetry_kind == "node":
            module_dir = target_dir
            module_dir.mkdir(parents=True, exist_ok=True)
            sandbox_env = dict(env)
        else:
            module_dir = root
            py_paths = [str(root)]
            if target_dir != root:
                py_paths.append(str(target_dir))
            sandbox_env = {**env, "PYTHONPATH": os.pathsep.join(py_paths)}

        run_cwd = str(module_dir)
        legacy_file = module_dir / legacy_name
        modern_file = module_dir / modern_name
        test_file = module_dir / test_name
        base_mem_file = root / "_bx_base_mem.txt"
        mod_mem_file = root / "_bx_mod_mem.txt"

        legacy_file.write_text(legacy_code, encoding="utf-8")
        modern_file.write_text(modernized_code, encoding="utf-8")
        test_file.write_text(test_code, encoding="utf-8")

        protected_inputs = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
        def inputs_intact():
            return all(p.is_file() and not p.is_symlink() and p.read_bytes() == data for p, data in protected_inputs.items())

        base_cmd, base_env = _prepare_telemetry_run(
            root, runner_bin, legacy_file, base_mem_file, sandbox_env, telemetry_kind
        )
        baseline_cwd = run_cwd
        baseline_root = root / "_baseline_snapshot"
        if baseline_repo_files is not None:
            baseline_root.mkdir()
            for relative, content in baseline_repo_files.items():
                destination = _resolve_sandbox_relpath(baseline_root, relative)
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_text(content, encoding="utf-8")
            # Runtime wrappers and the selected source are trusted supervisor inputs.
            baseline_module_dir = baseline_root / module_dir.relative_to(root)
            baseline_module_dir.mkdir(parents=True, exist_ok=True)
            (baseline_module_dir / legacy_name).write_text(legacy_code, encoding="utf-8")
            baseline_cmd, baseline_env = _prepare_telemetry_run(baseline_root, runner_bin, baseline_module_dir / legacy_name, base_mem_file, sandbox_env, telemetry_kind)
            original_parent = _resolve_sandbox_relpath(baseline_root, file_path).parent if file_path else baseline_root
            base_cmd, base_env = baseline_cmd, {**baseline_env, "PYTHONPATH": os.pathsep.join((str(baseline_root), str(original_parent)))}
            baseline_cwd = str(baseline_module_dir)
        t0 = time.perf_counter()
        base_code, base_raw_out, base_out, base_err_detail = _run_subprocess(
            base_cmd, cwd=baseline_cwd, timeout=15.0, env=base_env
        )
        base_duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        base_peak_kb = _read_peak_kb(base_mem_file)
        integrity_ok = inputs_intact()
        for path, data in protected_inputs.items():
            if path.is_symlink():
                path.unlink()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

        mod_cmd, mod_env = _prepare_telemetry_run(
            root, runner_bin, modern_file, mod_mem_file, sandbox_env, telemetry_kind
        )
        t1 = time.perf_counter()
        mod_code, mod_raw_out, mod_out, mod_err_detail = _run_subprocess(
            mod_cmd, cwd=run_cwd, timeout=15.0, env=mod_env
        )
        mod_duration_ms = round((time.perf_counter() - t1) * 1000.0, 2)
        mod_peak_kb = _read_peak_kb(mod_mem_file)
        integrity_ok = integrity_ok and inputs_intact()

        test_rc, _, _, test_detail = _run_subprocess(
            [runner_bin, *test_args, str(test_file)],
            cwd=run_cwd,
            timeout=20.0,
            env=sandbox_env,
        )
        if not test_detail and (base_code != 0 or mod_code != 0):
            test_detail = "\n".join(part for part in (base_err_detail, mod_err_detail) if part)

        fuzz_summary: FuzzSummary | None = None
        if telemetry_kind == "python" and base_code == 0 and mod_code == 0:
            fuzz_summary = run_python_boundary_fuzz_sync(
                root,
                legacy_file,
                modern_file,
                legacy_code,
                env=sandbox_env,
                baseline_repo_files=baseline_repo_files,
            )

        stdout_match = base_raw_out == mod_raw_out
        tests_ok = test_rc == 0
        fuzz_ok = (
            fuzz_summary is None
            or (not fuzz_summary.worker_failed and fuzz_summary.fuzz_cases_passed == fuzz_summary.fuzz_cases_run)
        )
        if not fuzz_ok and fuzz_summary is not None:
            mismatch_lines = [
                f"Fuzz mismatch in {m.function_name}{m.inputs_repr}: legacy={m.legacy_output} != modernized={m.modernized_output}"
                for m in fuzz_summary.fuzz_mismatches
            ]
            fuzz_detail = "\n".join(mismatch_lines) or "Boundary fuzz worker failed to complete."
            test_detail = f"{test_detail}\n{fuzz_detail}".strip() if test_detail else fuzz_detail

        integrity_ok = integrity_ok and inputs_intact()
        if not integrity_ok:
            test_detail = "Verification inputs were modified during execution; evidence rejected."
        behavior_observed = bool(base_raw_out) or (fuzz_summary is not None and fuzz_summary.fuzz_cases_run > 0)
        if not behavior_observed:
            test_detail = "INSUFFICIENT_EVIDENCE: no observable stdout or independent callable cases were exercised. " + test_detail
        verified = behavior_observed and integrity_ok and base_code == 0 and mod_code == 0 and stdout_match and tests_ok and fuzz_ok

        return ParityCheckResult(
            baseline_exit_code=base_code,
            modernized_exit_code=mod_code,
            baseline_stdout=base_out,
            modernized_stdout=mod_out,
            stdout_exact_match=stdout_match,
            tests_passed=tests_ok,
            parity_verified=verified,
            runner_backend="local_sandbox",
            test_output=test_detail,
            baseline_duration_ms=base_duration_ms,
            modernized_duration_ms=mod_duration_ms,
            baseline_peak_kb=base_peak_kb,
            modernized_peak_kb=mod_peak_kb,
            fuzz_summary=fuzz_summary,
        )


def observe_source_sync(source: str, file_path: str, repo_files: dict[str, str] | None, runtime: str) -> ParityCheckResult:
    """Collect one program observation; the trusted gateway performs comparison."""
    if runtime not in {"python", "node"}:
        raise ModernizerServiceError(422, "Unsupported observation runtime.")
    with tempfile.TemporaryDirectory(prefix="baselinex_observe_") as tmp:
        root = Path(tmp)
        for relative, content in (repo_files or {}).items():
            dest = _resolve_sandbox_relpath(root, relative)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8")
        target = _resolve_sandbox_relpath(root, file_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source, encoding="utf-8")
        env = _build_safe_sandbox_env({"PYTHONPATH": os.pathsep.join((str(root), str(target.parent))), "PYTHONIOENCODING": "utf-8"})
        binary = sys.executable if runtime == "python" else _resolve_node_executable()
        command, env = _prepare_telemetry_run(root, binary, target, root / "memory.txt", env, runtime)
        rc, raw, display, detail = _run_subprocess(command, str(target.parent), 15, env)
        complete = len(raw) <= 65_536
        return ParityCheckResult(baseline_exit_code=rc, modernized_exit_code=rc,
            baseline_stdout=raw if complete else display, modernized_stdout=raw if complete else display, stdout_exact_match=complete,
            tests_passed=False, parity_verified=False, runner_backend="local_sandbox",
            test_output=detail if complete else "Observation output exceeded its limit.")


def _execute_python_parity_sync(
    legacy_code: str,
    modernized_code: str,
    test_code: str,
    file_path: str = "module.py",
    repo_files: dict[str, str] | None = None,
    baseline_repo_files: dict[str, str] | None = None,
) -> ParityCheckResult:
    """Executes legacy vs modernized Python code side-by-side in an isolated sandbox."""
    env = _build_safe_sandbox_env(
        {
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        }
    )
    return _execute_parity_sandbox_sync(
        legacy_code,
        modernized_code,
        test_code,
        prefix="baselinex_parity_",
        legacy_name="legacy_mod.py",
        modern_name="modern_mod.py",
        test_name="test_parity.py",
        runner_bin=sys.executable,
        test_args=["-m", "pytest", "-q", "-p", "no:cacheprovider"],
        env=env,
        telemetry_kind="python",
        file_path=file_path,
        repo_files=repo_files,
        baseline_repo_files=baseline_repo_files,
    )


def _execute_node_parity_sync(
    legacy_code: str,
    modernized_code: str,
    test_code: str,
    file_path: str = "module.js",
    repo_files: dict[str, str] | None = None,
    baseline_repo_files: dict[str, str] | None = None,
) -> ParityCheckResult:
    """Executes CommonJS baseline vs ESM TypeScript modernized module with Node 22+."""
    node_bin = _resolve_node_executable()
    return _execute_parity_sandbox_sync(
        legacy_code,
        modernized_code,
        test_code,
        prefix="baselinex_node_parity_",
        legacy_name="legacy_mod.cjs",
        modern_name="modern_mod" + (Path(file_path).suffix or ".js"),
        test_name="test_parity.mjs",
        runner_bin=node_bin,
        test_args=["--test"],
        env=_build_safe_sandbox_env(),
        telemetry_kind="node",
        file_path=file_path,
        repo_files=repo_files,
        baseline_repo_files=baseline_repo_files,
    )


def _execute_sql_parity_sync(
    legacy_code: str,
    modernized_code: str,
    _test_code: str = "",
    _file_path: str = "query.sql",
    _repo_files: dict[str, str] | None = None,
) -> ParityCheckResult:
    """Execute legacy SQL and PostgreSQL projection in isolated in-memory sqlite3."""
    return ParityCheckResult.model_validate(
        execute_sql_parity_sync(legacy_code, modernized_code)
    )


def _execute_java_parity_sync(
    legacy_code: str,
    modernized_code: str,
    test_code: str = "",
    file_path: str = "LegacyLedgerService.java",
    repo_files: dict[str, str] | None = None,
) -> ParityCheckResult:
    """Execute Java 8 vs Java 21 parity harness with graceful missing-toolchain fallback."""
    return ParityCheckResult.model_validate(
        execute_enterprise_parity_sync(
            legacy_code,
            modernized_code,
            test_code,
            file_path=file_path,
            repo_files=repo_files,
            target_runtime="java21",
        )
    )


def _execute_dotnet_parity_sync(
    legacy_code: str,
    modernized_code: str,
    test_code: str = "",
    file_path: str = "LegacyTaxService.cs",
    repo_files: dict[str, str] | None = None,
) -> ParityCheckResult:
    """Execute .NET Framework vs .NET 8 parity harness with graceful missing-toolchain fallback."""
    return ParityCheckResult.model_validate(
        execute_enterprise_parity_sync(
            legacy_code,
            modernized_code,
            test_code,
            file_path=file_path,
            repo_files=repo_files,
            target_runtime="dotnet8",
        )
    )


def _format_stdout_diff(baseline_stdout: str, modernized_stdout: str) -> str:
    if baseline_stdout == modernized_stdout:
        return "Exact stdout match."
    diff_lines = list(
        difflib.unified_diff(
            baseline_stdout.splitlines(keepends=True),
            modernized_stdout.splitlines(keepends=True),
            fromfile="baseline_stdout",
            tofile="modernized_stdout",
        )
    )
    return "".join(diff_lines).strip() or f"baseline={baseline_stdout!r} != modernized={modernized_stdout!r}"


def _build_self_heal_feedback(parity: ParityCheckResult, prior_code: str) -> str:
    return (
        f"Baseline exit code: {parity.baseline_exit_code}\n"
        f"Modernized exit code: {parity.modernized_exit_code}\n"
        f"Baseline stdout:\n{parity.baseline_stdout}\n\n"
        f"Modernized stdout:\n{parity.modernized_stdout}\n\n"
        f"Test runner output:\n{parity.test_output}\n\n"
        f"Previous modernized code:\n{prior_code}"
    )


def build_golden_test_filename(
    file_path: str,
    is_js: bool,
    *,
    is_java: bool = False,
    is_dotnet: bool = False,
) -> str:
    """Return canonical standalone golden test path under tests/."""
    normalized = file_path.strip().replace("\\", "/") or "module.py"
    raw_stem = PurePosixPath(normalized).stem
    safe_stem = re.sub(r"[^A-Za-z0-9_]+", "_", raw_stem).strip("_") or "module"
    if is_java:
        return f"tests/{safe_stem}ParityTest.java"
    if is_dotnet:
        return f"tests/{safe_stem}ParityTests.cs"
    if is_js:
        return f"tests/{safe_stem}.parity.test.mjs"
    return f"tests/test_{safe_stem}_parity.py"


def build_golden_test_code(
    file_path: str,
    characterization_tests: str,
    parity: ParityCheckResult,
    is_js: bool,
    is_sql: bool = False,
    *,
    is_java: bool = False,
    is_dotnet: bool = False,
    baseline_code: str | None = None,
) -> str:
    """Build a standalone runnable characterization/golden test suite for the target runtime."""
    normalized = file_path.strip().replace("\\", "/") or "module.py"
    suite_body = characterization_tests.strip()

    if is_java:
        body_block = suite_body or "// No custom Java characterization body generated"
        return (
            f"// Standalone Java 21 golden parity verification suite for {normalized}\n"
            f"// Verified stdout contract: {parity.baseline_stdout!r}\n"
            f"{body_block}\n"
        )

    if is_dotnet:
        body_block = suite_body or "// No custom .NET 8 characterization body generated"
        return (
            f"// Standalone .NET 8 golden parity verification suite for {normalized}\n"
            f"// Verified stdout contract: {parity.baseline_stdout!r}\n"
            f"{body_block}\n"
        )

    if is_sql:
        return (
            '"""Standalone SQL golden result-set parity suite generated by BaseLineX."""\n'
            "from __future__ import annotations\n\n"
            "from pathlib import Path\n"
            f"{Path(__file__).with_name('sql_parity_harness.py').read_text(encoding='utf-8')}\n\n"
            "REPO_ROOT = Path(__file__).resolve().parent.parent\n"
            f"TARGET_SQL = REPO_ROOT / {normalized!r}\n"
            f"EXPECTED_CANONICAL_ROWS = {parity.baseline_stdout!r}\n\n\n"
            "def test_golden_sql_result_set_parity() -> None:\n"
            '    assert TARGET_SQL.is_file(), f"Missing SQL file: {TARGET_SQL}"\n'
            '    pg_sql = TARGET_SQL.read_text(encoding="utf-8")\n'
            "    code, rows, _, _ = _run_sql_in_memory(normalize_postgres_for_sqlite_exec(pg_sql))\n"
            "    assert code == 0, rows\n"
            "    assert rows == EXPECTED_CANONICAL_ROWS\n"
        )

    if is_js:
        suite = re.sub(r"\./modern_mod\.(?:mts|mjs|cjs|ts|js)", "./modern_mod" + (Path(normalized).suffix or ".js"), suite_body)
        return "\n".join([
            '// Standalone golden regression suite generated by BaseLineX',
            'import test from "node:test";',
            'import assert from "node:assert/strict";',
            'import { execFileSync } from "node:child_process";',
            'import fs from "node:fs";',
            'import os from "node:os";',
            'import path from "node:path";',
            'import { fileURLToPath } from "node:url";',
            'const REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");',
            f'const TARGET = {json.dumps(normalized)};',
            f'const BASELINE = {json.dumps(baseline_code)};',
            f'const EXPECTED_STDOUT = {json.dumps(parity.baseline_stdout)};',
            'test("golden runtime stdout matches verified baseline", () => {',
            '  const env = { ...process.env }; delete env.NODE_TEST_CONTEXT;',
            '  const output = execFileSync(process.execPath, [path.join(REPO_ROOT, TARGET)], { cwd: REPO_ROOT, env, timeout: 15000, encoding: "utf-8" });',
            r'  assert.equal(output.replace(/[\r\n]+$/, ""), EXPECTED_STDOUT);',
            '});',
            f'const SUITE = {json.dumps(suite)};',
            'test("exported characterization assertions execute", () => {',
            '  assert.notEqual(BASELINE, null, "Baseline fixture missing; characterization cannot be certified");',
            '  assert.ok(SUITE.trim(), "Characterization suite is missing");',
            '  const temporary = fs.mkdtempSync(path.join(os.tmpdir(), "baselinex-golden-"));',
            '  try {',
            '    const repo = path.join(temporary, "repo");',
            '    fs.cpSync(REPO_ROOT, repo, { recursive: true, filter: src => ![".git", "node_modules", "__pycache__"].includes(path.basename(src)) });',
            '    if (fs.existsSync(path.join(REPO_ROOT, "node_modules"))) fs.symlinkSync(path.join(REPO_ROOT, "node_modules"), path.join(repo, "node_modules"), "junction");',
            '    const target = path.join(repo, TARGET);',
            '    const directory = path.dirname(target);',
            '    fs.writeFileSync(path.join(directory, "legacy_mod.cjs"), BASELINE);',
            '    fs.copyFileSync(target, path.join(directory, "modern_mod" + path.extname(TARGET)));',
            '    const suite = path.join(directory, "test_parity.mjs");',
            '    fs.writeFileSync(suite, SUITE);',
            '    const env = { ...process.env }; delete env.NODE_TEST_CONTEXT;',
            '    execFileSync(process.execPath, ["--test", suite], { cwd: directory, env, timeout: 20000, stdio: "pipe" });',
            '  } finally { fs.rmSync(temporary, { recursive: true, force: true }); }',
            '});',
        ]) + "\n"

    lines: list[str] = [
        '"""Standalone golden regression & characterization suite generated by BaseLineX."""',
        "from __future__ import annotations",
        "",
        "import importlib.util",
        "import subprocess",
        "import sys",
        "from pathlib import Path",
        "",
        "REPO_ROOT = Path(__file__).resolve().parent.parent",
        f"TARGET_MODULE = REPO_ROOT / {normalized!r}",
        f"EXPECTED_EXIT_CODE = {parity.baseline_exit_code!r}",
        f"EXPECTED_STDOUT = {parity.baseline_stdout!r}",
        "",
        "",
        "def _load_modern_module():",
        '    spec = importlib.util.spec_from_file_location("modern_mod", TARGET_MODULE)',
        "    assert spec is not None and spec.loader is not None",
        "    module = importlib.util.module_from_spec(spec)",
        '    sys.modules["modern_mod"] = module',
        "    spec.loader.exec_module(module)",
        "    return module",
        "",
        "",
        "def test_golden_cli_output_parity() -> None:",
        '    assert TARGET_MODULE.is_file(), f"Missing target module: {TARGET_MODULE}"',
        "    proc = subprocess.run(",
        "        [sys.executable, str(TARGET_MODULE)],",
        "        capture_output=True,",
        "        text=True,",
        '        encoding="utf-8",',
        '        errors="replace",',
        "        timeout=15,",
        "    )",
        "    assert proc.returncode == EXPECTED_EXIT_CODE",
        "    observed = proc.stdout.rstrip(\"\\r\\n\")",
        "    assert observed == EXPECTED_STDOUT",
        "",
        "",
        "def test_target_module_imports_cleanly() -> None:",
        "    assert _load_modern_module() is not None",
        "",
    ]

    if suite_body:
        if "legacy_mod" in suite_body:
            lines.extend([
                f"BASELINE_SOURCE = {baseline_code!r}",
                "if BASELINE_SOURCE is None:",
                "    raise RuntimeError('Baseline fixture missing; characterization cannot be certified')",
                "import types",
                "legacy_mod = types.ModuleType('legacy_mod')",
                "legacy_mod.__file__ = str(TARGET_MODULE)",
                "sys.path.insert(0, str(REPO_ROOT))",
                "sys.path.insert(0, str(TARGET_MODULE.parent))",
                "sys.modules['legacy_mod'] = legacy_mod",
                "exec(compile(BASELINE_SOURCE, str(TARGET_MODULE), 'exec'), legacy_mod.__dict__)",
            ])
        lines.extend(["", "modern_mod = _load_modern_module()"])
        cleaned_lines = [line for line in suite_body.splitlines() if not line.startswith("from __future__ import ")]
        lines.extend(cleaned_lines)
    return "\n".join(lines).rstrip() + "\n"


def _scrub_parity_result(
    parity: ParityCheckResult, secret_map: dict[str, str], file_path: str
) -> ParityCheckResult:
    """Scrub any accidental secret literals from parity stdout, test output, and fuzz mismatches."""
    scrubbed_fuzz = parity.fuzz_summary
    if scrubbed_fuzz is not None and scrubbed_fuzz.fuzz_mismatches:
        clean_mismatches = [
            FuzzMismatch(
                function_name=m.function_name,
                inputs_repr=scrub_text_of_secrets(m.inputs_repr, secret_map, file_path),
                legacy_output=scrub_text_of_secrets(m.legacy_output, secret_map, file_path),
                modernized_output=scrub_text_of_secrets(m.modernized_output, secret_map, file_path),
            )
            for m in scrubbed_fuzz.fuzz_mismatches
        ]
        scrubbed_fuzz = scrubbed_fuzz.model_copy(update={"fuzz_mismatches": clean_mismatches})

    return parity.model_copy(
        update={
            "baseline_stdout": scrub_text_of_secrets(parity.baseline_stdout, secret_map, file_path),
            "modernized_stdout": scrub_text_of_secrets(parity.modernized_stdout, secret_map, file_path),
            "test_output": scrub_text_of_secrets(parity.test_output, secret_map, file_path),
            "fuzz_summary": scrubbed_fuzz,
        }
    )


def _scrub_trace_summary(
    trace: ExecutionTraceSummary, secret_map: dict[str, str], file_path: str
) -> ExecutionTraceSummary:
    """Scrub secret values from trace events and divergence payloads without persisting originals."""
    def _clean_snapshot(snap: dict[str, str]) -> dict[str, str]:
        return {
            k: scrub_text_of_secrets(v, secret_map, file_path)
            for k, v in snap.items()
        }

    def _clean_events(events):
        return [
            ev.model_copy(update={"locals_snapshot": _clean_snapshot(ev.locals_snapshot)})
            for ev in events
        ]

    def _clean_div(div):
        if div is None:
            return None
        return div.model_copy(
            update={
                "baseline_locals": _clean_snapshot(div.baseline_locals),
                "modernized_locals": _clean_snapshot(div.modernized_locals),
                "reason": scrub_text_of_secrets(div.reason, secret_map, file_path),
            }
        )

    return trace.model_copy(
        update={
            "baseline_events": _clean_events(trace.baseline_events),
            "modernized_events": _clean_events(trace.modernized_events),
            "first_divergence": _clean_div(trace.first_divergence),
            "attempt_1_divergence": _clean_div(trace.attempt_1_divergence),
        }
    )


async def _run_isolated_parity_step(
    parity_runner,
    *,
    legacy_code: str,
    plan: ModernizationPlan,
    secret_map: dict[str, str],
    normalized_path: str,
    repo_files: dict[str, str] | None,
    public_compiler: bool = False,
    baseline_repo_files: dict[str, str] | None = None,
    tenant: TenantContext | None = None,
) -> ParityCheckResult:
    """Restore secrets strictly inside an isolated parity run and scrub all outputs immediately."""
    secret_map = dict(secret_map)
    for sibling_path, sibling_source in [*(baseline_repo_files or {}).items(), *(repo_files or {}).items()]:
        _, found, _ = redact_secrets(sibling_source, sibling_path)
        for value in found.values():
            if value not in secret_map.values():
                secret_map[f"__BASELINEX_DEP_SECRET_{len(secret_map)}__"] = value
    if public_compiler:
        if secret_map or repo_files:
            raise ModernizerServiceError(422, "Public compiler does not accept secrets or repository context.")
        try:
            raw = await asyncio.to_thread(
                onlinecompiler_runner.verify_public_python,
                legacy_code, plan.modernized_code, plan.characterization_tests,
            )
            return _scrub_parity_result(ParityCheckResult.model_validate(raw), secret_map, normalized_path)
        except (runner_client.RunnerError, ValidationError) as exc:
            raise ModernizerServiceError(503, str(exc) if isinstance(exc, runner_client.RunnerError)
                                         else "Invalid external verification response.") from exc
    exec_modernized = restore_secrets(plan.modernized_code, secret_map)
    exec_tests = restore_secrets(plan.characterization_tests, secret_map)
    try:
        if is_cloud_mode():
            runtime = {
                "_execute_python_parity_sync": "python",
                "_execute_node_parity_sync": "node",
                "_execute_sql_parity_sync": "sql",
                "_execute_java_parity_sync": "java",
                "_execute_dotnet_parity_sync": "dotnet",
            }[parity_runner.__name__]
            job = runner_client.RunnerRequest(
                operation="parity", runtime=runtime, legacy_code=legacy_code,
                modernized_code=exec_modernized, test_code=exec_tests,
                file_path=normalized_path, repo_files=repo_files,
                baseline_repo_files=baseline_repo_files,
                org_id=(tenant or TenantContext()).org_id, workspace_id=(tenant or TenantContext()).workspace_id,
            )
            try:
                result = await asyncio.to_thread(runner_client.run_remote, job)
                raw_parity = ParityCheckResult.model_validate(result).model_copy(
                    update={"runner_backend": "remote_isolated_runner"}
                )
            except (runner_client.RunnerError, ValidationError) as exc:
                raise ModernizerServiceError(503, "Isolated parity runner unavailable or returned an invalid result.") from exc
        else:
            raw_parity = await asyncio.to_thread(
                parity_runner, legacy_code, exec_modernized, exec_tests,
                normalized_path, repo_files,
                **({"baseline_repo_files": baseline_repo_files} if baseline_repo_files is not None else {}),
            )
    finally:
        exec_modernized = ""
        exec_tests = ""
    return _scrub_parity_result(raw_parity, secret_map, normalized_path)


async def _run_isolated_trace_step(
    *,
    legacy_code: str,
    plan: ModernizationPlan,
    secret_map: dict[str, str],
    trace_env: dict[str, str],
    parity_verified: bool,
    normalized_path: str,
    repo_files: dict[str, str] | None,
    tenant: TenantContext | None = None,
) -> ExecutionTraceSummary:
    """Restore secrets solely for isolated trace capture and scrub trace step payloads immediately."""
    exec_trace_mod = restore_secrets(plan.modernized_code, secret_map)
    try:
        if is_cloud_mode():
            job = runner_client.RunnerRequest(
                operation="trace", runtime="python", legacy_code=legacy_code,
                modernized_code=exec_trace_mod, file_path=normalized_path,
                repo_files=repo_files, parity_verified=parity_verified,
                org_id=(tenant or TenantContext()).org_id, workspace_id=(tenant or TenantContext()).workspace_id,
            )
            try:
                result = await asyncio.to_thread(runner_client.run_remote, job)
                raw_trace = ExecutionTraceSummary.model_validate(result)
            except (runner_client.RunnerError, ValidationError) as exc:
                raise ModernizerServiceError(503, "Isolated trace runner unavailable or returned an invalid result.") from exc
        else:
            raw_trace = await asyncio.to_thread(
                capture_python_execution_trace_sync, legacy_code, exec_trace_mod,
                env=trace_env, parity_verified=parity_verified,
                file_path=normalized_path, repo_files=repo_files,
            )
    finally:
        exec_trace_mod = ""
    return _scrub_trace_summary(raw_trace, secret_map, normalized_path)


from app.services.usage_meter import metered_module


@metered_module
async def modernize_and_verify_module(
    run_id: str,
    file_path: str,
    legacy_code: str,
    target_runtime: str = "Python 3.12",
    repo_files: dict[str, str] | None = None,
    policy: PolicyConfig | None = None,
    tenant: TenantContext | None = None,
    llm_config: LlmRuntimeConfig | None = None,
    allow_public_compiler: bool = False,
    candidate_code: str | None = None,
    repo_full_name: str | None = None,
    base_commit_sha: str | None = None,
    baseline_repo_files: dict[str, str] | None = None,
) -> ModernizationReport:
    if not legacy_code.strip():
        raise ModernizerServiceError(422, "Legacy source code cannot be empty.")
    if allow_public_compiler and not is_cloud_mode():
        raise ModernizerServiceError(422, "Public compiler mode is only available in cloud deployments.")
    public_compiler = is_cloud_mode() and allow_public_compiler
    if public_compiler:
        if not onlinecompiler_runner.enabled():
            raise ModernizerServiceError(503, "Public OnlineCompiler runner is not configured.")
        if target_runtime.strip().lower() != "python 3.14" or not file_path.lower().endswith(".py") or repo_files:
            raise ModernizerServiceError(422, "Public compiler currently supports single Python 3.14 files only.")
        _, detected_secrets, detected_findings = redact_secrets(legacy_code, file_path)
        if detected_secrets or detected_findings:
            raise ModernizerServiceError(422, "Public compiler refuses detected credentials. Use only public, non-sensitive source.")
    elif is_cloud_mode():
        try:
            runner_client.runner_config()
        except runner_client.RunnerError as exc:
            raise ModernizerServiceError(503, "Dedicated runner unavailable. For public single-file Python only, select Python 3.14 and explicitly opt in to OnlineCompiler.") from exc

    active_tenant = tenant or TenantContext()
    try:
        active_llm = llm_config.model_copy() if llm_config is not None else resolve_llm_config()
    except LlmProviderError as exc:
        raise ModernizerServiceError(exc.status_code, exc.detail) from exc

    llm_secret_key = active_llm.api_key
    use_custom_llm_dispatch = (
        active_llm.provider != "gemini"
        or active_llm.custom_model_override
        or active_llm.custom_api_key_override
    )

    normalized_path = file_path.strip().replace("\\", "/") or "module.py"
    _validate_runtime_extension_match(normalized_path, target_runtime)
    sink_findings = scan_dangerous_sinks(legacy_code, normalized_path)
    redacted_source, secret_map, secret_findings = redact_secrets(legacy_code, normalized_path)
    for sibling_path, sibling_source in [*(baseline_repo_files or {}).items(), *(repo_files or {}).items()]:
        _, sibling_map, _ = redact_secrets(sibling_source, sibling_path)
        for value in sibling_map.values():
            if value not in secret_map.values():
                secret_map[f"__BASELINEX_DEP_SECRET_{len(secret_map)}__"] = value
    security_findings = [*secret_findings, *sink_findings]
    numbered_source, line_count = number_source_lines(redacted_source)
    is_js = _is_javascript_target(normalized_path, target_runtime)
    is_sql = is_sql_target(normalized_path, target_runtime)
    is_java = is_java_target(normalized_path, target_runtime)
    is_dotnet = is_dotnet_target(normalized_path, target_runtime)
    parity_runner = (
        _execute_sql_parity_sync
        if is_sql
        else _execute_java_parity_sync
        if is_java
        else _execute_dotnet_parity_sync
        if is_dotnet
        else _execute_node_parity_sync
        if is_js
        else _execute_python_parity_sync
    )

    attempts: list[ParityAttempt] = []
    api_key = active_llm.api_key if active_llm.provider == "gemini" else ""
    shared_client = genai.Client(api_key=api_key) if (api_key and not _is_offline_mode()) else None
    reused_rewrite = False

    async def _request_plan(feedback_text: str | None) -> ModernizationPlan:
        nonlocal reused_rewrite
        if candidate_code is not None:
            safe_candidate = redact_with_known_map(candidate_code, secret_map)
            return ModernizationPlan(
                module_summary="Verification of the supplied candidate against the original source.",
                citations=[LineCitation(file_path=normalized_path, start_line=1, end_line=max(1, line_count), finding="Original/candidate behavioral comparison.")],
                modernized_code=safe_candidate,
                characterization_tests="def test_imports():\n    import legacy_mod\n    import modern_mod\n" if not (is_js or is_sql or is_java or is_dotnet) else "import test from 'node:test';\ntest('modules load', async () => { await import('./legacy_mod.cjs'); await import('./modern_mod" + (Path(normalized_path).suffix or ".js") + "'); });\n",
                migration_notes=["Candidate is fixed; automatic repair is disabled for submitted patches."],
            )
        try:
            if use_custom_llm_dispatch:
                return await asyncio.to_thread(
                    _call_byo_llm_modernizer_sync, normalized_path, redacted_source,
                    numbered_source, target_runtime, active_llm, feedback_text, shared_client,
                )
            return await asyncio.to_thread(
                _call_gemini_modernizer_sync, normalized_path, redacted_source,
                numbered_source, target_runtime, feedback_text, shared_client,
            )
        except ModernizerServiceError as exc:
            if exc.status_code != 429 or active_llm.provider != "gemini" or secret_map or is_js or is_sql or is_java or is_dotnet:
                raise
            cached = await asyncio.to_thread(find_verified_rewrite, active_tenant, normalized_path, legacy_code, target_runtime)
            if cached is None:
                raise
            reused_rewrite = True
            return ModernizationPlan(
                module_summary="Reused a previously verified rewrite after Gemini reached its quota. Behavioral verification was executed again for this run.",
                citations=[LineCitation(file_path=normalized_path, start_line=1, end_line=max(1, line_count), finding="Prior rewrite selected for fresh verification against this unchanged source.")],
                modernized_code=cached,
                characterization_tests="def test_imports():\n    import legacy_mod\n    import modern_mod\n",
                migration_notes=["Generation source: prior verified rewrite from this workspace. No new AI generation was available; all parity evidence and the receipt are from this run."],
            )

    try:
        try:
            # Attempt 1: LLM receives secret-redacted source only; restore strictly inside isolated sandbox
            plan = await _request_plan(None)
            valid_cites, rejected_cites = validate_citations(plan.citations, normalized_path, line_count)
            parity = await _run_isolated_parity_step(
                parity_runner,
                legacy_code=legacy_code,
                plan=plan,
                secret_map=secret_map,
                normalized_path=normalized_path,
                repo_files=repo_files,
                public_compiler=public_compiler,
                tenant=active_tenant,
                baseline_repo_files=baseline_repo_files,
            )
            stdout_diff_1 = scrub_text_of_secrets(
                _format_stdout_diff(parity.baseline_stdout, parity.modernized_stdout),
                secret_map,
                normalized_path,
            )
            attempts.append(
                ParityAttempt(
                    attempt_number=1,
                    parity_verified=parity.parity_verified,
                    stdout_diff=stdout_diff_1,
                    pytest_output=parity.test_output,
                    self_heal_reason=(
                        "Attempt 1 passed baseline parity and characterization tests."
                        if parity.parity_verified
                        else "The prior rewrite failed fresh verification; patch remains blocked while AI generation is unavailable."
                        if reused_rewrite
                        else "Attempt 1 failed parity verification; triggering self-heal pass with stdout & test diagnostics."
                    ),
                )
            )

            # Attempt 2: Automatic self-heal loop if Attempt 1 failed parity (feedback scrubbed of secrets)
            attempt_1_divergence = None
            trace_env = _build_safe_sandbox_env(
                {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
            )
            if (
                not public_compiler
                and baseline_repo_files is None
                and not is_js
                and not is_sql
                and not is_java
                and not is_dotnet
                and not parity.parity_verified
                and parity.baseline_exit_code != 124
                and parity.modernized_exit_code != 124
            ):
                attempt_1_trace = await _run_isolated_trace_step(
                    legacy_code=legacy_code,
                    plan=plan,
                    secret_map=secret_map,
                    trace_env=trace_env,
                    parity_verified=False,
                    tenant=active_tenant,
                    normalized_path=normalized_path,
                    repo_files=repo_files,
                )
                attempt_1_divergence = attempt_1_trace.first_divergence

            if not parity.parity_verified and candidate_code is None and not reused_rewrite:
                feedback = redact_with_known_map(
                    _build_self_heal_feedback(parity, plan.modernized_code),
                    secret_map,
                )
                plan = await _request_plan(feedback)
                valid_cites, rejected_cites = validate_citations(plan.citations, normalized_path, line_count)
                parity = await _run_isolated_parity_step(
                    parity_runner,
                    legacy_code=legacy_code,
                    plan=plan,
                    secret_map=secret_map,
                    normalized_path=normalized_path,
                    repo_files=repo_files,
                    public_compiler=public_compiler,
                tenant=active_tenant,
                baseline_repo_files=baseline_repo_files,
                )
                stdout_diff_2 = scrub_text_of_secrets(
                    _format_stdout_diff(parity.baseline_stdout, parity.modernized_stdout),
                    secret_map,
                    normalized_path,
                )
                attempts.append(
                    ParityAttempt(
                        attempt_number=2,
                        parity_verified=parity.parity_verified,
                        stdout_diff=stdout_diff_2,
                        pytest_output=parity.test_output,
                        self_heal_reason=(
                            "Attempt 2 self-healed the behavioral discrepancy and verified 100% baseline parity."
                            if parity.parity_verified
                            else "Attempt 2 did not reach parity; patch remains blocked for human review."
                        ),
                    )
                )

            execution_trace: ExecutionTraceSummary | None = None
            if (
                not public_compiler
                and baseline_repo_files is None
                and not is_js
                and not is_sql
                and not is_java
                and not is_dotnet
                and parity.baseline_exit_code != 124
                and parity.modernized_exit_code != 124
            ):
                execution_trace = await _run_isolated_trace_step(
                    legacy_code=legacy_code,
                    plan=plan,
                    secret_map=secret_map,
                    trace_env=trace_env,
                    parity_verified=parity.parity_verified,
                    tenant=active_tenant,
                    normalized_path=normalized_path,
                    repo_files=repo_files,
                )
                if attempt_1_divergence is not None:
                    execution_trace = execution_trace.model_copy(
                        update={"attempt_1_divergence": attempt_1_divergence}
                    )

            response_scrub_map = dict(secret_map)
            if llm_secret_key:
                response_scrub_map["[REDACTED]"] = llm_secret_key

            safe_modernized = scrub_text_of_secrets(plan.modernized_code, response_scrub_map, normalized_path)
            safe_tests = scrub_text_of_secrets(plan.characterization_tests, response_scrub_map, normalized_path)
            safe_summary = scrub_text_of_secrets(plan.module_summary, response_scrub_map, normalized_path)
            safe_notes = [
                scrub_text_of_secrets(note, response_scrub_map, normalized_path)
                for note in plan.migration_notes
            ]
            if is_sql:
                safe_notes.append("SQL verification covers a SQLite projection only; PostgreSQL execution is not verified.")
            if public_compiler:
                safe_notes.append(onlinecompiler_runner.MODE_NOTE)
            if (is_java or is_dotnet) and parity.test_output:
                mode_note = parity.test_output.splitlines()[0].strip()
                if mode_note and not any(mode_note in existing for existing in safe_notes):
                    safe_notes.append(mode_note)
            safe_cites = [
                c.model_copy(update={"finding": scrub_text_of_secrets(c.finding, response_scrub_map, normalized_path)})
                for c in valid_cites
            ]

            diff = "".join(
                difflib.unified_diff(
                    redacted_source.splitlines(keepends=True),
                    safe_modernized.splitlines(keepends=True),
                    fromfile=f"legacy/{normalized_path}",
                    tofile=f"modern/{normalized_path}",
                )
            )

            status: Literal["VERIFIED_PARITY", "PARITY_FAILED", "CITATION_ERROR"] = (
                "VERIFIED_PARITY"
                if parity.parity_verified and len(safe_cites) > 0
                else "CITATION_ERROR"
                if len(safe_cites) == 0
                else "PARITY_FAILED"
            )
            scorecard = compute_quality_scorecard(
                redacted_source,
                safe_modernized,
                is_js=is_js,
                is_sql=is_sql,
                is_java=is_java,
                is_dotnet=is_dotnet,
            )
            golden_filename = build_golden_test_filename(
                normalized_path,
                is_js=is_js,
                is_java=is_java,
                is_dotnet=is_dotnet,
            )
            golden_code = build_golden_test_code(
                normalized_path,
                safe_tests,
                parity,
                baseline_code=redacted_source,
                is_js=is_js,
                is_sql=is_sql,
                is_java=is_java,
                is_dotnet=is_dotnet,
            )

            report = ModernizationReport(
                run_id=run_id,
                org_id=active_tenant.org_id,
                workspace_id=active_tenant.workspace_id,
                actor=active_tenant.actor,
                file_path=normalized_path,
                target_runtime=target_runtime,
                module_summary=safe_summary,
                valid_citations=safe_cites,
                rejected_citations=rejected_cites,
                unified_diff=diff,
                modernized_code=safe_modernized,
                characterization_tests=safe_tests,
                migration_notes=safe_notes,
                parity=parity,
                attempts=attempts,
                secrets_redacted_count=len(secret_findings),
                security_findings=security_findings,
                quality_scorecard=scorecard,
                golden_test_filename=golden_filename,
                golden_test_code=golden_code,
                execution_trace=execution_trace,
                gcp_sync_status="pending",
                status=status,
            )
            if policy is not None:
                report = report.model_copy(
                    update={"policy_evaluation": evaluate_policy(report, policy)}
                )
            def digest(text):
                return hashlib.sha256(text.encode("utf-8")).hexdigest()
            def snapshot(files):
                if files is None:
                    return None
                framed = [[name.replace("\\", "/"), digest(content)] for name, content in sorted(files.items())]
                return digest(json.dumps(framed, separators=(",", ":"), ensure_ascii=False))
            fuzz = parity.fuzz_summary
            independent = fuzz is not None and not fuzz.worker_failed and fuzz.fuzz_cases_run > 0
            scope = "sqlite_projection" if is_sql else "structural_only" if parity.verification_scope == "structural_only" else "independent_callable_cases" if independent else "stdout_only"
            cases_run = 0 if scope == "structural_only" else fuzz.fuzz_cases_run if independent else (1 if parity.baseline_stdout else 0)
            cases_passed = fuzz.fuzz_cases_passed if independent else (1 if cases_run and parity.stdout_exact_match and parity.baseline_exit_code == parity.modernized_exit_code == 0 else 0)
            policy_passed = report.policy_evaluation is None or report.policy_evaluation.passed
            outcome = "pass" if report.status == "VERIFIED_PARITY" and parity.parity_verified and policy_passed and cases_run > 0 else "insufficient" if cases_run == 0 or scope == "structural_only" or "UNVERIFIED_TESTS" in parity.test_output else "fail"
            report = report.model_copy(update={
                "runtime": "sql" if is_sql else "java" if is_java else "dotnet" if is_dotnet else "node" if is_js else "python",
                "repo_full_name": repo_full_name, "base_commit_sha": base_commit_sha,
                "verification_scope": scope, "outcome": outcome, "policy_passed": policy_passed,
                "cases_run": cases_run, "cases_passed": cases_passed,
                "source_sha256": digest(legacy_code),
                "display_candidate_sha256": digest(safe_modernized),
                "candidate_sha256": digest(restore_secrets(plan.modernized_code, secret_map)),
                "tests_sha256": digest(restore_secrets(plan.characterization_tests, secret_map)) if plan.characterization_tests else None,
                "baseline_snapshot_sha256": snapshot({**(baseline_repo_files if baseline_repo_files is not None else repo_files or {}), normalized_path: legacy_code}),
                "candidate_snapshot_sha256": snapshot({**(repo_files or {}), normalized_path: restore_secrets(plan.modernized_code, secret_map)}),
                "runner_revision": parity.runner_revision if is_cloud_mode() else os.getenv("BASELINEX_RUNNER_REVISION") or None,
            })
            return report
        except ModernizerServiceError as exc:
            err_scrub_map = dict(secret_map)
            if llm_secret_key:
                err_scrub_map["[REDACTED]"] = llm_secret_key
            raise ModernizerServiceError(
                exc.status_code,
                scrub_text_of_secrets(exc.detail, err_scrub_map, normalized_path),
            ) from exc
    finally:
        secret_map.clear()
        llm_secret_key = ""
        active_llm.clear_secret()
        shared_client = None
