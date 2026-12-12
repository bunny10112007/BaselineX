import httpx
import pytest

from app.main import app
from app.services import modernizer
from app.services.modernizer import LineCitation, ModernizationPlan
from app.services.security_gate import (
    redact_secrets,
    restore_secrets,
    scan_dangerous_sinks,
)


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


def test_redact_secrets_and_restore_roundtrip():
    # Generate synthetic key-shaped values without publishing complete key literals.
    secrets = [
        "".join(("AKIA", "A" * 16)),
        "".join(("AIza", "A" * 35)),
        "AQ.AbcDefGhIjKlMnOpQrStUvWxYz0123456789",
        "".join(("ghp_", "a" * 36)),
        "sk_test_51DummySecretTokenValue12345678",
        "s3cr3tPassValue!",
        "jwt-signing-secret-val",
        "postgres://appuser:dbpass99@db.internal:5432/prod",
    ]
    source = (
        f'AWS_KEY = "{secrets[0]}"\n'
        f'GEMINI_KEY = "{secrets[1]}"\n'
        f'VERTEX_TOKEN = "{secrets[2]}"\n'
        f'GH_TOKEN = "{secrets[3]}"\n'
        f'API_SK = "{secrets[4]}"\n'
        f'password = "{secrets[5]}"\n'
        f'SECRET_KEY = "{secrets[6]}"\n'
        f'DB_URI = "{secrets[7]}"\n'
    )

    redacted, secret_map, findings = redact_secrets(source, "secrets_sample.py")

    assert len(findings) >= 8
    assert all(f.category == "secret_redacted" for f in findings)
    for raw_secret in secrets:
        assert raw_secret not in redacted
    assert "__BASELINEX_SECRET_1__" in redacted
    assert restore_secrets(redacted, secret_map) == source


def test_scan_dangerous_sinks_flags_exact_lines():
    source = (
        "# safe header line\n"
        "val = eval(user_input)\n"
        "exec(payload)\n"
        "data = pickle.loads(raw_bytes)\n"
        "subprocess.run(cmd, shell=True)\n"
        'cursor.execute(f"SELECT * FROM users WHERE id = {uid}")\n'
    )

    findings = scan_dangerous_sinks(source, "risky.py")
    lines_by_rule = {f.rule_id: (f.line, f.severity) for f in findings}

    assert len(findings) >= 5
    assert any(line == 2 and sev == "HIGH" for line, sev in lines_by_rule.values())
    assert any(line == 3 and sev == "HIGH" for line, sev in lines_by_rule.values())
    assert any(line == 4 and sev == "HIGH" for line, sev in lines_by_rule.values())
    assert any(line == 5 and sev == "HIGH" for line, sev in lines_by_rule.values())
    assert any(line == 6 for line, _ in lines_by_rule.values())


