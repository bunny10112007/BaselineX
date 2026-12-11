from __future__ import annotations

import json
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.auth import require_api_key
from app.core.github_access import require_server_github_access, webhook_repository_tenant
from app.core.tenant import TenantContext, get_tenant_context
from app.services import github_pr_checker
from app.services.github_pr_checker import (
    GITHUB_REPO_RE,
    MAX_PR_CHANGED_FILES,
    MAX_PR_FILE_CHARS,
    MAX_WEBHOOK_BODY_BYTES,
    PR_CHECKABLE_ACTIONS,
    GitHubPrCheckError,
    GitHubPrCheckSummary,
    ParsedPullRequestEvent,
    PrChangedFile,
)

router = APIRouter(prefix="/api/github", tags=["github"])


class GitHubWebhookIgnoredResponse(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    ignored: Literal[True] = True
    event: str
    action: str = ""
    detail: str


class ManualPrFileInput(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    filename: str = Field(min_length=1, max_length=400)
    source_code: str = Field(max_length=MAX_PR_FILE_CHARS)
    baseline_source: str | None = Field(default=None, max_length=MAX_PR_FILE_CHARS)
    target_runtime: str | None = Field(default=None, max_length=64)


class ManualPrCheckRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    repo_full_name: str = Field(min_length=3, max_length=200)
    pr_number: int = Field(ge=1)
    head_sha: str | None = Field(default=None, max_length=120)
    base_ref: str = Field(default="main", min_length=1, max_length=120)
    head_ref: str = Field(default="feature", min_length=1, max_length=120)
    installation_id: int | None = Field(default=None, ge=1)
    github_token: str | None = Field(default=None, max_length=400)
    policy_yaml: str | None = Field(default=None, max_length=20_000)
    files: list[ManualPrFileInput] | None = Field(default=None, max_length=MAX_PR_CHANGED_FILES)

    @field_validator("repo_full_name")
    @classmethod
    def _validate_repo_name(cls, value: str) -> str:
        cleaned = value.strip().strip("/")
        if ".." in cleaned or not GITHUB_REPO_RE.match(cleaned):
            raise ValueError("repo_full_name must be a valid 'owner/repo' slug.")
        return cleaned

    @field_validator("head_sha")
    @classmethod
    def _validate_optional_sha(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return ""
        if any(ch.isspace() for ch in cleaned) or ".." in cleaned or len(cleaned) < 4:
            raise ValueError("head_sha must be at least 4 non-space characters without '..'.")
        return cleaned

    @field_validator("base_ref", "head_ref")
    @classmethod
    def _validate_non_blank_ref(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned or any(ch.isspace() for ch in cleaned) or ".." in cleaned:
            raise ValueError("Git ref must not be blank, contain spaces, or contain '..'.")
        return cleaned


@router.post(
    "/webhook",
    response_model=GitHubPrCheckSummary | GitHubWebhookIgnoredResponse,
)
async def handle_github_webhook(
    request: Request,
    org_id: str | None = Query(default=None),
    workspace_id: str | None = Query(default=None),
) -> GitHubPrCheckSummary | GitHubWebhookIgnoredResponse:
    """Verify GitHub X-Hub-Signature-256 and evaluate opened/synchronized PRs."""
    raw_body = await request.body()
    if len(raw_body) > MAX_WEBHOOK_BODY_BYTES:
        raise HTTPException(
            status_code=413,
            detail="Webhook payload exceeds the 1 MB limit.",
        )

    try:
        github_pr_checker.verify_github_webhook_signature(
            raw_body,
            request.headers.get("X-Hub-Signature-256"),
        )
    except GitHubPrCheckError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    event_name = (request.headers.get("X-GitHub-Event") or "").strip().lower()
    if event_name != "pull_request":
        return GitHubWebhookIgnoredResponse(
            event=event_name or "unknown",
            detail=f"Ignored GitHub event '{event_name or 'unknown'}'; only pull_request events run parity checks.",
        )

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=400, detail="Webhook body must be valid UTF-8 JSON.") from exc

    if not isinstance(payload, dict):
        raise HTTPException(status_code=422, detail="Webhook payload must be a JSON object.")

    raw_action = payload.get("action")
    action = raw_action.strip() if isinstance(raw_action, str) else ""
    if action not in PR_CHECKABLE_ACTIONS:
        return GitHubWebhookIgnoredResponse(
            event="pull_request",
            action=action,
            detail=f"Ignored pull_request action '{action or 'none'}'.",
        )

    try:
        parsed_event = github_pr_checker.parse_pull_request_webhook(payload)
        tenant = webhook_repository_tenant(parsed_event.repo_full_name)
        return await github_pr_checker.evaluate_pull_request_files(
            parsed_event,
            tenant=tenant,
        )
    except GitHubPrCheckError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.post(
    "/pr-check",
    response_model=GitHubPrCheckSummary,
    dependencies=[Depends(require_api_key)],
)
async def trigger_manual_pr_check(
    req: ManualPrCheckRequest,
    request: Request,
    tenant: TenantContext = Depends(get_tenant_context),
) -> GitHubPrCheckSummary:
    """Manual/CI trigger to verify changed PR files against parity and .baselinex.yml policy."""
    if not (req.github_token or "").strip():
        require_server_github_access(request, req.repo_full_name, tenant)
    event = ParsedPullRequestEvent(
        action="manual",
        installation_id=req.installation_id,
        repo_full_name=req.repo_full_name,
        pr_number=req.pr_number,
        head_sha=(req.head_sha or "").strip(),
        base_ref=req.base_ref,
        head_ref=req.head_ref,
    )
    prefetched = (
        [
            PrChangedFile(
                filename=item.filename,
                source_code=item.source_code,
                baseline_source=item.baseline_source,
                target_runtime=item.target_runtime,
            )
            for item in req.files
        ]
        if req.files is not None
        else None
    )
    try:
        return await github_pr_checker.evaluate_pull_request_files(
            event,
            tenant=tenant,
            policy_yaml=req.policy_yaml,
            prefetched_files=prefetched,
            github_token=req.github_token,
        )
    except GitHubPrCheckError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


# Repository connection is separate from OAuth sign-in and operator credentials.
def _connection_user(request: Request):
    user = getattr(request.state, "session_user", None)
    if user is None:
        raise HTTPException(403, "Sign in to BaseLineX to connect a GitHub account.")
    return user


class ConnectGitHubRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    token: str = Field(min_length=1, max_length=400, repr=False)


class GitHubConnectionResponse(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    connected: bool
    login: str | None = None


class ConnectedGitHubRepository(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    full_name: str
    default_branch: str
    private: bool


class GitHubRepositoriesResponse(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    repositories: list[ConnectedGitHubRepository]
    page: int = Field(ge=1)
    has_more: bool


def _transport(request):
    return getattr(request.app.state, "github_connection_transport", None)


@router.get("/connection", response_model=GitHubConnectionResponse, dependencies=[Depends(require_api_key)])
async def github_connection_status(request: Request):
    import asyncio
    from app.services.github_connection import connection_status
    return await asyncio.to_thread(connection_status, _connection_user(request))


@router.post("/connection", response_model=GitHubConnectionResponse, dependencies=[Depends(require_api_key)])
async def connect_github_account(payload: ConnectGitHubRequest, request: Request):
    from app.services.github_connection import connect
    token = payload.token.strip()
    if not token:
        raise HTTPException(422, "GitHub token must not be blank.")
    return await connect(_connection_user(request), token, transport=_transport(request))


@router.delete("/connection", response_model=GitHubConnectionResponse, dependencies=[Depends(require_api_key)])
async def disconnect_github_account(request: Request):
    import asyncio
    from app.services.github_connection import disconnect
    await asyncio.to_thread(disconnect, _connection_user(request))
    return {"connected": False, "login": None}


@router.get("/repositories", response_model=GitHubRepositoriesResponse, dependencies=[Depends(require_api_key)])
async def list_connected_repositories(request: Request, page: int = Query(default=1, ge=1, le=100)):
    from app.services.github_connection import repositories
    return await repositories(_connection_user(request), page, transport=_transport(request))
