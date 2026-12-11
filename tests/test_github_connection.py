import sqlite3
from unittest.mock import AsyncMock

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app.main import app
from app.services.auth_service import register_user
from app.services.github_connection import connection_token
from app.services.modernizer import ModernizationReport, ParityCheckResult
from app.services.pr_exporter import GitHubPrResult

TOKEN = 'github_pat_test_secret_not_for_logging'


@pytest.fixture
def setup_connection(monkeypatch, tmp_path):
    monkeypatch.setenv('BASELINEX_CONNECTION_ENCRYPTION_KEY', Fernet.generate_key().decode())
    user, token, _ = register_user(email='alice@example.com', password='strong-password', full_name='Alice')
    other, other_token, _ = register_user(email='bob@example.com', password='strong-password', full_name='Bob')
    seen = []
    def handler(request):
        seen.append(request)
        assert request.headers['authorization'] == 'Bearer ' + TOKEN
        if request.url.path == '/user':
            return httpx.Response(200, json={'login': 'alice-github'})
        if request.url.path == '/user/repos':
            return httpx.Response(200, json=[
                {'full_name': 'alice/app', 'default_branch': 'develop', 'permissions': {'push': True}, 'private': True},
                {'full_name': 'elsewhere/readonly', 'permissions': {'push': False}},
                {'full_name': 'alice/archive', 'archived': True, 'permissions': {'push': True}},
            ])
        if request.url.path == '/repos/alice/app':
            return httpx.Response(200, json={'permissions': {'push': True}})
        return httpx.Response(404)
    monkeypatch.setitem(app.state._state, 'github_connection_transport', httpx.MockTransport(handler))
    return user, {'X-BaseLineX-Session': token}, other, {'X-BaseLineX-Session': other_token}, seen


def test_connection_requires_user_session():
    with TestClient(app) as client:
        assert client.post('/api/github/connection', json={'token': TOKEN}).status_code == 403


def test_connection_is_encrypted_isolated_and_disconnectable(setup_connection, monkeypatch):
    user, headers, other, other_headers, _ = setup_connection
    with TestClient(app) as client:
        response = client.post('/api/github/connection', headers=headers, json={'token': TOKEN})
        assert response.status_code == 200
        assert response.json() == {'connected': True, 'login': 'alice-github'}
        assert TOKEN not in response.text
        with sqlite3.connect(__import__('os').environ['BASELINEX_AUDIT_DB']) as db:
            saved = db.execute('SELECT encrypted_token FROM github_connections').fetchone()[0]
        assert TOKEN not in saved
        assert connection_token(user) == TOKEN
        assert client.get('/api/github/connection', headers=other_headers).json()['connected'] is False
        assert client.get('/api/github/repositories', headers=other_headers).status_code == 409
        spoofed = {**other_headers, 'X-BaseLineX-Org-Id': user.org_id, 'X-BaseLineX-Workspace-Id': user.workspace_id}
        assert client.get('/api/github/connection', headers=spoofed).json()['connected'] is False
        repos = client.get('/api/github/repositories?page=2', headers=headers)
        assert repos.status_code == 200
        assert repos.json()['repositories'] == [{'full_name': 'alice/app', 'default_branch': 'develop', 'private': True}]
        assert client.delete('/api/github/connection', headers=other_headers).status_code == 200
        assert client.get('/api/github/connection', headers=headers).json()['connected']
        assert client.delete('/api/github/connection', headers=headers).json()['connected'] is False
        assert client.get('/api/github/repositories', headers=headers).status_code == 409


def test_expired_token_is_not_saved(setup_connection, monkeypatch):
    _, headers, _, _, _ = setup_connection
    monkeypatch.setitem(app.state._state, 'github_connection_transport', httpx.MockTransport(lambda r: httpx.Response(401, text=TOKEN)))
    with TestClient(app) as client:
        response = client.post('/api/github/connection', headers=headers, json={'token': TOKEN})
        assert response.status_code == 409
        assert TOKEN not in response.text
        assert not client.get('/api/github/connection', headers=headers).json()['connected']


def test_cloud_connection_requires_operator_encryption_key(setup_connection, monkeypatch):
    _, headers, _, _, _ = setup_connection
    monkeypatch.setenv('BASELINEX_CLOUD_MODE', 'true')
    monkeypatch.delenv('BASELINEX_CONNECTION_ENCRYPTION_KEY')
    with TestClient(app) as client:
        response = client.post('/api/github/connection', headers=headers, json={'token': TOKEN})
        assert response.status_code == 503
        assert TOKEN not in response.text


def test_connected_account_creates_pr_and_rechecks_repository(setup_connection, monkeypatch):
    _, headers, _, other_headers, _ = setup_connection
    from app.routes import modernize
    exporter = AsyncMock(return_value=GitHubPrResult(pr_url='https://github.com/alice/app/pull/1', branch_name='baselinex/test', pr_number=1))
    monkeypatch.setattr(modernize, 'create_github_pr', exporter)
    report = ModernizationReport(run_id='test', file_path='app.py', target_runtime='Python 3.12', module_summary='Verified candidate', valid_citations=[], rejected_citations=[], unified_diff='', modernized_code='print(1)', characterization_tests='', migration_notes=[], status='VERIFIED_PARITY', gcp_sync_status='skipped', parity=ParityCheckResult(baseline_exit_code=0, modernized_exit_code=0, baseline_stdout='1', modernized_stdout='1', stdout_exact_match=True, tests_passed=True, parity_verified=True, runner_backend='local_sandbox'))
    payload = {'report': report.model_dump(), 'repo_full_name': 'alice/app'}
    with TestClient(app) as client:
        client.post('/api/github/connection', headers=headers, json={'token': TOKEN})
        assert client.post('/api/modernize/create-github-pr', headers=other_headers, json=payload).status_code == 409
        denied = client.post('/api/modernize/create-github-pr', headers=headers, json={**payload, 'repo_full_name': 'elsewhere/private'})
        assert denied.status_code == 403
        exporter.assert_not_called()
        result = client.post('/api/modernize/create-github-pr', headers=headers, json=payload)
        assert result.status_code == 200
        assert TOKEN not in result.text
        assert exporter.await_args.kwargs['github_token'] == TOKEN
        assert exporter.await_args.kwargs['repo_full_name'] == 'alice/app'
