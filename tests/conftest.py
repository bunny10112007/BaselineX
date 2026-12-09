from pathlib import Path
import pytest


@pytest.fixture(autouse=True)
def _isolate_audit_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep pytest runs isolated from live audit DB and ambient auth secrets."""
    monkeypatch.setenv("BASELINEX_AUDIT_DB", str(tmp_path / "audit.db"))
    monkeypatch.delenv("BASELINEX_API_KEYS", raising=False)
    monkeypatch.delenv("BASELINEX_GITHUB_WEBHOOK_SECRET", raising=False)
    monkeypatch.delenv("BASELINEX_GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("BASELINEX_MONTHLY_MODULE_QUOTA", raising=False)
    monkeypatch.delenv("BASELINEX_LLM_PROVIDER", raising=False)
    monkeypatch.delenv("BASELINEX_LLM_BASE_URL", raising=False)
    monkeypatch.delenv("BASELINEX_LLM_API_KEY", raising=False)
    monkeypatch.delenv("BASELINEX_LLM_MODEL", raising=False)
    monkeypatch.delenv("BASELINEX_AUTH_REQUIRED", raising=False)
    monkeypatch.delenv("BASELINEX_ALLOW_SIGNUP", raising=False)
    monkeypatch.delenv("BASELINEX_SESSION_TTL_HOURS", raising=False)
    monkeypatch.delenv("BASELINEX_GOOGLE_CLIENT_ID", raising=False)
    monkeypatch.delenv("BASELINEX_GOOGLE_CLIENT_SECRET", raising=False)
    monkeypatch.delenv("BASELINEX_GITHUB_OAUTH_CLIENT_ID", raising=False)
    monkeypatch.delenv("BASELINEX_GITHUB_OAUTH_CLIENT_SECRET", raising=False)
    monkeypatch.delenv("BASELINEX_PUBLIC_BASE_URL", raising=False)
    monkeypatch.delenv("BASELINEX_LOGIN_GATE_ENABLED", raising=False)
    monkeypatch.delenv("BASELINEX_ALLOWED_EMAILS", raising=False)
    monkeypatch.delenv("BASELINEX_ALLOWED_DOMAINS", raising=False)
    monkeypatch.delenv("BASELINEX_ALLOWED_GITHUB_LOGINS", raising=False)