async def test_modernize_redacts_secrets_across_self_heal_and_populates_py_telemetry(monkeypatch):
    monkeypatch.delenv("BASELINEX_OFFLINE_MODE", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "test-mock-key")

    aws_secret = "".join(("AKIA", "A" * 16))
    legacy_code = (
        f'API_TOKEN = "{aws_secret}"\n'
        'computed = eval("20 + 22")\n'
        'print("%s|%d" % (API_TOKEN[:4], computed))\n'
    )

    captured_calls: list[dict[str, str | None]] = []

    def _mock_gemini(
        file_path: str,
        seen_legacy: str,
        numbered_source: str,
        target_runtime: str,
        self_heal_feedback: str | None = None,
        client=None,
    ) -> ModernizationPlan:
        captured_calls.append(
            {
                "legacy": seen_legacy,
                "numbered": numbered_source,
                "feedback": self_heal_feedback,
            }
        )
        # Gemini sees placeholder in numbered_source and reproduces it verbatim
        placeholder = "__BASELINEX_SECRET_1__"
        if self_heal_feedback is None:
            # Attempt 1 intentionally breaks stdout to force Attempt 2 self-heal
            return ModernizationPlan(
                module_summary="Attempt 1 intentional mismatch.",
                citations=[LineCitation(file_path=file_path, start_line=1, end_line=3, finding="Legacy print")],
                modernized_code=(
                    f'API_TOKEN: str = "{placeholder}"\n'
                    'print("WRONG|0")\n'
                ),
                characterization_tests="def test_smoke():\n    assert True\n",
                migration_notes=["Attempt 1"],
            )
        return ModernizationPlan(
            module_summary="Attempt 2 preserves exact output and keeps secret placeholder.",
            citations=[LineCitation(file_path=file_path, start_line=1, end_line=3, finding="Legacy print")],
            modernized_code=(
                f'API_TOKEN: str = "{placeholder}"\n'
                "computed: int = 20 + 22\n"
                'print(f"{API_TOKEN[:4]}|{computed}")\n'
            ),
            characterization_tests=(
                "import legacy_mod, modern_mod\n"
                "def test_tokens():\n"
                "    assert legacy_mod.API_TOKEN == modern_mod.API_TOKEN\n"
            ),
            migration_notes=["Self-healed with placeholder preserved"],
        )

    monkeypatch.setattr(modernizer, "_call_gemini_modernizer_sync", _mock_gemini)

    report = await modernizer.modernize_and_verify_module(
        run_id="run_sec_1",
        file_path="billing_token.py",
        legacy_code=legacy_code,
        target_runtime="Python 3.12",
    )

    # Secrets never leaked in Attempt 1 or Attempt 2 payloads to Gemini
    assert len(captured_calls) == 2
    for call in captured_calls:
        assert aws_secret not in (call["legacy"] or "")
        assert aws_secret not in (call["numbered"] or "")
        assert aws_secret not in (call["feedback"] or "")
        assert "__BASELINEX_SECRET_1__" in (call["numbered"] or "")

    assert "__BASELINEX_SECRET_1__" in (captured_calls[1]["feedback"] or "")

    # Restored strictly inside isolated parity execution; kept masked in returned API report and trace
    assert report.status == "VERIFIED_PARITY"
    assert report.parity.parity_verified is True
    assert report.parity.baseline_stdout == "AKIA|42"
    assert report.parity.modernized_stdout == "AKIA|42"
    assert "__BASELINEX_SECRET_1__" in report.modernized_code
    assert aws_secret not in report.modernized_code
    assert aws_secret not in report.unified_diff
    assert aws_secret not in report.golden_test_code
    if report.execution_trace is not None:
        assert aws_secret not in report.execution_trace.model_dump_json()
    assert report.secrets_redacted_count == 1
    assert any(f.category == "secret_redacted" and f.line == 1 for f in report.security_findings)
    assert any(f.category == "dangerous_sink" and f.line == 2 for f in report.security_findings)

    # Telemetry populated cleanly
    assert report.parity.baseline_duration_ms > 0.0
    assert report.parity.modernized_duration_ms > 0.0
    assert report.parity.baseline_peak_kb > 0
    assert report.parity.modernized_peak_kb > 0


def test_node_parity_captures_telemetry_without_stdout_pollution():
    legacy_cjs = (
        "function add(a, b) { return a + b; }\n"
        "module.exports = { add };\n"
        "if (require.main === module) { console.log('sum=' + add(20, 22)); }\n"
    )
    modern_mts = (
        "export function add(a: number, b: number): number { return a + b; }\n"
        "import { pathToFileURL } from 'node:url';\n"
        "if (import.meta.url === pathToFileURL(process.argv[1]).href) {\n"
        "  console.log(`sum=${add(20, 22)}`);\n"
        "}\n"
    )
    test_mjs = (
        "import test from 'node:test';\n"
        "import assert from 'node:assert/strict';\n"
        "import { createRequire } from 'node:module';\n"
        "import { add as modernAdd } from './modern_mod.mts';\n"
        "const require = createRequire(import.meta.url);\n"
        "const { add: legacyAdd } = require('./legacy_mod.cjs');\n"
        "test('parity', () => { assert.equal(modernAdd(3, 4), legacyAdd(3, 4)); });\n"
    )

    parity = modernizer._execute_node_parity_sync(legacy_cjs, modern_mts, test_mjs, file_path="module.mts")

    assert parity.parity_verified is True
    assert parity.stdout_exact_match is True
    assert parity.baseline_stdout == "sum=42"
    assert parity.modernized_stdout == "sum=42"
    assert parity.baseline_duration_ms > 0.0
    assert parity.modernized_duration_ms > 0.0
    assert parity.baseline_peak_kb > 0
    assert parity.modernized_peak_kb > 0


