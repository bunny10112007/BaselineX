from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from pydantic import BaseModel, ConfigDict, Field

from app.core.db import _get_audit_db_path, database_session, storage_exists
from app.core.tenant import (
    DEFAULT_ORG_ID,
    DEFAULT_WORKSPACE_ID,
    TenantContext,
    validate_tenant_identifier,
)

MONTHLY_QUOTA_ENV_VAR = "BASELINEX_MONTHLY_MODULE_QUOTA"
QUOTA_EXCEEDED_DETAIL = "Monthly verified module quota exceeded"
_PERIOD_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


class QuotaExceededError(Exception):
    """Raised when a tenant reaches or exceeds its monthly verified module quota."""

    def __init__(
        self,
        *,
        org_id: str,
        workspace_id: str,
        used: int,
        quota: int,
        period: str,
    ) -> None:
        super().__init__(QUOTA_EXCEEDED_DETAIL)
        self.detail = QUOTA_EXCEEDED_DETAIL
        self.org_id = org_id
        self.workspace_id = workspace_id
        self.used = used
        self.quota = quota
        self.period = period


class UsagePeriodValidationError(ValueError):
    """Raised when a caller requests an invalid billing period format."""


class WorkspaceUsageEntry(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    org_id: str
    workspace_id: str
    period: str
    verified_modules: int = Field(default=0, ge=0)
    parity_runs: int = Field(default=0, ge=0)
    pr_checks: int = Field(default=0, ge=0)
    updated_at: str = ""


class UsageSummaryResponse(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    org_id: str
    workspace_id: str | None = None
    period: str
    verified_modules: int = Field(default=0, ge=0)
    parity_runs: int = Field(default=0, ge=0)
    pr_checks: int = Field(default=0, ge=0)
    monthly_module_quota: int | None = None
    remaining_modules: int | None = None
    quota_exceeded: bool = False
    unlimited: bool = True
    updated_at: str = ""
    workspaces: list[WorkspaceUsageEntry] = Field(default_factory=list)


def current_billing_period(now: datetime | None = None) -> str:
    """Return current UTC billing period formatted as YYYY-MM."""
    dt = now or datetime.now(timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m")


def normalize_billing_period(period: str | None = None) -> str:
    """Validate optional YYYY-MM billing period or default to current UTC month."""
    if period is None or not period.strip():
        return current_billing_period()
    cleaned = period.strip()
    if not _PERIOD_RE.match(cleaned):
        raise UsagePeriodValidationError(
            f"Invalid billing period '{cleaned}'. Expected YYYY-MM."
        )
    return cleaned


def get_monthly_module_quota() -> int | None:
    """Parse BASELINEX_MONTHLY_MODULE_QUOTA; unset, invalid, or <= 0 means unlimited."""
    raw = os.getenv(MONTHLY_QUOTA_ENV_VAR, "").strip()
    if not raw:
        return None
    try:
        quota = int(raw)
    except ValueError:
        return None
    return quota if quota > 0 else None


def record_usage_event(
    *,
    org_id: str = DEFAULT_ORG_ID,
    workspace_id: str = DEFAULT_WORKSPACE_ID,
    period: str | None = None,
    verified_modules: int = 0,
    parity_runs: int = 0,
    pr_checks: int = 0,
) -> WorkspaceUsageEntry:
    """Atomically increment monthly tenant usage counters in SQLite."""
    clean_org = validate_tenant_identifier(org_id, "org_id")
    clean_ws = validate_tenant_identifier(workspace_id, "workspace_id")
    active_period = normalize_billing_period(period)

    inc_verified = max(0, int(verified_modules))
    inc_runs = max(0, int(parity_runs))
    inc_prs = max(0, int(pr_checks))
    now_iso = datetime.now(timezone.utc).isoformat()

    db_path = _get_audit_db_path()
    with database_session(db_path) as conn:
        with conn:
            conn.execute(
                """
                INSERT INTO tenant_usage_monthly (
                    org_id, workspace_id, period,
                    verified_modules, parity_runs, pr_checks, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(org_id, workspace_id, period) DO UPDATE SET
                    verified_modules = tenant_usage_monthly.verified_modules + excluded.verified_modules,
                    parity_runs = tenant_usage_monthly.parity_runs + excluded.parity_runs,
                    pr_checks = tenant_usage_monthly.pr_checks + excluded.pr_checks,
                    updated_at = excluded.updated_at
                """,
                (
                    clean_org,
                    clean_ws,
                    active_period,
                    inc_verified,
                    inc_runs,
                    inc_prs,
                    now_iso,
                ),
            )
            row = conn.execute(
                """
                SELECT org_id, workspace_id, period, verified_modules, parity_runs, pr_checks, updated_at
                FROM tenant_usage_monthly
                WHERE org_id = ? AND workspace_id = ? AND period = ?
                """,
                (clean_org, clean_ws, active_period),
            ).fetchone()

    return WorkspaceUsageEntry(
        org_id=str(row["org_id"]),
        workspace_id=str(row["workspace_id"]),
        period=str(row["period"]),
        verified_modules=int(row["verified_modules"]),
        parity_runs=int(row["parity_runs"]),
        pr_checks=int(row["pr_checks"]),
        updated_at=str(row["updated_at"]),
    )


def fetch_usage_summary(
    *,
    org_id: str | None = DEFAULT_ORG_ID,
    workspace_id: str | None = DEFAULT_WORKSPACE_ID,
    period: str | None = None,
) -> UsageSummaryResponse:
    """Fetch tenant-scoped current or requested billing-period usage and quota status."""
    active_period = normalize_billing_period(period)
    quota = get_monthly_module_quota()

    resolved_org = (
        validate_tenant_identifier(org_id, "org_id")
        if org_id is not None
        else DEFAULT_ORG_ID
    )
    resolved_ws = (
        validate_tenant_identifier(workspace_id, "workspace_id")
        if workspace_id is not None
        else None
    )

    db_path = _get_audit_db_path()
    rows: list[WorkspaceUsageEntry] = []
    if storage_exists(db_path):
        clauses = ["org_id = ?", "period = ?"]
        params: list[str] = [resolved_org, active_period]
        if resolved_ws is not None:
            clauses.append("workspace_id = ?")
            params.append(resolved_ws)
        where_sql = "WHERE " + " AND ".join(clauses)
        with database_session(db_path) as conn:
            db_rows = conn.execute(
                f"""
                SELECT org_id, workspace_id, period, verified_modules, parity_runs, pr_checks, updated_at
                FROM tenant_usage_monthly
                {where_sql}
                ORDER BY workspace_id ASC
                """,
                tuple(params),
            ).fetchall()
        rows = [
            WorkspaceUsageEntry(
                org_id=str(r["org_id"]),
                workspace_id=str(r["workspace_id"]),
                period=str(r["period"]),
                verified_modules=int(r["verified_modules"]),
                parity_runs=int(r["parity_runs"]),
                pr_checks=int(r["pr_checks"]),
                updated_at=str(r["updated_at"]),
            )
            for r in db_rows
        ]

    total_verified = sum(item.verified_modules for item in rows)
    total_runs = sum(item.parity_runs for item in rows)
    total_prs = sum(item.pr_checks for item in rows)
    latest_updated = max((item.updated_at for item in rows if item.updated_at), default="")

    remaining = max(0, quota - total_verified) if quota is not None else None
    exceeded = quota is not None and total_verified >= quota

    return UsageSummaryResponse(
        org_id=resolved_org,
        workspace_id=resolved_ws,
        period=active_period,
        verified_modules=total_verified,
        parity_runs=total_runs,
        pr_checks=total_prs,
        monthly_module_quota=quota,
        remaining_modules=remaining,
        quota_exceeded=exceeded,
        unlimited=quota is None,
        updated_at=latest_updated,
        workspaces=rows,
    )


def enforce_monthly_module_quota(
    tenant: TenantContext | None = None,
    *,
    period: str | None = None,
) -> UsageSummaryResponse:
    """Enforce BASELINEX_MONTHLY_MODULE_QUOTA for a tenant workspace; raises QuotaExceededError."""
    active_tenant = tenant or TenantContext()
    summary = fetch_usage_summary(
        org_id=active_tenant.org_id,
        workspace_id=active_tenant.workspace_id,
        period=period,
    )
    if (
        summary.monthly_module_quota is not None
        and summary.verified_modules >= summary.monthly_module_quota
    ):
        raise QuotaExceededError(
            org_id=active_tenant.org_id,
            workspace_id=active_tenant.workspace_id,
            used=summary.verified_modules,
            quota=summary.monthly_module_quota,
            period=summary.period,
        )
    return summary
