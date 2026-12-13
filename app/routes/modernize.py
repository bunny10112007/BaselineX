import asyncio
import hashlib
import json
import os
import shutil
import time
import uuid
from collections.abc import AsyncIterator
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Literal
from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.cloud.gcp_sync import sync_modernization_audit_to_gcp
from app.core import is_cloud_mode
from app.core.auth import AUTH_ERROR_DETAIL, require_api_key
from app.core.github_access import require_github_session_user, verify_github_repo_access
from app.core.tenant import TenantContext, get_tenant_context
from app.services.llm_provider import (
    LlmProviderError,
    LlmRuntimeConfig,
    enforce_ai_readiness_if_required,
    get_llm_config,
    get_llm_readiness_status,
)
from app.services.modernizer import (
    SAMPLE_LEGACY_CODE,
    SAMPLE_LEGACY_FILE,
    SAMPLE_LEGACY_JS_CODE,
    SAMPLE_LEGACY_JS_FILE,
    SAMPLE_LEGACY_SQL_CODE,
    SAMPLE_LEGACY_SQL_FILE,
    ModernizationReport,
    ModernizerServiceError,
    ParityCheckResult,
    _is_javascript_target,
    build_golden_test_code,
    build_golden_test_filename,
    modernize_and_verify_module,
)
from app.services.policy_engine import (
    DEFAULT_BASELINE_POLICY_YAML,
    PolicyConfig,
    PolicyEvaluation,
    PolicyParseError,
    parse_policy_yaml,
)
from app.services.enterprise_modernizer import (
    SAMPLE_LEGACY_CSHARP_CODE,
    SAMPLE_LEGACY_CSHARP_FILE,
    SAMPLE_LEGACY_JAVA_CODE,
    SAMPLE_LEGACY_JAVA_FILE,
    is_dotnet_target,
    is_java_target,
)
from app.services.shadow_wrapper import ShadowWrapperBundle, generate_shadow_wrapper
from app.services.sql_modernizer import is_sql_target
from app.services.usage_meter import (
    QuotaExceededError,
    enforce_monthly_module_quota,
    record_usage_event,
)
from app.services.pr_exporter import (
    GitHubPrResult,
    PrExporterError,
    PrMarkdownExport,
    build_pr_markdown,
    build_pr_title,
    create_github_pr,
)
from app.services.receipt_store import (
    ReceiptOutcome,
    ReceiptStoreError,
    VerificationReceipt,
    VerificationScope,
    get_receipt,
    save_receipt,
)
from app.services.repo_scanner import (
    MAX_ZIP_BYTES,
    RepoScanError,
    RepoScanResponse,
    scan_github_repo,
    scan_zip_archive_sync,
)

router = APIRouter(prefix="/api/modernize", tags=["modernize"])


def _require_non_blank(value: str, field_name: str) -> str:
    if not value.strip():
        raise ValueError(f"{field_name} must not be empty or whitespace only.")
    return value


def _validate_repo_files(repo_files: dict[str, str] | None) -> dict[str, str] | None:
    if repo_files is None:
        return None
    if len(repo_files) > 200:
        raise ValueError("repo_files cannot exceed 200 entries.")
    cleaned: dict[str, str] = {}
    for raw_key, content in repo_files.items():
        key = raw_key.strip()
        if not key or len(key) > 400 or "\x00" in key:
            raise ValueError(f"Invalid repo_files relative path: {raw_key!r}")
        if key.startswith(("/", "\\")):
            raise ValueError(f"repo_files path must be relative: {raw_key!r}")
        if PureWindowsPath(key).drive or (len(key) >= 2 and key[1] == ":"):
            raise ValueError(f"repo_files path must not include a drive prefix: {raw_key!r}")
        norm = key.replace("\\", "/")
        if any(part == ".." for part in PurePosixPath(norm).parts):
            raise ValueError(f"repo_files path must not contain '..': {raw_key!r}")
        if len(content) > 100_000:
            raise ValueError(f"repo_files entry '{norm}' exceeds 100,000 character limit.")
        cleaned[norm] = content
    return cleaned


class ModernizeRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    file_path: str = Field(min_length=1, max_length=400)
    legacy_code: str = Field(min_length=1, max_length=50_000)
    target_runtime: str = Field(default="Python 3.12", min_length=2, max_length=64)
    repo_files: dict[str, str] | None = None
    policy_yaml: str | None = Field(default=None, max_length=20_000)
    allow_public_compiler: bool = False

    @field_validator("file_path")
    @classmethod
    def _validate_file_path(cls, value: str) -> str:
        return _require_non_blank(value, "file_path").strip()

    @field_validator("legacy_code")
    @classmethod
    def _validate_legacy_code(cls, value: str) -> str:
        return _require_non_blank(value, "legacy_code")

    @field_validator("target_runtime")
    @classmethod
    def _validate_runtime(cls, value: str) -> str:
        return _require_non_blank(value, "target_runtime").strip()

    @field_validator("repo_files")
    @classmethod
    def _validate_repo_files_map(cls, value: dict[str, str] | None) -> dict[str, str] | None:
        return _validate_repo_files(value)


class ApplyPatchRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    target_path: str = Field(min_length=1, max_length=400)
    modernized_code: str = Field(min_length=1, max_length=50_000)
    policy_evaluation: PolicyEvaluation | None = None

    @field_validator("target_path")
    @classmethod
    def _validate_target_path(cls, value: str) -> str:
        return _require_non_blank(value, "target_path").strip()

    @field_validator("modernized_code")
    @classmethod
    def _validate_modernized_code(cls, value: str) -> str:
        return _require_non_blank(value, "modernized_code")


class ApplyPatchResponse(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    applied_path: str
    backup_path: str | None = None
    bytes_written: int


class BatchFileItem(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    relative_path: str = Field(min_length=1, max_length=400)
    source_code: str = Field(default="", max_length=50_000)
    target_runtime: str = Field(default="Python 3.12", min_length=2, max_length=64)

    @field_validator("relative_path")
    @classmethod
    def _validate_relative_path(cls, value: str) -> str:
        return _require_non_blank(value, "relative_path").strip()

    @field_validator("target_runtime")
    @classmethod
    def _validate_batch_runtime(cls, value: str) -> str:
        return _require_non_blank(value, "target_runtime").strip()


class BatchStreamRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    files: list[BatchFileItem] = Field(min_length=1, max_length=100)
    stop_on_failure: bool = True
    repo_files: dict[str, str] | None = None
    policy_yaml: str | None = Field(default=None, max_length=20_000)

    @field_validator("repo_files")
    @classmethod
    def _validate_batch_repo_files(cls, value: dict[str, str] | None) -> dict[str, str] | None:
        return _validate_repo_files(value)


def _format_sse(event: str, payload: dict[str, object]) -> str:
    """Serialize one Server-Sent Event frame with JSON payload."""
    return f"event: {event}\ndata: {json.dumps(payload)}\n\n"


class ModernizeRunResponse(ModernizationReport):
    """Backwards-compatible ModernizationReport extended with server-issued receipt_id and evidence fields."""

    receipt_id: str | None = None
    runtime: str | None = None
    verification_scope: VerificationScope | None = None
    outcome: ReceiptOutcome | None = None
    cases_run: int | None = None
    cases_passed: int | None = None
    runner_revision: str | None = None
    source_sha256: str | None = None
    display_candidate_sha256: str | None = None
    candidate_sha256: str | None = None


def _sha256_utf8(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _resolve_runtime_name(file_path: str, target_runtime: str) -> str:
    if is_sql_target(file_path, target_runtime):
        return "sql"
    if is_java_target(file_path, target_runtime):
        return "java"
    if is_dotnet_target(file_path, target_runtime):
        return "dotnet"
    if _is_javascript_target(file_path, target_runtime):
        return "node"
    return "python"


def _opt_str(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _resolve_legacy_scope(
    report: ModernizationReport,
    file_path: str = "",
    target_runtime: str = "",
) -> str:
    explicit_legacy = getattr(report, "runtime_scope", None)
    if explicit_legacy in {"executable", "sqlite_projection", "structural_only"}:
        return str(explicit_legacy)
    effective_file = _opt_str(getattr(report, "file_path", None)) or file_path
    effective_runtime = _opt_str(getattr(report, "target_runtime", None)) or target_runtime
    if is_sql_target(effective_file, effective_runtime):
        return "sqlite_projection"
    parity = getattr(report, "parity", None)
    test_output = _opt_str(getattr(parity, "test_output", None)) if parity is not None else None
    if (
        is_java_target(effective_file, effective_runtime)
        or is_dotnet_target(effective_file, effective_runtime)
    ) and "structural_offline_fallback" in (test_output or ""):
        return "structural_only"
    return "executable"


def _resolve_case_counts(
    report: ModernizationReport,
    legacy_scope: str,
) -> tuple[int, int]:
    explicit_run = getattr(report, "cases_run", None)
    explicit_passed = getattr(report, "cases_passed", None)
    if type(explicit_run) is int and type(explicit_passed) is int:
        return max(explicit_run, 0), max(0, min(explicit_passed, max(explicit_run, 0)))

    if legacy_scope == "structural_only":
        return 0, 0
    parity = getattr(report, "parity", None)
    parity_verified = getattr(parity, "parity_verified", None) is True
    if legacy_scope == "sqlite_projection":
        return (1, 1 if parity_verified else 0) if getattr(parity, "baseline_stdout", "") else (0, 0)

    fuzz = getattr(parity, "fuzz_summary", None) if parity is not None else None
    fuzz_run = getattr(fuzz, "fuzz_cases_run", None) if fuzz is not None else None
    fuzz_passed = getattr(fuzz, "fuzz_cases_passed", None) if fuzz is not None else None
    if (
        fuzz is not None
        and getattr(fuzz, "worker_failed", None) is False
        and type(fuzz_run) is int
        and type(fuzz_passed) is int
        and fuzz_run > 0
    ):
        return fuzz_run, max(0, min(fuzz_passed, fuzz_run))

    baseline_exit = getattr(parity, "baseline_exit_code", None) if parity is not None else None
    modernized_exit = getattr(parity, "modernized_exit_code", None) if parity is not None else None
    if getattr(parity, "baseline_stdout", ""):
        passed = int(parity_verified and baseline_exit == modernized_exit == 0 and getattr(parity, "stdout_exact_match", False) is True)
        return 1, passed

    return 0, 0


def _resolve_verification_scope(
    report: ModernizationReport,
    legacy_scope: str,
    cases_run: int,
) -> VerificationScope:
    explicit_scope = getattr(report, "verification_scope", None)
    if explicit_scope in {
        "independent_callable_cases",
        "stdout_only",
        "sqlite_projection",
        "structural_only",
    }:
        return explicit_scope
    if legacy_scope == "sqlite_projection":
        return "sqlite_projection"
    if legacy_scope == "structural_only":
        return "structural_only"
    if legacy_scope == "executable":
        fuzz = getattr(getattr(report, "parity", None), "fuzz_summary", None)
        if fuzz is not None and getattr(fuzz, "worker_failed", True) is False and getattr(fuzz, "fuzz_cases_run", 0) > 0:
            return "independent_callable_cases"
        return "stdout_only" if cases_run >= 1 else "structural_only"
    return "structural_only"


def _build_receipt_payload(
    report: ModernizationReport,
    legacy_code: str,
    *,
    fallback_run_id: str = "",
    fallback_file_path: str = "",
    fallback_target_runtime: str = "",
) -> dict[str, Any]:
    effective_run_id = _opt_str(getattr(report, "run_id", None)) or fallback_run_id or uuid.uuid4().hex[:12]
    effective_file_path = _opt_str(getattr(report, "file_path", None)) or fallback_file_path or "module.py"
    effective_target_runtime = _opt_str(getattr(report, "target_runtime", None)) or fallback_target_runtime or "Python 3.12"
    effective_modernized = _opt_str(getattr(report, "modernized_code", None))
    if effective_modernized is None:
        effective_modernized = legacy_code
    effective_tests = _opt_str(getattr(report, "characterization_tests", None)) or ""

    source_sha256 = _opt_str(getattr(report, "source_sha256", None)) or _sha256_utf8(legacy_code)
    display_candidate_sha256 = _opt_str(getattr(report, "display_candidate_sha256", None)) or _sha256_utf8(
        effective_modernized
    )
    deployable_code = _opt_str(getattr(report, "deployable_code", None))
    candidate_sha256 = (
        _opt_str(getattr(report, "candidate_sha256", None))
        or (
            _sha256_utf8(deployable_code)
            if deployable_code is not None
            else display_candidate_sha256
        )
    )
    tests_sha256 = _opt_str(getattr(report, "tests_sha256", None)) or (
        _sha256_utf8(effective_tests) if effective_tests else None
    )

    policy_eval = getattr(report, "policy_evaluation", None)
    explicit_policy_passed = getattr(policy_eval, "passed", None) if policy_eval is not None else None
    policy_passed = explicit_policy_passed if isinstance(explicit_policy_passed, bool) else True

    legacy_scope = _resolve_legacy_scope(report, effective_file_path, effective_target_runtime)
    cases_run, cases_passed = _resolve_case_counts(report, legacy_scope)
    verification_scope = _resolve_verification_scope(report, legacy_scope, cases_run)
    if verification_scope == "structural_only":
        cases_run, cases_passed = 0, 0

    report_status = _opt_str(getattr(report, "status", None))
    explicit_outcome = getattr(report, "outcome", None)
    parity = getattr(report, "parity", None)
    if explicit_outcome in {"fail", "insufficient", "unavailable"}:
        outcome: ReceiptOutcome = explicit_outcome
    elif (
        report_status == "VERIFIED_PARITY"
        and getattr(parity, "parity_verified", False) is True
        and verification_scope != "structural_only"
        and cases_run >= 1
        and cases_passed == cases_run
        and policy_passed
    ):
        outcome = "pass"
    elif cases_run == 0:
        outcome = "insufficient"
    else:
        outcome = "fail"

    runner_revision = _opt_str(getattr(report, "runner_revision", None))
    parity = getattr(report, "parity", None)
    runner_backend = _opt_str(getattr(parity, "runner_backend", None)) if parity is not None else None
    if runner_revision is None and runner_backend == "remote_isolated_runner":
        runner_revision = os.getenv("BASELINEX_RUNNER_IMAGE", "").strip() or None

    return {
        "schema_version": 1,
        "run_id": effective_run_id,
        "file_path": effective_file_path,
        "repo_full_name": _opt_str(getattr(report, "repo_full_name", None)),
        "base_commit_sha": _opt_str(getattr(report, "base_commit_sha", None)),
        "source_sha256": source_sha256,
        "display_candidate_sha256": display_candidate_sha256,
        "candidate_sha256": candidate_sha256,
        "tests_sha256": tests_sha256,
        "baseline_snapshot_sha256": _opt_str(getattr(report, "baseline_snapshot_sha256", None)),
        "candidate_snapshot_sha256": _opt_str(getattr(report, "candidate_snapshot_sha256", None)),
        "runtime": _opt_str(getattr(report, "runtime", None))
        or _resolve_runtime_name(effective_file_path, effective_target_runtime),
        "verification_scope": verification_scope,
        "outcome": outcome,
        "cases_run": cases_run,
        "cases_passed": cases_passed,
        "policy_passed": policy_passed,
        "runner_revision": runner_revision,
    }


def _build_batch_error_report(
    item: BatchFileItem,
    detail: str,
    tenant: TenantContext | None = None,
) -> ModernizeRunResponse:
    """Construct a structured PARITY_FAILED report if a batch item errors mid-stream."""
    active_tenant = tenant or TenantContext()
    return ModernizeRunResponse(
        run_id=uuid.uuid4().hex[:12],
        org_id=active_tenant.org_id,
        workspace_id=active_tenant.workspace_id,
        actor=active_tenant.actor,
        file_path=item.relative_path,
        target_runtime=item.target_runtime,
        module_summary=detail,
        valid_citations=[],
        rejected_citations=[],
        unified_diff="",
        modernized_code=item.source_code,
        characterization_tests="",
        migration_notes=[detail],
        parity=ParityCheckResult(
            baseline_exit_code=1,
            modernized_exit_code=1,
            baseline_stdout="",
            modernized_stdout="",
            stdout_exact_match=False,
            tests_passed=False,
            parity_verified=False,
            runner_backend="local_sandbox",
            test_output=detail,
        ),
        attempts=[],
        duration_ms=0.0,
        gcp_sync_status="skipped",
        status="PARITY_FAILED",
        receipt_id=None,
    )


async def _execute_and_record_run(
    file_path: str,
    legacy_code: str,
    target_runtime: str,
    repo_files: dict[str, str] | None = None,
    policy: PolicyConfig | None = None,
    tenant: TenantContext | None = None,
    llm_config: LlmRuntimeConfig | None = None,
    allow_public_compiler: bool = False,
) -> ModernizeRunResponse:
    """Run single-module parity verification, persist a server receipt, and record telemetry."""
    active_tenant = tenant or TenantContext()
    if llm_config is not None:
        enforce_ai_readiness_if_required(llm_config)
    await asyncio.to_thread(enforce_monthly_module_quota, active_tenant)

    run_id = uuid.uuid4().hex[:12]
    started = time.perf_counter()
    report = await modernize_and_verify_module(
        run_id=run_id,
        file_path=file_path,
        legacy_code=legacy_code,
        target_runtime=target_runtime,
        repo_files=repo_files,
        policy=policy,
        tenant=active_tenant,
        llm_config=llm_config,
        allow_public_compiler=allow_public_compiler,
    )
    duration_ms = round((time.perf_counter() - started) * 1000.0, 2)
    report_with_timing = report.model_copy(update={"duration_ms": duration_ms})

    receipt_payload = _build_receipt_payload(
        report_with_timing,
        legacy_code,
        fallback_run_id=run_id,
        fallback_file_path=file_path,
        fallback_target_runtime=target_runtime,
    )
    receipt_id = await asyncio.to_thread(save_receipt, active_tenant, receipt_payload)

    sync_meta = await asyncio.to_thread(
        sync_modernization_audit_to_gcp,
        run_id,
        report_with_timing.model_dump() if isinstance(report_with_timing, BaseModel) else {},
        _opt_str(getattr(report_with_timing, "unified_diff", None)) or "",
    )
    await asyncio.to_thread(
        record_usage_event,
        org_id=active_tenant.org_id,
        workspace_id=active_tenant.workspace_id,
        verified_modules=0,  # The modernizer already settles its reserved module atomically.
        parity_runs=1,
    )
    report_with_sync = report_with_timing.model_copy(
        update={"gcp_sync_status": sync_meta.get("status", "skipped")}
    )
    evidence_updates = {
        "receipt_id": receipt_id,
        "runtime": receipt_payload["runtime"],
        "verification_scope": receipt_payload["verification_scope"],
        "outcome": receipt_payload["outcome"],
        "cases_run": receipt_payload["cases_run"],
        "cases_passed": receipt_payload["cases_passed"],
        "runner_revision": receipt_payload["runner_revision"],
        "source_sha256": receipt_payload["source_sha256"],
        "display_candidate_sha256": receipt_payload["display_candidate_sha256"],
        "candidate_sha256": receipt_payload["candidate_sha256"],
    }
    if not isinstance(report_with_sync, BaseModel):
        return report_with_sync.model_copy(update=evidence_updates)
    response_payload = report_with_sync.model_dump()
    response_payload.update(evidence_updates)
    return ModernizeRunResponse(**response_payload)


def _parse_optional_policy_yaml(policy_yaml: str | None) -> PolicyConfig | None:
    if policy_yaml is None:
        return None
    try:
        return parse_policy_yaml(policy_yaml)
    except PolicyParseError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.get("/readiness")
async def get_modernize_readiness(
    llm_config: LlmRuntimeConfig = Depends(get_llm_config),
) -> dict[str, Any]:
    """Return non-secret active AI key mode and runner readiness state."""
    try:
        return get_llm_readiness_status(llm_config)
    finally:
        llm_config.clear_secret()


@router.get("/policy-default")
async def get_default_policy_yaml() -> dict[str, str]:
    return {"policy_yaml": DEFAULT_BASELINE_POLICY_YAML}


@router.get("/sample")
async def get_sample_legacy_module(
    lang: Literal["py", "js", "sql", "java", "cs"] = Query(default="py"),
) -> dict[str, str]:
    if lang == "java":
        return {
            "file_path": SAMPLE_LEGACY_JAVA_FILE,
            "legacy_code": SAMPLE_LEGACY_JAVA_CODE,
            "target_runtime": "java21",
        }
    if lang == "cs":
        return {
            "file_path": SAMPLE_LEGACY_CSHARP_FILE,
            "legacy_code": SAMPLE_LEGACY_CSHARP_CODE,
            "target_runtime": "dotnet8",
        }
    if lang == "sql":
        return {
            "file_path": SAMPLE_LEGACY_SQL_FILE,
            "legacy_code": SAMPLE_LEGACY_SQL_CODE,
            "target_runtime": "PostgreSQL 16",
        }
    if lang == "js":
        return {
            "file_path": SAMPLE_LEGACY_JS_FILE,
            "legacy_code": SAMPLE_LEGACY_JS_CODE,
            "target_runtime": "Node 22 + TypeScript",
        }
    return {
        "file_path": SAMPLE_LEGACY_FILE,
        "legacy_code": SAMPLE_LEGACY_CODE,
        "target_runtime": "Python 3.12",
    }


def _require_receipt_tenant_context(request: Request) -> TenantContext:
    """Require an authenticated user session or API key and return its locked TenantContext."""
    identity = require_api_key(request)
    if identity is None:
        raise HTTPException(
            status_code=401,
            detail=AUTH_ERROR_DETAIL,
            headers={"WWW-Authenticate": "Bearer"},
        )
    return get_tenant_context(request)


@router.get("/receipts/{receipt_id}", response_model=VerificationReceipt)
async def get_verification_receipt(
    receipt_id: str,
    tenant: TenantContext = Depends(_require_receipt_tenant_context),
) -> VerificationReceipt:
    """Fetch a server-stored verification receipt scoped strictly to the authenticated tenant."""
    try:
        return await asyncio.to_thread(get_receipt, tenant, receipt_id)
    except ReceiptStoreError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.post("/run", response_model=ModernizeRunResponse)
async def run_modernization(
    req: ModernizeRequest,
    tenant: TenantContext = Depends(get_tenant_context),
    llm_config: LlmRuntimeConfig = Depends(get_llm_config),
) -> ModernizeRunResponse:
    policy_cfg = _parse_optional_policy_yaml(req.policy_yaml)
    try:
        return await _execute_and_record_run(
            file_path=req.file_path,
            legacy_code=req.legacy_code,
            target_runtime=req.target_runtime,
            repo_files=req.repo_files,
            policy=policy_cfg,
            tenant=tenant,
            llm_config=llm_config,
            allow_public_compiler=req.allow_public_compiler,
        )
    except (ModernizerServiceError, ReceiptStoreError, LlmProviderError) as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    finally:
        llm_config.clear_secret()


@router.post("/batch-stream")
async def stream_batch_modernization(
    req: BatchStreamRequest,
    request: Request,
    tenant: TenantContext = Depends(get_tenant_context),
    llm_config: LlmRuntimeConfig = Depends(get_llm_config),
) -> StreamingResponse:
    """Modernize repository files sequentially in topological order and stream SSE progress."""
    policy_cfg = _parse_optional_policy_yaml(req.policy_yaml)
    try:
        enforce_ai_readiness_if_required(llm_config)
    except LlmProviderError as exc:
        llm_config.clear_secret()
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    await asyncio.to_thread(enforce_monthly_module_quota, tenant)
    batch_repo_files: dict[str, str] = dict(req.repo_files or {})
    for item in req.files:
        batch_repo_files[item.relative_path.replace("\\", "/")] = item.source_code

    async def _event_stream() -> AsyncIterator[str]:
        total = len(req.files)
        verified_count = 0
        failed_count = 0

        try:
            for idx, item in enumerate(req.files):
                if await request.is_disconnected():
                    return

                yield _format_sse(
                    "file_started",
                    {
                        "relative_path": item.relative_path,
                        "index": idx,
                        "total": total,
                    },
                )

                if not item.source_code.strip():
                    empty_report = _build_batch_error_report(
                        item,
                        "Skipped empty source file (no executable statements).",
                        tenant=tenant,
                    )
                    empty_sha = _sha256_utf8(item.source_code)
                    empty_receipt_id = await asyncio.to_thread(
                        save_receipt,
                        tenant,
                        {
                            "schema_version": 1,
                            "run_id": empty_report.run_id,
                            "file_path": item.relative_path,
                            "source_sha256": empty_sha,
                            "display_candidate_sha256": empty_sha,
                            "candidate_sha256": empty_sha,
                            "tests_sha256": None,
                            "runtime": _resolve_runtime_name(item.relative_path, item.target_runtime),
                            "verification_scope": "structural_only",
                            "outcome": "insufficient",
                            "cases_run": 0,
                            "cases_passed": 0,
                            "policy_passed": True,
                        },
                    )
                    empty_payload = empty_report.model_dump()
                    empty_payload.update(
                        {
                            "receipt_id": empty_receipt_id,
                            "runtime": _resolve_runtime_name(item.relative_path, item.target_runtime),
                            "verification_scope": "structural_only",
                            "outcome": "insufficient",
                            "cases_run": 0,
                            "cases_passed": 0,
                            "source_sha256": empty_sha,
                            "display_candidate_sha256": empty_sha,
                            "candidate_sha256": empty_sha,
                        }
                    )
                    empty_resp = ModernizeRunResponse(**empty_payload)
                    yield _format_sse(
                        "file_completed",
                        {
                            "relative_path": item.relative_path,
                            "status": empty_resp.status,
                            "parity_verified": False,
                            "policy_passed": True,
                            "attempts_used": 0,
                            "skipped_empty": True,
                            "receipt_id": empty_receipt_id,
                            "report": empty_resp.model_dump(),
                        },
                    )
                    continue

                try:
                    run_task = asyncio.create_task(_execute_and_record_run(
                        file_path=item.relative_path,
                        legacy_code=item.source_code,
                        target_runtime=item.target_runtime,
                        repo_files=batch_repo_files,
                        policy=policy_cfg,
                        tenant=tenant,
                        llm_config=llm_config,
                    ))
                    try:
                        while not run_task.done():
                            completed, _ = await asyncio.wait({run_task}, timeout=10.0)
                            if not completed:
                                yield ": keep-alive\n\n"
                        report = await run_task
                    finally:
                        if not run_task.done():
                            run_task.cancel()
                            await asyncio.gather(run_task, return_exceptions=True)
                except QuotaExceededError as exc:
                    yield _format_sse(
                        "batch_paused",
                        {
                            "relative_path": item.relative_path,
                            "status": "QUOTA_EXCEEDED",
                            "detail": exc.detail,
                            "used": exc.used,
                            "quota": exc.quota,
                            "verified_count": verified_count,
                            "failed_count": failed_count,
                            "total_files": total,
                        },
                    )
                    return
                except ReceiptStoreError as exc:
                    yield _format_sse(
                        "batch_paused",
                        {
                            "relative_path": item.relative_path,
                            "status": "RECEIPT_STORAGE_UNAVAILABLE",
                            "detail": exc.detail,
                            "verified_count": verified_count,
                            "failed_count": failed_count,
                            "total_files": total,
                        },
                    )
                    return
                except (ModernizerServiceError, LlmProviderError) as exc:
                    if exc.status_code == 429:
                        yield _format_sse("batch_paused", {
                            "relative_path": item.relative_path,
                            "status": "PROVIDER_RATE_LIMITED",
                            "detail": exc.detail,
                            "verified_count": verified_count,
                            "failed_count": failed_count,
                            "total_files": total,
                        })
                        return
                    report = _build_batch_error_report(item, exc.detail, tenant=tenant)

                policy_passed = (
                    report.policy_evaluation.passed
                    if report.policy_evaluation is not None
                    else True
                )
                if report.parity.parity_verified and report.status == "VERIFIED_PARITY" and policy_passed:
                    verified_count += 1
                else:
                    failed_count += 1

                yield _format_sse(
                    "file_completed",
                    {
                        "relative_path": item.relative_path,
                        "status": report.status,
                        "parity_verified": report.parity.parity_verified,
                        "policy_passed": policy_passed,
                        "attempts_used": len(report.attempts),
                        "receipt_id": report.receipt_id,
                        "report": report.model_dump(),
                    },
                )

                if req.stop_on_failure and (
                    report.status != "VERIFIED_PARITY"
                    or not report.parity.parity_verified
                    or not policy_passed
                ):
                    yield _format_sse(
                        "batch_paused",
                        {
                            "relative_path": item.relative_path,
                            "status": report.status,
                            "verified_count": verified_count,
                            "failed_count": failed_count,
                            "total_files": total,
                        },
                    )
                    return

            yield _format_sse(
                "batch_finished",
                {
                    "verified_count": verified_count,
                    "failed_count": failed_count,
                    "total_files": total,
                },
            )
        finally:
            llm_config.clear_secret()

    return StreamingResponse(
        _event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


_PROTECTED_APPLY_DIRS = {
    "app",
    "frontend",
    ".venv",
    "venv",
    ".baselinex-artifacts",
    ".git",
    ".github",
}
_PROTECTED_APPLY_FILES = {
    "dockerfile",
    "pyproject.toml",
    "uv.lock",
    "cloudbuild.yaml",
    "pytest.ini",
    ".dockerignore",
    ".gitignore",
}


def _apply_patch_sync(target_path: str, modernized_code: str) -> ApplyPatchResponse:
    workspace_root = Path(os.getcwd()).resolve()
    try:
        raw_target = Path(target_path)
        dest = (
            raw_target.resolve()
            if raw_target.is_absolute()
            else (workspace_root / raw_target).resolve()
        )
    except (OSError, ValueError) as exc:
        raise ValueError(f"Invalid target path: {target_path}") from exc

    if workspace_root not in dest.parents:
        raise PermissionError("Target path must reside inside the active workspace directory.")

    rel = dest.relative_to(workspace_root)
    rel_parts = [part.lower() for part in rel.parts]
    if (
        rel_parts[0] in _PROTECTED_APPLY_DIRS
        or rel_parts[0] in _PROTECTED_APPLY_FILES
        or any(part == ".env" or part.startswith(".env.") for part in rel_parts)
    ):
        raise ValueError(
            f"Target path '{rel.as_posix()}' points to a protected BaseLineX internal path."
        )

    if dest.is_dir():
        raise IsADirectoryError("Target path points to a directory, not a file.")

    backup_path: str | None = None
    if dest.is_file():
        bak = dest.with_name(f"{dest.name}.baselinex.bak")
        shutil.copy2(dest, bak)
        backup_path = str(bak)

    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(modernized_code, encoding="utf-8")
    return ApplyPatchResponse(
        applied_path=str(dest),
        backup_path=backup_path,
        bytes_written=len(modernized_code.encode("utf-8")),
    )


class ImportGitHubRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    repo_url: str = Field(min_length=1, max_length=400)
    branch: str | None = Field(default=None, max_length=120)


@router.post("/upload-zip", response_model=RepoScanResponse)
async def upload_repository_zip(file: UploadFile = File(...)) -> RepoScanResponse:
    filename = (file.filename or "").strip()
    if filename and not filename.lower().endswith(".zip"):
        raise HTTPException(status_code=400, detail="Only .zip repository archives are supported.")

    payload = await file.read(MAX_ZIP_BYTES + 1)
    if len(payload) > MAX_ZIP_BYTES:
        raise HTTPException(status_code=413, detail="Archive exceeds the 10 MB upload limit.")

    try:
        return await asyncio.to_thread(scan_zip_archive_sync, payload)
    except RepoScanError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.post("/import-github", response_model=RepoScanResponse)
async def import_public_github_repository(req: ImportGitHubRequest) -> RepoScanResponse:
    try:
        return await asyncio.to_thread(scan_github_repo, req.repo_url, req.branch)
    except RepoScanError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


class ExportPrMarkdownRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    report: ModernizeRunResponse
    receipt_id: str | None = Field(default=None, max_length=128)


class CreateGitHubPrRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    report: ModernizeRunResponse
    receipt_id: str | None = Field(default=None, max_length=128)
    repo_full_name: str = Field(min_length=3, max_length=200)
    base_branch: str = Field(default="main", min_length=1, max_length=120)
    github_token: str | None = Field(default=None, min_length=1, max_length=400)
    pr_title: str | None = Field(default=None, max_length=250)
    include_golden_test: bool = True

    @field_validator("repo_full_name")
    @classmethod
    def _validate_repo_name(cls, value: str) -> str:
        return _require_non_blank(value, "repo_full_name").strip()

    @field_validator("base_branch")
    @classmethod
    def _validate_base_branch(cls, value: str) -> str:
        return _require_non_blank(value, "base_branch").strip()

    @field_validator("github_token")
    @classmethod
    def _validate_github_token(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _require_non_blank(value, "github_token").strip()


async def _resolve_and_verify_pr_receipt(
    tenant: TenantContext,
    report: ModernizeRunResponse,
    explicit_receipt_id: str | None,
    *,
    allow_redacted_artifacts: bool = False,
) -> VerificationReceipt | None:
    req_rid = (explicit_receipt_id or "").strip() or None
    rep_rid = (report.receipt_id or "").strip() or None
    if req_rid and rep_rid and req_rid != rep_rid:
        raise HTTPException(
            status_code=422,
            detail="receipt_id in request body does not match report.receipt_id.",
        )
    effective_rid = req_rid or rep_rid
    if effective_rid is None:
        return None

    try:
        receipt = await asyncio.to_thread(get_receipt, tenant, effective_rid)
    except ReceiptStoreError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    if receipt.run_id != report.run_id:
        raise HTTPException(
            status_code=409,
            detail="Verification receipt run_id does not match the report; re-run verification.",
        )
    norm_report_path = report.file_path.strip().replace("\\", "/").lstrip("/")
    norm_receipt_path = receipt.file_path.strip().replace("\\", "/").lstrip("/")
    if norm_report_path != norm_receipt_path:
        raise HTTPException(
            status_code=409,
            detail="Verification receipt file_path does not match the report; re-run verification.",
        )

    deployable = getattr(report, "deployable_code", None)
    candidate_text = deployable if isinstance(deployable, str) else report.modernized_code
    if _sha256_utf8(report.modernized_code) != receipt.display_candidate_sha256:
        raise HTTPException(
            status_code=409,
            detail="Displayed candidate code was modified after verification; re-run verification.",
        )
    if _sha256_utf8(candidate_text) != receipt.candidate_sha256 and not allow_redacted_artifacts:
        raise HTTPException(
            status_code=409,
            detail="Deployable candidate code was modified after verification; re-run verification.",
        )
    if receipt.tests_sha256 is not None:
        if _sha256_utf8(report.characterization_tests) != receipt.tests_sha256 and not allow_redacted_artifacts:
            raise HTTPException(
                status_code=409,
                detail="Verification tests were modified after verification; re-run verification.",
            )
    return receipt


@router.post("/export-pr-markdown", response_model=PrMarkdownExport)
async def export_pr_markdown(
    req: ExportPrMarkdownRequest,
    tenant: TenantContext = Depends(get_tenant_context),
) -> PrMarkdownExport:
    receipt = await _resolve_and_verify_pr_receipt(tenant, req.report, req.receipt_id)
    is_js = _is_javascript_target(req.report.file_path, req.report.target_runtime)
    is_sql = is_sql_target(req.report.file_path, req.report.target_runtime)
    is_java = is_java_target(req.report.file_path, req.report.target_runtime)
    is_dotnet = is_dotnet_target(req.report.file_path, req.report.target_runtime)
    golden_filename = (req.report.golden_test_filename.strip() if receipt is None else "") or build_golden_test_filename(
        req.report.file_path,
        is_js=is_js,
        is_java=is_java,
        is_dotnet=is_dotnet,
    )
    golden_code = (req.report.golden_test_code if receipt is None else "") or build_golden_test_code(
        req.report.file_path,
        req.report.characterization_tests,
        req.report.parity,
        is_js=is_js,
        is_sql=is_sql,
        is_java=is_java,
        is_dotnet=is_dotnet,
    )
    if receipt is not None and receipt.tests_sha256 is None:
        golden_filename, golden_code = "", ""
    enriched_report = req.report.model_copy(
        update={
            "golden_test_filename": golden_filename,
            "golden_test_code": golden_code,
        }
    )
    title = build_pr_title(enriched_report, receipt=receipt)
    markdown = build_pr_markdown(enriched_report, include_golden_test=True, receipt=receipt)
    return PrMarkdownExport(
        title=title,
        markdown=markdown,
        patch=req.report.unified_diff,
        golden_test_filename=golden_filename,
        golden_test_code=golden_code,
    )


@router.post("/create-github-pr", response_model=GitHubPrResult)
async def create_live_github_pr(
    req: CreateGitHubPrRequest,
    request: Request,
    tenant: TenantContext = Depends(get_tenant_context),
) -> GitHubPrResult:
    transport = getattr(request.app.state, "github_http_transport", None)
    if req.github_token is None:
        user, locked_tenant = require_github_session_user(request)
        effective_tenant = locked_tenant
        resolved_token, _login = await verify_github_repo_access(
            user,
            effective_tenant,
            req.repo_full_name,
            require_push=True,
            transport=transport,
        )
    else:
        effective_tenant = tenant
        resolved_token = req.github_token

    receipt = await _resolve_and_verify_pr_receipt(
        effective_tenant, req.report, req.receipt_id, allow_redacted_artifacts=True,
    )
    publication_report = req.report
    if receipt is not None:
        golden_filename = build_golden_test_filename(
            req.report.file_path, receipt.runtime == "node",
            is_java=receipt.runtime == "java", is_dotnet=receipt.runtime == "dotnet",
        ) if req.include_golden_test and receipt.tests_sha256 is not None else ""
        publication_report = req.report.model_copy(update={"golden_test_filename": golden_filename})
    pr_title = (req.pr_title or "").strip() or build_pr_title(publication_report, receipt=receipt)
    pr_body = build_pr_markdown(
        publication_report,
        include_golden_test=req.include_golden_test,
        receipt=receipt,
    )
    deployable = getattr(req.report, "deployable_code", None)
    try:
        return await create_github_pr(
            repo_full_name=req.repo_full_name,
            base_branch=req.base_branch,
            github_token=resolved_token,
            file_path=req.report.file_path,
            modernized_code=req.report.modernized_code,
            pr_body=pr_body,
            pr_title=pr_title,
            include_golden_test=req.include_golden_test,
            golden_test_filename=req.report.golden_test_filename,
            golden_test_code=req.report.golden_test_code,
            receipt=receipt,
            deployable_code=deployable if isinstance(deployable, str) else None,
            characterization_tests=req.report.characterization_tests,
            parity_result=req.report.parity,
            transport=transport,
        )
    except PrExporterError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


class ShadowWrapperRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    file_path: str = Field(min_length=1, max_length=400)
    legacy_code: str = Field(default="", max_length=50_000)
    modernized_code: str = Field(min_length=1, max_length=50_000)
    target_runtime: str = Field(default="Python 3.12", min_length=2, max_length=64)

    @field_validator("file_path", "modernized_code", "target_runtime")
    @classmethod
    def _validate_shadow_non_blank(cls, value: str) -> str:
        return _require_non_blank(value, "field").strip()


@router.post("/shadow-wrapper", response_model=ShadowWrapperBundle)
async def create_shadow_wrapper(req: ShadowWrapperRequest) -> ShadowWrapperBundle:
    if (
        is_sql_target(req.file_path, req.target_runtime)
        or is_java_target(req.file_path, req.target_runtime)
        or is_dotnet_target(req.file_path, req.target_runtime)
    ):
        raise HTTPException(
            status_code=422,
            detail="Shadow-traffic code wrappers apply to Python and JavaScript/TypeScript modules.",
        )
    is_js = _is_javascript_target(req.file_path, req.target_runtime)
    return generate_shadow_wrapper(
        file_path=req.file_path,
        legacy_code=req.legacy_code or req.modernized_code,
        modernized_code=req.modernized_code,
        is_js=is_js,
    )


@router.post("/apply", response_model=ApplyPatchResponse)
async def apply_modernized_patch(req: ApplyPatchRequest) -> ApplyPatchResponse:
    if is_cloud_mode():
        raise HTTPException(
            status_code=403,
            detail="Patch application (/api/modernize/apply) is disabled in public cloud mode (BASELINEX_CLOUD_MODE=true).",
        )
    if req.policy_evaluation is not None and not req.policy_evaluation.passed:
        raise HTTPException(
            status_code=409,
            detail="Patch write blocked: Policy-as-Code compliance checks failed.",
        )
    try:
        return await asyncio.to_thread(_apply_patch_sync, req.target_path, req.modernized_code)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (IsADirectoryError, ValueError, OSError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
