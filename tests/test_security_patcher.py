import io
import json
import time
import zipfile

import httpx
import pytest

from app.cloud.gcp_sync import _get_audit_db_path, _sqlite_session
from app.core.tenant import TenantContext
from app.main import app
from app.services.security_patcher import (
    SecurityPatchError,
    parse_manifest_dependencies,
    patch_code_security_sinks,
    run_security_scan,
)


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


def test_parse_all_web_manifest_ecosystems_and_block_xxe():
    eco_npm, npm_deps = parse_manifest_dependencies(
        "package.json",
        json.dumps(
            {
                "dependencies": {"lodash": "^4.17.19"},
                "devDependencies": {"minimist": "1.2.5"},
            }
        ),
    )
    assert eco_npm == "npm"
    assert [(d.name, d.current_version) for d in npm_deps] == [
        ("lodash", "4.17.19"),
        ("minimist", "1.2.5"),
    ]

    eco_req, req_deps = parse_manifest_dependencies(
        "requirements.txt",
        "# pinned dependencies\nrequests==2.25.0\nPyYAML>=5.3,<6.0\n",
    )
    assert eco_req == "PyPI"
    assert [(d.name, d.current_version) for d in req_deps] == [
        ("requests", "2.25.0"),
        ("PyYAML", "5.3"),
    ]

    eco_toml, toml_deps = parse_manifest_dependencies(
        "pyproject.toml",
        '[project]\ndependencies = ["urllib3==1.26.4"]\n\n[tool.poetry.dependencies]\npython = "^3.12"\ndjango = "^4.2.10"\n',
    )
    assert eco_toml == "PyPI"
    assert [(d.name, d.current_version) for d in toml_deps] == [
        ("urllib3", "1.26.4"),
        ("django", "4.2.10"),
    ]

    eco_php, php_deps = parse_manifest_dependencies(
        "composer.json",
        json.dumps(
            {
                "require": {
                    "php": "^8.2",
                    "guzzlehttp/guzzle": "^7.4.0",
                }
            }
        ),
    )
    assert eco_php == "Packagist"
    assert [(d.name, d.current_version) for d in php_deps] == [
        ("guzzlehttp/guzzle", "7.4.0")
    ]

    eco_mvn, mvn_deps = parse_manifest_dependencies(
        "pom.xml",
        "<project><properties><log4j.version>2.14.1</log4j.version></properties>"
        "<dependencies><dependency><groupId>org.apache.logging.log4j</groupId>"
        "<artifactId>log4j-core</artifactId><version>${log4j.version}</version>"
        "</dependency></dependencies></project>",
    )
    assert eco_mvn == "Maven"
    assert [(d.name, d.current_version) for d in mvn_deps] == [
        ("org.apache.logging.log4j:log4j-core", "2.14.1")
    ]

    with pytest.raises(SecurityPatchError) as xxe_exc:
        parse_manifest_dependencies(
            "pom.xml",
            '<!DOCTYPE foo [<!ENTITY bar "baz">]><project/>',
        )
    assert xxe_exc.value.status_code == 400


