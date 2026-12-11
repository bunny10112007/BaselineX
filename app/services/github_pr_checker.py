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
from app.services.pr_exporter import (
    GITHUB_API_BASE,
    GITHUB_TIMEOUT_SECONDS,
    _sanitize_error_text,
    _sha256_utf8,
    is_trusted_pass_receipt,
)
from app.services.receipt_store import (
    ReceiptStoreError,
    VerificationReceipt,
    get_receipt,
    save_receipt,
)
from app.services.repo_scanner import MAX_FILE_CHARS, SKIP_DIR_PARTS
from app.services.usage_meter import enforce_monthly_module_quota, record_usage_event

GITHUB_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_SAFE_REF_RE = re.compile(r"^[0-9A-Za-z._/-]{1,120}$")
_SAFE_SHA_RE = re.compile(r"^[0-9A-Za-z._-]{4,120}$")
WEBHOOK_SECRET_ENV = "BASELINEX_GITHUB_WEBHOOK_SECRET"
MAX_PR_CHANGED_FILES = 20
MAX_PR_FILE_CHARS = MAX_FILE_CHARS
MAX_WEBHOOK_BODY_BYTES = 1 * 1024 * 1024
MAX_CHECK_RUN_ANNOTATIONS = 50
PR_CHECKABLE_ACTIONS = frozenset({"opened", "synchronize", "reopened"})
CheckRunStatus = Literal[
    "published",
    "skipped_no_token",
    "skipped_missing_sha",
    "blocked_unverified",
    "failed",
]

