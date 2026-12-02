from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import inspect
import os
import re
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Literal
from urllib.parse import quote
import httpx
from pydantic import BaseModel, ConfigDict, Field

from app.cloud.gcp_sync import sync_modernization_audit_to_gcp
from app.core.tenant import (
    DEFAULT_ACTOR,
    DEFAULT_ORG_ID,
    DEFAULT_WORKSPACE_ID,
    TenantContext,
)
from app.services.modernizer import (
    ModernizerServiceError,
    modernize_and_verify_module,
)
from app.services.policy_engine import (
    PolicyConfig,
    PolicyParseError,
    PolicyViolation,
    evaluate_policy,
    parse_policy_yaml,
)
from app.services.pr_exporter import GITHUB_API_BASE, GITHUB_TIMEOUT_SECONDS, _sanitize_error_text
from app.services.repo_scanner import MAX_FILE_CHARS, SKIP_DIR_PARTS

GITHUB_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_SAFE_REF_RE = re.compile(r"^[0-9A-Za-z._/-]{1,120}$")
_SAFE_SHA_RE = re.compile(r"^[0-9A-Za-z._-]{4,120}$")
WEBHOOK_SECRET_ENV = "BASELINEX_GITHUB_WEBHOOK_SECRET"
MAX_PR_CHANGED_FILES = 20
MAX_PR_FILE_CHARS = MAX_FILE_CHARS
MAX_WEBHOOK_BODY_BYTES = 1 * 1024 * 1024
PR_CHECKABLE_ACTIONS = frozenset({"opened", "synchronize", "reopened"})

SUPPORTED_EXTENSION_RUNTIMES: dict[str, str] = {
    ".py": "Python 3.12",
    ".js": "Node 22 + TypeScript",
    ".ts": "Node 22 + TypeScript",
    ".sql": "PostgreSQL 16",
}