async def test_api_modernize_run_returns_security_and_telemetry_fields(client, monkeypatch):
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)

    legacy = (
        'SECRET_KEY = "demo-secret-key-99"\n'
        'res = eval("6 * 7")\n'
        'print(f"ok={res}")\n'
    )
    resp = await client.post(
        "/api/modernize/run",
        json={"file_path": "demo_gate.py", "legacy_code": legacy, "target_runtime": "Python 3.12"},
    )
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["secrets_redacted_count"] == 1
    assert any(f["category"] == "dangerous_sink" and f["line"] == 2 for f in payload["security_findings"])
    assert payload["parity"]["baseline_duration_ms"] > 0.0
    assert payload["parity"]["baseline_peak_kb"] > 0


def test_parity_sandbox_isolates_os_environ_secrets(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "secret-gemini-key-leak-check")
    monkeypatch.setenv("GCP_PROJECT_ID", "secret-gcp-project-id")
    monkeypatch.setenv("ELEVENLABS_API_KEY", "secret-elevenlabs-key")

    py_code = (
        "import os\n"
        "print(f\"G={os.environ.get('GEMINI_API_KEY')}|P={os.environ.get('GCP_PROJECT_ID')}|E={os.environ.get('ELEVENLABS_API_KEY')}\")\n"
    )
    py_parity = modernizer._execute_python_parity_sync(
        py_code,
        py_code,
        "def test_ok():\n    assert True\n",
    )
    assert py_parity.baseline_exit_code == 0
    assert py_parity.baseline_stdout == "G=None|P=None|E=None"
    assert "secret-gemini-key-leak-check" not in py_parity.baseline_stdout

    js_legacy = (
        "console.log(`G=${process.env.GEMINI_API_KEY}|P=${process.env.GCP_PROJECT_ID}|E=${process.env.ELEVENLABS_API_KEY}`);\n"
    )
    js_modern = (
        "console.log(`G=${process.env.GEMINI_API_KEY}|P=${process.env.GCP_PROJECT_ID}|E=${process.env.ELEVENLABS_API_KEY}`);\n"
    )
    js_test = (
        "import test from 'node:test';\n"
        "import assert from 'node:assert/strict';\n"
        "test('ok', () => assert.equal(1, 1));\n"
    )
    js_parity = modernizer._execute_node_parity_sync(js_legacy, js_modern, js_test)
    assert js_parity.baseline_exit_code == 0
    assert js_parity.baseline_stdout == "G=undefined|P=undefined|E=undefined"
    assert "secret-gemini-key-leak-check" not in js_parity.baseline_stdout


