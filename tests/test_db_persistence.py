import sqlite3
import traceback
from types import SimpleNamespace

import pytest

from app.cloud import gcp_sync
from app.core import db
from app.services import auth_service, oauth_service
from app.services.usage_meter import fetch_usage_summary, record_usage_event


class PostgresStub:
    """Exercise psycopg's parameter and row contract against a private test file."""

    def __init__(self, path):
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row

    def execute(self, sql, params):
        assert "?" not in sql and "INSERT OR" not in sql and "PRAGMA" not in sql
        if "pg_advisory_xact_lock" in sql:
            return self.conn.execute("SELECT 1")
        if "information_schema.columns" in sql:
            return self.conn.execute("SELECT name FROM pragma_table_info(?)", params)
        return self.conn.execute(sql.replace("%s", "?"), params)

    def commit(self):
        self.conn.commit()

    def close(self):
        self.conn.close()


def test_sqlite_default(tmp_path):
    assert not db.postgres_url()
    assert db._get_audit_db_path() == tmp_path / "audit.db"
    db.initialize_database()
    db.initialize_database()
    assert db._get_audit_db_path().is_file()


def test_normalization_and_precedence(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgres://host/a")
    assert db.postgres_url() == "postgresql://host/a"
    monkeypatch.setenv("BASELINEX_DATABASE_URL", "postgresql://another/b")
    assert db.postgres_url() == "postgresql://another/b"


@pytest.mark.parametrize("missing", [True, False])
def test_driver_failure_is_actionable_and_sanitized(monkeypatch, missing):
    monkeypatch.setenv("DATABASE_URL", "postgres://user:private-placeholder@host/db")

    def fail(*args, **kwargs):
        raise RuntimeError("private-placeholder")

    def load(name):
        if missing:
            raise ImportError("private-placeholder")
        return SimpleNamespace(connect=fail, dict_row=dict)

    monkeypatch.setattr(db, "import_module", load)
    with pytest.raises(db.DatabaseConfigurationError, match="uv sync|connect") as err:
        db.initialize_database()
    assert "private-placeholder" not in "".join(traceback.format_exception(err.value))
    assert not db._get_audit_db_path().exists()


@pytest.mark.parametrize("postgres", [False, True])
def test_schema_crud_and_tenant_metering(tmp_path, monkeypatch, postgres):
    if postgres:
        monkeypatch.setenv("DATABASE_URL", "postgres://stub/test")
        driver = SimpleNamespace(
            connect=lambda *a, **kw: PostgresStub(tmp_path / "pg-stub.db"),
            IntegrityError=sqlite3.IntegrityError, Error=sqlite3.Error, dict_row=dict,
        )
        monkeypatch.setattr(db, "import_module", lambda name: driver)
        monkeypatch.setattr(db, "_initialized", set())

    db.initialize_database()
    db.initialize_database()
    path = db._get_audit_db_path()
    with db.database_session(path) as conn:
        for table in ("modernization_runs", "shadow_mismatches", "tenant_usage_monthly",
                      "security_advisory_cache", "users", "user_sessions", "user_oauth_identities",
                      "api_keys"):
            assert conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"] == 0
        conn.execute("INSERT INTO security_advisory_cache VALUES (?, ?, ?, ?, ?)",
                     ("npm", "sample", "1", "[]", 1.0))
    with db.database_session(path) as conn:
        conn.execute("UPDATE security_advisory_cache SET fetched_at_epoch = ? WHERE package_name = ?", (2, "sample"))
        assert conn.execute("SELECT fetched_at_epoch AS t FROM security_advisory_cache").fetchone()["t"] == 2
        conn.execute("DELETE FROM security_advisory_cache WHERE package_name = ?", ("sample",))
    record_usage_event(org_id="org_a", workspace_id="ws_a", verified_modules=1)
    record_usage_event(org_id="org_a", workspace_id="ws_a", verified_modules=1)
    assert fetch_usage_summary(org_id="org_a", workspace_id="ws_a").verified_modules == 2
    assert fetch_usage_summary(org_id="org_b", workspace_id="ws_a").verified_modules == 0
    user, token, _ = auth_service.register_user(
        email="dev@example.test", password="Example-only-123!", full_name="Dev"
    )
    assert auth_service.get_session_by_token(token).user.workspace_id == user.workspace_id
    profile = oauth_service.OAuthProfile("google", "subject-1", user.email, "Dev")
    # A verified OAuth email does not establish ownership of a password account
    # that could have been preregistered by someone else.
    with pytest.raises(oauth_service.OAuthCallbackError) as rejected:
        oauth_service.link_or_provision_oauth_user(profile)
    assert rejected.value.code == "account_link_required"
    profile = oauth_service.OAuthProfile("google", "subject-2", "oauth-dev@example.test", "OAuth Dev")
    oauth_user = oauth_service.link_or_provision_oauth_user(profile)
    assert oauth_user.id != user.id
    assert oauth_service.link_or_provision_oauth_user(profile).id == oauth_user.id
    with db.database_session(path) as conn:
        session_row = conn.execute("SELECT token_hash FROM user_sessions").fetchone()
        assert session_row["token_hash"] == auth_service.hash_session_token(token)
        password_row = conn.execute("SELECT password_hash FROM users").fetchone()
        assert password_row["password_hash"].startswith("scrypt$")
    assert auth_service.revoke_session_token(token)
    assert auth_service.get_session_by_token(token) is None

    payload = {"file_path": "sample.py", "org_id": user.org_id, "workspace_id": user.workspace_id,
               "actor": user.email, "status": "VERIFIED_PARITY"}
    gcp_sync.sync_modernization_audit_to_gcp("sample-run", payload, "first revision")
    gcp_sync.sync_modernization_audit_to_gcp("sample-run", payload, "second revision")
    runs, backend, _ = gcp_sync.fetch_audit_runs(org_id=user.org_id, workspace_id=user.workspace_id)
    assert [run["unified_diff"] for run in runs] == ["second revision"]
    assert backend == ("postgresql" if postgres else "local_sqlite_fallback")
    if postgres:
        assert not path.exists()
