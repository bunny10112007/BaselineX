import base64
import hashlib
import re
import time
import uuid
from urllib.parse import quote
import httpx
from pydantic import BaseModel, ConfigDict, Field

from app.services.modernizer import (
    ModernizationReport,
    ParityCheckResult,
    build_golden_test_code,
    build_golden_test_filename,
)
from app.services.receipt_store import VerificationReceipt
from app.services.security_gate import prepare_deployable_code

GITHUB_API_BASE = "https://api.github.com"
GITHUB_TIMEOUT_SECONDS = 15.0
REPO_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


class PrExporterError(Exception):
    """Typed export/GitHub API error mapped cleanly to HTTP responses."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class PrMarkdownExport(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    title: str
    markdown: str
    patch: str
    golden_test_filename: str = ""
    golden_test_code: str = ""


class GitHubPrResult(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    pr_url: str
    branch_name: str
    pr_number: int = Field(ge=1)


def _sanitize_error_text(text: str, secret_token: str) -> str:
    cleaned = text.strip()
    if secret_token and secret_token in cleaned:
        cleaned = cleaned.replace(secret_token, "[REDACTED]")
    return cleaned


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_utf8(text: str) -> str:
    return _sha256_bytes(text.encode("utf-8"))


def is_trusted_pass_receipt(receipt: VerificationReceipt | None) -> bool:
    """Return True only when a server-issued receipt meets all trusted pass criteria."""
    if receipt is None:
        return False
    return (
        receipt.outcome == "pass"
        and receipt.verification_scope in {"independent_callable_cases", "stdout_only"}
        and receipt.policy_passed is True
        and receipt.cases_run >= 1
        and receipt.cases_passed == receipt.cases_run
    )


def _verdict_badge(status: str) -> str:
    if status == "VERIFIED_PARITY":
        return "![Parity Verdict](https://img.shields.io/badge/BaseLineX-VERIFIED__PARITY-10b981) `VERIFIED_PARITY`"
    if status == "CITATION_ERROR":
        return "![Parity Verdict](https://img.shields.io/badge/BaseLineX-CITATION__ERROR-eab308) `CITATION_ERROR`"
    return "![Parity Verdict](https://img.shields.io/badge/BaseLineX-PARITY__FAILED-ef4444) `PARITY_FAILED`"


def build_pr_title(
    report: ModernizationReport,
    *,
    receipt: VerificationReceipt | None = None,
) -> str:
    if is_trusted_pass_receipt(receipt):
        return f"[BaseLineX] Modernize {report.file_path} to {report.target_runtime} (VERIFIED_PARITY)"
    return f"[BaseLineX][UNVERIFIED DRAFT] Modernize {report.file_path} to {report.target_runtime}"


def build_pr_markdown(
    report: ModernizationReport,
    *,
    include_golden_test: bool = True,
    receipt: VerificationReceipt | None = None,
) -> str:
    """Build a PR Markdown body, downgrading to an unverified review draft without a passing receipt."""
    trusted = is_trusted_pass_receipt(receipt)
    lines: list[str] = [
        f"## BaseLineX Parity Modernization: `{report.file_path}`",
        "",
    ]
    if trusted and receipt is not None:
        lines.extend(
            [
                f"**Parity Verdict:** {_verdict_badge('VERIFIED_PARITY')}  ",
                f"**Target Runtime:** `{report.target_runtime}`  ",
                f"**Audit Run ID:** `{report.run_id}`  ",
                f"**Verification Receipt ID:** `{receipt.receipt_id}`  ",
                f"**Verification Scope:** `{receipt.verification_scope}` (`{receipt.cases_passed}/{receipt.cases_run}` cases passed)  ",
                f"**Source SHA-256:** `{receipt.source_sha256}`  ",
                f"**Candidate SHA-256:** `{receipt.candidate_sha256}`",
            ]
        )
    else:
        reason = (
            f"receipt `{receipt.receipt_id}` has outcome=`{receipt.outcome}`, "
            f"cases=`{receipt.cases_passed}/{receipt.cases_run}`, policy_passed=`{receipt.policy_passed}`"
            if receipt is not None
            else "no server verification receipt was attached"
        )
        verdict_line = (
            f"**Draft Status:** `UNVERIFIED_REVIEW_DRAFT` ({_verdict_badge(report.status)})  "
            if report.status in {"PARITY_FAILED", "CITATION_ERROR"}
            else "**Draft Status:** `UNVERIFIED_REVIEW_DRAFT`  "
        )
        lines.extend(
            [
                f"> **UNVERIFIED REVIEW DRAFT** — {reason}. Do not merge without manual review and verification.",
                "",
                verdict_line,
                f"**Target Runtime:** `{report.target_runtime}`  ",
                f"**Audit Run ID:** `{report.run_id}`",
            ]
        )
        if receipt is not None:
            lines.append(
                f"**Receipt ID:** `{receipt.receipt_id}` (`{receipt.verification_scope}`, `{receipt.cases_passed}/{receipt.cases_run}` cases)"
            )

    lines.extend(
        [
            "",
            "### Module Summary",
            report.module_summary.strip() or "Automated legacy module modernization.",
            "",
            "### Self-Heal Attempt Summary",
        ]
    )

    if report.attempts:
        for attempt in report.attempts:
            outcome = "VERIFIED" if attempt.parity_verified else "FAILED"
            lines.append(
                f"- **Attempt {attempt.attempt_number} ({outcome}):** {attempt.self_heal_reason}"
            )
    else:
        lines.append("- Single execution pass completed (no retry telemetry recorded).")

    base_ms = report.parity.baseline_duration_ms
    mod_ms = report.parity.modernized_duration_ms
    ms_delta = round(mod_ms - base_ms, 2)
    ms_sign = "+" if ms_delta > 0 else ""

    base_kb = report.parity.baseline_peak_kb
    mod_kb = report.parity.modernized_peak_kb
    kb_delta = mod_kb - base_kb
    kb_sign = "+" if kb_delta > 0 else ""

    lines.extend(
        [
            "",
            "### Performance Delta",
            "| Metric | Legacy Baseline | Modernized | Delta |",
            "| --- | --- | --- | --- |",
            f"| Execution Latency | {base_ms:.2f} ms | {mod_ms:.2f} ms | {ms_sign}{ms_delta:.2f} ms |",
            f"| Peak Memory | {base_kb} KB | {mod_kb} KB | {kb_sign}{kb_delta} KB |",
            "",
            "### Security Gate Summary",
        ]
    )

    dangerous_sinks = [f for f in report.security_findings if f.category == "dangerous_sink"]
    lines.append(
        f"- **Secret Redaction:** `0 secrets leaked` ({report.secrets_redacted_count} secret(s) masked pre-LLM and restored locally)"
    )
    if dangerous_sinks:
        lines.append(f"- **Static Sink Warnings:** {len(dangerous_sinks)} dangerous pattern(s) detected")
        for sink in dangerous_sinks:
            lines.append(
                f"  - `{sink.severity}` `L{sink.line}` `{sink.rule_id}`: {sink.message}"
            )
    else:
        lines.append("- **Static Sink Warnings:** 0 dangerous sinks detected")

    citations_heading = (
        "### Verified Source-Line Citations"
        if trusted
        else "### Source-Line Citations (Unverified Draft)"
    )
    lines.extend(["", citations_heading])
    if report.valid_citations:
        lines.extend(
            [
                "| File | Line Span | Finding |",
                "| --- | --- | --- |",
            ]
        )
        for cite in report.valid_citations:
            safe_finding = cite.finding.replace("|", "\\|").replace("\n", " ").strip()
            lines.append(
                f"| `{cite.file_path}` | `L{cite.start_line}-L{cite.end_line}` | {safe_finding} |"
            )
    else:
        lines.append("_No valid source-line citations attached._")

    if report.migration_notes:
        lines.extend(["", "### Migration Notes"])
        for note in report.migration_notes:
            lines.append(f"- {note}")

    if include_golden_test and report.golden_test_filename.strip():
        lines.extend(
            [
                "",
                "### Golden Characterization Test Suite",
                f"- Included runnable regression test suite: `{report.golden_test_filename.strip()}`",
            ]
        )

    return "\n".join(lines).strip() + "\n"


def _extract_github_error_message(resp: httpx.Response, token: str) -> str:
    try:
        data = resp.json()
        if isinstance(data, dict) and data.get("message"):
            return _sanitize_error_text(str(data["message"]), token)
    except ValueError:
        pass
    return _sanitize_error_text(resp.text[:240], token) or f"HTTP {resp.status_code}"


def _raise_for_github_status(resp: httpx.Response, base_branch: str, token: str) -> None:
    if resp.status_code < 400:
        return
    msg = _extract_github_error_message(resp, token)
    if resp.status_code == 401:
        raise PrExporterError(401, "GitHub authentication failed (401). Verify your Personal Access Token.")
    if resp.status_code == 403:
        raise PrExporterError(
            403,
            f"GitHub rejected authorization (403): {msg}",
        )
    if resp.status_code == 404:
        raise PrExporterError(
            404,
            f"GitHub repository, file path, or branch '{base_branch}' was not found (404): {msg}",
        )
    if resp.status_code == 422:
        raise PrExporterError(422, f"GitHub rejected the request (422): {msg}")
    raise PrExporterError(502, f"GitHub API returned status {resp.status_code}: {msg}")


def _normalize_repo_file_path(raw_path: str, label: str) -> str:
    norm_path = raw_path.strip().replace("\\", "/").lstrip("/")
    if not norm_path or ".." in norm_path.split("/"):
        raise PrExporterError(422, f"Invalid {label} path for GitHub commit.")
    return norm_path


async def _upsert_github_file(
    *,
    client: httpx.AsyncClient,
    repo_clean: str,
    branch_name: str,
    branch_base: str,
    token: str,
    file_path: str,
    content: str,
    commit_message: str,
) -> None:
    """Create or update a file on the target branch, supplying blob SHA if already present."""
    quoted_file = quote(file_path, safe="/")
    existing_sha: str | None = None
    get_file_resp = await client.get(
        f"/repos/{repo_clean}/contents/{quoted_file}",
        params={"ref": branch_name},
    )
    if get_file_resp.status_code == 200:
        file_meta = get_file_resp.json()
        if isinstance(file_meta, dict) and file_meta.get("sha"):
            existing_sha = str(file_meta["sha"])
    elif get_file_resp.status_code != 404:
        _raise_for_github_status(get_file_resp, branch_base, token)

    commit_payload: dict[str, str] = {
        "message": commit_message,
        "content": base64.b64encode(content.encode("utf-8")).decode("ascii"),
        "branch": branch_name,
    }
    if existing_sha:
        commit_payload["sha"] = existing_sha

    put_resp = await client.put(
        f"/repos/{repo_clean}/contents/{quoted_file}",
        json=commit_payload,
    )
    _raise_for_github_status(put_resp, branch_base, token)


def _enforce_unverified_draft_body(title: str, body: str) -> tuple[str, str]:
    clean_title = title.replace("(VERIFIED_PARITY)", "").strip()
    if "[UNVERIFIED DRAFT]" not in clean_title:
        if clean_title.startswith("[BaseLineX]"):
            clean_title = clean_title.replace("[BaseLineX]", "[BaseLineX][UNVERIFIED DRAFT]", 1)
        else:
            clean_title = f"[UNVERIFIED DRAFT] {clean_title}"

    clean_body = body
    if "VERIFIED__PARITY" in clean_body or "img.shields.io/badge/BaseLineX-VERIFIED" in clean_body:
        clean_body = re.sub(
            r"!\[Parity Verdict\]\(https://img\.shields\.io/badge/BaseLineX-VERIFIED[^\)]*\)\s*`?VERIFIED_PARITY`?",
            "`UNVERIFIED_REVIEW_DRAFT`",
            clean_body,
        )
        clean_body = (
            "> **UNVERIFIED REVIEW DRAFT** — No passing server verification receipt is attached. "
            "Do not merge without manual review and verification.\n\n" + clean_body
        )
    return clean_title, clean_body


async def _verify_live_repo_base_for_receipt(
    *,
    client: httpx.AsyncClient,
    repo_clean: str,
    branch_base: str,
    base_sha: str,
    norm_path: str,
    token: str,
    receipt: VerificationReceipt,
) -> str:
    if receipt.repo_full_name and receipt.repo_full_name.strip().lower() != repo_clean.lower():
        raise PrExporterError(
            409,
            f"Verification receipt is bound to repository '{receipt.repo_full_name}', not '{repo_clean}'. "
            "Re-run verification against the target repository before opening a PR.",
        )
    if receipt.base_commit_sha and base_sha != receipt.base_commit_sha:
        raise PrExporterError(
            409,
            f"Target branch '{branch_base}' moved from verified commit {receipt.base_commit_sha} to {base_sha}. "
            "Pull the latest changes and re-run verification before opening a PR.",
        )

    quoted_file = quote(norm_path, safe="/")
    base_file_resp = await client.get(
        f"/repos/{repo_clean}/contents/{quoted_file}",
        params={"ref": base_sha},
    )
    if base_file_resp.status_code == 200:
        meta = base_file_resp.json()
        if not isinstance(meta, dict):
            raise PrExporterError(
                409,
                f"Unable to inspect base file '{norm_path}' at commit {base_sha}. Re-run verification before opening a PR.",
            )
        encoding = str(meta.get("encoding") or "").lower()
        raw_content = meta.get("content")
        if encoding == "base64" and isinstance(raw_content, str):
            try:
                source_bytes = base64.b64decode("".join(raw_content.split()), validate=True)
                source_text = source_bytes.decode("utf-8")
            except (ValueError, UnicodeDecodeError) as exc:
                raise PrExporterError(409, "Base file content could not be decoded for verification.") from exc
            live_sha = _sha256_bytes(source_bytes)
            if live_sha != receipt.source_sha256:
                raise PrExporterError(
                    409,
                    f"Base file '{norm_path}' on '{branch_base}' changed after verification (concurrent edits detected). "
                    "Re-import and re-run verification before opening a PR.",
                )
            return source_text
        if encoding in {"", "utf-8", "utf8"} and isinstance(raw_content, str):
            if _sha256_utf8(raw_content) != receipt.source_sha256:
                raise PrExporterError(
                    409,
                    f"Base file '{norm_path}' on '{branch_base}' changed after verification. "
                    "Re-import and re-run verification before opening a PR.",
                )
            return raw_content
        raise PrExporterError(
            409,
            f"Base file '{norm_path}' content was unavailable for SHA verification at {base_sha}. "
            "Re-run verification before opening a PR.",
        )

    if base_file_resp.status_code == 404:
        raise PrExporterError(
            409,
            f"Base file '{norm_path}' was not found on '{branch_base}' at {base_sha}. "
            "Re-import and re-run verification before opening a PR.",
        )

    _raise_for_github_status(base_file_resp, branch_base, token)
    raise PrExporterError(409, "Base file content was unavailable for verification.")


async def create_github_pr(
    *,
    repo_full_name: str,
    base_branch: str = "main",
    github_token: str,
    file_path: str,
    modernized_code: str,
    pr_body: str,
    pr_title: str | None = None,
    include_golden_test: bool = True,
    golden_test_filename: str | None = None,
    golden_test_code: str | None = None,
    receipt: VerificationReceipt | None = None,
    deployable_code: str | None = None,
    characterization_tests: str | None = None,
    parity_result: ParityCheckResult | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> GitHubPrResult:
    """Create a branch, commit verified code (and optional golden test), and open a PR."""
    repo_clean = repo_full_name.strip().strip("/")
    if not REPO_NAME_RE.match(repo_clean):
        raise PrExporterError(422, "Repository must be specified in 'owner/repo' format.")

    branch_base = (base_branch or "main").strip()
    if not branch_base or any(ch.isspace() for ch in branch_base):
        raise PrExporterError(422, "Base branch name must not be empty or contain spaces.")

    norm_path = _normalize_repo_file_path(file_path, "target file")
    norm_golden_path: str | None = None
    if receipt is None and include_golden_test and golden_test_filename and golden_test_code and golden_test_code.strip():
        candidate = _normalize_repo_file_path(golden_test_filename, "golden test")
        if candidate != norm_path:
            norm_golden_path = candidate

    deploy_text = deployable_code if deployable_code is not None else modernized_code

    if receipt is not None:
        receipt_path = _normalize_repo_file_path(receipt.file_path, "receipt file")
        if receipt_path != norm_path:
            raise PrExporterError(
                409,
                f"Verification receipt is for '{receipt_path}', not '{norm_path}'. Re-run verification.",
            )
        if _sha256_utf8(modernized_code) != receipt.display_candidate_sha256:
            raise PrExporterError(
                409,
                "Displayed candidate code was modified after verification; re-run verification before opening a PR.",
            )

    token = github_token.strip()
    if not token:
        raise PrExporterError(422, "GitHub Personal Access Token is required.")

    branch_name = f"baselinex/modernize-{int(time.time())}-{uuid.uuid4().hex[:6]}"
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "BaseLineX-Modernizer/1.0",
    }
    quoted_branch = quote(branch_base, safe="")
    commit_title = (pr_title or f"[BaseLineX] Modernize {norm_path}").strip()
    effective_body = pr_body
    if not is_trusted_pass_receipt(receipt):
        commit_title, effective_body = _enforce_unverified_draft_body(commit_title, effective_body)

    try:
        async with httpx.AsyncClient(
            base_url=GITHUB_API_BASE,
            headers=headers,
            timeout=GITHUB_TIMEOUT_SECONDS,
            transport=transport,
        ) as client:
            # 1. Fetch base branch commit SHA
            ref_resp = await client.get(f"/repos/{repo_clean}/git/ref/heads/{quoted_branch}")
            _raise_for_github_status(ref_resp, branch_base, token)
            base_sha = str(ref_resp.json()["object"]["sha"])

            # 1b. Verify live base commit and base file bytes match server receipt
            if receipt is not None:
                original_source = await _verify_live_repo_base_for_receipt(
                    client=client,
                    repo_clean=repo_clean,
                    branch_base=branch_base,
                    base_sha=base_sha,
                    norm_path=norm_path,
                    token=token,
                    receipt=receipt,
                )
                try:
                    deploy_text = prepare_deployable_code(original_source, deploy_text)
                    executed_tests = prepare_deployable_code(original_source, characterization_tests or "")
                except ValueError as exc:
                    raise PrExporterError(409, str(exc)) from exc
                if _sha256_utf8(deploy_text) != receipt.candidate_sha256:
                    raise PrExporterError(409, "Deployable candidate code was modified after verification; re-run verification.")
                if receipt.tests_sha256 is not None and _sha256_utf8(executed_tests) != receipt.tests_sha256:
                    raise PrExporterError(409, "Verification tests were modified after verification; re-run verification.")
                if include_golden_test:
                    # The client-provided wrapper and output path are not evidence. Rebuild
                    # from the exact executed suite and the hash-checked original source.
                    if receipt.tests_sha256 is None:
                        norm_golden_path = None
                        golden_test_code = None
                    elif parity_result is None or not executed_tests.strip():
                        raise PrExporterError(409, "Verified golden test artifacts are unavailable; re-run verification or omit the golden suite.")
                    else:
                        is_js = receipt.runtime == "node"
                        is_java = receipt.runtime == "java"
                        is_dotnet = receipt.runtime == "dotnet"
                        norm_golden_path = build_golden_test_filename(norm_path, is_js, is_java=is_java, is_dotnet=is_dotnet)
                        if norm_golden_path == norm_path:
                            raise PrExporterError(409, "Golden test path conflicts with the candidate source path.")
                        golden_test_code = build_golden_test_code(
                            norm_path, executed_tests, parity_result, is_js,
                            is_sql=receipt.runtime == "sql", is_java=is_java,
                            is_dotnet=is_dotnet, baseline_code=original_source,
                        )

            # 2. Create feature branch from base SHA
            create_ref_resp = await client.post(
                f"/repos/{repo_clean}/git/refs",
                json={"ref": f"refs/heads/{branch_name}", "sha": base_sha},
            )
            _raise_for_github_status(create_ref_resp, branch_base, token)
            branch_created = True

            try:
                # 3a. Commit modernized source file
                await _upsert_github_file(
                    client=client,
                    repo_clean=repo_clean,
                    branch_name=branch_name,
                    branch_base=branch_base,
                    token=token,
                    file_path=norm_path,
                    content=deploy_text,
                    commit_message=f"chore(baselinex): modernize {norm_path}",
                )

                # 3b. Optionally commit standalone golden characterization suite
                if norm_golden_path and golden_test_code is not None:
                    await _upsert_github_file(
                        client=client,
                        repo_clean=repo_clean,
                        branch_name=branch_name,
                        branch_base=branch_base,
                        token=token,
                        file_path=norm_golden_path,
                        content=golden_test_code,
                        commit_message=f"test(baselinex): add golden parity suite {norm_golden_path}",
                    )

                # 4. Open Pull Request (explicitly never auto-merged)
                pr_resp = await client.post(
                    f"/repos/{repo_clean}/pulls",
                    json={
                        "title": commit_title,
                        "body": effective_body,
                        "head": branch_name,
                        "base": branch_base,
                        "draft": not is_trusted_pass_receipt(receipt),
                    },
                )
                _raise_for_github_status(pr_resp, branch_base, token)
                pr_data = pr_resp.json()
                return GitHubPrResult(
                    pr_url=str(pr_data["html_url"]),
                    branch_name=branch_name,
                    pr_number=int(pr_data["number"]),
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
    except PrExporterError:
        raise
    except httpx.TimeoutException as exc:
        raise PrExporterError(504, "GitHub API request timed out after 15s.") from exc
    except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
        safe_detail = _sanitize_error_text(str(exc), token)
        raise PrExporterError(502, f"GitHub PR creation failed: {safe_detail}") from exc
