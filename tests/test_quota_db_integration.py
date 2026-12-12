"""Quota compatibility with SQLite and psycopg-shaped dict rows/transactions.

The PG-shaped adapter executes against SQLite, so these are not live PostgreSQL
isolation tests. Its interface deliberately has no .commit and rejects SQLite
transaction syntax passing through the PostgreSQL adapter.
"""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import sqlite3
import threading
from types import SimpleNamespace

import pytest

from app.core import db
from app.core.tenant import TenantContext
from app.services import usage_meter


class DictCursor:
    def __init__(self, cursor):
        self.cursor = cursor

    def fetchone(self):
        row = self.cursor.fetchone()
        return dict(row) if row is not None else None

    def fetchall(self):
        return [dict(row) for row in self.cursor.fetchall()]


class PgShapedRaw:
    def __init__(self, path):
        self.conn = sqlite3.connect(path, timeout=10)
        self.conn.row_factory = sqlite3.Row

    def execute(self, sql, params=()):
        assert '?' not in sql and 'BEGIN IMMEDIATE' not in sql and 'PRAGMA' not in sql
        if 'pg_advisory_xact_lock' in sql:
            # Emulate a transaction lock for deterministic cross-thread behavior;
            # SQLite serializes all tenants here, unlike PG's separate advisory keys.
            if not self.conn.in_transaction:
                self.conn.execute('BEGIN IMMEDIATE')
            return DictCursor(self.conn.execute('SELECT 1 AS locked'))
        if 'information_schema.columns' in sql:
            return DictCursor(self.conn.execute('SELECT name FROM pragma_table_info(?)', params))
        return DictCursor(self.conn.execute(sql.replace('%s', '?'), params))

    def commit(self):
        self.conn.commit()

    def close(self):
        self.conn.close()


@pytest.fixture(params=['sqlite', 'postgres_dict'])
def quota_backend(request, monkeypatch, tmp_path):
    if request.param == 'postgres_dict':
        monkeypatch.setenv('BASELINEX_DATABASE_URL', 'postgresql://quota-test/database')
        driver = SimpleNamespace(IntegrityError=sqlite3.IntegrityError, Error=sqlite3.Error)
        monkeypatch.setattr(db, '_connect_postgres', lambda url: db._PostgresConnection(PgShapedRaw(tmp_path/'pg-shaped.db'), driver))
        monkeypatch.setattr(db, '_initialized', set())
    db.initialize_database()
    monkeypatch.setenv('BASELINEX_MONTHLY_MODULE_QUOTA', '1')
    return request.param


def remaining_reservations():
    with db.database_session(db._get_audit_db_path()) as conn:
        return conn.execute('SELECT COUNT(*) AS n FROM module_reservations').fetchone()['n']


def test_reservations_atomic_across_concurrent_callers(quota_backend):
    tenant = TenantContext()
    def reserve(index):
        try:
            return usage_meter._reserve_module(tenant, f'job-{index}')
        except usage_meter.QuotaExceededError:
            return None
    with ThreadPoolExecutor(max_workers=6) as executor:
        outcomes=list(executor.map(reserve, range(6)))
    assert sum(value is not None for value in outcomes)==1
    assert remaining_reservations()==1


def test_settlement_is_idempotent_and_tenant_scoped(quota_backend):
    tenant=TenantContext()
    period=usage_meter._reserve_module(tenant,'one')
    other=TenantContext(org_id='other',workspace_id='other')
    usage_meter._settle_module(other,'one',period,True)
    assert remaining_reservations()==1
    usage_meter._settle_module(tenant,'one',period,True)
    usage_meter._settle_module(tenant,'one',period,True)
    assert remaining_reservations()==0
    assert usage_meter.fetch_usage_summary().verified_modules==1
    assert usage_meter.fetch_usage_summary(org_id='other',workspace_id='other').verified_modules==0
    with pytest.raises(usage_meter.QuotaExceededError):
        usage_meter._reserve_module(tenant,'two')


def test_failures_release_capacity_without_charging(quota_backend):
    tenant=TenantContext()
    period=usage_meter._reserve_module(tenant,'one')
    usage_meter._settle_module(tenant,'one',period,False)
    assert remaining_reservations()==0
    assert usage_meter.fetch_usage_summary().verified_modules==0
    usage_meter._reserve_module(tenant,'two')


async def test_cancel_during_reservation_releases_late_row(quota_backend, monkeypatch):
    entered=threading.Event(); release=threading.Event()
    original=usage_meter._reserve_module
    def blocked(*args):
        entered.set()
        assert release.wait(5)
        return original(*args)
    monkeypatch.setattr(usage_meter,'_reserve_module',blocked)
    @usage_meter.metered_module
    async def job(tenant=None):
        pytest.fail('Cancelled reservation must not start job')
    task=asyncio.create_task(job(tenant=TenantContext()))
    assert await asyncio.to_thread(entered.wait,5)
    task.cancel()
    await asyncio.sleep(0)
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert remaining_reservations()==0
    assert usage_meter.fetch_usage_summary().verified_modules==0


async def test_cancel_after_reservation_releases_capacity(quota_backend):
    started=asyncio.Event()
    @usage_meter.metered_module
    async def job(tenant=None):
        started.set()
        await asyncio.Event().wait()
    task=asyncio.create_task(job(tenant=TenantContext()))
    await asyncio.wait_for(started.wait(),5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert remaining_reservations()==0
    assert usage_meter.fetch_usage_summary().verified_modules==0


def test_legacy_session_identity_migrates_unverified(quota_backend):
    with db.database_session(db._get_audit_db_path()) as conn:
        conn.execute('DROP TABLE user_sessions')
        conn.execute("""CREATE TABLE user_sessions (
            token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL, org_id TEXT NOT NULL,
            workspace_id TEXT NOT NULL, expires_at TEXT NOT NULL, revoked INTEGER NOT NULL DEFAULT 0,
            login_verified INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL)""")
        conn.execute("INSERT INTO user_sessions (token_hash,user_id,org_id,workspace_id,expires_at,created_at) VALUES (?,?,?,?,?,?)",
                     ('legacy-token','legacy-user','org_default','ws_default','2099-01-01','2020-01-01'))
    db.initialize_database()
    with db.database_session(db._get_audit_db_path()) as conn:
        row=conn.execute('SELECT token_hash,identity_verified FROM user_sessions').fetchone()
    assert row['token_hash']=='legacy-token'
    assert row['identity_verified']==0
