"""Exercise a private disposable PostgreSQL cluster when local tools are present."""

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

import pytest

from app.core import db
from app.core.tenant import TenantContext
from app.services import auth_service, github_connection, receipt_store, usage_meter


def test_real_postgres_storage_and_atomic_quota(monkeypatch):
    pytest.importorskip("psycopg")
    if os.geteuid() == 0 or not all(shutil.which(tool) for tool in ("initdb", "pg_ctl")):
        pytest.skip("Requires PostgreSQL binaries and a non-root user")
    with tempfile.TemporaryDirectory(prefix="bx-pg-") as directory:
        root = Path(directory)
        data = root / "data"
        subprocess.run(["initdb", "-D", str(data), "--auth=trust", "--no-locale", "--encoding=UTF8"],
                       check=True, capture_output=True, timeout=30)
        subprocess.run(["pg_ctl", "-D", str(data), "-l", str(root / "server.log"),
                        "-o", f"-F -h '' -k {root} -p 55439", "-w", "start"],
                       check=True, capture_output=True, timeout=30)
        try:
            monkeypatch.setenv("BASELINEX_DATABASE_URL", f"postgresql:///postgres?host={root}&port=55439")
            monkeypatch.setattr(db, "_initialized", set())
            db.initialize_database()
            user, token, _ = auth_service.register_user(
                email="smoke@example.com", password="StrongPassword123!", full_name="Storage smoke",
            )
            assert auth_service.get_session_by_token(token).user.id == user.id
            tenant = TenantContext(org_id=user.org_id, workspace_id=user.workspace_id)
            github_connection.store_user_github_connection(
                user_id=user.id, org_id=user.org_id, workspace_id=user.workspace_id,
                github_token="disposable-test-token", github_login="test-user",
            )
            assert github_connection.get_user_github_token(
                user.id, org_id=user.org_id, workspace_id=user.workspace_id,
            ) == ("disposable-test-token", "test-user")
            receipt_id = receipt_store.save_receipt(tenant, {
                "run_id": "pg-smoke", "file_path": "sample.py", "source_sha256": "a" * 64,
                "display_candidate_sha256": "b" * 64, "candidate_sha256": "b" * 64,
                "runtime": "python", "verification_scope": "stdout_only", "outcome": "pass",
                "cases_run": 1, "cases_passed": 1, "policy_passed": True,
            })
            assert receipt_store.get_receipt(tenant, receipt_id).outcome == "pass"
            with pytest.raises(receipt_store.ReceiptTenantMismatchError):
                receipt_store.get_receipt(TenantContext(), receipt_id)

            monkeypatch.setenv("BASELINEX_MONTHLY_MODULE_QUOTA", "1")
            def reserve(index):
                try:
                    period = usage_meter._reserve_module(tenant, str(index))
                    return str(index), period
                except usage_meter.QuotaExceededError:
                    return None
            with ThreadPoolExecutor(max_workers=8) as workers:
                winners = [item for item in workers.map(reserve, range(8)) if item]
            assert len(winners) == 1
            reservation, period = winners[0]
            usage_meter._settle_module(tenant, reservation, period, True)
            usage_meter._settle_module(tenant, reservation, period, True)
            summary = usage_meter.fetch_usage_summary(org_id=tenant.org_id, workspace_id=tenant.workspace_id)
            assert summary.verified_modules == 1
            assert auth_service.revoke_session_token(token)
            assert auth_service.get_session_by_token(token) is None
        finally:
            subprocess.run(["pg_ctl", "-D", str(data), "-m", "immediate", "-w", "stop"],
                           check=True, capture_output=True, timeout=15)
