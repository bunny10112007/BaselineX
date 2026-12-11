import asyncio
import json
import os
import shutil
import time
import uuid
from collections.abc import AsyncIterator
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Literal
from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.cloud.gcp_sync import sync_modernization_audit_to_gcp
from app.core import is_cloud_mode
from app.services.security_gate import prepare_deployable_code
from app.core.tenant import TenantContext, get_tenant_context
from app.services.llm_provider import LlmRuntimeConfig, get_llm_config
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
    source_code: str = Field(min_length=1, max_length=50_000)
    target_runtime: str = Field(default="Python 3.12", min_length=2, max_length=64)

    @field_validator("relative_path")
    @classmethod
    def _validate_relative_path(cls, value: str) -> str:
        return _require_non_blank(value, "relative_path").strip()

    @field_validator("source_code")
    @classmethod
    def _validate_source_code(cls, value: str) -> str:
        return _require_non_blank(value, "source_code")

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


def _build_batch_error_report(
    item: BatchFileItem,
    detail: str,
    tenant: TenantContext | None = None,
) -> ModernizationReport:
    """Construct a structured PARITY_FAILED report if a batch item errors mid-stream."""
    active_tenant = tenant or TenantContext()
    return ModernizationReport(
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
) -> ModernizationReport:
    """Run single-module parity verification and record audit telemetry."""
    active_tenant = tenant or TenantContext()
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

    sync_meta = await asyncio.to_thread(
        sync_modernization_audit_to_gcp,
        run_id,
        report_with_timing.model_dump(),
        report_with_timing.unified_diff,
    )
    await asyncio.to_thread(
        record_usage_event,
        org_id=active_tenant.org_id,
        workspace_id=active_tenant.workspace_id,
        verified_modules=0,  # settled atomically by the verification service
        parity_runs=1,
    )
    return report_with_timing.model_copy(
        update={"gcp_sync_status": sync_meta.get("status", "skipped")}
    )


def _parse_optional_policy_yaml(policy_yaml: str | None) -> PolicyConfig | None:
    if policy_yaml is None:
        return None
    try:
        return parse_policy_yaml(policy_yaml)
    except PolicyParseError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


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


@router.post("/run", response_model=ModernizationReport)
async def run_modernization(
    req: ModernizeRequest,
    tenant: TenantContext = Depends(get_tenant_context),
    llm_config: LlmRuntimeConfig = Depends(get_llm_config),
) -> ModernizationReport:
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
    except ModernizerServiceError as exc:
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

                try:
                    report = await _execute_and_record_run(
                        file_path=item.relative_path,
                        legacy_code=item.source_code,
                        target_runtime=item.target_runtime,
                        repo_files=batch_repo_files,
                        policy=policy_cfg,
                        tenant=tenant,
                        llm_config=llm_config,
                    )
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
                except ModernizerServiceError as exc:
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

    modernized_code = prepare_deployable_code(dest.read_text(encoding="utf-8") if dest.is_file() else "", modernized_code)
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
    report: ModernizationReport


class CreateGitHubPrRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    report: ModernizationReport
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
        return _require_non_blank(value, "github_token").strip() if value is not None else None


@router.post("/export-pr-markdown", response_model=PrMarkdownExport)
async def export_pr_markdown(req: ExportPrMarkdownRequest) -> PrMarkdownExport:
    is_js = _is_javascript_target(req.report.file_path, req.report.target_runtime)
    is_sql = is_sql_target(req.report.file_path, req.report.target_runtime)
    is_java = is_java_target(req.report.file_path, req.report.target_runtime)
    is_dotnet = is_dotnet_target(req.report.file_path, req.report.target_runtime)
    golden_filename = req.report.golden_test_filename.strip() or build_golden_test_filename(
        req.report.file_path,
        is_js=is_js,
        is_java=is_java,
        is_dotnet=is_dotnet,
    )
    golden_code = req.report.golden_test_code or build_golden_test_code(
        req.report.file_path,
        req.report.characterization_tests,
        req.report.parity,
        is_js=is_js,
        is_sql=is_sql,
        is_java=is_java,
        is_dotnet=is_dotnet,
    )
    enriched_report = req.report.model_copy(
        update={
            "golden_test_filename": golden_filename,
            "golden_test_code": golden_code,
        }
    )
    title = build_pr_title(enriched_report)
    markdown = build_pr_markdown(enriched_report, include_golden_test=True)
    return PrMarkdownExport(
        title=title,
        markdown=markdown,
        patch=req.report.unified_diff,
        golden_test_filename=golden_filename,
        golden_test_code=golden_code,
    )


@router.post("/create-github-pr", response_model=GitHubPrResult)
async def create_live_github_pr(req: CreateGitHubPrRequest, request: Request) -> GitHubPrResult:
    token = req.github_token
    if token is None:
        from app.routes.github import _connection_user
        from app.services.github_connection import authorized_token
        token = await authorized_token(_connection_user(request), req.repo_full_name,
            transport=getattr(request.app.state, "github_connection_transport", None))
    pr_title = (req.pr_title or "").strip() or build_pr_title(req.report)
    pr_body = build_pr_markdown(
        req.report, include_golden_test=req.include_golden_test
    )
    try:
        return await create_github_pr(
            repo_full_name=req.repo_full_name,
            base_branch=req.base_branch,
            github_token=token,
            file_path=req.report.file_path,
            modernized_code=req.report.modernized_code,
            pr_body=pr_body,
            pr_title=pr_title,
            include_golden_test=req.include_golden_test,
            golden_test_filename=req.report.golden_test_filename,
            golden_test_code=req.report.golden_test_code,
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
