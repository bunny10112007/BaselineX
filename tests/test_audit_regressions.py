import asyncio
import io
import time
import zipfile
from concurrent.futures import Future

import httpx
import pytest

from app.main import app
from app.services import modernizer
from app.services.enterprise_modernizer import execute_enterprise_parity_sync
from app.services.repo_scanner import scan_zip_archive_sync
from app.services.security_gate import prepare_deployable_code
from app.services.security_patcher import extract_security_files_from_zip, SecurityPatchError
from app.services.shadow_wrapper import generate_shadow_wrapper
from app.services.sql_modernizer import execute_sql_parity_sync
from app.services.usage_meter import _reserve_module, _settle_module, QuotaExceededError
from app.core.tenant import TenantContext


def test_empty_package_markers_are_not_batch_targets():
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, 'w') as z:
        z.writestr('pkg/__init__.py', '')
        z.writestr('pkg/run.py', 'print(1)\n')
    result = scan_zip_archive_sync(archive.getvalue())
    assert [f.relative_path for f in result.files] == ['pkg/run.py']


def test_structural_changes_never_claim_execution(monkeypatch):
    monkeypatch.setenv('BASELINEX_OFFLINE_MODE', 'true')
    old = 'public class Calc { public static int f() { return 1; } }'
    result = execute_enterprise_parity_sync(old, old.replace('return 1', 'return 999'), file_path='Calc.java')
    assert not result['parity_verified']
    assert not result['tests_passed']


def test_source_tampering_rejects_evidence():
    old = 'from pathlib import Path\nPath("modern_mod.py").write_text("print(1)\\n")\nprint(1)\n'
    result = modernizer._execute_python_parity_sync(old, 'print(999)\n', 'def test_smoke():\n    assert True\n')
    assert not result.parity_verified
    assert 'modified' in result.test_output


def test_sql_quoted_boolean_is_not_rewritten():
    assert not execute_sql_parity_sync("SELECT '1' AS value;", "SELECT 'TRUE' AS value;")['parity_verified']


def test_deployment_restores_only_known_placeholders():
    assert prepare_deployable_code('password = "original-value"', 'password = "__BASELINEX_SECRET_1__"') == 'password = "original-value"'
    with pytest.raises(ValueError):
        prepare_deployable_code('', 'password = "__BASELINEX_SECRET_1__"')


async def test_sibling_secret_cannot_reach_feedback():
    plan = modernizer.ModernizationPlan(module_summary='x', citations=[], modernized_code='print("other")', characterization_tests='def test_ok():\n    assert True', migration_notes=[])
    result = await modernizer._run_isolated_parity_step(modernizer._execute_python_parity_sync, legacy_code='import config\nprint(config.password)', plan=plan, secret_map={}, normalized_path='main.py', repo_files={'config.py': 'password = "sibling-private-value"'})
    assert 'sibling-private-value' not in result.baseline_stdout


async def test_invalid_scan_is_a_validation_response():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        response = await client.post('/api/security/scan', json={'filename': 'package.json'})
    assert response.status_code == 422


def test_security_zip_checks_declared_expansion(monkeypatch):
    import app.services.security_patcher as service
    monkeypatch.setattr(service, 'MAX_UNCOMPRESSED_BYTES', 16)
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('package.json', ' ' * 100)
    with pytest.raises(SecurityPatchError):
        extract_security_files_from_zip(archive.getvalue())


def test_quota_reservations_are_atomic(monkeypatch):
    monkeypatch.setenv('BASELINEX_MONTHLY_MODULE_QUOTA', '1')
    tenant = TenantContext()
    period = _reserve_module(tenant, 'one')
    with pytest.raises(QuotaExceededError):
        _reserve_module(tenant, 'two')
    _settle_module(tenant, 'one', period, False)
    period = _reserve_module(tenant, 'two')
    _settle_module(tenant, 'two', period, True)
    with pytest.raises(QuotaExceededError):
        _reserve_module(tenant, 'three')


def test_shadow_default_never_runs_candidate_or_delays_response():
    bundle = generate_shadow_wrapper(file_path='module.py', legacy_code='def f(): pass', modernized_code='def f(): pass', is_js=False)
    namespace = {}
    exec(bundle.wrapper_code, namespace)
    def forbidden():
        raise AssertionError('Candidate requires an isolated worker adapter')
    wrapped = namespace['shadow_proxy'](lambda: 42, forbidden, function_name='f')
    assert wrapped() == 42


def test_gateway_compares_independent_jobs(monkeypatch):
    from app import runner_gateway
    from app.services.runner_client import RunnerRequest
    seen = []
    def container(job, image, tenant_key=None):
        seen.append((job.legacy_code, job.modernized_code))
        # Simulate forged success from the combined suite; independent outputs differ.
        output = '999' if job.legacy_code == job.modernized_code == 'print(999)' else '1'
        result = modernizer.ParityCheckResult(baseline_exit_code=0, modernized_exit_code=0,
            baseline_stdout=output, modernized_stdout=output, stdout_exact_match=True,
            tests_passed=True, parity_verified=True, runner_backend='local_sandbox')
        return result.model_dump_json().encode()
    monkeypatch.setattr(runner_gateway, '_execute_container', container)
    job = RunnerRequest(operation='parity', runtime='python', file_path='app.py',
                        legacy_code='print(1)', modernized_code='print(999)')
    result = modernizer.ParityCheckResult.model_validate_json(runner_gateway._execute(job, 'image'))
    assert not result.parity_verified
    assert seen == [('print(1)', 'print(1)'), ('print(999)', 'print(999)'), ('print(1)', 'print(999)')]


async def test_supplied_candidate_is_never_auto_repaired(monkeypatch):
    monkeypatch.setenv('BASELINEX_OFFLINE_MODE', 'true')
    report = await modernizer.modernize_and_verify_module('fixed-pair', 'mod.py', 'def f(x):\n    return x + 1\n', candidate_code='def f(x):\n    return x + 2\n')
    assert not report.parity.parity_verified
    assert len(report.attempts) == 1
    assert 'x + 2' in report.modernized_code


def test_fine_grained_github_tokens_are_scrubbed():
    from app.services.security_gate import redact_secrets, scrub_text_of_secrets
    token = 'github_pat_' + 'a' * 80
    redacted, mapping, findings = redact_secrets('GITHUB_TOKEN = "' + token + '"')
    assert token not in redacted
    assert token in mapping.values()
    assert findings
    assert token not in scrub_text_of_secrets('Provider output: ' + token)
    for is_js, extension in ((False, 'py'), (True, 'js')):
        bundle = generate_shadow_wrapper(file_path='example.' + extension, legacy_code='def f(): pass' if not is_js else 'function f() {}', modernized_code='def f(): pass' if not is_js else 'function f() {}', is_js=is_js)
        assert 'github_pat' in bundle.wrapper_code