class GitHubPrCheckError(Exception):
    """Typed webhook signature, payload, or GitHub API error mapped to HTTP responses."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class ParsedPullRequestEvent(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    action: str
    installation_id: int | None = None
    repo_full_name: str
    pr_number: int = Field(ge=1)
    head_sha: str
    base_ref: str
    head_ref: str
    html_url: str = ""


class PrChangedFile(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    filename: str
    status: str = "modified"
    source_code: str = ""
    target_runtime: str | None = None


class FetchedPrFilesBundle(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    files: list[PrChangedFile] = Field(default_factory=list)
    policy_yaml: str | None = None
    skipped_files: list[str] = Field(default_factory=list)
    truncated: bool = False


class PrPolicyViolationSummary(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    file_path: str
    rule: str
    severity: Literal["BLOCKING", "WARNING"] = "BLOCKING"
    message: str
    actual: str = ""
    threshold: str = ""


class PrFileCheckResult(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    file_path: str
    target_runtime: str
    run_id: str
    status: Literal["VERIFIED_PARITY", "PARITY_FAILED", "CITATION_ERROR", "ERROR"]
    parity_verified: bool
    policy_passed: bool
    passed: bool
    violations: list[PolicyViolation] = Field(default_factory=list)
    gcp_sync_status: str = "skipped"
    detail: str = ""


class GitHubPrCheckSummary(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    repo: str
    pr_number: int = Field(ge=1)
    head_sha: str
    base_ref: str = ""
    head_ref: str = ""
    installation_id: int | None = None
    org_id: str = DEFAULT_ORG_ID
    workspace_id: str = DEFAULT_WORKSPACE_ID
    actor: str = DEFAULT_ACTOR
    checked_files: int = Field(ge=0)
    passed_count: int = Field(ge=0)
    failed_count: int = Field(ge=0)
    policy_violations: list[PrPolicyViolationSummary] = Field(default_factory=list)
    results: list[PrFileCheckResult] = Field(default_factory=list)
    skipped_files: list[str] = Field(default_factory=list)
    truncated: bool = False
    status: Literal["PASSED", "FAILED", "NO_SUPPORTED_FILES"] = "PASSED"


PrFileFetcher = Callable[
    [ParsedPullRequestEvent],
    Awaitable[list[PrChangedFile] | FetchedPrFilesBundle]
    | list[PrChangedFile]
    | FetchedPrFilesBundle,
]


def verify_github_webhook_signature(
    raw_body: bytes,
    signature_header: str | None,
    *,
    secret: str | None = None,
) -> None:
    """Verify GitHub X-Hub-Signature-256 HMAC-SHA256 using constant-time comparison."""
    configured_secret = (
        secret if secret is not None else os.getenv(WEBHOOK_SECRET_ENV, "")
    ).strip()
    if not configured_secret:
        raise GitHubPrCheckError(
            503,
            f"GitHub webhook secret ({WEBHOOK_SECRET_ENV}) is not configured.",
        )

    presented = (signature_header or "").strip()
    if not presented.startswith("sha256="):
        raise GitHubPrCheckError(401, "Invalid or missing GitHub webhook signature.")

    digest = presented[7:].strip()
    if len(digest) != 64:
        raise GitHubPrCheckError(401, "Invalid or missing GitHub webhook signature.")

    expected_digest = hmac.new(
        configured_secret.encode("utf-8"),
        raw_body,
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(digest.lower(), expected_digest):
        raise GitHubPrCheckError(401, "Invalid or missing GitHub webhook signature.")


def _require_safe_git_identifier(raw_val: Any, pattern: re.Pattern[str], label: str) -> str:
    if not isinstance(raw_val, str):
        raise GitHubPrCheckError(422, f"Missing or invalid {label} in GitHub webhook payload.")
    cleaned = raw_val.strip()
    if not cleaned or ".." in cleaned or not pattern.match(cleaned):
        raise GitHubPrCheckError(422, f"Invalid {label} in GitHub webhook payload: '{cleaned}'.")
    return cleaned


def parse_pull_request_webhook(payload: dict[str, Any]) -> ParsedPullRequestEvent:
    """Parse and strictly validate a GitHub pull_request webhook payload."""
    if not isinstance(payload, dict):
        raise GitHubPrCheckError(422, "Webhook payload must be a JSON object.")

    action_raw = payload.get("action")
    action = action_raw.strip() if isinstance(action_raw, str) else ""
    if not action:
        raise GitHubPrCheckError(422, "Missing pull_request 'action' in webhook payload.")

    installation_id: int | None = None
    inst_obj = payload.get("installation")
    if isinstance(inst_obj, dict) and inst_obj.get("id") is not None:
        raw_inst_id = inst_obj["id"]
        if isinstance(raw_inst_id, bool) or not isinstance(raw_inst_id, int) or raw_inst_id < 1:
            raise GitHubPrCheckError(422, "Invalid installation.id in webhook payload.")
        installation_id = raw_inst_id

    repo_obj = payload.get("repository")
    if not isinstance(repo_obj, dict):
        raise GitHubPrCheckError(422, "Missing 'repository' object in webhook payload.")
    repo_full_name = _require_safe_git_identifier(
        repo_obj.get("full_name"), GITHUB_REPO_RE, "repository.full_name"
    )

    pr_obj = payload.get("pull_request")
    if not isinstance(pr_obj, dict):
        raise GitHubPrCheckError(422, "Missing 'pull_request' object in webhook payload.")

    raw_pr_num = payload.get("number", pr_obj.get("number"))
    if isinstance(raw_pr_num, bool) or not isinstance(raw_pr_num, int) or raw_pr_num < 1:
        raise GitHubPrCheckError(422, "Missing or invalid pull request number in webhook payload.")

    head_obj = pr_obj.get("head")
    base_obj = pr_obj.get("base")
    if not isinstance(head_obj, dict) or not isinstance(base_obj, dict):
        raise GitHubPrCheckError(422, "Missing pull_request head/base metadata.")

    head_sha = _require_safe_git_identifier(head_obj.get("sha"), _SAFE_SHA_RE, "pull_request.head.sha")
    head_ref = _require_safe_git_identifier(head_obj.get("ref"), _SAFE_REF_RE, "pull_request.head.ref")
    base_ref = _require_safe_git_identifier(base_obj.get("ref"), _SAFE_REF_RE, "pull_request.base.ref")
    html_url = str(pr_obj.get("html_url") or "")

    return ParsedPullRequestEvent(
        action=action,
        installation_id=installation_id,
        repo_full_name=repo_full_name,
        pr_number=raw_pr_num,
        head_sha=head_sha,
        base_ref=base_ref,
        head_ref=head_ref,
        html_url=html_url,
    )


def _normalize_pr_file_path(raw_path: str) -> str | None:
    cleaned = raw_path.strip().replace("\\", "/")
    if not cleaned or "\x00" in cleaned:
        return None
    if cleaned.startswith("/"):
        return None
    win_drive = PureWindowsPath(cleaned).drive
    if win_drive or (len(cleaned) >= 2 and cleaned[1] == ":"):
        return None
    parts = PurePosixPath(cleaned).parts
    if not parts or any(part == ".." for part in parts):
        return None
    if any(part in SKIP_DIR_PARTS for part in parts[:-1]):
        return None
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned or None


def _extract_github_api_error(resp: httpx.Response, token: str) -> str:
    try:
        data = resp.json()
        if isinstance(data, dict) and data.get("message"):
            return _sanitize_error_text(str(data["message"]), token)
    except ValueError:
        pass
    return _sanitize_error_text(resp.text[:240], token) or f"HTTP {resp.status_code}"


def _raise_for_pr_api_status(resp: httpx.Response, repo_full_name: str, token: str) -> None:
    if resp.status_code < 400:
        return
    msg = _extract_github_api_error(resp, token)
    if resp.status_code == 401:
        raise GitHubPrCheckError(401, "GitHub authentication failed (401) while reading PR files.")
    if resp.status_code == 403:
        raise GitHubPrCheckError(403, f"GitHub API access denied for '{repo_full_name}' (403): {msg}")
    if resp.status_code == 404:
        raise GitHubPrCheckError(404, f"GitHub PR or repository '{repo_full_name}' was not found (404).")
    raise GitHubPrCheckError(502, f"GitHub API returned status {resp.status_code}: {msg}")


async def _fetch_repo_file_at_ref(
    client: httpx.AsyncClient,
    *,
    repo_full_name: str,
    file_path: str,
    ref: str,
    token: str,
    allow_404: bool = False,
) -> str | None:
    quoted_path = quote(file_path, safe="/")
    resp = await client.get(
        f"/repos/{repo_full_name}/contents/{quoted_path}",
        params={"ref": ref},
    )
    if allow_404 and resp.status_code == 404:
        return None
    _raise_for_pr_api_status(resp, repo_full_name, token)
    meta = resp.json()
    if not isinstance(meta, dict):
        return None

    size_val = meta.get("size", 0)
    if isinstance(size_val, int) and size_val > MAX_PR_FILE_CHARS * 2:
        raise ValueError(f"File '{file_path}' exceeds size cap ({size_val} bytes).")

    encoding = str(meta.get("encoding") or "").lower()
    raw_content = meta.get("content")
    if encoding == "base64" and isinstance(raw_content, str):
        raw_bytes = base64.b64decode(raw_content)
        try:
            text = raw_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError(f"File '{file_path}' is not valid UTF-8.") from exc
        if len(text) > MAX_PR_FILE_CHARS:
            raise ValueError(f"File '{file_path}' exceeds {MAX_PR_FILE_CHARS} characters.")
        return text

    if isinstance(raw_content, str):
        if len(raw_content) > MAX_PR_FILE_CHARS:
            raise ValueError(f"File '{file_path}' exceeds {MAX_PR_FILE_CHARS} characters.")
        return raw_content
    return None


async def fetch_pr_changed_files_from_github(
    event: ParsedPullRequestEvent,
    *,
    token: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> FetchedPrFilesBundle:
    """Fetch changed supported source files and optional .baselinex.yml from GitHub REST API."""
    resolved_token = (
        token
        if token is not None
        else (os.getenv("BASELINEX_GITHUB_TOKEN", "").strip() or os.getenv("GITHUB_TOKEN", "").strip())
    )
    headers: dict[str, str] = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "BaseLineX-PR-Checker/1.0",
    }
    if resolved_token:
        headers["Authorization"] = f"Bearer {resolved_token}"

    try:
        async with httpx.AsyncClient(
            base_url=GITHUB_API_BASE,
            headers=headers,
            timeout=GITHUB_TIMEOUT_SECONDS,
            transport=transport,
        ) as client:
            files_resp = await client.get(
                f"/repos/{event.repo_full_name}/pulls/{event.pr_number}/files",
                params={"per_page": 100},
            )
            _raise_for_pr_api_status(files_resp, event.repo_full_name, resolved_token)
            raw_items = files_resp.json()
            if not isinstance(raw_items, list):
                raise GitHubPrCheckError(502, "Unexpected GitHub pulls files response payload.")

            candidates: list[tuple[str, str]] = []
            skipped_files: list[str] = []
            truncated = False

            for item in raw_items:
                if not isinstance(item, dict):
                    continue
                status = str(item.get("status") or "modified").strip().lower()
                raw_name = str(item.get("filename") or "")
                norm_name = _normalize_pr_file_path(raw_name)
                if not norm_name:
                    if raw_name:
                        skipped_files.append(raw_name)
                    continue
                if status == "removed":
                    continue
                suffix = Path(norm_name).suffix.lower()
                if suffix not in SUPPORTED_EXTENSION_RUNTIMES:
                    continue
                if len(candidates) >= MAX_PR_CHANGED_FILES:
                    truncated = True
                    skipped_files.append(norm_name)
                    continue
                candidates.append((norm_name, status))

            fetched_files: list[PrChangedFile] = []
            for norm_name, status in candidates:
                try:
                    source_text = await _fetch_repo_file_at_ref(
                        client,
                        repo_full_name=event.repo_full_name,
                        file_path=norm_name,
                        ref=event.head_sha,
                        token=resolved_token,
                        allow_404=False,
                    )
                except ValueError:
                    skipped_files.append(norm_name)
                    continue
                if source_text is None or not source_text.strip():
                    skipped_files.append(norm_name)
                    continue
                suffix = Path(norm_name).suffix.lower()
                fetched_files.append(
                    PrChangedFile(
                        filename=norm_name,
                        status=status,
                        source_code=source_text,
                        target_runtime=SUPPORTED_EXTENSION_RUNTIMES[suffix],
                    )
                )

            policy_yaml_text: str | None = None
            try:
                policy_yaml_text = await _fetch_repo_file_at_ref(
                    client,
                    repo_full_name=event.repo_full_name,
                    file_path=".baselinex.yml",
                    ref=event.head_sha,
                    token=resolved_token,
                    allow_404=True,
                )
            except ValueError:
                policy_yaml_text = None

            return FetchedPrFilesBundle(
                files=fetched_files,
                policy_yaml=policy_yaml_text,
                skipped_files=skipped_files,
                truncated=truncated,
            )
    except GitHubPrCheckError:
        raise
    except httpx.TimeoutException as exc:
        raise GitHubPrCheckError(504, "GitHub API request timed out while inspecting PR.") from exc
    except (httpx.HTTPError, ValueError, TypeError) as exc:
        safe_detail = _sanitize_error_text(str(exc), resolved_token)
        raise GitHubPrCheckError(502, f"GitHub PR inspection failed: {safe_detail}") from exc


async def _resolve_pr_files_bundle(
    event: ParsedPullRequestEvent,
    *,
    file_fetcher: PrFileFetcher | None = None,
    prefetched_files: list[PrChangedFile] | None = None,
    github_token: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> FetchedPrFilesBundle:
    if prefetched_files is not None:
        return FetchedPrFilesBundle(files=list(prefetched_files))

    target_fetcher: Any = (
        file_fetcher if file_fetcher is not None else fetch_pr_changed_files_from_github
    )
    kwargs: dict[str, Any] = {}
    if file_fetcher is None:
        if github_token is not None:
            kwargs["token"] = github_token
        if transport is not None:
            kwargs["transport"] = transport

    raw_res = target_fetcher(event, **kwargs)
    if inspect.isawaitable(raw_res):
        raw_res = await raw_res
    if isinstance(raw_res, FetchedPrFilesBundle):
        return raw_res
    return FetchedPrFilesBundle(files=list(raw_res))


async def evaluate_pull_request_files(
    event: ParsedPullRequestEvent,
    *,
    tenant: TenantContext | None = None,
    policy_yaml: str | None = None,
    file_fetcher: PrFileFetcher | None = None,
    prefetched_files: list[PrChangedFile] | None = None,
    github_token: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    record_audit: bool = True,
) -> GitHubPrCheckSummary:
    """Evaluate supported PR files via BaseLineX modernization, parity, and Policy-as-Code gates."""
    active_tenant = tenant or TenantContext()

    bundle = await _resolve_pr_files_bundle(
        event,
        file_fetcher=file_fetcher,
        prefetched_files=prefetched_files,
        github_token=github_token,
        transport=transport,
    )

    effective_policy_yaml = policy_yaml if policy_yaml is not None else bundle.policy_yaml
    if effective_policy_yaml is not None:
        try:
            active_policy = parse_policy_yaml(effective_policy_yaml)
        except PolicyParseError as exc:
            raise GitHubPrCheckError(exc.status_code, exc.detail) from exc
    else:
        active_policy = PolicyConfig()

    eligible_files: list[tuple[str, str, str]] = []
    skipped_files = list(bundle.skipped_files)
    truncated = bundle.truncated

    for changed in bundle.files:
        norm_path = _normalize_pr_file_path(changed.filename)
        if not norm_path:
            if changed.filename:
                skipped_files.append(changed.filename)
            continue
        if changed.status.strip().lower() == "removed":
            continue
        suffix = Path(norm_path).suffix.lower()
        if suffix not in SUPPORTED_EXTENSION_RUNTIMES:
            continue
        if not changed.source_code.strip() or len(changed.source_code) > MAX_PR_FILE_CHARS:
            skipped_files.append(norm_path)
            continue
        if len(eligible_files) >= MAX_PR_CHANGED_FILES:
            truncated = True
            skipped_files.append(norm_path)
            continue
        runtime = (changed.target_runtime or "").strip() or SUPPORTED_EXTENSION_RUNTIMES[suffix]
        eligible_files.append((norm_path, changed.source_code, runtime))

    repo_files_map = {path: code for path, code, _ in eligible_files}
    results: list[PrFileCheckResult] = []
    policy_violations: list[PrPolicyViolationSummary] = []
    passed_count = 0
    failed_count = 0

    for norm_path, source_code, target_runtime in eligible_files:
        run_id = uuid.uuid4().hex[:12]
        try:
            report = await modernize_and_verify_module(
                run_id=run_id,
                file_path=norm_path,
                legacy_code=source_code,
                target_runtime=target_runtime,
                repo_files=repo_files_map,
                policy=active_policy,
                tenant=active_tenant,
            )
            policy_eval = report.policy_evaluation or evaluate_policy(report, active_policy)
            parity_ok = report.parity.parity_verified and report.status == "VERIFIED_PARITY"
            policy_ok = policy_eval.passed
            file_passed = parity_ok and policy_ok

            sync_status = "skipped"
            if record_audit:
                sync_meta = await asyncio.to_thread(
                    sync_modernization_audit_to_gcp,
                    run_id,
                    report.model_dump(),
                    report.unified_diff,
                )
                sync_status = str(sync_meta.get("status", "skipped"))

            for v in policy_eval.violations:
                policy_violations.append(
                    PrPolicyViolationSummary(
                        file_path=norm_path,
                        rule=v.rule,
                        severity=v.severity,
                        message=v.message,
                        actual=v.actual,
                        threshold=v.threshold,
                    )
                )

            results.append(
                PrFileCheckResult(
                    file_path=norm_path,
                    target_runtime=target_runtime,
                    run_id=run_id,
                    status=report.status,
                    parity_verified=report.parity.parity_verified,
                    policy_passed=policy_ok,
                    passed=file_passed,
                    violations=policy_eval.violations,
                    gcp_sync_status=sync_status,
                    detail="" if file_passed else report.module_summary,
                )
            )
            if file_passed:
                passed_count += 1
            else:
                failed_count += 1
        except ModernizerServiceError as exc:
            failed_count += 1
            results.append(
                PrFileCheckResult(
                    file_path=norm_path,
                    target_runtime=target_runtime,
                    run_id=run_id,
                    status="ERROR",
                    parity_verified=False,
                    policy_passed=False,
                    passed=False,
                    violations=[],
                    gcp_sync_status="skipped",
                    detail=exc.detail,
                )
            )

    checked_files = len(results)
    overall_status: Literal["PASSED", "FAILED", "NO_SUPPORTED_FILES"] = (
        "NO_SUPPORTED_FILES"
        if checked_files == 0
        else "PASSED"
        if failed_count == 0
        else "FAILED"
    )

    return GitHubPrCheckSummary(
        repo=event.repo_full_name,
        pr_number=event.pr_number,
        head_sha=event.head_sha,
        base_ref=event.base_ref,
        head_ref=event.head_ref,
        installation_id=event.installation_id,
        org_id=active_tenant.org_id,
        workspace_id=active_tenant.workspace_id,
        actor=active_tenant.actor,
        checked_files=checked_files,
        passed_count=passed_count,
        failed_count=failed_count,
        policy_violations=policy_violations,
        results=results,
        skipped_files=skipped_files,
        truncated=truncated,
        status=overall_status,
    )
