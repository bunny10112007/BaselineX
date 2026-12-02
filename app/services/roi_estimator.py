from __future__ import annotations

from collections import defaultdict
from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.services.repo_scanner import RepoScanResponse


DEFAULT_HOURLY_RATE_USD = 95.0


def _coerce_numeric_positive(value: Any) -> Any:
    if isinstance(value, bool):
        raise ValueError("Boolean is not valid for numeric rate.")
    if isinstance(value, int):
        return float(value)
    return value


class BlastRadiusModule(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    relative_path: str
    fan_in: int = Field(ge=0)
    risk_score: int = Field(ge=0)
    blast_radius_score: int = Field(ge=0)
    line_count: int = Field(ge=0)


class RoiEstimateRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    repo_scan: RepoScanResponse | None = None
    hourly_rate_usd: float = Field(default=DEFAULT_HOURLY_RATE_USD, gt=0.0, le=2000.0)

    @field_validator("hourly_rate_usd", mode="before")
    @classmethod
    def _coerce_rate(cls, value: Any) -> Any:
        return _coerce_numeric_positive(value)


class RoiEstimateResponse(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    estimated_manual_hours_saved: float = Field(ge=0.0)
    estimated_engineering_cost_saved_usd: float = Field(ge=0.0)
    hourly_rate_usd: float = Field(gt=0.0)
    projected_compute_delta_pct: float
    top_blast_radius_modules: list[BlastRadiusModule] = Field(default_factory=list)
    total_files_analyzed: int = Field(ge=0)
    total_loc_analyzed: int = Field(ge=0)
    telemetry_runs_sampled: int = Field(ge=0)
    source: Literal["repo_scan", "audit_history", "combined"]


def compute_compute_delta_pct(
    audit_telemetry: dict[str, Any] | None,
) -> tuple[float, int]:
    """Return (projected_compute_delta_pct, sampled_runs) from baseline vs modernized durations."""
    if not audit_telemetry:
        return 0.0, 0
    total_base = float(audit_telemetry.get("total_baseline_ms", 0.0) or 0.0)
    total_mod = float(audit_telemetry.get("total_modernized_ms", 0.0) or 0.0)
    sampled = int(audit_telemetry.get("telemetry_runs_sampled", 0) or 0)
    if total_base <= 0.0:
        return 0.0, sampled
    delta_pct = round(((total_mod - total_base) / total_base) * 100.0, 1)
    return delta_pct, sampled


def compute_roi_estimate(
    *,
    repo_scan: RepoScanResponse | None = None,
    audit_telemetry: dict[str, Any] | None = None,
    hourly_rate_usd: float = DEFAULT_HOURLY_RATE_USD,
) -> RoiEstimateResponse:
    """Compute FinOps migration ROI, compute speedup telemetry delta, and blast-radius ranking."""
    compute_delta_pct, sampled_runs = compute_compute_delta_pct(audit_telemetry)

    if repo_scan is not None:
        fan_in_sources: dict[str, set[str]] = defaultdict(set)
        known_paths = {entry.relative_path for entry in repo_scan.files}

        for edge in repo_scan.dependency_edges:
            if edge.source != edge.target and edge.target in known_paths:
                fan_in_sources[edge.target].add(edge.source)
        for entry in repo_scan.files:
            for dep in entry.dependencies:
                if dep != entry.relative_path and dep in known_paths:
                    fan_in_sources[dep].add(entry.relative_path)

        blast_modules: list[BlastRadiusModule] = []
        total_loc = 0
        total_risk = 0
        total_fan_in = 0

        for entry in repo_scan.files:
            fan_in = len(fan_in_sources[entry.relative_path])
            blast_score = fan_in * entry.risk_score
            total_loc += entry.line_count
            total_risk += entry.risk_score
            total_fan_in += fan_in
            blast_modules.append(
                BlastRadiusModule(
                    relative_path=entry.relative_path,
                    fan_in=fan_in,
                    risk_score=entry.risk_score,
                    blast_radius_score=blast_score,
                    line_count=entry.line_count,
                )
            )

        blast_modules.sort(
            key=lambda m: (
                -m.blast_radius_score,
                -m.fan_in,
                -m.risk_score,
                m.relative_path,
            )
        )
        top_three = blast_modules[:3]

        manual_hours = (
            round((total_loc / 45.0) + (total_risk * 0.6) + (total_fan_in * 0.45), 2)
            if repo_scan.files
            else 0.0
        )
        cost_saved = round(manual_hours * hourly_rate_usd, 2)
        has_audit = bool(audit_telemetry and int(audit_telemetry.get("total_runs", 0) or 0) > 0)
        source: Literal["repo_scan", "audit_history", "combined"] = (
            "combined" if has_audit else "repo_scan"
        )

        return RoiEstimateResponse(
            estimated_manual_hours_saved=manual_hours,
            estimated_engineering_cost_saved_usd=cost_saved,
            hourly_rate_usd=hourly_rate_usd,
            projected_compute_delta_pct=compute_delta_pct,
            top_blast_radius_modules=top_three,
            total_files_analyzed=repo_scan.total_files,
            total_loc_analyzed=total_loc,
            telemetry_runs_sampled=sampled_runs,
            source=source,
        )

    # Fallback: estimate cumulative ROI from persisted audit ledger runs
    telemetry = audit_telemetry or {}
    total_runs = int(telemetry.get("total_runs", 0) or 0)
    if total_runs == 0:
        return RoiEstimateResponse(
            estimated_manual_hours_saved=0.0,
            estimated_engineering_cost_saved_usd=0.0,
            hourly_rate_usd=hourly_rate_usd,
            projected_compute_delta_pct=0.0,
            top_blast_radius_modules=[],
            total_files_analyzed=0,
            total_loc_analyzed=0,
            telemetry_runs_sampled=0,
            source="audit_history",
        )

    raw_loc = int(telemetry.get("total_loc", 0) or 0)
    eff_loc = raw_loc if raw_loc > 0 else total_runs * 35
    total_cites = int(telemetry.get("total_valid_citations", 0) or 0)
    self_healed = int(telemetry.get("self_healed_runs", 0) or 0)

    manual_hours = round(
        (eff_loc / 45.0) + (total_cites * 0.15) + (self_healed * 0.75),
        2,
    )
    cost_saved = round(manual_hours * hourly_rate_usd, 2)

    return RoiEstimateResponse(
        estimated_manual_hours_saved=manual_hours,
        estimated_engineering_cost_saved_usd=cost_saved,
        hourly_rate_usd=hourly_rate_usd,
        projected_compute_delta_pct=compute_delta_pct,
        top_blast_radius_modules=[],
        total_files_analyzed=total_runs,
        total_loc_analyzed=eff_loc,
        telemetry_runs_sampled=sampled_runs,
        source="audit_history",
    )
