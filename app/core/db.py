"""Transactional application storage. Run python -m app.core.db to apply migrations."""
import hashlib
import os
import sqlite3
import threading
from contextlib import closing, contextmanager
from importlib import import_module
from pathlib import Path

DEFAULT_AUDIT_DB = ".baselinex-artifacts/audit.db"


class DatabaseConfigurationError(RuntimeError):
    pass


def postgres_url():
    url = os.getenv("BASELINEX_DATABASE_URL", "").strip() or os.getenv("DATABASE_URL", "").strip()
    if url.startswith("postgres://"):
        return "postgresql://" + url[len("postgres://"):]
    if url and not url.startswith("postgresql://"):
        raise DatabaseConfigurationError("Use a postgresql:// URL or unset both database URL variables for SQLite.")
    return url


def _get_audit_db_path():
    return Path(os.getenv("BASELINEX_AUDIT_DB", "").strip() or DEFAULT_AUDIT_DB)


def storage_exists(path):
    return bool(postgres_url()) or path.is_file()


def storage_backend():
    return "postgresql" if postgres_url() else "local_sqlite_fallback"


class _PostgresConnection:
    def __init__(self, raw, driver):
        self.raw = raw
        self.driver = driver

    def execute(self, sql, params=()):
        # Application queries use qmark parameters; values always travel separately.
        try:
            return self.raw.execute(sql.replace("?", "%s"), params)
        except self.driver.IntegrityError:
            raise sqlite3.IntegrityError("Database constraint violated.") from None
        except self.driver.Error:
            raise RuntimeError("PostgreSQL query failed. Check schema and database permissions.") from None

    def __enter__(self):
        return self

    def __exit__(self, kind, value, traceback):
        # The enclosing session owns the transaction.
        return False


def _connect_postgres(url):
    try:
        driver = import_module("psycopg")
        rows = import_module("psycopg.rows")
    except ImportError:
        raise DatabaseConfigurationError("Install the PostgreSQL driver with uv sync --extra postgres.") from None
    try:
        raw = driver.connect(url, connect_timeout=5, row_factory=rows.dict_row)
    except Exception:
        raise DatabaseConfigurationError("Cannot connect to PostgreSQL. Check database URL, connectivity and TLS settings.") from None
    return _PostgresConnection(raw, driver)


def _columns(conn, table, postgres):
    if postgres:
        rows = conn.execute(
            "SELECT column_name AS name FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = ?", (table,)
        )
    else:
        rows = conn.execute(f"PRAGMA table_info({table})")
    return {row["name"] for row in rows.fetchall()}


def _initialize_schema(conn, postgres):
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
    existing_cols = _columns(conn, "modernization_runs", postgres)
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
    shadow_cols = _columns(conn, "shadow_mismatches", postgres)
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
            fetched_at_epoch DOUBLE PRECISION NOT NULL,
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
    session_cols = _columns(conn, "user_sessions", postgres)
    if "login_verified" not in session_cols:
        conn.execute(
            "ALTER TABLE user_sessions ADD COLUMN login_verified INTEGER NOT NULL DEFAULT 1"
        )
    if "identity_verified" not in session_cols:
        conn.execute(
            "ALTER TABLE user_sessions ADD COLUMN identity_verified INTEGER NOT NULL DEFAULT 0"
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


    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS module_reservations (
            id TEXT PRIMARY KEY,
            org_id TEXT NOT NULL,
            workspace_id TEXT NOT NULL,
            period TEXT NOT NULL,
            expires DOUBLE PRECISION NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_module_reservations_tenant "
        "ON module_reservations (org_id, workspace_id, period, expires)"
    )


@contextmanager
def _sqlite_session(db_path):
    """Compatibility entry point for explicitly SQLite-backed callers."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(str(db_path), timeout=10.0)) as conn:
        conn.row_factory = sqlite3.Row
        with conn:
            _initialize_schema(conn, False)
        with conn:
            yield conn


_schema_lock = threading.Lock()
_initialized = set()


def _prepare_postgres(conn, url, force):
    key = hashlib.sha256(url.encode()).digest()
    with _schema_lock:
        if force or key not in _initialized:
            # Serialize DDL across workers and release the lock on transaction end.
            conn.execute("SELECT pg_advisory_xact_lock(709341611)")
            _initialize_schema(conn, True)
            conn.raw.commit()
            _initialized.add(key)


@contextmanager
def database_session(db_path, *, migrate=False):
    url = postgres_url()
    if not url:
        with _sqlite_session(db_path) as conn:
            yield conn
        return
    conn = _connect_postgres(url)
    try:
        _prepare_postgres(conn, url, migrate)
        yield conn
        conn.raw.commit()
    except conn.driver.Error:
        raise DatabaseConfigurationError("PostgreSQL transaction failed. Check connectivity and database permissions.") from None
    finally:
        # Closing an uncommitted psycopg connection rolls back all pending writes.
        conn.raw.close()


def initialize_database():
    with database_session(_get_audit_db_path(), migrate=True):
        pass


if __name__ == "__main__":
    initialize_database()