SUPPORTED_EXTENSION_RUNTIMES: dict[str, str] = {
    ".py": "Python 3.12",
    ".js": "Node 22 + TypeScript",
    ".ts": "Node 22 + TypeScript",
    ".sql": "PostgreSQL 16",
    ".java": "java21",
    ".cs": "dotnet8",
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
    head_sha: str = ""
    base_ref: str = ""
    head_ref: str = ""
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
    head_sha: str = ""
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
    receipt_id: str | None = None
    status: Literal["VERIFIED_PARITY", "PARITY_FAILED", "CITATION_ERROR", "ERROR"]
    parity_verified: bool
    policy_passed: bool
    passed: bool
    violations: list[PolicyViolation] = Field(default_factory=list)
    gcp_sync_status: str = "skipped"
    detail: str = ""


class GitHubCheckRunAnnotation(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    path: str
    start_line: int = Field(default=1, ge=1)
    end_line: int = Field(default=1, ge=1)
    annotation_level: Literal["notice", "warning", "failure"] = "failure"
    title: str
    message: str


class CheckRunPublishResult(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    status: CheckRunStatus
    conclusion: Literal["success", "failure"] | None = None
    check_run_id: int | None = None
    html_url: str = ""
    annotations_count: int = Field(default=0, ge=0)
    detail: str = ""


class GitHubPrCheckSummary(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    repo: str
    pr_number: int = Field(ge=1)
    head_sha: str = ""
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
    check_run_status: CheckRunStatus = "skipped_no_token"
    check_run_conclusion: Literal["success", "failure"] | None = None
    check_run_url: str = ""
    check_run_id: int | None = None
    check_run_detail: str = ""


PrFileFetcher = Callable[
    [ParsedPullRequestEvent],
    Awaitable[list[PrChangedFile] | FetchedPrFilesBundle]
    | list[PrChangedFile]
    | FetchedPrFilesBundle,
]
CheckRunPublisher = Callable[
    ["GitHubPrCheckSummary", dict[str, Any]],
    Awaitable[CheckRunPublishResult] | CheckRunPublishResult,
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


def _resolve_github_token(explicit_token: str | None = None) -> str:
    if explicit_token is not None:
        return explicit_token.strip()
    return (
        os.getenv("BASELINEX_GITHUB_TOKEN", "").strip()
        or os.getenv("GITHUB_TOKEN", "").strip()
    )


def _build_github_headers(token: str) -> dict[str, str]:
    headers: dict[str, str] = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "BaseLineX-PR-Checker/1.0",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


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
        params={"ref": ref} if ref else None,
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
    resolved_token = _resolve_github_token(token)
    headers = _build_github_headers(resolved_token)

    try:
        async with httpx.AsyncClient(
            base_url=GITHUB_API_BASE,
            headers=headers,
            timeout=GITHUB_TIMEOUT_SECONDS,
            transport=transport,
        ) as client:
            resolved_head_sha = event.head_sha.strip()
            if not resolved_head_sha:
                pr_meta_resp = await client.get(
                    f"/repos/{event.repo_full_name}/pulls/{event.pr_number}"
                )
                if pr_meta_resp.status_code == 200:
                    pr_meta = pr_meta_resp.json()
                    if isinstance(pr_meta, dict):
                        head_obj = pr_meta.get("head")
                        if isinstance(head_obj, dict) and head_obj.get("sha"):
                            resolved_head_sha = str(head_obj["sha"]).strip()
                elif pr_meta_resp.status_code in {401, 403, 404}:
                    _raise_for_pr_api_status(pr_meta_resp, event.repo_full_name, resolved_token)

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
                        ref=resolved_head_sha,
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
                    ref=resolved_head_sha,
                    token=resolved_token,
                    allow_404=True,
                )
            except ValueError:
                policy_yaml_text = None

            return FetchedPrFilesBundle(
                files=fetched_files,
                policy_yaml=policy_yaml_text,
                head_sha=resolved_head_sha,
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


def _resolve_pr_runtime_name(file_path: str, target_runtime: str) -> str:
    fp = file_path.strip().lower()
    rt = target_runtime.strip().lower()
    if fp.endswith(".sql") or "postgres" in rt or rt == "sql":
        return "sql"
    if fp.endswith(".java") or "java" in rt:
        return "java"
    if fp.endswith(".cs") or "dotnet" in rt or ".net" in rt or "c#" in rt:
        return "dotnet"
    if fp.endswith((".js", ".cjs", ".mjs", ".ts", ".mts")) or "node" in rt or "typescript" in rt or "javascript" in rt:
        return "node"
    return "python"


def _persist_pr_file_receipt(
    *,
    tenant: TenantContext,
    repo_full_name: str,
    head_sha: str,
    file_path: str,
    source_code: str,
    target_runtime: str,
    report: Any,
    policy_ok: bool,
) -> VerificationReceipt | None:
    runtime = _resolve_pr_runtime_name(file_path, target_runtime)
    test_output = getattr(report.parity, "test_output", "") or ""
    if runtime == "sql":
        legacy_scope = "sqlite_projection"
    elif runtime in {"java", "dotnet"} and "structural_offline_fallback" in test_output:
        legacy_scope = "structural_only"
    else:
        legacy_scope = "executable"

    if legacy_scope == "structural_only":
        cases_run, cases_passed = 0, 0
    elif legacy_scope == "sqlite_projection":
        cases_run = 1
        cases_passed = 1 if report.parity.parity_verified else 0
    else:
        fuzz = getattr(report.parity, "fuzz_summary", None)
        if fuzz is not None and not fuzz.worker_failed and fuzz.fuzz_cases_run > 0:
            test_cases = 1 if report.characterization_tests.strip() else 0
            cases_run = fuzz.fuzz_cases_run + test_cases
            cases_passed = fuzz.fuzz_cases_passed + (test_cases if report.parity.tests_passed else 0)
        elif (
            report.characterization_tests.strip()
            or report.parity.baseline_exit_code == 0
            or report.parity.modernized_exit_code == 0
            or test_output.strip()
        ):
            cases_run = 1
            cases_passed = 1 if (report.parity.parity_verified and report.parity.tests_passed) else 0
        else:
            cases_run, cases_passed = 0, 0

    if legacy_scope == "sqlite_projection":
        verification_scope = "sqlite_projection"
    elif legacy_scope == "structural_only":
        verification_scope = "structural_only"
    else:
        verification_scope = "independent_callable_cases" if cases_run >= 1 else "structural_only"

    if (
        report.status == "VERIFIED_PARITY"
        and cases_run >= 1
        and cases_passed == cases_run
        and policy_ok
    ):
        outcome = "pass"
    elif cases_run == 0:
        outcome = "insufficient"
    else:
        outcome = "fail"

    candidate_sha = _sha256_utf8(report.modernized_code)
    payload = {
        "schema_version": 1,
        "run_id": report.run_id,
        "file_path": file_path,
        "repo_full_name": repo_full_name,
        "base_commit_sha": head_sha or None,
        "source_sha256": _sha256_utf8(source_code),
        "display_candidate_sha256": candidate_sha,
        "candidate_sha256": candidate_sha,
        "tests_sha256": _sha256_utf8(report.characterization_tests) if report.characterization_tests else None,
        "baseline_snapshot_sha256": None,
        "candidate_snapshot_sha256": None,
        "runtime": runtime,
        "verification_scope": verification_scope,
        "outcome": outcome,
        "cases_run": cases_run,
        "cases_passed": cases_passed,
        "policy_passed": policy_ok,
        "runner_revision": None,
    }
    try:
        rid = save_receipt(tenant, payload)
        return get_receipt(tenant, rid)
    except ReceiptStoreError:
        return None


async def evaluate_pull_request_files(
    event: ParsedPullRequestEvent,
    *,
    tenant: TenantContext | None = None,
    policy_yaml: str | None = None,
    file_fetcher: PrFileFetcher | None = None,
    prefetched_files: list[PrChangedFile] | None = None,
    github_token: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    check_run_publisher: CheckRunPublisher | None = None,
    publish_check_run: bool = True,
    record_audit: bool = True,
    receipt_id: str | None = None,
) -> GitHubPrCheckSummary:
    """Evaluate supported PR files via BaseLineX modernization, parity, and Policy-as-Code gates."""
    active_tenant = tenant or TenantContext()
    await asyncio.to_thread(enforce_monthly_module_quota, active_tenant)

    provided_receipt: VerificationReceipt | None = None
    cleaned_receipt_id = (receipt_id or "").strip() or None
    if cleaned_receipt_id is not None:
        try:
            provided_receipt = await asyncio.to_thread(
                get_receipt,
                active_tenant,
                cleaned_receipt_id,
            )
        except ReceiptStoreError as exc:
            raise GitHubPrCheckError(exc.status_code, exc.detail) from exc

    bundle = await _resolve_pr_files_bundle(
        event,
        file_fetcher=file_fetcher,
        prefetched_files=prefetched_files,
        github_token=github_token,
        transport=transport,
    )
    effective_head_sha = event.head_sha.strip() or bundle.head_sha.strip()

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
    file_receipts: list[VerificationReceipt] = []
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

            stored_receipt = await asyncio.to_thread(
                _persist_pr_file_receipt,
                tenant=active_tenant,
                repo_full_name=event.repo_full_name,
                head_sha=effective_head_sha,
                file_path=norm_path,
                source_code=source_code,
                target_runtime=target_runtime,
                report=report,
                policy_ok=policy_ok,
            )
            if stored_receipt is not None:
                file_receipts.append(stored_receipt)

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
                    receipt_id=stored_receipt.receipt_id if stored_receipt is not None else None,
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
    completed_modules = sum(1 for item in results if item.status != "ERROR")
    await asyncio.to_thread(
        record_usage_event,
        org_id=active_tenant.org_id,
        workspace_id=active_tenant.workspace_id,
        verified_modules=completed_modules,
        parity_runs=completed_modules,
        pr_checks=1,
    )
    overall_status: Literal["PASSED", "FAILED", "NO_SUPPORTED_FILES"] = (
        "NO_SUPPORTED_FILES"
        if checked_files == 0
        else "PASSED"
        if failed_count == 0
        else "FAILED"
    )

    summary = GitHubPrCheckSummary(
        repo=event.repo_full_name,
        pr_number=event.pr_number,
        head_sha=effective_head_sha,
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

    if publish_check_run:
        is_github_sourced = prefetched_files is None and event.action != "manual"
        has_valid_provided_receipt = (
            provided_receipt is not None
            and is_trusted_pass_receipt(provided_receipt)
            and provided_receipt.repo_full_name == event.repo_full_name
            and bool(effective_head_sha)
            and provided_receipt.base_commit_sha == effective_head_sha
            and len(eligible_files) == 1
            and provided_receipt.file_path == eligible_files[0][0]
            and provided_receipt.source_sha256 == _sha256_utf8(eligible_files[0][1])
        )
        effective_receipts = (
            [provided_receipt]
            if has_valid_provided_receipt and provided_receipt is not None
            else file_receipts
        )
        allow_check_run = is_github_sourced or has_valid_provided_receipt
        pub_kwargs: dict[str, Any] = {
            "allow_trusted_success": allow_check_run,
            "trusted_receipts": effective_receipts,
        }
        if github_token is not None:
            pub_kwargs["token"] = github_token
        if transport is not None:
            pub_kwargs["transport"] = transport
        if check_run_publisher is not None:
            pub_kwargs["check_run_publisher"] = check_run_publisher

        pub_res = await publish_github_check_run(summary, **pub_kwargs)
        summary = summary.model_copy(
            update={
                "check_run_status": pub_res.status,
                "check_run_conclusion": pub_res.conclusion,
                "check_run_url": pub_res.html_url,
                "check_run_id": pub_res.check_run_id,
                "check_run_detail": pub_res.detail,
            }
        )

    return summary


def build_check_run_annotations(summary: GitHubPrCheckSummary) -> list[GitHubCheckRunAnnotation]:
    """Build capped GitHub Check Run file and policy annotations."""
    annotations: list[GitHubCheckRunAnnotation] = []
    annotated_paths: set[str] = set()

    for violation in summary.policy_violations:
        if len(annotations) >= MAX_CHECK_RUN_ANNOTATIONS:
            break
        annotated_paths.add(violation.file_path)
        threshold_info = ""
        if violation.actual or violation.threshold:
            threshold_info = f" (actual={violation.actual}, threshold={violation.threshold})"
        annotations.append(
            GitHubCheckRunAnnotation(
                path=violation.file_path,
                start_line=1,
                end_line=1,
                annotation_level="warning" if violation.severity == "WARNING" else "failure",
                title=f"Policy violation: {violation.rule}",
                message=f"{violation.message}{threshold_info}",
            )
        )

    for res in summary.results:
        if len(annotations) >= MAX_CHECK_RUN_ANNOTATIONS:
            break
        if res.passed or res.file_path in annotated_paths:
            continue
        annotations.append(
            GitHubCheckRunAnnotation(
                path=res.file_path,
                start_line=1,
                end_line=1,
                annotation_level="failure",
                title=f"Parity check failed ({res.status})",
                message=(
                    res.detail
                    or f"{res.file_path} failed baseline parity verification on {res.target_runtime}."
                ),
            )
        )

    return annotations


def build_check_run_markdown(summary: GitHubPrCheckSummary) -> str:
    """Render concise Markdown summary for GitHub Check Runs."""
    lines: list[str] = [
        f"### BaseLineX PR Parity & Policy Gate (`{summary.status}`)",
        "",
        f"- **Repository:** `{summary.repo}` (PR `#{summary.pr_number}`)",
        f"- **Tenant Scope:** `{summary.org_id}/{summary.workspace_id}`",
        f"- **Checked Files:** `{summary.checked_files}` | **Passed:** `{summary.passed_count}` | **Failed:** `{summary.failed_count}` | **Policy Violations:** `{len(summary.policy_violations)}`",
    ]
    if summary.results:
        lines.extend(
            [
                "",
                "| File | Runtime | Status | Parity | Policy | Run ID |",
                "| --- | --- | --- | --- | --- | --- |",
            ]
        )
        for item in summary.results:
            parity_label = "PASS" if item.parity_verified else "FAIL"
            policy_label = "PASS" if item.policy_passed else f"FAIL ({len(item.violations)})"
            lines.append(
                f"| `{item.file_path}` | `{item.target_runtime}` | `{item.status}` | {parity_label} | {policy_label} | `{item.run_id}` |"
            )

    if summary.policy_violations:
        lines.extend(["", "#### Policy Violations"])
        for v in summary.policy_violations:
            lines.append(f"- `{v.file_path}` (`{v.severity}` / `{v.rule}`): {v.message}")

    return "\n".join(lines).strip() + "\n"


async def publish_github_check_run(
    summary: GitHubPrCheckSummary,
    *,
    token: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    check_run_publisher: CheckRunPublisher | None = None,
    allow_trusted_success: bool = False,
    trusted_receipts: list[VerificationReceipt] | None = None,
) -> CheckRunPublishResult:
    """Publish a GitHub Check Run only when SHA, source verification, and passing receipts hold."""
    raw_conclusion: Literal["success", "failure"] = (
        "success"
        if summary.checked_files >= 1
        and summary.failed_count == 0
        and len(summary.policy_violations) == 0
        else "failure"
    )
    effective_sha = summary.head_sha.strip()
    if not effective_sha:
        return CheckRunPublishResult(
            status="skipped_missing_sha",
            conclusion=None if raw_conclusion == "success" else raw_conclusion,
            detail="Skipped Check Run publishing: head_sha is not available.",
        )

    resolved_token = _resolve_github_token(token)
    if not resolved_token:
        return CheckRunPublishResult(
            status="skipped_no_token",
            conclusion=None if (raw_conclusion == "success" and not allow_trusted_success) else raw_conclusion,
            detail="Skipped Check Run publishing: no GitHub token configured.",
        )

    if not allow_trusted_success:
        return CheckRunPublishResult(
            status="blocked_unverified",
            conclusion=None,
            detail="Blocked GitHub Check Run publishing: unverified manual/prefetched source without a validated server receipt.",
        )

    if raw_conclusion == "success":
        receipts = list(trusted_receipts or [])
        receipts_valid = (
            summary.checked_files >= 1
            and len(receipts) >= summary.checked_files
            and all(
                is_trusted_pass_receipt(r)
                and (not r.repo_full_name or r.repo_full_name == summary.repo)
                and (not r.base_commit_sha or r.base_commit_sha == effective_sha)
                for r in receipts
            )
        )
        if not receipts_valid:
            return CheckRunPublishResult(
                status="blocked_unverified",
                conclusion=None,
                detail="Blocked trusted GitHub Check Run: passing server verification receipts are required.",
            )

    conclusion = raw_conclusion

    annotations = build_check_run_annotations(summary)
    title = (
        f"Parity & Policy passed ({summary.passed_count}/{summary.checked_files})"
        if conclusion == "success"
        else f"Gate failed: {summary.failed_count} failed, {len(summary.policy_violations)} policy violation(s)"
    )
    payload: dict[str, Any] = {
        "name": "BaseLineX Parity & Policy Gate",
        "head_sha": effective_sha,
        "status": "completed",
        "conclusion": conclusion,
        "output": {
            "title": title,
            "summary": build_check_run_markdown(summary),
            "annotations": [ann.model_dump() for ann in annotations],
        },
    }

    if check_run_publisher is not None:
        try:
            hook_res = check_run_publisher(summary, payload)
            if inspect.isawaitable(hook_res):
                hook_res = await hook_res
            return hook_res
        except Exception as exc:
            safe_detail = _sanitize_error_text(str(exc), resolved_token)
            return CheckRunPublishResult(
                status="failed",
                conclusion=conclusion,
                annotations_count=len(annotations),
                detail=f"Check Run publisher hook failed: {safe_detail}",
            )

    headers = _build_github_headers(resolved_token)
    try:
        async with httpx.AsyncClient(
            base_url=GITHUB_API_BASE,
            headers=headers,
            timeout=GITHUB_TIMEOUT_SECONDS,
            transport=transport,
        ) as client:
            resp = await client.post(
                f"/repos/{summary.repo}/check-runs",
                json=payload,
            )
            if resp.status_code >= 400:
                msg = _extract_github_api_error(resp, resolved_token)
                return CheckRunPublishResult(
                    status="failed",
                    conclusion=conclusion,
                    annotations_count=len(annotations),
                    detail=f"GitHub Check Run API returned HTTP {resp.status_code}: {msg}",
                )
            data = resp.json()
            check_run_id = int(data["id"]) if isinstance(data, dict) and data.get("id") else None
            html_url = str(data.get("html_url") or "") if isinstance(data, dict) else ""
            return CheckRunPublishResult(
                status="published",
                conclusion=conclusion,
                check_run_id=check_run_id,
                html_url=html_url,
                annotations_count=len(annotations),
                detail="Published GitHub Check Run.",
            )
    except httpx.TimeoutException:
        return CheckRunPublishResult(
            status="failed",
            conclusion=conclusion,
            annotations_count=len(annotations),
            detail="GitHub Check Run API request timed out after 15s.",
        )
    except (httpx.HTTPError, ValueError, TypeError) as exc:
        safe_detail = _sanitize_error_text(str(exc), resolved_token)
        return CheckRunPublishResult(
            status="failed",
            conclusion=conclusion,
            annotations_count=len(annotations),
            detail=f"GitHub Check Run request failed: {safe_detail}",
        )
