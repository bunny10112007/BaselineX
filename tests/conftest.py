from pathlib import Path
import pytest


@pytest.fixture(autouse=True)
def _isolate_audit_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep pytest runs isolated from live audit DB and ambient auth secrets."""
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    for name in ("DATABASE_URL", "BASELINEX_DATABASE_URL", "GCP_PROJECT_ID",
                 "BASELINEX_GCS_BUCKET", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("BASELINEX_AUDIT_DB", str(tmp_path / "audit.db"))
    for name in ("BASELINEX_GITHUB_REPOSITORIES", "BASELINEX_ALLOWED_EMAILS",
                 "BASELINEX_ALLOWED_DOMAINS", "BASELINEX_ALLOWED_GITHUB_LOGINS",
                 "BASELINEX_LOGIN_GATE_ENABLED"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("BASELINEX_API_KEYS", raising=False)
    monkeypatch.delenv("BASELINEX_SCOPED_API_KEYS", raising=False)
    monkeypatch.delenv("BASELINEX_CLOUD_MODE", raising=False)
    monkeypatch.delenv("BASELINEX_ONLINECOMPILER_API_KEY", raising=False)
    monkeypatch.delenv("BASELINEX_RUNNER_URL", raising=False)
    monkeypatch.delenv("BASELINEX_RUNNER_TOKEN", raising=False)
    monkeypatch.delenv("BASELINEX_RUNNER_IMAGE", raising=False)
    monkeypatch.delenv("BASELINEX_RUNNER_SIGNING_SECRET", raising=False)
    monkeypatch.delenv("BASELINEX_RUNNER_SIGNATURE_MAX_SKEW_S", raising=False)
    monkeypatch.delenv("BASELINEX_RUNNER_MAX_CONCURRENCY_PER_TENANT", raising=False)
    monkeypatch.delenv("BASELINEX_RUNNER_ACQUIRE_TIMEOUT_S", raising=False)
    monkeypatch.delenv("BASELINEX_CONTAINER_BIN", raising=False)
    monkeypatch.delenv("BASELINEX_GITHUB_WEBHOOK_SECRET", raising=False)
    monkeypatch.delenv("BASELINEX_GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("BASELINEX_MONTHLY_MODULE_QUOTA", raising=False)
    monkeypatch.delenv("BASELINEX_CONNECTION_ENCRYPTION_KEY", raising=False)
    monkeypatch.delenv("BASELINEX_TOKEN_ENCRYPTION_KEY", raising=False)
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


@pytest.fixture
def mock_isolated_runner(monkeypatch):
    """Simulate remote transport with trusted test fixtures only; not an isolation test."""
    from app.services import runner_client, modernizer
    from app.services.tracer import capture_python_execution_trace_sync
    from app.services.security_gate import build_safe_sandbox_env
    monkeypatch.setenv("BASELINEX_RUNNER_URL", "https://runner.example")
    monkeypatch.setenv("BASELINEX_RUNNER_TOKEN", "test-token-" + "x" * 32)

    def execute(job):
        if job.operation == "trace":
            return capture_python_execution_trace_sync(
                job.legacy_code, job.modernized_code, env=build_safe_sandbox_env(),
                parity_verified=job.parity_verified, file_path=job.file_path,
                repo_files=job.repo_files,
            ).model_dump()
        runner = {
            "python": modernizer._execute_python_parity_sync,
            "node": modernizer._execute_node_parity_sync,
            "sql": modernizer._execute_sql_parity_sync,
            "java": modernizer._execute_java_parity_sync,
            "dotnet": modernizer._execute_dotnet_parity_sync,
        }[job.runtime]
        return runner(job.legacy_code, job.modernized_code, job.test_code,
                      job.file_path, job.repo_files,
                      **({"baseline_repo_files": job.baseline_repo_files} if job.baseline_repo_files is not None and job.runtime in {"python", "node"} else {})).model_dump()

    monkeypatch.setattr(runner_client, "run_remote", execute)


@pytest.fixture
def configure_scoped_keys(monkeypatch):
    import hashlib
    import json
    def configure(keys, org_id="org_default", workspace_id="ws_default", actor="ci"):
        mapping = {hashlib.sha256(key.encode()).hexdigest(): {
            "org_id": org_id, "workspace_id": workspace_id, "actor": actor,
        } for key in keys}
        monkeypatch.setenv("BASELINEX_SCOPED_API_KEYS", json.dumps(mapping))
    return configure
