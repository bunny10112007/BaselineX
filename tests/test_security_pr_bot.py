import base64
import json
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest
import yaml

from app.core.tenant import TenantContext
from app.main import app
from app.services import security_pr_bot
from app.services.security_pr_bot import (
    FetchedRepoBlob,
    SecurityPrBotError,
    run_github_security_autopatch_pr,
)


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


async def test_github_autopatch_pr_full_rest_sequence_with_mock_transport(monkeypatch):
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    fake_token = "ghp_super_secret_token_9876543210abcd"
    base_sha = "1234567890abcdef1234567890abcdef12345678"
    pkg_raw = json.dumps({"dependencies": {"lodash": "^4.17.19"}}, indent=2) + "\n"
    py_raw = (
        "import yaml\n\n"
        "def load_cfg(raw):\n"
        "    return yaml.load(raw, Loader=yaml.Loader)\n\n"
        'if __name__ == "__main__":\n'
        '    print("OK|" + str(load_cfg("k: 7")["k"]))\n'
    )

    recorded_calls: list[dict[str, object]] = []

    def _mock_github(request: httpx.Request) -> httpx.Response:
        body_json = None
        if request.content:
            try:
                body_json = json.loads(request.content.decode("utf-8"))
            except ValueError:
                body_json = request.content.decode("utf-8", errors="replace")
        recorded_calls.append(
            {
                "method": request.method,
                "path": request.url.path,
                "accept": request.headers.get("accept"),
                "api_version": request.headers.get("x-github-api-version"),
                "auth": request.headers.get("authorization"),
                "json": body_json,
            }
        )

        p = request.url.path
        if request.method == "GET" and p == "/repos/acme/web-portal/git/ref/heads/main":
            return httpx.Response(200, json={"object": {"sha": base_sha}})
        if request.method == "GET" and p == "/repos/acme/web-portal/git/trees/main":
            return httpx.Response(
                200,
                json={
                    "tree": [
                        {"path": "package.json", "type": "blob", "sha": "sha_pkg_orig", "size": len(pkg_raw)},
                        {"path": "app.py", "type": "blob", "sha": "sha_app_orig", "size": len(py_raw)},
                        {"path": "node_modules/ignored/package.json", "type": "blob", "sha": "sha_nm", "size": 20},
                    ]
                },
            )
        if request.method == "GET" and p == "/repos/acme/web-portal/contents/package.json":
            return httpx.Response(
                200,
                json={
                    "sha": "sha_pkg_orig",
                    "encoding": "base64",
                    "content": base64.b64encode(pkg_raw.encode("utf-8")).decode("ascii"),
                },
            )
        if request.method == "GET" and p == "/repos/acme/web-portal/contents/app.py":
            return httpx.Response(
                200,
                json={
                    "sha": "sha_app_orig",
                    "encoding": "base64",
                    "content": base64.b64encode(py_raw.encode("utf-8")).decode("ascii"),
                },
            )
        if request.method == "POST" and p == "/repos/acme/web-portal/git/refs":
            return httpx.Response(201, json={"ref": body_json["ref"]})
        if request.method == "PUT" and p.startswith("/repos/acme/web-portal/contents/"):
            return httpx.Response(200, json={"commit": {"sha": "commit_sha_1"}})
        if request.method == "POST" and p == "/repos/acme/web-portal/pulls":
            return httpx.Response(
                201,
                json={
                    "number": 108,
                    "html_url": "https://github.com/acme/web-portal/pull/108",
                },
            )
        return httpx.Response(404, json={"message": f"Unhandled path {p}"})

    res = await run_github_security_autopatch_pr(
        repo="acme/web-portal",
        base_branch="main",
        dry_run=False,
        verify_parity=True,
        tenant=TenantContext(org_id="org_gh", workspace_id="ws_web"),
        github_token=fake_token,
        transport=httpx.MockTransport(_mock_github),
    )

    assert res.status == "opened"
    assert res.pr_number == 108
    assert res.pr_url == "https://github.com/acme/web-portal/pull/108"
    expected_date = datetime.now(timezone.utc).strftime("%Y%m%d")
    assert res.branch_name == f"baselinex/security-patch-{expected_date}-{base_sha[:7]}"
    assert res.patched_cve_count == 1
    assert res.code_fixes_count == 1
    assert res.verified_code_files == 1
    assert '"lodash": "^4.17.21"' in res.patched_files["package.json"]
    assert "yaml.safe_load(raw)" in res.patched_files["app.py"]
    assert "| Package / File | Vulnerability | Current -> Fixed | Severity | Parity Status |" in res.pr_markdown
    assert fake_token not in res.model_dump_json()

    # Check required GitHub headers and original blob SHA forwarding on commits
    for call in recorded_calls:
        assert call["accept"] == "application/vnd.github+json"
        assert call["api_version"] == "2026-03-10"
        assert call["auth"] == f"Bearer {fake_token}"

    puts = [c for c in recorded_calls if c["method"] == "PUT"]
    assert len(puts) == 2
    puts_by_path = {c["path"]: c["json"] for c in puts}
    assert puts_by_path["/repos/acme/web-portal/contents/package.json"]["sha"] == "sha_pkg_orig"
    assert puts_by_path["/repos/acme/web-portal/contents/app.py"]["sha"] == "sha_app_orig"


