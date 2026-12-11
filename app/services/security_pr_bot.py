"""Automated GitHub Security Auto-Patch PR service."""

from __future__ import annotations

import base64
import inspect
import re
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from pathlib import PurePosixPath
from typing import Any, Literal
from urllib.parse import quote

import httpx
from pydantic import BaseModel, ConfigDict, Field

from app.core.tenant import (
    DEFAULT_ACTOR,
    DEFAULT_ORG_ID,
    DEFAULT_WORKSPACE_ID,
    TenantContext,
)
from app.services.github_pr_checker import GITHUB_REPO_RE, _resolve_github_token
from app.services.llm_provider import LlmRuntimeConfig
from app.services.pr_exporter import (
    GITHUB_API_BASE,
    GITHUB_TIMEOUT_SECONDS,
    _sanitize_error_text,
)
from app.services.repo_scanner import MAX_FILE_CHARS, SKIP_DIR_PARTS
from app.services.security_gate import scrub_text_of_secrets, truncate_output
from app.services.security_patcher import (
    MAX_SECURITY_FILES,
    SUPPORTED_CODE_EXTENSIONS,
    SUPPORTED_MANIFEST_NAMES,
    AdvisoryFetcher,
    SecurityAutoPatchResponse,
    SecurityPatchError,
    run_security_auto_patch,
    validate_safe_security_path,
)

GITHUB_SECURITY_API_VERSION = "2026-03-10"
_SAFE_BRANCH_RE = re.compile(r"^[0-9A-Za-z._/-]{1,120}$")

AutoPatchPrStatus = Literal[
    "opened",
    "dry_run",
    "skipped_no_token",
    "no_patches_needed",
]


