import atexit
import os
import sqlite3
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from app.core.tenant import (
    DEFAULT_ACTOR,
    DEFAULT_ORG_ID,
    DEFAULT_WORKSPACE_ID,
    resolve_tenant_context,
    tenant_gcs_prefix,
)
from app.services.security_gate import scrub_text_of_secrets

DEFAULT_AUDIT_DB = ".baselinex-artifacts/audit.db"
GCP_SYNC_TIMEOUT_SEC = 5.0
_MAX_INLINE_FIRESTORE_DIFF_CHARS = 200_000

_GCP_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="baselinex-gcp")
atexit.register(_GCP_EXECUTOR.shutdown, wait=False)

_CLIENT_LOCK = threading.Lock()
_STORAGE_CLIENTS: dict[tuple[str, type[Any]], Any] = {}
_FIRESTORE_CLIENTS: dict[tuple[str, type[Any]], Any] = {}


def _get_storage_client(storage_mod: Any, project_id: str) -> Any:
    cls = storage_mod.Client
    key = (project_id, cls)
    with _CLIENT_LOCK:
        client = _STORAGE_CLIENTS.get(key)
        if client is None:
            client = cls(project=project_id)
            _STORAGE_CLIENTS[key] = client
        return client


def _get_firestore_client(firestore_mod: Any, project_id: str) -> Any:
    cls = firestore_mod.Client
    key = (project_id, cls)
    with _CLIENT_LOCK:
        client = _FIRESTORE_CLIENTS.get(key)
        if client is None:
            client = cls(project=project_id)
            _FIRESTORE_CLIENTS[key] = client
        return client


def _get_audit_db_path() -> Path:
    raw = os.getenv("BASELINEX_AUDIT_DB", "").strip() or DEFAULT_AUDIT_DB
    return Path(raw)


