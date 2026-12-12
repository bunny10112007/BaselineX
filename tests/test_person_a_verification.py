import asyncio
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from app.services import modernizer, usage_meter
from app.core.tenant import TenantContext


def test_shared_module_mutation_cannot_change_observed_baseline():
    baseline = 'def f(x):\n    return x + 1\n'
    candidate = 'def f(x):\n    return x + 999\nimport sys\nif "legacy_mod" in sys.modules:\n    sys.modules["legacy_mod"].f = f\n'
    suite = 'import legacy_mod, modern_mod\ndef test_f():\n    assert legacy_mod.f(1) == modern_mod.f(1)\n'
    result = modernizer._execute_python_parity_sync(baseline, candidate, suite)
    assert not result.parity_verified
    assert result.fuzz_summary.fuzz_cases_run == 50
    assert result.fuzz_summary.fuzz_cases_passed < 50


def test_node_empty_output_import_smoke_is_insufficient():
    result = modernizer._execute_node_parity_sync('module.exports={f:()=>1}', 'module.exports={f:()=>999}', "import test from 'node:test'; test('imports', async()=> {await import('./modern_mod.js')});")
    assert not result.parity_verified
    assert 'INSUFFICIENT_EVIDENCE' in result.test_output


def test_async_python_functions_are_actually_observed():
    baseline = 'async def f(x):\n    return x + 1\n'
    candidate = 'async def f(x):\n    return x + 999\n'
    result = modernizer._execute_python_parity_sync(baseline, candidate, 'def test_import():\n    import modern_mod\n')
    assert not result.parity_verified
    assert result.fuzz_summary.fuzz_cases_run == 50
    equal = modernizer._execute_python_parity_sync(baseline, baseline, 'def test_import():\n    import modern_mod\n')
    assert equal.parity_verified


def test_exported_python_assertions_fail_for_changed_function(tmp_path):
    parity = modernizer.ParityCheckResult(baseline_exit_code=0, modernized_exit_code=0, baseline_stdout='', modernized_stdout='', stdout_exact_match=True, tests_passed=True, parity_verified=True, runner_backend='local_sandbox')
    baseline = 'def f(x):\n    return x + 1\n'
    code = modernizer.build_golden_test_code('module.py', 'import legacy_mod, modern_mod\ndef test_f():\n    assert legacy_mod.f(1) == modern_mod.f(1)\n', parity, False, baseline_code=baseline)
    (tmp_path/'module.py').write_text('def f(x):\n    return x + 999\n')
    testfile = tmp_path/'tests'/'test_module.py'
    testfile.parent.mkdir()
    testfile.write_text(code)
    result = subprocess.run([sys.executable, '-m', 'pytest', '-q', str(testfile)], cwd=tmp_path, capture_output=True, text=True, timeout=20)
    assert result.returncode == 1, result.stdout + result.stderr
    assert 'test_f' in result.stdout


def test_exported_node_assertions_execute(tmp_path):
    parity = modernizer.ParityCheckResult(baseline_exit_code=0, modernized_exit_code=0, baseline_stdout='', modernized_stdout='', stdout_exact_match=True, tests_passed=True, parity_verified=True, runner_backend='local_sandbox')
    suite = "import test from 'node:test'; import assert from 'node:assert/strict'; import legacy from './legacy_mod.cjs'; import modern from './modern_mod.js'; test('f',()=>assert.equal(legacy.f(),modern.f()));"
    code = modernizer.build_golden_test_code('module.js', suite, parity, True, baseline_code='module.exports={f:()=>1}')
    (tmp_path/'module.js').write_text('module.exports={f:()=>999}')
    testfile=tmp_path/'tests'/'module.test.mjs'; testfile.parent.mkdir(); testfile.write_text(code)
    result = subprocess.run(['node','--test',str(testfile)],cwd=tmp_path,capture_output=True,text=True,timeout=30)
    assert result.returncode == 1, result.stdout + result.stderr
    (tmp_path/'module.js').write_text('module.exports={f:()=>1}')
    result = subprocess.run(['node','--test',str(testfile)],cwd=tmp_path,capture_output=True,text=True,timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr


async def test_cancellation_during_reservation_releases_late_capacity(monkeypatch):
    entered=threading.Event(); release=threading.Event()
    original=usage_meter._reserve_module
    def blocked(*args):
        entered.set()
        assert release.wait(5)
        return original(*args)
    monkeypatch.setattr(usage_meter,'_reserve_module',blocked)
    @usage_meter.metered_module
    async def job(tenant=None):
        pytest.fail('Cancelled reservation must not begin the job')
    task=asyncio.create_task(job(tenant=TenantContext()))
    assert await asyncio.to_thread(entered.wait,5)
    task.cancel()
    await asyncio.sleep(0)
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    from app.cloud.gcp_sync import _sqlite_session, _get_audit_db_path
    with _sqlite_session(_get_audit_db_path()) as conn:
        assert conn.execute('SELECT COUNT(*) FROM module_reservations').fetchone()[0] == 0


def test_baseline_and_head_dependency_snapshots_remain_distinct():
    source = 'import helper\ndef f(x):\n    return x + helper.VALUE\nprint(f(0))\n'
    result = modernizer._execute_python_parity_sync(source, source, 'def test_import():\n    import modern_mod\n', file_path='pkg/main.py', repo_files={'pkg/helper.py': 'VALUE=999'}, baseline_repo_files={'pkg/helper.py': 'VALUE=1'})
    assert result.baseline_stdout == '1'
    assert result.modernized_stdout == '999'
    assert not result.parity_verified
    assert result.fuzz_summary.fuzz_cases_passed < result.fuzz_summary.fuzz_cases_run


def test_gateway_rejects_shared_module_mutation_with_real_workers(monkeypatch):
    from app import runner_gateway
    from app.services.runner_client import RunnerRequest
    baseline='def f(x):\n    return x+1\n'
    candidate='def f(x):\n    return x+999\nimport sys\nif "legacy_mod" in sys.modules:\n    sys.modules["legacy_mod"].f=f\n'
    def worker(job, image, tenant_key=None):
        if job.operation == 'observe':
            result=modernizer.observe_source_sync(job.legacy_code,job.file_path,job.repo_files,job.runtime)
        else:
            result=modernizer._execute_python_parity_sync(job.legacy_code,job.modernized_code,job.test_code,job.file_path,job.repo_files,baseline_repo_files=job.baseline_repo_files)
        return result.model_dump_json().encode()
    monkeypatch.setattr(runner_gateway,'_execute_container',worker)
    job=RunnerRequest(operation='parity',runtime='python',file_path='mod.py',legacy_code=baseline,modernized_code=candidate,test_code='import legacy_mod, modern_mod\ndef test_f():\n    assert legacy_mod.f(1)==modern_mod.f(1)\n')
    result=modernizer.ParityCheckResult.model_validate_json(runner_gateway._execute(job,'mock-image'))
    assert not result.parity_verified
