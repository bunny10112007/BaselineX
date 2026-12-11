"""API routes for OSV.dev advisory scanning and automated security patching."""

from __future__ import annotations

import json
import asyncio
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from starlette.datastructures import UploadFile as StarletteUploadFile

from app.core.auth import require_api_key
from app.core.github_access import require_server_github_access
from app.core.tenant import TenantContext, get_tenant_context
from app.services.llm_provider import LlmRuntimeConfig, get_llm_config
from app.services.security_patcher import (
    SecurityAutoPatchResponse,
    SecurityPatchError,
    SecurityScanResponse,
    extract_security_files_from_zip,
    get_sample_manifest,
    run_security_auto_patch,
    run_security_scan,
)
from app.services.security_pr_bot import (
    GitHubAutoPatchPrResponse,
    SecurityPrBotError,
    run_github_security_autopatch_pr,
)

router = APIRouter(
    prefix="/api/security",
    tags=["security"],
    dependencies=[Depends(require_api_key)],
)


def _require_non_blank(value: str, field_name: str) -> str:
    if not value.strip():
        raise ValueError(f"{field_name} must not be empty or whitespace only.")
    return value


class SecurityFileInput(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    filename: str = Field(min_length=1, max_length=400)
    content: str = Field(min_length=1, max_length=100_000)

    @field_validator("filename")
    @classmethod
    def _validate_filename(cls, value: str) -> str:
        return _require_non_blank(value, "filename").strip()

    @field_validator("content")
    @classmethod
    def _validate_content(cls, value: str) -> str:
        return _require_non_blank(value, "content")


class SecurityScanRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    filename: str | None = Field(default=None, max_length=400)
    content: str | None = Field(default=None, max_length=100_000)
    files: list[SecurityFileInput] | None = Field(default=None, max_length=50)
    use_cache: bool = True

    @model_validator(mode="after")
    def _validate_payload_inputs(self) -> SecurityScanRequest:
        has_single = self.filename is not None or self.content is not None
        if has_single and (
            not (self.filename and self.filename.strip())
            or not (self.content and self.content.strip())
        ):
            raise ValueError("Both 'filename' and non-empty 'content' are required together.")
        if not has_single and not self.files:
            raise ValueError("Provide either 'filename' + 'content' or a non-empty 'files' list.")
        return self

    def resolved_files(self) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        if self.filename and self.content:
            out.append((self.filename.strip(), self.content))
        if self.files:
            for item in self.files:
                out.append((item.filename, item.content))
        return out


class SecurityAutoPatchRequest(SecurityScanRequest):
    verify_parity: bool = True
    use_llm: bool = False


class GitHubAutoPatchPrRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    repo: str = Field(min_length=3, max_length=200)
    base_branch: str = Field(default="main", min_length=1, max_length=120)
    target_paths: list[str] | None = Field(default=None, max_length=50)
    dry_run: bool = False
    verify_parity: bool = True
    use_cache: bool = True

    @field_validator("repo")
    @classmethod
    def _validate_repo(cls, value: str) -> str:
        return _require_non_blank(value, "repo").strip()

    @field_validator("base_branch")
    @classmethod
    def _validate_base_branch(cls, value: str) -> str:
        return _require_non_blank(value, "base_branch").strip()


@router.get("/sample")
async def get_vulnerable_manifest_sample(
    ecosystem: Literal["npm", "PyPI", "Packagist", "Maven"] = Query(default="npm"),
) -> dict[str, str]:
    try:
        return get_sample_manifest(ecosystem)
    except SecurityPatchError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.post("/scan", response_model=SecurityScanResponse)
async def scan_security_advisories(
    request: Request,
    tenant: TenantContext = Depends(get_tenant_context),
) -> SecurityScanResponse:
    content_type = (request.headers.get("content-type") or "").lower()
    use_cache = True
    files_to_scan: list[tuple[str, str]] = []

    if "multipart/form-data" in content_type:
        form = await request.form()
        uploaded = form.get("file")
        if uploaded is None or not isinstance(uploaded, StarletteUploadFile):
            raise HTTPException(
                status_code=400,
                detail="Multipart scan requires a '.zip' archive under form field 'file'.",
            )
        raw_cache = form.get("use_cache")
        if isinstance(raw_cache, str) and raw_cache.strip().lower() in {"false", "0", "no"}:
            use_cache = False
        zip_bytes = await uploaded.read(10 * 1024 * 1024 + 1)
        if len(zip_bytes) > 10 * 1024 * 1024:
            raise HTTPException(413, "Archive exceeds the 10 MB upload limit.")
        try:
            files_to_scan = await asyncio.to_thread(extract_security_files_from_zip, zip_bytes)
        except SecurityPatchError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
        if not files_to_scan:
            raise HTTPException(
                status_code=400,
                detail="Uploaded archive contained no supported manifests or web source files.",
            )
    else:
        raw_body = await request.body()
        if not raw_body:
            raise HTTPException(status_code=422, detail="Request body cannot be empty.")
        try:
            raw_json = json.loads(raw_body)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=f"Invalid JSON body: {exc}") from exc
        try:
            req = SecurityScanRequest.model_validate(raw_json)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=exc.errors(include_context=False)) from exc
        use_cache = req.use_cache
        files_to_scan = req.resolved_files()

    try:
        return await run_security_scan(
            files_to_scan,
            tenant=tenant,
            use_cache=use_cache,
        )
    except SecurityPatchError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.post("/auto-patch", response_model=SecurityAutoPatchResponse)
async def auto_patch_security_findings(
    req: SecurityAutoPatchRequest,
    tenant: TenantContext = Depends(get_tenant_context),
    llm_config: LlmRuntimeConfig = Depends(get_llm_config),
) -> SecurityAutoPatchResponse:
    try:
        return await run_security_auto_patch(
            req.resolved_files(),
            tenant=tenant,
            use_cache=req.use_cache,
            verify_parity=req.verify_parity,
            use_llm=req.use_llm,
            llm_config=llm_config,
        )
    except SecurityPatchError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    finally:
        llm_config.clear_secret()


@router.post("/github-autopatch-pr", response_model=GitHubAutoPatchPrResponse)
async def github_security_autopatch_pr(
    req: GitHubAutoPatchPrRequest,
    request: Request,
    tenant: TenantContext = Depends(get_tenant_context),
    llm_config: LlmRuntimeConfig = Depends(get_llm_config),
) -> GitHubAutoPatchPrResponse:
    try:
        require_server_github_access(request, req.repo, tenant)
        return await run_github_security_autopatch_pr(
            repo=req.repo,
            base_branch=req.base_branch,
            target_paths=req.target_paths,
            dry_run=req.dry_run,
            verify_parity=req.verify_parity,
            use_cache=req.use_cache,
            tenant=tenant,
            llm_config=llm_config,
        )
    except SecurityPrBotError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    finally:
        llm_config.clear_secret()
