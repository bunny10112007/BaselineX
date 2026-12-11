"""Server-side verification receipt persistence with strict tenant isolation."""

from __future__ import annotations

from datetime import datetime, timezone
import re
import sqlite3
from typing import Any, Literal
import uuid

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from app.core.db import DatabaseConfigurationError, _get_audit_db_path, database_session
from app.core.tenant import TenantContext, validate_tenant_identifier

_SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")

VerificationScope = Literal[
    "independent_callable_cases",
    "stdout_only",
    "sqlite_projection",
    "structural_only",
]
ReceiptOutcome = Literal["pass", "fail", "insufficient", "unavailable"]

_RECEIPT_COLUMNS = (
    "receipt_id, schema_version, run_id, org_id, workspace_id, file_path, "
    "repo_full_name, base_commit_sha, source_sha256, display_candidate_sha256, "
    "candidate_sha256, tests_sha256, baseline_snapshot_sha256, candidate_snapshot_sha256, "
    "runtime, verification_scope, outcome, cases_run, cases_passed, policy_passed, "
    "runner_revision, created_at"
)

_CREATE_RECEIPTS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS verification_receipts (
    receipt_id TEXT PRIMARY KEY,
    schema_version INTEGER NOT NULL DEFAULT 1,
    run_id TEXT NOT NULL,
    org_id TEXT NOT NULL,
    workspace_id TEXT NOT NULL,
    file_path TEXT NOT NULL,
    repo_full_name TEXT,
    base_commit_sha TEXT,
    source_sha256 TEXT NOT NULL,
    display_candidate_sha256 TEXT NOT NULL,
    candidate_sha256 TEXT NOT NULL,
    tests_sha256 TEXT,
    baseline_snapshot_sha256 TEXT,
    candidate_snapshot_sha256 TEXT,
    runtime TEXT NOT NULL,
    verification_scope TEXT NOT NULL,
    outcome TEXT NOT NULL,
    cases_run INTEGER NOT NULL,
    cases_passed INTEGER NOT NULL,
    policy_passed INTEGER NOT NULL,
    runner_revision TEXT,
    created_at TEXT NOT NULL
)
"""

_CREATE_RECEIPTS_TENANT_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS idx_verification_receipts_tenant "
    "ON verification_receipts (org_id, workspace_id, created_at DESC)"
)

_CREATE_RECEIPTS_RUN_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS idx_verification_receipts_run_id "
    "ON verification_receipts (run_id, created_at DESC)"
)

_INSERT_RECEIPT_SQL = f"""
INSERT INTO verification_receipts ({_RECEIPT_COLUMNS})
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""