async def test_zero_retention_wipes_secret_map_and_scrubs_api_sqlite_and_trace(
    client, monkeypatch
):
    from pathlib import Path
    from app.cloud.gcp_sync import fetch_audit_runs
    from app.services import security_gate
    from app.services.fuzzer import run_python_boundary_fuzz_sync
    from app.services.shadow_wrapper import generate_shadow_wrapper
    from app.services.tracer import capture_python_execution_trace_sync

    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)
    monkeypatch.delenv("BASELINEX_CLOUD_MODE", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "secret-gemini-canary-phase1a")
    monkeypatch.setenv("ELEVENLABS_API_KEY", "secret-elevenlabs-canary-phase1a")
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", "C:/secret/sa-key.json")

    raw_secret = "".join(("AKIA", "A" * 16))
    captured_maps: list[dict[str, str]] = []
    real_redact = security_gate.redact_secrets

    def _spy_redact(source_code: str, file_path: str = "module.py"):
        redacted, s_map, findings = real_redact(source_code, file_path)
        if s_map:
            captured_maps.append(s_map)
        return redacted, s_map, findings

    monkeypatch.setattr(modernizer, "redact_secrets", _spy_redact)

    legacy = (
        f'AWS_TOKEN = "{raw_secret}"\n'
        "def token_len():\n"
        "    local_tok = AWS_TOKEN\n"
        "    return len(local_tok)\n"
        'if __name__ == "__main__":\n'
        "    print(token_len())\n"
    )
    res = await client.post(
        "/api/modernize/run",
        json={"file_path": "zero_retention.py", "legacy_code": legacy, "target_runtime": "Python 3.12"},
    )
    assert res.status_code == 200
    body = res.json()
    serialized = res.text

    # Secret map cleared after run and secret never echoed in API response or SQLite audit
    assert captured_maps and all(len(m) == 0 for m in captured_maps)
    assert raw_secret not in serialized
    assert raw_secret not in body["modernized_code"]
    assert raw_secret not in body["unified_diff"]
    assert "__BASELINEX_SECRET_" in body["modernized_code"]

    runs, _, _ = fetch_audit_runs(limit=10)
    assert runs
    assert raw_secret not in runs[0]["unified_diff"]

    # Direct tracer & fuzzer strip raw os.environ secrets and scrub local snapshots
    import os
    import tempfile

    trace = capture_python_execution_trace_sync(
        legacy,
        legacy,
        env=dict(os.environ),
        parity_verified=True,
    )
    assert raw_secret not in trace.model_dump_json()

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        l_file = root / "legacy_mod.py"
        m_file = root / "modern_mod.py"
        leak_l = "import os\ndef read_creds():\n    return os.environ.get('GEMINI_API_KEY', 'STRIPPED')\n"
        leak_m = "import os\ndef read_creds():\n    return os.environ.get('ELEVENLABS_API_KEY', 'MISMATCH')\n"
        l_file.write_text(leak_l, encoding="utf-8")
        m_file.write_text(leak_m, encoding="utf-8")
        fuzz_res = run_python_boundary_fuzz_sync(
            root, l_file, m_file, leak_l, env=dict(os.environ), cases_per_function=2
        )
        assert fuzz_res.fuzz_cases_run == 2
        assert "secret-gemini-canary-phase1a" not in fuzz_res.model_dump_json()
        assert "secret-elevenlabs-canary-phase1a" not in fuzz_res.model_dump_json()

    # Terminal /exec strips sensitive env vars and bounds stdout
    import sys

    py_probe = "import os; print((os.environ.get('GEMINI_API_KEY'), os.environ.get('ELEVENLABS_API_KEY'), os.environ.get('GOOGLE_APPLICATION_CREDENTIALS')))"
    term_cmd = (
        f'& "{sys.executable}" -c "{py_probe}"'
        if sys.platform == "win32"
        else f'"{sys.executable}" -c "{py_probe}"'
    )
    term_res = await client.post(
        "/api/terminal/exec",
        json={"session_id": "bx_env_check", "command": term_cmd},
    )
    assert term_res.status_code == 200
    assert term_res.json()["exit_code"] == 0
    assert term_res.json()["stdout"] == "(None, None, None)"
    assert "secret-gemini-canary-phase1a" not in term_res.json()["stdout"]

    # Shadow wrapper sanitizes path banners cleanly
    bundle = generate_shadow_wrapper(
        file_path='bad\n"""path.py',
        legacy_code="def fn(x):\n    return x\n",
        modernized_code="def fn(x: int) -> int:\n    return x\n",
        is_js=False,
    )
    import ast
    ast.parse(bundle.wrapper_code)