async def test_osv_mock_batch_query_and_sqlite_cache_ttl(monkeypatch):
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "false")
    monkeypatch.setenv("BASELINEX_OSV_CACHE_TTL_SECONDS", "3600")

    http_calls: list[tuple[str, str]] = []

    def _mock_osv(request: httpx.Request) -> httpx.Response:
        http_calls.append((request.method, request.url.path))
        if request.url.path == "/v1/querybatch":
            return httpx.Response(
                200,
                json={
                    "results": [
                        {"vulns": [{"id": "GHSA-35jh-r3h4-6jhm", "modified": "2024-01-01T00:00:00Z"}]}
                    ]
                },
            )
        if request.url.path == "/v1/vulns/GHSA-35jh-r3h4-6jhm":
            return httpx.Response(
                200,
                json={
                    "id": "GHSA-35jh-r3h4-6jhm",
                    "aliases": ["CVE-2021-23337"],
                    "summary": "Command Injection in lodash",
                    "database_specific": {"severity": "HIGH"},
                    "affected": [
                        {
                            "package": {"ecosystem": "npm", "name": "lodash"},
                            "ranges": [
                                {
                                    "type": "SEMVER",
                                    "events": [{"introduced": "0"}, {"fixed": "4.17.21"}],
                                }
                            ],
                        }
                    ],
                },
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(_mock_osv)
    pkg_json = json.dumps({"dependencies": {"lodash": "^4.17.19"}}, indent=2) + "\n"

    # First scan hits live OSV API (querybatch + vuln detail) and populates SQLite cache
    scan_1 = await run_security_scan(
        [("package.json", pkg_json)],
        tenant=TenantContext(org_id="org_sec", workspace_id="ws_1"),
        transport=transport,
    )
    assert len(http_calls) == 2
    assert scan_1.cache_hits == 0
    assert scan_1.vulnerabilities_count == 1
    assert scan_1.manifest_results[0].vulnerabilities[0].source == "osv_live"
    assert scan_1.manifest_results[0].vulnerabilities[0].fixed_version == "4.17.21"
    assert '"lodash": "^4.17.21"' in scan_1.manifest_results[0].patched_content

    # Second scan hits SQLite cache with zero outbound HTTP calls
    scan_2 = await run_security_scan(
        [("package.json", pkg_json)],
        tenant=TenantContext(org_id="org_sec", workspace_id="ws_2"),
        transport=transport,
    )
    assert len(http_calls) == 2
    assert scan_2.cache_hits == 1
    assert scan_2.manifest_results[0].vulnerabilities[0].source == "sqlite_cache"
    assert scan_2.manifest_results[0].vulnerabilities[0].cache_hit is True

    # Expire cache timestamp manually and verify live API re-queries cleanly
    with _sqlite_session(_get_audit_db_path()) as conn:
        with conn:
            conn.execute(
                "UPDATE security_advisory_cache SET fetched_at_epoch = ?",
                (time.time() - 7200,),
            )

    scan_3 = await run_security_scan(
        [("package.json", pkg_json)],
        tenant=TenantContext(org_id="org_sec", workspace_id="ws_1"),
        transport=transport,
    )
    assert len(http_calls) == 4
    assert scan_3.cache_hits == 0


async def test_offline_samples_scan_across_all_ecosystems(client, monkeypatch):
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")

    for eco in ("npm", "PyPI", "Packagist", "Maven"):
        sample_res = await client.get("/api/security/sample", params={"ecosystem": eco})
        assert sample_res.status_code == 200
        sample = sample_res.json()

        scan_res = await client.post(
            "/api/security/scan",
            json={"filename": sample["filename"], "content": sample["content"]},
        )
        assert scan_res.status_code == 200
        payload = scan_res.json()
        assert payload["offline_fallback"] is True
        assert payload["vulnerabilities_count"] >= 2
        assert payload["manifest_results"][0]["patched_count"] >= 2
        assert payload["combined_diff"].strip() != ""


async def test_zip_security_scan_and_path_traversal_guard(client, monkeypatch):
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("requirements.txt", "PyYAML==5.3.1\n")
        zf.writestr(
            "routes/api.py",
            "import yaml\n\ndef load_cfg(raw):\n    return yaml.load(raw, Loader=yaml.Loader)\n",
        )

    res = await client.post(
        "/api/security/scan",
        files={"file": ("web_repo.zip", buf.getvalue(), "application/zip")},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["scanned_files"] == 2
    assert body["vulnerabilities_count"] >= 1
    assert body["code_sinks_count"] == 1
    assert "PyYAML==5.4.0" in body["combined_diff"]
    assert "yaml.safe_load" in body["combined_diff"]

    bad_buf = io.BytesIO()
    with zipfile.ZipFile(bad_buf, "w", compression=zipfile.ZIP_DEFLATED) as bad_zf:
        bad_zf.writestr("../../etc/passwd.py", "print(1)\n")
    bad_res = await client.post(
        "/api/security/scan",
        files={"file": ("evil.zip", bad_buf.getvalue(), "application/zip")},
    )
    assert bad_res.status_code == 400


def test_code_level_sink_patching_across_python_js_ts_and_php():
    py_patched = patch_code_security_sinks(
        "app.py",
        (
            "import subprocess, yaml\n"
            'API_TOKEN = "ghp_1234567890abcdefghij123456"\n'
            "def handle(cursor, user_id, cmd, raw, expr):\n"
            '    cursor.execute(f"SELECT * FROM users WHERE id = {user_id}")\n'
            "    subprocess.run(cmd, shell=True)\n"
            "    cfg = yaml.load(raw, Loader=yaml.Loader)\n"
            "    return eval(expr), cfg\n"
        ),
    )
    assert "ghp_1234567890abcdefghij123456" not in py_patched.patched_content
    assert "yaml.safe_load(raw)" in py_patched.patched_content
    assert "ast.literal_eval(expr)" in py_patched.patched_content
    assert "shell=False" in py_patched.patched_content
    assert "cursor.execute(\"SELECT * FROM users WHERE id = ?\", (user_id,))" in py_patched.patched_content
    assert len(py_patched.findings) >= 4

    js_patched = patch_code_security_sinks(
        "handler.ts",
        (
            "function deepMerge(target: any, src: any) {\n"
            "  for (const k of Object.keys(src)) {\n"
            "    target[k] = src[k];\n"
            "  }\n"
            "}\n"
            "el.innerHTML = userHtml;\n"
            "db.query(`SELECT * FROM orders WHERE id = ${orderId}`);\n"
            'exec("ls " + dirName);\n'
            "const parsed = eval(rawJson);\n"
        ),
    )
    assert '.innerHTML' not in js_patched.patched_content
    assert ".textContent = userHtml;" in js_patched.patched_content
    assert 'db.query("SELECT * FROM orders WHERE id = $1", [orderId]);' in js_patched.patched_content
    assert 'execFile("ls", [dirName]);' in js_patched.patched_content
    assert "JSON.parse(rawJson)" in js_patched.patched_content
    assert '"__proto__"' in js_patched.patched_content
    assert len(js_patched.findings) >= 5

    php_patched = patch_code_security_sinks(
        "index.php",
        (
            "<?php\n"
            "echo $_GET['name'];\n"
            '$pdo->query("SELECT * FROM users WHERE id = " . $_GET[\'id\']);\n'
            'shell_exec("ls " . $dir);\n'
            "$obj = unserialize($payload);\n"
        ),
    )
    assert "htmlspecialchars(" in php_patched.patched_content
    assert "$pdo->prepare(" in php_patched.patched_content
    assert "escapeshellarg(" in php_patched.patched_content
    assert "json_decode(" in php_patched.patched_content
    assert len(php_patched.findings) == 4


async def test_auto_patch_endpoint_verifies_parity_and_enforces_auth_tenant_and_quota(
    client, monkeypatch
):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")
    monkeypatch.setenv("BASELINEX_API_KEYS", "sec-test-key")

    # Missing API key rejected cleanly with HTTP 401
    unauth = await client.post(
        "/api/security/scan",
        json={"filename": "requirements.txt", "content": "PyYAML==5.3.1\n"},
    )
    assert unauth.status_code == 401

    headers = {
        "X-API-Key": "sec-test-key",
        "X-BaseLineX-Org-Id": "org_sec",
        "X-BaseLineX-Workspace-Id": "ws_auto",
    }

    py_sample = (
        "import yaml\n\n"
        "def load_cfg(raw):\n"
        "    return yaml.load(raw, Loader=yaml.Loader)\n\n"
        'if __name__ == "__main__":\n'
        '    print("CFG|" + str(load_cfg("a: 1")["a"]))\n'
    )
    patch_res = await client.post(
        "/api/security/auto-patch",
        headers=headers,
        json={
            "files": [
                {"filename": "requirements.txt", "content": "PyYAML==5.3.1\n"},
                {"filename": "pyproject.toml", "content": '[project]\ndependencies = ["requests==2.25.0"]\n'},
                {"filename": "service.py", "content": py_sample},
            ],
            "verify_parity": True,
        },
    )
    assert patch_res.status_code == 200
    body = patch_res.json()
    assert body["org_id"] == "org_sec"
    assert body["workspace_id"] == "ws_auto"
    assert body["patched_dependencies_count"] == 2
    assert body["code_fixes_count"] == 1
    assert body["verified_code_files"] == 1
    assert body["failed_code_files"] == 0
    assert "PyYAML==5.4.0" in body["patched_files"]["requirements.txt"]
    assert "requests>=2.32.2" in body["patched_files"]["pyproject.toml"]
    assert "yaml.safe_load(raw)" in body["patched_files"]["service.py"]
    assert body["code_results"][0]["parity_verified"] is True

    # Usage recorded under tenant scope only
    usage_res = await client.get("/api/usage", headers=headers)
    assert usage_res.status_code == 200
    assert usage_res.json()["verified_modules"] == 1

    # Quota limit enforced cleanly with HTTP 429
    monkeypatch.setenv("BASELINEX_MONTHLY_MODULE_QUOTA", "1")
    quota_res = await client.post(
        "/api/security/auto-patch",
        headers=headers,
        json={"filename": "requirements.txt", "content": "PyYAML==5.3.1\n"},
    )
    assert quota_res.status_code == 429