class ReceiptStoreError(Exception):
    """Base typed exception for verification receipt operations."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class ReceiptNotFoundError(ReceiptStoreError):
    """Raised when a receipt_id does not exist."""

    def __init__(self, detail: str = "Verification receipt not found.") -> None:
        super().__init__(404, detail)


class ReceiptTenantMismatchError(ReceiptStoreError):
    """Raised when a receipt belongs to another org/workspace."""

    def __init__(self, detail: str = "Verification receipt belongs to another workspace.") -> None:
        super().__init__(403, detail)


class ReceiptStorageUnavailableError(ReceiptStoreError):
    """Raised when persistent receipt storage cannot be reached or written."""

    def __init__(self, detail: str = "Verification receipt storage is unavailable.") -> None:
        super().__init__(503, detail)


class ReceiptValidationError(ReceiptStoreError):
    """Raised when a receipt payload violates schema or invariant constraints."""

    def __init__(self, detail: str = "Invalid verification receipt payload.") -> None:
        super().__init__(422, detail)


def _validate_sha256_hex(value: str, field_name: str) -> str:
    cleaned = value.strip()
    if not _SHA256_HEX_RE.match(cleaned):
        raise ValueError(f"{field_name} must be a 64-character SHA-256 hex digest.")
    return cleaned.lower()


def _validate_optional_sha256_hex(value: str | None, field_name: str) -> str | None:
    if value is None:
        return None
    return _validate_sha256_hex(value, field_name)


def _validate_non_blank(value: str, field_name: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} must not be blank.")
    return cleaned


class VerificationReceipt(BaseModel):
    """Immutable server-issued verification receipt matching TEAM_CONTRACTS Section 4."""

    model_config = ConfigDict(strict=True, extra="forbid")

    schema_version: Literal[1] = 1
    receipt_id: str
    run_id: str
    org_id: str
    workspace_id: str
    file_path: str
    repo_full_name: str | None = None
    base_commit_sha: str | None = None
    source_sha256: str
    display_candidate_sha256: str
    candidate_sha256: str
    tests_sha256: str | None = None
    baseline_snapshot_sha256: str | None = None
    candidate_snapshot_sha256: str | None = None
    runtime: str
    verification_scope: VerificationScope
    outcome: ReceiptOutcome
    cases_run: int = Field(ge=0)
    cases_passed: int = Field(ge=0)
    policy_passed: bool
    runner_revision: str | None = None
    created_at: str

    @field_validator("receipt_id", "run_id", "file_path", "runtime", "created_at")
    @classmethod
    def _check_non_blank_required(cls, value: str, info: Any) -> str:
        return _validate_non_blank(value, str(info.field_name))

    @field_validator("org_id")
    @classmethod
    def _check_org_id(cls, value: str) -> str:
        return validate_tenant_identifier(value, "org_id")

    @field_validator("workspace_id")
    @classmethod
    def _check_workspace_id(cls, value: str) -> str:
        return validate_tenant_identifier(value, "workspace_id")

    @field_validator("source_sha256", "display_candidate_sha256", "candidate_sha256")
    @classmethod
    def _check_required_sha256(cls, value: str, info: Any) -> str:
        return _validate_sha256_hex(value, str(info.field_name))

    @field_validator("tests_sha256", "baseline_snapshot_sha256", "candidate_snapshot_sha256")
    @classmethod
    def _check_optional_sha256(cls, value: str | None, info: Any) -> str | None:
        return _validate_optional_sha256_hex(value, str(info.field_name))

    @model_validator(mode="after")
    def _check_case_and_outcome_invariants(self) -> VerificationReceipt:
        if self.cases_passed > self.cases_run:
            raise ValueError("cases_passed cannot exceed cases_run.")
        if self.outcome == "pass":
            if self.cases_run < 1:
                raise ValueError("outcome='pass' requires cases_run >= 1.")
            if self.cases_passed != self.cases_run:
                raise ValueError("outcome='pass' requires cases_passed == cases_run.")
            if not self.policy_passed:
                raise ValueError("outcome='pass' requires policy_passed=True.")
        return self


def _coerce_tenant(tenant: TenantContext | Any) -> TenantContext:
    if isinstance(tenant, TenantContext):
        return tenant
    org_id = getattr(tenant, "org_id", None)
    workspace_id = getattr(tenant, "workspace_id", None)
    if not isinstance(org_id, str) or not isinstance(workspace_id, str):
        raise ReceiptValidationError(
            "Authenticated tenant context with org_id and workspace_id is required."
        )
    try:
        return TenantContext(org_id=org_id, workspace_id=workspace_id)
    except ValueError as exc:
        raise ReceiptValidationError(str(exc)) from exc


def _ensure_receipts_table(conn: Any) -> None:
    conn.execute(_CREATE_RECEIPTS_TABLE_SQL)
    conn.execute(_CREATE_RECEIPTS_TENANT_INDEX_SQL)
    conn.execute(_CREATE_RECEIPTS_RUN_INDEX_SQL)


def _normalize_outcome_before_save(payload: dict[str, Any]) -> None:
    """Enforce fail-closed outcome invariants before persisting a server receipt."""
    if payload.get("outcome") != "pass":
        return
    cases_run = payload.get("cases_run")
    cases_passed = payload.get("cases_passed")
    policy_passed = payload.get("policy_passed")
    if type(cases_run) is not int or type(cases_passed) is not int or type(policy_passed) is not bool:
        return
    if cases_run == 0:
        payload["outcome"] = "insufficient"
    elif cases_passed != cases_run or not policy_passed:
        payload["outcome"] = "fail"


def save_receipt(tenant: TenantContext, receipt: VerificationReceipt | dict[str, Any]) -> str:
    """Persist a server-authoritative VerificationReceipt and return its generated receipt_id."""
    active_tenant = _coerce_tenant(tenant)

    if isinstance(receipt, BaseModel):
        payload: dict[str, Any] = receipt.model_dump()
    elif isinstance(receipt, dict):
        payload = dict(receipt)
    else:
        raise ReceiptValidationError("receipt must be a VerificationReceipt or dict.")

    payload["receipt_id"] = str(uuid.uuid4())
    payload["org_id"] = active_tenant.org_id
    payload["workspace_id"] = active_tenant.workspace_id
    payload["created_at"] = datetime.now(timezone.utc).isoformat()
    _normalize_outcome_before_save(payload)

    try:
        validated = VerificationReceipt(**payload)
    except ValidationError as exc:
        raise ReceiptValidationError(f"Invalid verification receipt: {exc}") from exc

    row_values = (
        validated.receipt_id,
        validated.schema_version,
        validated.run_id,
        validated.org_id,
        validated.workspace_id,
        validated.file_path,
        validated.repo_full_name,
        validated.base_commit_sha,
        validated.source_sha256,
        validated.display_candidate_sha256,
        validated.candidate_sha256,
        validated.tests_sha256,
        validated.baseline_snapshot_sha256,
        validated.candidate_snapshot_sha256,
        validated.runtime,
        validated.verification_scope,
        validated.outcome,
        validated.cases_run,
        validated.cases_passed,
        1 if validated.policy_passed else 0,
        validated.runner_revision,
        validated.created_at,
    )

    try:
        with database_session(_get_audit_db_path()) as conn:
            _ensure_receipts_table(conn)
            conn.execute(_INSERT_RECEIPT_SQL, row_values)
    except (DatabaseConfigurationError, sqlite3.Error, OSError, RuntimeError):
        raise ReceiptStorageUnavailableError() from None

    return validated.receipt_id


def _row_to_receipt(row: Any) -> VerificationReceipt:
    return VerificationReceipt(
        schema_version=1 if int(row["schema_version"]) == 1 else int(row["schema_version"]),
        receipt_id=str(row["receipt_id"]),
        run_id=str(row["run_id"]),
        org_id=str(row["org_id"]),
        workspace_id=str(row["workspace_id"]),
        file_path=str(row["file_path"]),
        repo_full_name=str(row["repo_full_name"]) if row["repo_full_name"] is not None else None,
        base_commit_sha=str(row["base_commit_sha"]) if row["base_commit_sha"] is not None else None,
        source_sha256=str(row["source_sha256"]),
        display_candidate_sha256=str(row["display_candidate_sha256"]),
        candidate_sha256=str(row["candidate_sha256"]),
        tests_sha256=str(row["tests_sha256"]) if row["tests_sha256"] is not None else None,
        baseline_snapshot_sha256=(
            str(row["baseline_snapshot_sha256"])
            if row["baseline_snapshot_sha256"] is not None
            else None
        ),
        candidate_snapshot_sha256=(
            str(row["candidate_snapshot_sha256"])
            if row["candidate_snapshot_sha256"] is not None
            else None
        ),
        runtime=str(row["runtime"]),
        verification_scope=str(row["verification_scope"]),
        outcome=str(row["outcome"]),
        cases_run=int(row["cases_run"]),
        cases_passed=int(row["cases_passed"]),
        policy_passed=bool(row["policy_passed"]),
        runner_revision=str(row["runner_revision"]) if row["runner_revision"] is not None else None,
        created_at=str(row["created_at"]),
    )


def get_receipt(tenant: TenantContext, receipt_id: str) -> VerificationReceipt:
    """Fetch a server-stored VerificationReceipt if it belongs to the caller's tenant."""
    active_tenant = _coerce_tenant(tenant)
    cleaned_id = receipt_id.strip() if isinstance(receipt_id, str) else ""
    if not cleaned_id or len(cleaned_id) > 128:
        raise ReceiptNotFoundError()

    try:
        with database_session(_get_audit_db_path()) as conn:
            _ensure_receipts_table(conn)
            row = conn.execute(
                f"SELECT {_RECEIPT_COLUMNS} FROM verification_receipts WHERE receipt_id = ?",
                (cleaned_id,),
            ).fetchone()
    except (DatabaseConfigurationError, sqlite3.Error, OSError, RuntimeError):
        raise ReceiptStorageUnavailableError() from None

    if row is None:
        raise ReceiptNotFoundError()

    if (
        str(row["org_id"]) != active_tenant.org_id
        or str(row["workspace_id"]) != active_tenant.workspace_id
    ):
        raise ReceiptTenantMismatchError()

    try:
        return _row_to_receipt(row)
    except ValidationError as exc:
        raise ReceiptValidationError(f"Corrupt stored verification receipt: {exc}") from exc
