import asyncio
from fastapi import APIRouter, Body, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.cloud.gcp_sync import (
    fetch_audit_metrics,
    fetch_audit_runs,
    fetch_roi_audit_telemetry,
    fetch_shadow_mismatches,
    record_shadow_mismatch,
)
from app.services.repo_scanner import RepoScanResponse
from app.services.roi_estimator import (
    DEFAULT_HOURLY_RATE_USD,
    RoiEstimateRequest,
    RoiEstimateResponse,
    compute_roi_estimate,
)

router = APIRouter(prefix="/api/audit", tags=["audit"])


class AuditRunEntry(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    run_id: str
    file_path: str
    target_runtime: str
    status: str
    parity_verified: bool
    attempts_used: int = Field(ge=1)
    valid_citation_count: int = Field(ge=0)
    rejected_citation_count: int = Field(ge=0)
    duration_ms: float = Field(ge=0.0)
    gcs_diff_uri: str
    unified_diff: str
    gcp_sync_status: str
    created_at: str


class AuditRunsResponse(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    runs: list[AuditRunEntry]
    storage_backend: str
    gcp_configured: bool


class AuditMetricsResponse(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    total_runs: int = Field(ge=0)
    parity_pass_rate: float = Field(ge=0.0, le=100.0)
    citation_accuracy_rate: float = Field(ge=0.0, le=100.0)
    regressions_caught_and_healed: int = Field(ge=0)
    avg_latency_ms: float = Field(ge=0.0)
    storage_backend: str
    gcp_configured: bool


@router.get("/runs", response_model=AuditRunsResponse)
async def list_audit_runs(
    limit: int = Query(default=50, ge=1, le=200),
) -> AuditRunsResponse:
    runs, backend, gcp_configured = await asyncio.to_thread(fetch_audit_runs, limit)
    return AuditRunsResponse(
        runs=[AuditRunEntry(**r) for r in runs],
        storage_backend=backend,
        gcp_configured=gcp_configured,
    )


@router.get("/metrics", response_model=AuditMetricsResponse)
async def get_audit_metrics() -> AuditMetricsResponse:
    metrics, backend, gcp_configured = await asyncio.to_thread(fetch_audit_metrics)
    return AuditMetricsResponse(
        **metrics,
        storage_backend=backend,
        gcp_configured=gcp_configured,
    )


class ShadowMismatchRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    file_path: str = Field(min_length=1, max_length=400)
    function_name: str = Field(min_length=1, max_length=200)
    inputs_repr: str = Field(default="", max_length=2000)
    legacy_output: str = Field(default="", max_length=4000)
    modernized_output: str = Field(default="", max_length=4000)
    error: str = Field(default="", max_length=2000)

    @field_validator("file_path", "function_name")
    @classmethod
    def _validate_non_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Field must not be empty or whitespace only.")
        return value.strip()


class ShadowMismatchRecord(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    mismatch_id: str
    file_path: str
    function_name: str
    inputs_repr: str
    legacy_output: str
    modernized_output: str
    error: str
    gcp_sync_status: str
    created_at: str
    storage_backend: str = "local_sqlite_fallback"


class ShadowMismatchesResponse(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    mismatches: list[ShadowMismatchRecord]
    storage_backend: str
    gcp_configured: bool


@router.post("/shadow-mismatch", response_model=ShadowMismatchRecord)
async def log_shadow_mismatch(req: ShadowMismatchRequest) -> ShadowMismatchRecord:
    saved = await asyncio.to_thread(record_shadow_mismatch, req.model_dump())
    return ShadowMismatchRecord(**saved)


@router.get("/shadow-mismatches", response_model=ShadowMismatchesResponse)
async def list_shadow_mismatches(
    limit: int = Query(default=50, ge=1, le=200),
) -> ShadowMismatchesResponse:
    items, backend, gcp_configured = await asyncio.to_thread(fetch_shadow_mismatches, limit)
    return ShadowMismatchesResponse(
        mismatches=[ShadowMismatchRecord(**item, storage_backend=backend) for item in items],
        storage_backend=backend,
        gcp_configured=gcp_configured,
    )


@router.post("/roi-estimate", response_model=RoiEstimateResponse)
async def estimate_migration_roi(
    payload: RepoScanResponse | RoiEstimateRequest | None = Body(default=None),
    hourly_rate_usd: float | None = Query(default=None, gt=0.0, le=2000.0),
) -> RoiEstimateResponse:
    telemetry = await asyncio.to_thread(fetch_roi_audit_telemetry)
    if isinstance(payload, RepoScanResponse):
        scan = payload
        rate = hourly_rate_usd if hourly_rate_usd is not None else DEFAULT_HOURLY_RATE_USD
    elif isinstance(payload, RoiEstimateRequest):
        scan = payload.repo_scan
        rate = hourly_rate_usd if hourly_rate_usd is not None else payload.hourly_rate_usd
    else:
        scan = None
        rate = hourly_rate_usd if hourly_rate_usd is not None else DEFAULT_HOURLY_RATE_USD

    return compute_roi_estimate(
        repo_scan=scan,
        audit_telemetry=telemetry,
        hourly_rate_usd=rate,
    )
