from pathlib import Path
import pytest


@pytest.fixture(autouse=True)
def _isolate_audit_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep pytest runs isolated from the live .baselinex-artifacts/audit.db ledger."""
    monkeypatch.setenv("BASELINEX_AUDIT_DB", str(tmp_path / "audit.db"))