async def test_github_autopatch_pr_dry_run_mode_and_target_paths(monkeypatch):
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")

    mutating_calls: list[str] = []

    def _mock_github(request: httpx.Request) -> httpx.Response:
        if request.method in {"POST", "PUT", "DELETE"}:
            mutating_calls.append(f"{request.method} {request.url.path}")
        if request.url.path == "/repos/acme/api/git/ref/heads/main":
            return httpx.Response(200, json={"object": {"sha": "abcdef123456"}})
        if request.url.path == "/repos/acme/api/git/trees/main":
            return httpx.Response(
                200,
                json={
                    "tree": [
                        {"path": "services/requirements.txt", "type": "blob", "sha": "s1", "size": 50},
                        {"path": "legacy/composer.json", "type": "blob", "sha": "s2", "size": 80},
                    ]
                },
            )
        if request.url.path == "/repos/acme/api/contents/services/requirements.txt":
            return httpx.Response(
                200,
                json={"sha": "s1", "content": "PyYAML==5.3.1\n", "encoding": "none"},
            )
        if request.url.path == "/repos/acme/api/contents/legacy/composer.json":
            return httpx.Response(
                200,
                json={
                    "sha": "s2",
                    "content": json.dumps({"require": {"guzzlehttp/guzzle": "^7.4.0"}}),
                    "encoding": "none",
                },
            )
        return httpx.Response(404)

    res = await run_github_security_autopatch_pr(
        repo="acme/api",
        base_branch="main",
        target_paths=["services"],
        dry_run=True,
        github_token="ghp_unused_in_dry_run",
        transport=httpx.MockTransport(_mock_github),
    )

    assert res.status == "dry_run"
    assert res.pr_url == ""
    assert mutating_calls == []
    assert list(res.patched_files.keys()) == ["services/requirements.txt"]
    assert "PyYAML==5.4.0" in res.patched_files["services/requirements.txt"]