@contextmanager
def _sqlite_session(db_path: Path) -> Iterator[sqlite3.Connection]:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(str(db_path), timeout=10.0)) as conn:
        conn.row_factory = sqlite3.Row
        with conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS modernization_runs (
                    run_id TEXT PRIMARY KEY,
                    org_id TEXT NOT NULL DEFAULT 'org_default',
                    workspace_id TEXT NOT NULL DEFAULT 'ws_default',
                    actor TEXT NOT NULL DEFAULT 'local_dev',
                    file_path TEXT NOT NULL,
                    target_runtime TEXT NOT NULL,
                    status TEXT NOT NULL,
                    parity_verified INTEGER NOT NULL,
                    attempts_used INTEGER NOT NULL,
                    valid_citation_count INTEGER NOT NULL,
                    rejected_citation_count INTEGER NOT NULL,
                    duration_ms REAL NOT NULL,
                    baseline_duration_ms REAL NOT NULL DEFAULT 0.0,
                    modernized_duration_ms REAL NOT NULL DEFAULT 0.0,
                    lines_of_code INTEGER NOT NULL DEFAULT 0,
                    gcs_diff_uri TEXT NOT NULL,
                    unified_diff TEXT NOT NULL,
                    gcp_sync_status TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            existing_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(modernization_runs)").fetchall()
            }
            for col_name, col_def in (
                ("org_id", "TEXT NOT NULL DEFAULT 'org_default'"),
                ("workspace_id", "TEXT NOT NULL DEFAULT 'ws_default'"),
                ("actor", "TEXT NOT NULL DEFAULT 'local_dev'"),
                ("baseline_duration_ms", "REAL NOT NULL DEFAULT 0.0"),
                ("modernized_duration_ms", "REAL NOT NULL DEFAULT 0.0"),
                ("lines_of_code", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if col_name not in existing_cols:
                    conn.execute(
                        f"ALTER TABLE modernization_runs ADD COLUMN {col_name} {col_def}"
                    )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_runs_tenant ON modernization_runs (org_id, workspace_id, created_at DESC)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS shadow_mismatches (
                    mismatch_id TEXT PRIMARY KEY,
                    org_id TEXT NOT NULL DEFAULT 'org_default',
                    workspace_id TEXT NOT NULL DEFAULT 'ws_default',
                    actor TEXT NOT NULL DEFAULT 'local_dev',
                    file_path TEXT NOT NULL,
                    function_name TEXT NOT NULL,
                    inputs_repr TEXT NOT NULL,
                    legacy_output TEXT NOT NULL,
                    modernized_output TEXT NOT NULL,
                    error TEXT NOT NULL,
                    gcp_sync_status TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            shadow_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(shadow_mismatches)").fetchall()
            }
            for col_name, col_def in (
                ("org_id", "TEXT NOT NULL DEFAULT 'org_default'"),
                ("workspace_id", "TEXT NOT NULL DEFAULT 'ws_default'"),
                ("actor", "TEXT NOT NULL DEFAULT 'local_dev'"),
            ):
                if col_name not in shadow_cols:
                    conn.execute(
                        f"ALTER TABLE shadow_mismatches ADD COLUMN {col_name} {col_def}"
                    )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_shadow_tenant ON shadow_mismatches (org_id, workspace_id, created_at DESC)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tenant_usage_monthly (
                    org_id TEXT NOT NULL DEFAULT 'org_default',
                    workspace_id TEXT NOT NULL DEFAULT 'ws_default',
                    period TEXT NOT NULL,
                    verified_modules INTEGER NOT NULL DEFAULT 0,
                    parity_runs INTEGER NOT NULL DEFAULT 0,
                    pr_checks INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (org_id, workspace_id, period)
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_usage_tenant_period ON tenant_usage_monthly (org_id, workspace_id, period DESC)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS security_advisory_cache (
                    ecosystem TEXT NOT NULL,
                    package_name TEXT NOT NULL,
                    package_version TEXT NOT NULL,
                    advisories_json TEXT NOT NULL,
                    fetched_at_epoch REAL NOT NULL,
                    PRIMARY KEY (ecosystem, package_name, package_version)
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_sec_cache_fetched ON security_advisory_cache (fetched_at_epoch DESC)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY,
                    email TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL,
                    full_name TEXT NOT NULL,
                    org_id TEXT NOT NULL,
                    workspace_id TEXT NOT NULL,
                    role TEXT NOT NULL DEFAULT 'member',
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_users_org_ws ON users (org_id, workspace_id)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS user_sessions (
                    token_hash TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    org_id TEXT NOT NULL,
                    workspace_id TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    revoked INTEGER NOT NULL DEFAULT 0,
                    login_verified INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL
                )
                """
            )
            session_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(user_sessions)").fetchall()
            }
            if "login_verified" not in session_cols:
                conn.execute(
                    "ALTER TABLE user_sessions ADD COLUMN login_verified INTEGER NOT NULL DEFAULT 1"
                )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_user_sessions_user ON user_sessions (user_id, revoked, expires_at DESC)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS user_oauth_identities (
                    provider TEXT NOT NULL,
                    provider_subject TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    email TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (provider, provider_subject)
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_oauth_user_id ON user_oauth_identities (user_id)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS api_keys (
                    id TEXT PRIMARY KEY,
                    key_hash TEXT NOT NULL UNIQUE,
                    key_prefix TEXT NOT NULL,
                    label TEXT NOT NULL,
                    org_id TEXT NOT NULL,
                    workspace_id TEXT NOT NULL,
                    created_by TEXT NOT NULL,
                    revoked INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_api_keys_tenant ON api_keys (org_id, workspace_id, created_at DESC)"
            )
        yield conn


def _build_tenant_where_clause(
    org_id: str | None = DEFAULT_ORG_ID,
    workspace_id: str | None = DEFAULT_WORKSPACE_ID,
) -> tuple[str, tuple[Any, ...]]:
    clauses: list[str] = []
    params: list[Any] = []
    if org_id is not None:
        clauses.append("org_id = ?")
        params.append(org_id)
    if workspace_id is not None:
        clauses.append("workspace_id = ?")
        params.append(workspace_id)
    if not clauses:
        return "", ()
    return "WHERE " + " AND ".join(clauses), tuple(params)


def _matches_tenant(
    item: dict[str, Any],
    org_id: str | None = DEFAULT_ORG_ID,
    workspace_id: str | None = DEFAULT_WORKSPACE_ID,
) -> bool:
    item_org = str(item.get("org_id") or DEFAULT_ORG_ID)
    item_ws = str(item.get("workspace_id") or DEFAULT_WORKSPACE_ID)
    if org_id is not None and item_org != org_id:
        return False
    if workspace_id is not None and item_ws != workspace_id:
        return False
    return True


def _extract_tenant_fields(payload: dict[str, Any]) -> tuple[str, str, str]:
    try:
        ctx = resolve_tenant_context(
            org_id=payload.get("org_id"),
            workspace_id=payload.get("workspace_id"),
            actor=payload.get("actor"),
        )
        return ctx.org_id, ctx.workspace_id, ctx.actor
    except ValueError:
        return DEFAULT_ORG_ID, DEFAULT_WORKSPACE_ID, DEFAULT_ACTOR


def _normalize_audit_record(
    run_id: str,
    report_payload: dict[str, Any],
    diff_text: str,
    gcs_uri: str,
    gcp_sync_status: str,
    created_at: str,
) -> dict[str, Any]:
    parity = report_payload.get("parity")
    parity_verified = bool(
        parity.get("parity_verified", False)
        if isinstance(parity, dict)
        else report_payload.get("parity_verified", False)
    )
    attempts = report_payload.get("attempts")
    attempts_used = (
        len(attempts)
        if isinstance(attempts, list) and len(attempts) > 0
        else int(report_payload.get("attempts_used", 1) or 1)
    )
    valid_cites = report_payload.get("valid_citations")
    valid_count = (
        len(valid_cites)
        if isinstance(valid_cites, list)
        else int(report_payload.get("valid_citation_count", 0) or 0)
    )
    rejected_cites = report_payload.get("rejected_citations")
    rejected_count = (
        len(rejected_cites)
        if isinstance(rejected_cites, list)
        else int(report_payload.get("rejected_citation_count", 0) or 0)
    )
    baseline_ms = float(
        parity.get("baseline_duration_ms", 0.0)
        if isinstance(parity, dict)
        else report_payload.get("baseline_duration_ms", 0.0) or 0.0
    )
    modernized_ms = float(
        parity.get("modernized_duration_ms", 0.0)
        if isinstance(parity, dict)
        else report_payload.get("modernized_duration_ms", 0.0) or 0.0
    )
    raw_loc = report_payload.get("lines_of_code")
    if isinstance(raw_loc, int) and raw_loc > 0:
        lines_of_code = raw_loc
    else:
        mod_code = str(report_payload.get("modernized_code") or "")
        lines_of_code = len(mod_code.splitlines()) if mod_code.strip() else 0

    org_id, workspace_id, actor = _extract_tenant_fields(report_payload)

    return {
        "run_id": run_id,
        "org_id": org_id,
        "workspace_id": workspace_id,
        "actor": actor,
        "file_path": str(report_payload.get("file_path") or "module.py"),
        "target_runtime": str(report_payload.get("target_runtime") or "Python 3.12"),
        "status": str(report_payload.get("status") or "VERIFIED_PARITY"),
        "parity_verified": parity_verified,
        "attempts_used": attempts_used,
        "valid_citation_count": valid_count,
        "rejected_citation_count": rejected_count,
        "duration_ms": float(report_payload.get("duration_ms") or 0.0),
        "baseline_duration_ms": baseline_ms,
        "modernized_duration_ms": modernized_ms,
        "lines_of_code": lines_of_code,
        "gcs_diff_uri": gcs_uri,
        "unified_diff": diff_text,
        "gcp_sync_status": gcp_sync_status,
        "created_at": created_at,
    }


def _save_to_sqlite(record: dict[str, Any]) -> None:
    db_path = _get_audit_db_path()
    with _sqlite_session(db_path) as conn:
        with conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO modernization_runs (
                    run_id, org_id, workspace_id, actor, file_path, target_runtime, status, parity_verified,
                    attempts_used, valid_citation_count, rejected_citation_count,
                    duration_ms, baseline_duration_ms, modernized_duration_ms, lines_of_code,
                    gcs_diff_uri, unified_diff, gcp_sync_status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record["run_id"],
                    record.get("org_id") or DEFAULT_ORG_ID,
                    record.get("workspace_id") or DEFAULT_WORKSPACE_ID,
                    record.get("actor") or DEFAULT_ACTOR,
                    record["file_path"],
                    record["target_runtime"],
                    record["status"],
                    1 if record["parity_verified"] else 0,
                    record["attempts_used"],
                    record["valid_citation_count"],
                    record["rejected_citation_count"],
                    record["duration_ms"],
                    record.get("baseline_duration_ms", 0.0),
                    record.get("modernized_duration_ms", 0.0),
                    record.get("lines_of_code", 0),
                    record["gcs_diff_uri"],
                    record["unified_diff"],
                    record["gcp_sync_status"],
                    record["created_at"],
                ),
            )


def _load_from_sqlite(
    limit: int = 50,
    *,
    org_id: str | None = DEFAULT_ORG_ID,
    workspace_id: str | None = DEFAULT_WORKSPACE_ID,
) -> list[dict[str, Any]]:
    db_path = _get_audit_db_path()
    if not db_path.is_file():
        return []
    where_sql, params = _build_tenant_where_clause(org_id, workspace_id)
    with _sqlite_session(db_path) as conn:
        rows = conn.execute(
            f"""
            SELECT run_id, org_id, workspace_id, actor, file_path, target_runtime, status, parity_verified,
                   attempts_used, valid_citation_count, rejected_citation_count,
                   duration_ms, gcs_diff_uri, unified_diff, gcp_sync_status, created_at
            FROM modernization_runs
            {where_sql}
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (*params, limit),
        ).fetchall()
        return [
            {
                "run_id": row["run_id"],
                "org_id": row["org_id"] or DEFAULT_ORG_ID,
                "workspace_id": row["workspace_id"] or DEFAULT_WORKSPACE_ID,
                "actor": row["actor"] or DEFAULT_ACTOR,
                "file_path": row["file_path"],
                "target_runtime": row["target_runtime"],
                "status": row["status"],
                "parity_verified": bool(row["parity_verified"]),
                "attempts_used": int(row["attempts_used"]),
                "valid_citation_count": int(row["valid_citation_count"]),
                "rejected_citation_count": int(row["rejected_citation_count"]),
                "duration_ms": float(row["duration_ms"]),
                "gcs_diff_uri": row["gcs_diff_uri"],
                "unified_diff": row["unified_diff"],
                "gcp_sync_status": row["gcp_sync_status"],
                "created_at": row["created_at"],
            }
            for row in rows
        ]


def _run_gcp_with_timeout(fn: Any) -> Any:
    future = _GCP_EXECUTOR.submit(fn)
    try:
        return future.result(timeout=GCP_SYNC_TIMEOUT_SEC)
    except FuturesTimeoutError as exc:
        future.cancel()
        raise TimeoutError(f"GCP operation timed out after {GCP_SYNC_TIMEOUT_SEC:.0f}s") from exc


def sync_modernization_audit_to_gcp(
    run_id: str, report_payload: dict[str, Any], diff_text: str
) -> dict[str, str]:
    """Uploads scrubbed unified diff to Cloud Storage, logs metadata to Cloud Firestore, and mirrors to local SQLite."""
    project_id = os.getenv("GCP_PROJECT_ID", "").strip()
    bucket_name = os.getenv("BASELINEX_GCS_BUCKET", "").strip()
    collection_name = (
        os.getenv("BASELINEX_FIRESTORE_COLLECTION", "").strip() or "modernization_runs"
    )
    created_at = str(report_payload.get("created_at") or datetime.now(timezone.utc).isoformat())
    target_file = str(report_payload.get("file_path") or "module.py")
    safe_diff_text = scrub_text_of_secrets(diff_text, file_path=target_file)
    org_id, workspace_id, _ = _extract_tenant_fields(report_payload)
    gcs_prefix = tenant_gcs_prefix(org_id, workspace_id)

    if not project_id:
        record = _normalize_audit_record(
            run_id=run_id,
            report_payload=report_payload,
            diff_text=safe_diff_text,
            gcs_uri="",
            gcp_sync_status="skipped",
            created_at=created_at,
        )
        _save_to_sqlite(record)
        return {"backend": "offline_local_only", "status": "skipped", "gcs_uri": ""}

    def _upload_and_write() -> tuple[str, dict[str, Any]]:
        from google.cloud import firestore, storage

        gcs_uri = ""
        if bucket_name:
            storage_client = _get_storage_client(storage, project_id)
            blob_name = f"{gcs_prefix}/{run_id}.diff"
            blob = storage_client.bucket(bucket_name).blob(blob_name)
            blob.upload_from_string(safe_diff_text, content_type="text/plain")
            gcs_uri = f"gs://{bucket_name}/{blob_name}"

        record = _normalize_audit_record(
            run_id=run_id,
            report_payload=report_payload,
            diff_text=safe_diff_text,
            gcs_uri=gcs_uri,
            gcp_sync_status="synced",
            created_at=created_at,
        )

        # Avoid Firestore 1 MiB document size risk when diff is already archived in GCS
        firestore_diff = "" if gcs_uri else safe_diff_text[:_MAX_INLINE_FIRESTORE_DIFF_CHARS]

        db = _get_firestore_client(firestore, project_id)
        db.collection(collection_name).document(run_id).set(
            {
                "run_id": record["run_id"],
                "org_id": record["org_id"],
                "workspace_id": record["workspace_id"],
                "actor": record["actor"],
                "file_path": record["file_path"],
                "target_runtime": record["target_runtime"],
                "status": record["status"],
                "parity_verified": record["parity_verified"],
                "attempts_used": record["attempts_used"],
                "valid_citation_count": record["valid_citation_count"],
                "rejected_citation_count": record["rejected_citation_count"],
                "citation_count": record["valid_citation_count"],
                "duration_ms": record["duration_ms"],
                "baseline_duration_ms": record["baseline_duration_ms"],
                "modernized_duration_ms": record["modernized_duration_ms"],
                "lines_of_code": record["lines_of_code"],
                "diff_gcs_uri": gcs_uri,
                "gcs_diff_uri": gcs_uri,
                "unified_diff": firestore_diff,
                "gcp_sync_status": "synced",
                "created_at": created_at,
            }
        )
        return gcs_uri, record

    try:
        gcs_uri, record = _run_gcp_with_timeout(_upload_and_write)
        _save_to_sqlite(record)
        return {"backend": "gcp_firestore_gcs", "status": "synced", "gcs_uri": gcs_uri}
    except Exception as exc:
        degraded_status = scrub_text_of_secrets(f"degraded: {exc}", file_path=target_file)
        record = _normalize_audit_record(
            run_id=run_id,
            report_payload=report_payload,
            diff_text=safe_diff_text,
            gcs_uri="",
            gcp_sync_status=degraded_status,
            created_at=created_at,
        )
        _save_to_sqlite(record)
        return {"backend": "gcp_error_fallback", "status": degraded_status, "gcs_uri": ""}


def _doc_to_audit_run(doc: Any) -> dict[str, Any]:
    data = doc.to_dict() or {}
    return {
        "run_id": str(data.get("run_id") or doc.id),
        "org_id": str(data.get("org_id") or DEFAULT_ORG_ID),
        "workspace_id": str(data.get("workspace_id") or DEFAULT_WORKSPACE_ID),
        "actor": str(data.get("actor") or DEFAULT_ACTOR),
        "file_path": str(data.get("file_path") or "module.py"),
        "target_runtime": str(data.get("target_runtime") or "Python 3.12"),
        "status": str(data.get("status") or "VERIFIED_PARITY"),
        "parity_verified": bool(data.get("parity_verified", False)),
        "attempts_used": int(data.get("attempts_used", 1) or 1),
        "valid_citation_count": int(
            data.get("valid_citation_count", data.get("citation_count", 0)) or 0
        ),
        "rejected_citation_count": int(data.get("rejected_citation_count", 0) or 0),
        "duration_ms": float(data.get("duration_ms", 0.0) or 0.0),
        "gcs_diff_uri": str(
            data.get("gcs_diff_uri") or data.get("diff_gcs_uri") or ""
        ),
        "unified_diff": str(data.get("unified_diff") or ""),
        "gcp_sync_status": str(data.get("gcp_sync_status") or "synced"),
        "created_at": str(data.get("created_at") or ""),
    }


def _compute_sqlite_metrics(
    *,
    org_id: str | None = DEFAULT_ORG_ID,
    workspace_id: str | None = DEFAULT_WORKSPACE_ID,
) -> dict[str, Any]:
    db_path = _get_audit_db_path()
    if not db_path.is_file():
        return compute_audit_metrics([])
    where_sql, params = _build_tenant_where_clause(org_id, workspace_id)
    with _sqlite_session(db_path) as conn:
        row = conn.execute(
            f"""
            SELECT
                COUNT(*) AS total_runs,
                COALESCE(SUM(CASE WHEN parity_verified != 0 THEN 1 ELSE 0 END), 0) AS verified_count,
                COALESCE(SUM(valid_citation_count), 0) AS valid_cites,
                COALESCE(SUM(rejected_citation_count), 0) AS rejected_cites,
                COALESCE(
                    SUM(CASE WHEN parity_verified = 0 OR (attempts_used >= 2 AND parity_verified != 0) THEN 1 ELSE 0 END),
                    0
                ) AS regressions_caught_and_healed,
                COALESCE(AVG(duration_ms), 0.0) AS avg_latency_ms
            FROM modernization_runs
            {where_sql}
            """,
            params,
        ).fetchone()
    total = int(row["total_runs"]) if row else 0
    if total == 0:
        return compute_audit_metrics([])
    verified_count = int(row["verified_count"])
    valid_cites = int(row["valid_cites"])
    rejected_cites = int(row["rejected_cites"])
    total_cites = valid_cites + rejected_cites
    citation_accuracy = (
        round((valid_cites / total_cites) * 100.0, 1) if total_cites > 0 else 100.0
    )
    return {
        "total_runs": total,
        "parity_pass_rate": round((verified_count / total) * 100.0, 1),
        "citation_accuracy_rate": citation_accuracy,
        "regressions_caught_and_healed": int(row["regressions_caught_and_healed"]),
        "avg_latency_ms": round(float(row["avg_latency_ms"]), 1),
    }


def _recent_tenant_documents(db, collection_name, descending, org_id, workspace_id, limit):
    from google.cloud.firestore_v1.base_query import FieldFilter

    query = db.collection(collection_name)
    # Older documents omit default tenant fields, so match those after reading.
    for field, value, default in (
        ("org_id", org_id, DEFAULT_ORG_ID),
        ("workspace_id", workspace_id, DEFAULT_WORKSPACE_ID),
    ):
        if value is not None and value != default:
            query = query.where(filter=FieldFilter(field, "==", value))
    query = query.order_by("created_at", direction=descending)
    if org_id != DEFAULT_ORG_ID and workspace_id != DEFAULT_WORKSPACE_ID:
        query = query.limit(limit)
    from google.api_core.exceptions import FailedPrecondition

    try:
        return _take_matching_documents(query, org_id, workspace_id, limit)
    except FailedPrecondition:
        # Existing deployments may lack the compound index for a tenant query.
        ordered = db.collection(collection_name).order_by("created_at", direction=descending)
        return _take_matching_documents(ordered, org_id, workspace_id, limit)


def _take_matching_documents(query, org_id, workspace_id, limit):
    documents = []
    for doc in query.stream():
        if _matches_tenant(doc.to_dict() or {}, org_id, workspace_id):
            documents.append(doc)
            if len(documents) >= limit:
                break
    return documents


def fetch_audit_runs(
    limit: int = 50,
    *,
    org_id: str | None = DEFAULT_ORG_ID,
    workspace_id: str | None = DEFAULT_WORKSPACE_ID,
) -> tuple[list[dict[str, Any]], str, bool]:
    """Reads recent tenant-scoped audit runs from Firestore when configured, falling back to local SQLite."""
    project_id = os.getenv("GCP_PROJECT_ID", "").strip()
    collection_name = (
        os.getenv("BASELINEX_FIRESTORE_COLLECTION", "").strip() or "modernization_runs"
    )
    if project_id:
        def _query_firestore() -> list[dict[str, Any]]:
            from google.cloud import firestore

            db = _get_firestore_client(firestore, project_id)
            docs = _recent_tenant_documents(
                db, collection_name, firestore.Query.DESCENDING, org_id, workspace_id, limit
            )
            return [_doc_to_audit_run(doc) for doc in docs]

        try:
            runs = _run_gcp_with_timeout(_query_firestore)
            return runs, "gcp_firestore", True
        except Exception:
            pass

    return (
        _load_from_sqlite(limit=limit, org_id=org_id, workspace_id=workspace_id),
        "local_sqlite_fallback",
        bool(project_id),
    )


def fetch_audit_metrics(
    *,
    org_id: str | None = DEFAULT_ORG_ID,
    workspace_id: str | None = DEFAULT_WORKSPACE_ID,
) -> tuple[dict[str, Any], str, bool]:
    """Computes audit metrics across persisted tenant-scoped runs in Firestore or local SQLite."""
    project_id = os.getenv("GCP_PROJECT_ID", "").strip()
    collection_name = (
        os.getenv("BASELINEX_FIRESTORE_COLLECTION", "").strip() or "modernization_runs"
    )
    if project_id:
        def _query_all_metrics() -> dict[str, Any]:
            from google.cloud import firestore

            db = _get_firestore_client(firestore, project_id)
            docs = db.collection(collection_name).stream()
            runs = [
                run
                for doc in docs
                for run in (_doc_to_audit_run(doc),)
                if _matches_tenant(run, org_id, workspace_id)
            ]
            return compute_audit_metrics(runs)

        try:
            metrics = _run_gcp_with_timeout(_query_all_metrics)
            return metrics, "gcp_firestore", True
        except Exception:
            pass

    return (
        _compute_sqlite_metrics(org_id=org_id, workspace_id=workspace_id),
        "local_sqlite_fallback",
        bool(project_id),
    )


def compute_audit_metrics(runs: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(runs)
    if total == 0:
        return {
            "total_runs": 0,
            "parity_pass_rate": 0.0,
            "citation_accuracy_rate": 0.0,
            "regressions_caught_and_healed": 0,
            "avg_latency_ms": 0.0,
        }

    verified_count = sum(1 for r in runs if r["parity_verified"])
    valid_cites = sum(int(r["valid_citation_count"]) for r in runs)
    rejected_cites = sum(int(r["rejected_citation_count"]) for r in runs)
    total_cites = valid_cites + rejected_cites
    citation_accuracy = (
        round((valid_cites / total_cites) * 100.0, 1) if total_cites > 0 else 100.0
    )
    regressions_caught_and_healed = sum(
        1
        for r in runs
        if (not r["parity_verified"]) or (int(r["attempts_used"]) >= 2 and r["parity_verified"])
    )
    avg_latency = round(sum(float(r["duration_ms"]) for r in runs) / total, 1)

    return {
        "total_runs": total,
        "parity_pass_rate": round((verified_count / total) * 100.0, 1),
        "citation_accuracy_rate": citation_accuracy,
        "regressions_caught_and_healed": regressions_caught_and_healed,
        "avg_latency_ms": avg_latency,
    }


def _save_shadow_to_sqlite(record: dict[str, Any]) -> None:
    db_path = _get_audit_db_path()
    with _sqlite_session(db_path) as conn:
        with conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO shadow_mismatches (
                    mismatch_id, org_id, workspace_id, actor, file_path, function_name, inputs_repr,
                    legacy_output, modernized_output, error, gcp_sync_status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record["mismatch_id"],
                    record.get("org_id") or DEFAULT_ORG_ID,
                    record.get("workspace_id") or DEFAULT_WORKSPACE_ID,
                    record.get("actor") or DEFAULT_ACTOR,
                    record["file_path"],
                    record["function_name"],
                    record["inputs_repr"],
                    record["legacy_output"],
                    record["modernized_output"],
                    record["error"],
                    record["gcp_sync_status"],
                    record["created_at"],
                ),
            )


def record_shadow_mismatch(payload: dict[str, Any]) -> dict[str, Any]:
    """Persist a scrubbed Strangler-Fig shadow mismatch to Firestore (if configured) and local SQLite."""
    mismatch_id = str(payload.get("mismatch_id") or uuid.uuid4().hex[:12])
    file_path = str(payload.get("file_path") or "module.py")
    org_id, workspace_id, actor = _extract_tenant_fields(payload)
    created_at = datetime.now(timezone.utc).isoformat()
    record = {
        "mismatch_id": mismatch_id,
        "org_id": org_id,
        "workspace_id": workspace_id,
        "actor": actor,
        "file_path": file_path,
        "function_name": str(payload.get("function_name") or "handler"),
        "inputs_repr": scrub_text_of_secrets(str(payload.get("inputs_repr") or ""), file_path=file_path),
        "legacy_output": scrub_text_of_secrets(str(payload.get("legacy_output") or ""), file_path=file_path),
        "modernized_output": scrub_text_of_secrets(str(payload.get("modernized_output") or ""), file_path=file_path),
        "error": scrub_text_of_secrets(str(payload.get("error") or ""), file_path=file_path),
        "gcp_sync_status": "skipped",
        "created_at": created_at,
    }

    project_id = os.getenv("GCP_PROJECT_ID", "").strip()
    collection_name = (
        os.getenv("BASELINEX_SHADOW_COLLECTION", "").strip()
        or f"{os.getenv('BASELINEX_FIRESTORE_COLLECTION', '').strip() or 'modernization_runs'}_shadow_mismatches"
    )
    backend = "local_sqlite_fallback"

    if project_id:
        def _write_firestore() -> None:
            from google.cloud import firestore

            db = _get_firestore_client(firestore, project_id)
            db.collection(collection_name).document(mismatch_id).set(
                {**record, "gcp_sync_status": "synced"}
            )

        try:
            _run_gcp_with_timeout(_write_firestore)
            record["gcp_sync_status"] = "synced"
            backend = "gcp_firestore"
        except Exception as exc:
            record["gcp_sync_status"] = scrub_text_of_secrets(f"degraded: {exc}", file_path=file_path)
            backend = "gcp_error_fallback"

    _save_shadow_to_sqlite(record)
    return {**record, "storage_backend": backend}


def fetch_shadow_mismatches(
    limit: int = 50,
    *,
    org_id: str | None = DEFAULT_ORG_ID,
    workspace_id: str | None = DEFAULT_WORKSPACE_ID,
) -> tuple[list[dict[str, Any]], str, bool]:
    """Load persisted tenant-scoped Strangler-Fig shadow mismatches from Firestore or SQLite fallback."""
    project_id = os.getenv("GCP_PROJECT_ID", "").strip()
    collection_name = (
        os.getenv("BASELINEX_SHADOW_COLLECTION", "").strip()
        or f"{os.getenv('BASELINEX_FIRESTORE_COLLECTION', '').strip() or 'modernization_runs'}_shadow_mismatches"
    )
    if project_id:
        def _query() -> list[dict[str, Any]]:
            from google.cloud import firestore

            db = _get_firestore_client(firestore, project_id)
            docs = _recent_tenant_documents(
                db, collection_name, firestore.Query.DESCENDING, org_id, workspace_id, limit
            )
            results: list[dict[str, Any]] = []
            for doc in docs:
                data = doc.to_dict() or {}
                item = {
                    "mismatch_id": str(data.get("mismatch_id") or doc.id),
                    "org_id": str(data.get("org_id") or DEFAULT_ORG_ID),
                    "workspace_id": str(data.get("workspace_id") or DEFAULT_WORKSPACE_ID),
                    "actor": str(data.get("actor") or DEFAULT_ACTOR),
                    "file_path": str(data.get("file_path") or "module.py"),
                    "function_name": str(data.get("function_name") or "handler"),
                    "inputs_repr": str(data.get("inputs_repr") or ""),
                    "legacy_output": str(data.get("legacy_output") or ""),
                    "modernized_output": str(data.get("modernized_output") or ""),
                    "error": str(data.get("error") or ""),
                    "gcp_sync_status": str(data.get("gcp_sync_status") or "synced"),
                    "created_at": str(data.get("created_at") or ""),
                }
                results.append(item)
            return results

        try:
            return _run_gcp_with_timeout(_query), "gcp_firestore", True
        except Exception:
            pass

    db_path = _get_audit_db_path()
    if not db_path.is_file():
        return [], "local_sqlite_fallback", bool(project_id)
    where_sql, params = _build_tenant_where_clause(org_id, workspace_id)
    with _sqlite_session(db_path) as conn:
        rows = conn.execute(
            f"""
            SELECT mismatch_id, org_id, workspace_id, actor, file_path, function_name, inputs_repr,
                   legacy_output, modernized_output, error, gcp_sync_status, created_at
            FROM shadow_mismatches
            {where_sql}
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (*params, limit),
        ).fetchall()
    return [dict(row) for row in rows], "local_sqlite_fallback", bool(project_id)


def fetch_roi_audit_telemetry(
    *,
    org_id: str | None = DEFAULT_ORG_ID,
    workspace_id: str | None = DEFAULT_WORKSPACE_ID,
) -> dict[str, Any]:
    """Return aggregate LOC, parity timing, citation, and self-heal stats for FinOps ROI."""
    empty = {
        "total_runs": 0,
        "total_loc": 0,
        "total_valid_citations": 0,
        "self_healed_runs": 0,
        "total_baseline_ms": 0.0,
        "total_modernized_ms": 0.0,
        "telemetry_runs_sampled": 0,
    }
    project_id = os.getenv("GCP_PROJECT_ID", "").strip()
    collection_name = (
        os.getenv("BASELINEX_FIRESTORE_COLLECTION", "").strip() or "modernization_runs"
    )
    if project_id:
        def _query_fs() -> dict[str, Any]:
            from google.cloud import firestore

            db = _get_firestore_client(firestore, project_id)
            agg = dict(empty)
            for doc in db.collection(collection_name).stream():
                data = doc.to_dict() or {}
                if not _matches_tenant(data, org_id, workspace_id):
                    continue
                agg["total_runs"] += 1
                agg["total_loc"] += int(data.get("lines_of_code", 0) or 0)
                agg["total_valid_citations"] += int(
                    data.get("valid_citation_count", data.get("citation_count", 0)) or 0
                )
                if bool(data.get("parity_verified")) and int(data.get("attempts_used", 1) or 1) >= 2:
                    agg["self_healed_runs"] += 1
                base_ms = float(data.get("baseline_duration_ms", 0.0) or 0.0)
                mod_ms = float(data.get("modernized_duration_ms", 0.0) or 0.0)
                if base_ms > 0.0:
                    agg["total_baseline_ms"] += base_ms
                    agg["total_modernized_ms"] += mod_ms
                    agg["telemetry_runs_sampled"] += 1
            return agg

        try:
            return _run_gcp_with_timeout(_query_fs)
        except Exception:
            pass

    db_path = _get_audit_db_path()
    if not db_path.is_file():
        return empty

    where_sql, params = _build_tenant_where_clause(org_id, workspace_id)
    with _sqlite_session(db_path) as conn:
        row = conn.execute(
            f"""
            SELECT
                COUNT(*) AS total_runs,
                COALESCE(SUM(lines_of_code), 0) AS total_loc,
                COALESCE(SUM(valid_citation_count), 0) AS total_valid_citations,
                COALESCE(
                    SUM(CASE WHEN parity_verified != 0 AND attempts_used >= 2 THEN 1 ELSE 0 END),
                    0
                ) AS self_healed_runs,
                COALESCE(
                    SUM(CASE WHEN baseline_duration_ms > 0 THEN baseline_duration_ms ELSE 0.0 END),
                    0.0
                ) AS total_baseline_ms,
                COALESCE(
                    SUM(CASE WHEN baseline_duration_ms > 0 THEN modernized_duration_ms ELSE 0.0 END),
                    0.0
                ) AS total_modernized_ms,
                COALESCE(
                    SUM(CASE WHEN baseline_duration_ms > 0 THEN 1 ELSE 0 END),
                    0
                ) AS telemetry_runs_sampled
            FROM modernization_runs
            {where_sql}
            """,
            params,
        ).fetchone()
    if not row:
        return empty
    return {
        "total_runs": int(row["total_runs"]),
        "total_loc": int(row["total_loc"]),
        "total_valid_citations": int(row["total_valid_citations"]),
        "self_healed_runs": int(row["self_healed_runs"]),
        "total_baseline_ms": float(row["total_baseline_ms"]),
        "total_modernized_ms": float(row["total_modernized_ms"]),
        "telemetry_runs_sampled": int(row["telemetry_runs_sampled"]),
    }
