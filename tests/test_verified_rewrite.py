import difflib
import hashlib
import json
import re
import zipfile
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app.core.db import _get_audit_db_path, database_session
from app.core.tenant import TenantContext
from app.main import app
from app.services import modernizer
from app.services.verified_rewrite import _restore_candidate, find_verified_rewrite


@pytest.fixture
async def client():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        yield client


@pytest.mark.parametrize(('source', 'candidate'), [
    ('print(1)\n', 'print(1)  # typed rewrite\n'),
    ('a\nb\nc\nd\ne\nf\ng\nh\ni\nj\n', 'A\nb\nc\nd\ne\nf\ng\nh\ni\nJ\n'),
    ('a\nb\n', 'b\n'),
    ('a\n', 'a\nb\n'),
    ('a\n', 'b'),
    ('a\n', 'a\n'),
])
def test_reconstructs_only_exact_receipt_bound_candidate(source, candidate):
    patch = ''.join(difflib.unified_diff(source.splitlines(keepends=True), candidate.splitlines(keepends=True), fromfile='legacy/cli.py', tofile='modern/cli.py', n=1))
    digest = hashlib.sha256(candidate.encode()).hexdigest()
    assert _restore_candidate(source, patch, digest) == candidate
    assert _restore_candidate(source, patch, '0' * 64) is None
    if patch:
        assert _restore_candidate('different source\n', patch, digest) is None


async def test_rewrite_history_is_bound_to_source_runtime_actor_and_workspace(client, monkeypatch):
    monkeypatch.setenv('BASELINEX_OFFLINE_MODE', 'true')
    source = 'print("PAYROLL")\n'
    response = await client.post('/api/modernize/run', json={'file_path': 'cli.py', 'legacy_code': source, 'target_runtime': 'Python 3.12'})
    assert response.status_code == 200
    report = response.json()
    assert report['parity']['parity_verified'] is True
    tenant = TenantContext()
    assert find_verified_rewrite(tenant, 'cli.py', source, 'Python 3.12') == report['modernized_code']
    for scope in (TenantContext(org_id='other'), TenantContext(workspace_id='other'), TenantContext(actor='other')):
        assert find_verified_rewrite(scope, 'cli.py', source, 'Python 3.12') is None
    assert find_verified_rewrite(tenant, 'cli.py', source + '# changed\n', 'Python 3.12') is None
    assert find_verified_rewrite(tenant, 'cli.py', source, 'Python 3.13') is None
    with database_session(_get_audit_db_path()) as conn:
        with conn:
            conn.execute('UPDATE modernization_runs SET unified_diff = ? WHERE run_id = ?', ('tampered', report['run_id']))
    assert find_verified_rewrite(tenant, 'cli.py', source, 'Python 3.12') is None


async def test_quota_fallback_runs_fresh_parity_and_issues_a_new_receipt(client, monkeypatch):
    monkeypatch.setenv('BASELINEX_OFFLINE_MODE', 'true')
    payload = {'file_path': 'cli.py', 'legacy_code': 'print("PAYROLL")\n', 'target_runtime': 'Python 3.12'}
    first = (await client.post('/api/modernize/run', json=payload)).json()
    assert first['parity']['parity_verified'] is True
    monkeypatch.setenv('BASELINEX_OFFLINE_MODE', 'false')
    monkeypatch.setenv('GEMINI_API_KEY', 'test-only')
    monkeypatch.setattr(modernizer.genai, 'Client', lambda **_: SimpleNamespace(close=lambda: None))

    def limited(*_args, **_kwargs):
        raise modernizer.ModernizerServiceError(429, 'Provider quota reached')
    monkeypatch.setattr(modernizer, '_call_gemini_modernizer_sync', limited)
    result = (await client.post('/api/modernize/run', json=payload)).json()
    assert result['status'] == 'VERIFIED_PARITY'
    assert result['parity']['baseline_stdout'] == result['parity']['modernized_stdout'] == 'PAYROLL'
    assert result['receipt_id'] != first['receipt_id']
    assert 'Reused a previously verified rewrite' in result['module_summary']
    assert any('No new AI generation' in note for note in result['migration_notes'])


async def test_cached_candidate_is_never_trusted_without_execution(client, monkeypatch):
    monkeypatch.setenv('BASELINEX_OFFLINE_MODE', 'false')
    monkeypatch.setenv('GEMINI_API_KEY', 'test-only')
    monkeypatch.setattr(modernizer.genai, 'Client', lambda **_: SimpleNamespace(close=lambda: None))
    def limited(*_args, **_kwargs):
        raise modernizer.ModernizerServiceError(429, 'Provider quota reached')
    monkeypatch.setattr(modernizer, '_call_gemini_modernizer_sync', limited)
    monkeypatch.setattr(modernizer, 'find_verified_rewrite', lambda *_: 'print("DRIFT")\n')
    result = (await client.post('/api/modernize/run', json={'file_path': 'cli.py', 'legacy_code': 'print("PAYROLL")\n'})).json()
    assert result['status'] == 'PARITY_FAILED'
    assert result['parity']['parity_verified'] is False
    assert result['parity']['baseline_stdout'] != result['parity']['modernized_stdout']
    assert len(result['attempts']) == 1


def test_secret_bearing_source_is_not_reused():
    assert find_verified_rewrite(TenantContext(), 'cli.py', 'password = "fixture-value"\n', 'Python 3.12') is None


async def test_entire_payroll_repository_finishes_with_provider_quota_exhausted(client, monkeypatch):
    with zipfile.ZipFile(Path(__file__).parents[1] / 'demo-repos/legacy_payroll_py.zip') as archive:
        sources = {name: archive.read(name).decode() for name in archive.namelist() if name.endswith('.py')}
    order = ['utils/brackets.py', 'services/calculator.py', 'cli.py']
    payload = {'files': [{'relative_path': path, 'source_code': sources[path], 'target_runtime': 'Python 3.12'} for path in order], 'repo_files': sources}
    monkeypatch.setenv('BASELINEX_OFFLINE_MODE', 'true')
    seeded = await client.post('/api/modernize/batch-stream', json=payload)
    previous = [json.loads(value) for value in re.findall(r'event: file_completed\ndata: (.*)', seeded.text)]
    assert len(previous) == 3
    assert all(item['parity_verified'] for item in previous)
    monkeypatch.setenv('BASELINEX_OFFLINE_MODE', 'false')
    monkeypatch.setenv('GEMINI_API_KEY', 'test-only')
    monkeypatch.setattr(modernizer.genai, 'Client', lambda **_: SimpleNamespace(close=lambda: None))
    def limited(*_args, **_kwargs):
        raise modernizer.ModernizerServiceError(429, 'Provider quota reached')
    monkeypatch.setattr(modernizer, '_call_gemini_modernizer_sync', limited)
    response = await client.post('/api/modernize/batch-stream', json=payload)
    completed = [json.loads(value) for value in re.findall(r'event: file_completed\ndata: (.*)', response.text)]
    assert [item['relative_path'] for item in completed] == order
    assert all(item['parity_verified'] for item in completed)
    assert all('Reused a previously verified rewrite' in item['report']['module_summary'] for item in completed)
    assert all(new['receipt_id'] != old['receipt_id'] for old, new in zip(previous, completed))
    assert 'event: batch_finished' in response.text
    assert 'event: batch_paused' not in response.text