class SecurityPrBotError(Exception):
    """Typed GitHub security auto-patch PR error mapped cleanly to HTTP responses."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class FetchedRepoBlob(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    path: str
    content: str
    sha: str = ""


class GitHubAutoPatchPrResponse(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    status: AutoPatchPrStatus
    repo: str
    base_branch: str
    branch_name: str = ""
    base_sha: str = ""
    pr_url: str = ""
    pr_number: int | None = None
    org_id: str = DEFAULT_ORG_ID
    workspace_id: str = DEFAULT_WORKSPACE_ID
    actor: str = DEFAULT_ACTOR
    scanned_files: int = Field(default=0, ge=0)
    dependencies_count: int = Field(default=0, ge=0)
    vulnerabilities_count: int = Field(default=0, ge=0)
    patched_cve_count: int = Field(default=0, ge=0)
    code_fixes_count: int = Field(default=0, ge=0)
    verified_code_files: int = Field(default=0, ge=0)
    failed_code_files: int = Field(default=0, ge=0)
    severity_counts: dict[str, int] = Field(default_factory=dict)
    patched_files: dict[str, str] = Field(default_factory=dict)
    combined_diff: str = ""
    pr_markdown: str = ""
    detail: str = ""


RepoFilesFetcher = Callable[
    [str, str, list[str] | None],
    Awaitable[list[FetchedRepoBlob] | tuple[list[FetchedRepoBlob], str]]
    | list[FetchedRepoBlob]
    | tuple[list[FetchedRepoBlob], str],
]


def _validate_repo_and_branch(repo: str, base_branch: str) -> tuple[str, str]:
    repo_clean = (repo or "").strip().strip("/")
    if not repo_clean or ".." in repo_clean or not GITHUB_REPO_RE.match(repo_clean):
        raise SecurityPrBotError(422, "Repository must be specified in 'owner/repo' format.")

    branch_clean = (base_branch or "main").strip()
    if (
        not branch_clean
        or ".." in branch_clean
        or any(ch.isspace() for ch in branch_clean)
        or not _SAFE_BRANCH_RE.match(branch_clean)
    ):
        raise SecurityPrBotError(422, f"Invalid base branch name: '{branch_clean}'.")
    return repo_clean, branch_clean


def _validate_target_paths(target_paths: list[str] | None) -> list[str] | None:
    if target_paths is None:
        return None
    cleaned: list[str] = []
    for raw in target_paths:
        stripped = raw.strip().rstrip("/")
        if not stripped:
            continue
        try:
            norm = validate_safe_security_path(stripped)
        except SecurityPatchError as exc:
            raise SecurityPrBotError(400, exc.detail) from exc
        cleaned.append(norm)
    return cleaned or None


def _matches_target_paths(path: str, filters: list[str] | None) -> bool:
    if not filters:
        return True
    for target in filters:
        clean_target = target.rstrip("/")
        if path == clean_target or path.startswith(f"{clean_target}/"):
            return True
    return False


def _is_supported_security_path(path: str) -> tuple[bool, bool]:
    """Return (is_supported, is_manifest) for supported manifests and web code files."""
    parts = PurePosixPath(path).parts
    if any(part in SKIP_DIR_PARTS for part in parts[:-1]):
        return False, False
    name = PurePosixPath(path).name.lower()
    suffix = PurePosixPath(path).suffix.lower()
    if name in SUPPORTED_MANIFEST_NAMES:
        return True, True
    if suffix in SUPPORTED_CODE_EXTENSIONS:
        return True, False
    return False, False


def _build_github_headers(token: str) -> dict[str, str]:
    headers: dict[str, str] = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": GITHUB_SECURITY_API_VERSION,
        "User-Agent": "BaseLineX-Security-PR-Bot/1.0",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _raise_for_github_status(resp: httpx.Response, repo: str, token: str) -> None:
    if resp.status_code < 400:
        return
    raw_msg = ""
    try:
        data = resp.json()
        if isinstance(data, dict) and data.get("message"):
            raw_msg = str(data["message"])
    except ValueError:
        raw_msg = resp.text[:240]
    safe_msg = scrub_text_of_secrets(
        _sanitize_error_text(raw_msg or f"HTTP {resp.status_code}", token),
        file_path="github_api",
    )
    if resp.status_code == 401:
        raise SecurityPrBotError(
            401,
            "GitHub authentication failed (401): check BASELINEX_GITHUB_TOKEN / GITHUB_TOKEN.",
        )
    if resp.status_code == 403:
        raise SecurityPrBotError(
            403,
            f"GitHub API access denied for '{repo}' (403): {safe_msg}",
        )
    if resp.status_code == 404:
        raise SecurityPrBotError(
            404,
            f"GitHub repository, branch, or resource not found in '{repo}' (404): {safe_msg}",
        )
    if resp.status_code == 422:
        raise SecurityPrBotError(
            422,
            f"GitHub rejected repository update in '{repo}' (422): {safe_msg}",
        )
    raise SecurityPrBotError(
        502,
        f"GitHub API error for '{repo}' (HTTP {resp.status_code}): {safe_msg}",
    )


async def _fetch_repo_files_from_github(
    client: httpx.AsyncClient,
    *,
    repo: str,
    base_branch: str,
    target_paths: list[str] | None,
    token: str,
) -> tuple[list[FetchedRepoBlob], str]:
    quoted_branch = quote(base_branch, safe="")
    ref_resp = await client.get(f"/repos/{repo}/git/ref/heads/{quoted_branch}")
    _raise_for_github_status(ref_resp, repo, token)
    ref_data = ref_resp.json()
    base_sha = (
        str(ref_data.get("object", {}).get("sha") or "")
        if isinstance(ref_data, dict)
        else ""
    ).strip()

    tree_resp = await client.get(
        f"/repos/{repo}/git/trees/{quoted_branch}",
        params={"recursive": "1"},
    )
    _raise_for_github_status(tree_resp, repo, token)
    tree_json = tree_resp.json()
    tree_items = tree_json.get("tree") if isinstance(tree_json, dict) else None
    if not isinstance(tree_items, list):
        raise SecurityPrBotError(502, "Unexpected GitHub git tree response payload.")

    manifest_candidates: list[tuple[str, str]] = []
    code_candidates: list[tuple[str, str]] = []
    for item in tree_items:
        if not isinstance(item, dict) or item.get("type") != "blob":
            continue
        raw_path = str(item.get("path") or "")
        try:
            norm = validate_safe_security_path(raw_path)
        except SecurityPatchError:
            continue
        if not _matches_target_paths(norm, target_paths):
            continue
        size_val = item.get("size")
        if isinstance(size_val, int) and size_val > MAX_FILE_CHARS * 2:
            continue
        supported, is_manifest = _is_supported_security_path(norm)
        if not supported:
            continue
        sha_val = str(item.get("sha") or "")
        if is_manifest:
            manifest_candidates.append((norm, sha_val))
        else:
            code_candidates.append((norm, sha_val))

    selected = (manifest_candidates + code_candidates)[:MAX_SECURITY_FILES]
    blobs: list[FetchedRepoBlob] = []

    for norm_path, tree_sha in selected:
        quoted_path = quote(norm_path, safe="/")
        file_resp = await client.get(
            f"/repos/{repo}/contents/{quoted_path}",
            params={"ref": base_branch},
        )
        _raise_for_github_status(file_resp, repo, token)
        meta = file_resp.json()
        if not isinstance(meta, dict):
            continue
        encoding = str(meta.get("encoding") or "").lower()
        raw_content = meta.get("content")
        text: str | None = None
        if encoding == "base64" and isinstance(raw_content, str):
            raw_bytes = base64.b64decode(raw_content)
            if b"\x00" in raw_bytes:
                continue
            try:
                text = raw_bytes.decode("utf-8")
            except UnicodeDecodeError:
                continue
        elif isinstance(raw_content, str):
            text = raw_content
        if not text or not text.strip() or len(text) > MAX_FILE_CHARS:
            continue
        blob_sha = str(meta.get("sha") or tree_sha or "")
        blobs.append(FetchedRepoBlob(path=norm_path, content=text, sha=blob_sha))

    return blobs, base_sha


def build_security_pr_markdown(
    *,
    repo: str,
    base_branch: str,
    patch_result: SecurityAutoPatchResponse,
) -> str:
    """Build reviewer-ready Markdown summary table for an automated security patch PR."""
    lines: list[str] = [
        f"## BaseLineX Automated Security Auto-Patch (`{repo}` -> `{base_branch}`)",
        "",
        f"- **Patched Vulnerabilities:** {patch_result.patched_dependencies_count} "
        f"(detected={patch_result.vulnerabilities_count})",
        f"- **Code Sinks Remediated:** {patch_result.code_fixes_count}",
        f"- **Parity Verification:** verified={patch_result.verified_code_files}, "
        f"failed={patch_result.failed_code_files}",
        "",
        "| Package / File | Vulnerability | Current -> Fixed | Severity | Parity Status |",
        "| --- | --- | --- | --- | --- |",
    ]

    row_count = 0
    for manifest in patch_result.manifest_results:
        for vuln in manifest.vulnerabilities:
            fixed_label = vuln.fixed_version or "review_required"
            lines.append(
                f"| `{vuln.package_name}` (`{manifest.manifest_path}`) | `{vuln.advisory_id}` | "
                f"`{vuln.current_version}` -> `{fixed_label}` | `{vuln.severity}` | "
                f"`{'patched' if vuln.fixed_version else 'advisory_only'}` |"
            )
            row_count += 1

    for code_res in patch_result.code_results:
        for sink in code_res.findings:
            lines.append(
                f"| `{code_res.file_path}:L{sink.line}` | `{sink.rule_id}` ({sink.attack_class}) | "
                f"`vulnerable` -> `hardened` | `{sink.severity}` | `{code_res.parity_status}` |"
            )
            row_count += 1

    if row_count == 0:
        lines.append("| — | None | — | — | `CLEAN` |")

    if patch_result.offline_fallback:
        lines.extend(
            [
                "",
                "_Generated using BaseLineX deterministic security rules (offline CVE catalog mode)._",
            ]
        )

    return "\n".join(lines).strip() + "\n"


async def _create_branch_with_collision_fallback(
    client: httpx.AsyncClient,
    *,
    repo: str,
    base_branch: str,
    base_sha: str,
    token: str,
) -> str:
    date_tag = datetime.now(timezone.utc).strftime("%Y%m%d")
    short_sha = (base_sha or uuid.uuid4().hex)[:7]
    candidate = f"baselinex/security-patch-{date_tag}-{short_sha}"

    resp = await client.post(
        f"/repos/{repo}/git/refs",
        json={"ref": f"refs/heads/{candidate}", "sha": base_sha},
    )
    if resp.status_code != 422:
        _raise_for_github_status(resp, repo, token)
        return candidate

    # Retry once with short random suffix if scheduled run repeats on identical base SHA
    fallback_branch = f"{candidate}-{uuid.uuid4().hex[:4]}"
    retry_resp = await client.post(
        f"/repos/{repo}/git/refs",
        json={"ref": f"refs/heads/{fallback_branch}", "sha": base_sha},
    )
    _raise_for_github_status(retry_resp, repo, token)
    return fallback_branch


async def run_github_security_autopatch_pr(
    *,
    repo: str,
    base_branch: str = "main",
    target_paths: list[str] | None = None,
    dry_run: bool = False,
    verify_parity: bool = True,
    use_cache: bool = True,
    tenant: TenantContext | None = None,
    llm_config: LlmRuntimeConfig | None = None,
    github_token: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    osv_transport: httpx.AsyncBaseTransport | None = None,
    repo_fetcher: RepoFilesFetcher | None = None,
    advisory_fetcher: AdvisoryFetcher | None = None,
) -> GitHubAutoPatchPrResponse:
    """Scan a GitHub repository's manifests/web files, patch, verify parity, and open a PR."""
    repo_clean, branch_clean = _validate_repo_and_branch(repo, base_branch)
    filtered_paths = _validate_target_paths(target_paths)
    active_tenant = tenant or TenantContext()
    resolved_token = _resolve_github_token(github_token)

    base_sha = ""
    blobs: list[FetchedRepoBlob] = []

    try:
        if repo_fetcher is not None:
            raw_res = repo_fetcher(repo_clean, branch_clean, filtered_paths)
            if inspect.isawaitable(raw_res):
                raw_res = await raw_res
            if isinstance(raw_res, tuple):
                blobs, base_sha = list(raw_res[0]), str(raw_res[1] or "")
            else:
                blobs = list(raw_res)
        else:
            headers = _build_github_headers(resolved_token)
            try:
                async with httpx.AsyncClient(
                    base_url=GITHUB_API_BASE,
                    headers=headers,
                    timeout=GITHUB_TIMEOUT_SECONDS,
                    transport=transport,
                ) as client:
                    blobs, base_sha = await _fetch_repo_files_from_github(
                        client,
                        repo=repo_clean,
                        base_branch=branch_clean,
                        target_paths=filtered_paths,
                        token=resolved_token,
                    )
            except SecurityPrBotError:
                raise
            except httpx.TimeoutException as exc:
                raise SecurityPrBotError(
                    504, "GitHub API request timed out while reading repository tree."
                ) from exc
            except (httpx.HTTPError, ValueError, TypeError) as exc:
                safe_detail = scrub_text_of_secrets(
                    _sanitize_error_text(str(exc), resolved_token),
                    file_path="github_api",
                )
                raise SecurityPrBotError(
                    502, f"Failed to fetch GitHub repository files: {safe_detail}"
                ) from exc

        if filtered_paths is not None:
            blobs = [b for b in blobs if _matches_target_paths(b.path, filtered_paths)]

        if not blobs:
            return GitHubAutoPatchPrResponse(
                status="no_patches_needed",
                repo=repo_clean,
                base_branch=branch_clean,
                base_sha=base_sha,
                org_id=active_tenant.org_id,
                workspace_id=active_tenant.workspace_id,
                actor=active_tenant.actor,
                detail="No supported manifests or web source files matched the repository scan.",
            )

        orig_by_path = {b.path: b.content for b in blobs}
        sha_by_path = {b.path: b.sha for b in blobs}
        file_pairs = [(b.path, b.content) for b in blobs]

        try:
            patch_res = await run_security_auto_patch(
                file_pairs,
                tenant=active_tenant,
                use_cache=use_cache,
                verify_parity=verify_parity,
                llm_config=llm_config,
                transport=osv_transport,
                advisory_fetcher=advisory_fetcher,
            )
        except SecurityPatchError as exc:
            raise SecurityPrBotError(exc.status_code, exc.detail) from exc

        from app.services.security_gate import prepare_deployable_code
        try:
            deployable = {path: prepare_deployable_code(orig_by_path.get(path, ""), content)
                          for path, content in patch_res.patched_files.items()}
        except ValueError as exc:
            raise SecurityPrBotError(422, str(exc)) from exc
        if verify_parity and patch_res.failed_code_files and not dry_run:
            raise SecurityPrBotError(409, "Security patch verification failed or is unavailable; publication blocked.")

        changed_files: dict[str, str] = {
            path: content
            for path, content in deployable.items()
            if orig_by_path.get(path) != content
        }
        pr_markdown = build_security_pr_markdown(
            repo=repo_clean,
            base_branch=branch_clean,
            patch_result=patch_res,
        )

        if not changed_files:
            return GitHubAutoPatchPrResponse(
                status="no_patches_needed",
                repo=repo_clean,
                base_branch=branch_clean,
                base_sha=base_sha,
                org_id=active_tenant.org_id,
                workspace_id=active_tenant.workspace_id,
                actor=active_tenant.actor,
                scanned_files=patch_res.scanned_files,
                dependencies_count=patch_res.dependencies_count,
                vulnerabilities_count=patch_res.vulnerabilities_count,
                patched_cve_count=0,
                code_fixes_count=0,
                verified_code_files=patch_res.verified_code_files,
                failed_code_files=patch_res.failed_code_files,
                severity_counts=patch_res.severity_counts,
                pr_markdown=pr_markdown,
                detail="All scanned manifests and source files are already clean.",
            )

        common_payload: dict[str, Any] = {
            "repo": repo_clean,
            "base_branch": branch_clean,
            "base_sha": base_sha,
            "org_id": active_tenant.org_id,
            "workspace_id": active_tenant.workspace_id,
            "actor": active_tenant.actor,
            "scanned_files": patch_res.scanned_files,
            "dependencies_count": patch_res.dependencies_count,
            "vulnerabilities_count": patch_res.vulnerabilities_count,
            "patched_cve_count": patch_res.patched_dependencies_count,
            "code_fixes_count": patch_res.code_fixes_count,
            "verified_code_files": patch_res.verified_code_files,
            "failed_code_files": patch_res.failed_code_files,
            "severity_counts": patch_res.severity_counts,
            "patched_files": changed_files,
            "combined_diff": truncate_output(patch_res.combined_diff),
            "pr_markdown": pr_markdown,
        }

        if dry_run:
            return GitHubAutoPatchPrResponse(
                status="dry_run",
                detail="Dry run completed: generated verified patches without modifying GitHub.",
                **common_payload,
            )

        if not resolved_token:
            return GitHubAutoPatchPrResponse(
                status="skipped_no_token",
                detail=(
                    "Generated verified patches locally; skipped opening GitHub PR because "
                    "BASELINEX_GITHUB_TOKEN / GITHUB_TOKEN is not configured."
                ),
                **common_payload,
            )

        headers = _build_github_headers(resolved_token)
        try:
            async with httpx.AsyncClient(
                base_url=GITHUB_API_BASE,
                headers=headers,
                timeout=GITHUB_TIMEOUT_SECONDS,
                transport=transport,
            ) as client:
                if not base_sha:
                    quoted_branch = quote(branch_clean, safe="")
                    ref_resp = await client.get(f"/repos/{repo_clean}/git/ref/heads/{quoted_branch}")
                    _raise_for_github_status(ref_resp, repo_clean, resolved_token)
                    base_sha = str(ref_resp.json().get("object", {}).get("sha") or "").strip()
                    common_payload["base_sha"] = base_sha

                branch_name = await _create_branch_with_collision_fallback(
                    client,
                    repo=repo_clean,
                    base_branch=branch_clean,
                    base_sha=base_sha,
                    token=resolved_token,
                )
                branch_created = True
                try:
                    for file_path, new_content in changed_files.items():
                        quoted_file = quote(file_path, safe="/")
                        file_sha = sha_by_path.get(file_path, "")
                        if not file_sha:
                            meta_resp = await client.get(
                                f"/repos/{repo_clean}/contents/{quoted_file}",
                                params={"ref": branch_name},
                            )
                            if meta_resp.status_code == 200 and isinstance(meta_resp.json(), dict):
                                file_sha = str(meta_resp.json().get("sha") or "")

                        put_payload: dict[str, str] = {
                            "message": f"fix(security): automated BaseLineX patch for {file_path}",
                            "content": base64.b64encode(new_content.encode("utf-8")).decode("ascii"),
                            "branch": branch_name,
                        }
                        if file_sha:
                            put_payload["sha"] = file_sha

                        put_resp = await client.put(
                            f"/repos/{repo_clean}/contents/{quoted_file}",
                            json=put_payload,
                        )
                        _raise_for_github_status(put_resp, repo_clean, resolved_token)

                    pr_title = (
                        f"[BaseLineX Security] Patch {patch_res.patched_dependencies_count} dependency "
                        f"and {patch_res.code_fixes_count} code finding(s)"
                    )
                    pr_resp = await client.post(
                        f"/repos/{repo_clean}/pulls",
                        json={
                            "title": pr_title,
                            "body": pr_markdown,
                            "head": branch_name,
                            "base": branch_clean,
                        },
                    )
                    _raise_for_github_status(pr_resp, repo_clean, resolved_token)
                    pr_data = pr_resp.json()
                    return GitHubAutoPatchPrResponse(
                        status="opened",
                        branch_name=branch_name,
                        pr_url=str(pr_data.get("html_url") or ""),
                        pr_number=int(pr_data["number"]) if pr_data.get("number") else None,
                        detail=f"Opened automated security auto-patch PR #{pr_data.get('number')}.",
                        **common_payload,
                    )
                except Exception:
                    if branch_created:
                        try:
                            await client.delete(
                                f"/repos/{repo_clean}/git/refs/heads/{quote(branch_name, safe='/')}"
                            )
                        except Exception:
                            pass
                    raise
        except SecurityPrBotError:
            raise
        except httpx.TimeoutException as exc:
            raise SecurityPrBotError(
                504, "GitHub API request timed out while opening security auto-patch PR."
            ) from exc
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
            safe_detail = scrub_text_of_secrets(
                _sanitize_error_text(str(exc), resolved_token),
                file_path="github_api",
            )
            raise SecurityPrBotError(
                502, f"GitHub security PR creation failed: {safe_detail}"
            ) from exc
    finally:
        resolved_token = ""
        if llm_config is not None:
            llm_config.clear_secret()