async def test_github_autopatch_pr_skipped_no_token_and_no_patches_needed(monkeypatch):
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")
    monkeypatch.delenv("BASELINEX_GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)

    # Skipped no token when vulnerabilities exist
    def _vuln_fetcher(_repo: str, _branch: str, _targets):
        return (
            [
                FetchedRepoBlob(
                    path="requirements.txt",
                    content="requests==2.25.0\n",
                    sha="sha_req",
                )
            ],
            "deadbeef1234",
        )

    skipped_res = await run_github_security_autopatch_pr(
        repo="acme/demo",
        base_branch="main",
        dry_run=False,
        repo_fetcher=_vuln_fetcher,
    )
    assert skipped_res.status == "skipped_no_token"
    assert skipped_res.patched_cve_count == 1
    assert "requests==2.32.2" in skipped_res.patched_files["requirements.txt"]
    assert skipped_res.combined_diff != ""

    # No patches needed when manifests & code are already clean
    def _clean_fetcher(_repo: str, _branch: str, _targets):
        return (
            [
                FetchedRepoBlob(
                    path="requirements.txt",
                    content="PyYAML==6.0.1\nrequests==2.32.2\n",
                    sha="sha_clean",
                )
            ],
            "deadbeef1234",
        )

    clean_res = await run_github_security_autopatch_pr(
        repo="acme/demo",
        base_branch="main",
        dry_run=False,
        github_token="ghp_valid_token_abc1234567890",
        repo_fetcher=_clean_fetcher,
    )
    assert clean_res.status == "no_patches_needed"
    assert clean_res.patched_cve_count == 0
    assert clean_res.patched_files == {}


async def test_github_autopatch_pr_redacts_token_and_cleans_up_branch_on_error(monkeypatch):
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")
    leaked_token = "ghp_sensitive_token_do_not_echo_999"
    deleted_branches: list[str] = []

    def _failing_commit_transport(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/git/refs"):
            return httpx.Response(201, json={"ref": "refs/heads/baselinex/security-patch-x"})
        if request.method == "PUT":
            return httpx.Response(
                422,
                json={"message": f"Branch update error with token {leaked_token}"},
            )
        if request.method == "DELETE" and "/git/refs/heads/" in request.url.path:
            deleted_branches.append(request.url.path)
            return httpx.Response(204)
        return httpx.Response(404)

    with pytest.raises(SecurityPrBotError) as exc_info:
        await run_github_security_autopatch_pr(
            repo="acme/broken",
            base_branch="main",
            dry_run=False,
            github_token=leaked_token,
            repo_fetcher=lambda _r, _b, _t: (
                [FetchedRepoBlob(path="requirements.txt", content="PyYAML==5.3.1\n", sha="s1")],
                "1122334455",
            ),
            transport=httpx.MockTransport(_failing_commit_transport),
        )

    assert exc_info.value.status_code == 422
    assert leaked_token not in exc_info.value.detail
    assert "[REDACTED]" in exc_info.value.detail
    assert len(deleted_branches) == 1


async def test_github_autopatch_pr_endpoint_auth_tenant_and_quota(client, monkeypatch):
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")
    monkeypatch.setenv("BASELINEX_API_KEYS", "pr-bot-api-key")

    # Missing API key returns 401
    unauth = await client.post(
        "/api/security/github-autopatch-pr",
        json={"repo": "acme/web", "dry_run": True},
    )
    assert unauth.status_code == 401

    async def _fake_runner(**kwargs):
        return security_pr_bot.GitHubAutoPatchPrResponse(
            status="dry_run",
            repo=kwargs["repo"],
            base_branch=kwargs["base_branch"],
            org_id=kwargs["tenant"].org_id,
            workspace_id=kwargs["tenant"].workspace_id,
            actor=kwargs["tenant"].actor,
            patched_cve_count=2,
            detail="Dry run completed.",
        )

    # Invalid repo returns 422 before hitting GitHub
    headers = {
        "X-API-Key": "pr-bot-api-key",
        "X-BaseLineX-Org-Id": "org_gh_route",
        "X-BaseLineX-Workspace-Id": "ws_sched",
    }
    bad_repo = await client.post(
        "/api/security/github-autopatch-pr",
        headers=headers,
        json={"repo": "not-a-slug", "dry_run": True},
    )
    assert bad_repo.status_code == 422

    # Quota enforced with real service + mocked repo fetcher -> returns 429 when exceeded
    monkeypatch.setenv("BASELINEX_MONTHLY_MODULE_QUOTA", "1")
    from app.services.usage_meter import record_usage_event

    record_usage_event(org_id="org_gh_route", workspace_id="ws_sched", verified_modules=1)

    orig_fetch = security_pr_bot._fetch_repo_files_from_github

    async def _mock_fetch(*_a, **_kw):
        return (
            [FetchedRepoBlob(path="requirements.txt", content="PyYAML==5.3.1\n", sha="sha1")],
            "abc1234",
        )

    monkeypatch.setattr(security_pr_bot, "_fetch_repo_files_from_github", _mock_fetch)
    quota_res = await client.post(
        "/api/security/github-autopatch-pr",
        headers=headers,
        json={"repo": "acme/web", "dry_run": True},
    )
    assert quota_res.status_code == 429
    monkeypatch.setattr(security_pr_bot, "_fetch_repo_files_from_github", orig_fetch)

    # Verified request resolves TenantContext cleanly
    monkeypatch.delenv("BASELINEX_MONTHLY_MODULE_QUOTA", raising=False)
    monkeypatch.setattr(security_pr_bot, "run_github_security_autopatch_pr", _fake_runner)
    monkeypatch.setattr(
        "app.routes.security.run_github_security_autopatch_pr",
        _fake_runner,
    )
    ok_res = await client.post(
        "/api/security/github-autopatch-pr",
        headers=headers,
        json={"repo": "acme/web", "base_branch": "main", "dry_run": True},
    )
    assert ok_res.status_code == 200
    assert ok_res.json()["org_id"] == "org_gh_route"
    assert ok_res.json()["workspace_id"] == "ws_sched"


def test_github_action_workflow_template_yaml_valid():
    template_path = Path("templates/baselinex-security-autopatch.yml")
    assert template_path.is_file()
    raw = template_path.read_text(encoding="utf-8")
    parsed = yaml.safe_load(raw)
    assert isinstance(parsed, dict)
    # PyYAML 1.1 parses bare `on` as True
    triggers = parsed.get("on", parsed.get(True))
    assert isinstance(triggers, dict)
    assert "schedule" in triggers
    assert "workflow_dispatch" in triggers
    assert "/api/security/github-autopatch-pr" in raw
    assert "X-API-Key" in raw
    assert "X-BaseLineX-Org-Id" in raw
    assert "X-BaseLineX-Workspace-Id" in raw
