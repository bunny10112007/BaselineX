from __future__ import annotations

import asyncio
from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app.core.auth import require_api_key
from app.core.tenant import TenantContext, get_tenant_context, resolve_audit_scope
from app.services.usage_meter import (
    UsagePeriodValidationError,
    UsageSummaryResponse,
    fetch_usage_summary,
)

router = APIRouter(prefix="/api", tags=["usage"])


@router.get(
    "/usage",
    response_model=UsageSummaryResponse,
    dependencies=[Depends(require_api_key)],
)
async def get_tenant_usage(
    request: Request,
    org_id: str | None = Query(default=None),
    workspace_id: str | None = Query(default=None),
    period: str | None = Query(default=None),
    _tenant: TenantContext = Depends(get_tenant_context),
) -> UsageSummaryResponse:
    """Return billing-period usage counters and monthly quota status for the scoped tenant."""
    scope_org, scope_ws = resolve_audit_scope(request, org_id, workspace_id)
    try:
        return await asyncio.to_thread(
            fetch_usage_summary,
            org_id=scope_org,
            workspace_id=scope_ws,
            period=period,
        )
    except (UsagePeriodValidationError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
