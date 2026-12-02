import subprocess
from pathlib import Path
import httpx
import pytest

from app.main import app
from app.services import repo_scanner
from app.services.quality_metrics import compute_quality_scorecard


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


@pytest.mark.parametrize(
    "bad_url",
    [
        "file:///etc/passwd",
        "ssh://git@github.com/acme/repo.git",
        "http://github.com/acme/repo",
        "https://gitlab.com/acme/repo",
        "--upload-pack=evil",
        "-oProxyCommand=evil",
        "https://github.com/acme/repo/tree/main",
        "https://user:pass@github.com/acme/repo",
        "https://github.com/-bad/repo",
        "https://github.com/acme/repo?tab=readme",
    ],
)
async def test_import_github_rejects_invalid_and_flag_injection_urls(client, bad_url):
    resp = await client.post("/api/modernize/import-github", json={"repo_url": bad_url})
    assert resp.status_code == 400


async def test_import_github_clones_and_scans_repo_topologically(client, monkeypatch):
    captured_cmd: list[str] = []
    captured_env: dict[str, str] = {}

    def _mock_git_clone(cmd, **kwargs):
        captured_cmd.extend(cmd)
        captured_env.update(kwargs.get("env") or {})
        clone_dir = Path(cmd[-1])
        (clone_dir / "utils").mkdir(parents=True, exist_ok=True)
        (clone_dir / "utils" / "math_helpers.py").write_text(
            "def add(a, b):\n    return a + b\n",
            encoding="utf-8",
        )
        (clone_dir / "app.py").write_text(
            "from utils.math_helpers import add\nprint('%s' % add(1, 2))\n",
            encoding="utf-8",
        )
        # Ignored directories / binary skips
        (clone_dir / "node_modules").mkdir(parents=True, exist_ok=True)
        (clone_dir / "node_modules" / "ignored.js").write_text("var x = 1;\n", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(repo_scanner.subprocess, "run", _mock_git_clone)

    resp = await client.post(
        "/api/modernize/import-github",
        json={"repo_url": "https://github.com/acme/legacy-app", "branch": "main"},
    )
    assert resp.status_code == 200

    assert captured_cmd[:5] == ["git", "clone", "--depth", "1", "--single-branch"]
    assert "--branch" in captured_cmd and "main" in captured_cmd
    sep_idx = captured_cmd.index("--")
    assert captured_cmd[sep_idx + 1] == "https://github.com/acme/legacy-app.git"
    assert captured_env.get("GIT_TERMINAL_PROMPT") == "0"

    data = resp.json()
    assert data["total_files"] == 2
    paths = [f["relative_path"] for f in data["files"]]
    assert paths == ["utils/math_helpers.py", "app.py"]
    assert data["files"][0]["modernization_order"] == 1
    assert data["files"][1]["modernization_order"] == 2
    assert data["dependency_edges"] == [
        {"source": "app.py", "target": "utils/math_helpers.py"}
    ]


async def test_import_github_maps_missing_repo_404_and_timeout_504(client, monkeypatch):
    def _mock_404(cmd, **_kwargs):
        return subprocess.CompletedProcess(
            cmd, 128, stdout="", stderr="fatal: repository 'https://github.com/acme/missing.git/' not found"
        )

    monkeypatch.setattr(repo_scanner.subprocess, "run", _mock_404)
    resp_404 = await client.post(
        "/api/modernize/import-github",
        json={"repo_url": "https://github.com/acme/missing"},
    )
    assert resp_404.status_code == 404

    def _mock_timeout(cmd, **_kwargs):
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=30.0)

    monkeypatch.setattr(repo_scanner.subprocess, "run", _mock_timeout)
    resp_504 = await client.post(
        "/api/modernize/import-github",
        json={"repo_url": "https://github.com/acme/huge"},
    )
    assert resp_504.status_code == 504


def test_quality_scorecard_python_complexity_and_type_coverage():
    legacy_py = (
        "def process(items, flag):\n"
        "    total = 0\n"
        "    if flag:\n"
        "        for x in items:\n"
        "            if x > 0 and x < 10:\n"
        "                total += x\n"
        "    return total\n"
    )
    modern_py = (
        "def process(items: list[int], flag: bool) -> int:\n"
        "    if not flag:\n"
        "        return 0\n"
        "    return sum(items)\n"
    )

    score = compute_quality_scorecard(legacy_py, modern_py, is_js=False)
    assert score.before_complexity == 5
    assert score.after_complexity == 2
    assert score.complexity_delta_pct == -60.0
    assert score.before_type_coverage_pct == 0.0
    assert score.after_type_coverage_pct == 100.0
    assert 0.0 <= score.before_maintainability <= 100.0
    assert score.after_maintainability > score.before_maintainability


def test_quality_scorecard_js_ts_complexity_and_type_coverage():
    legacy_js = (
        "function calc(items, applyDiscount) {\n"
        "  if (applyDiscount && items.length > 0) {\n"
        "    var total = 0;\n"
        "    for (var i = 0; i < items.length; i++) {\n"
        "      total += items[i] ? items[i] : 0;\n"
        "    }\n"
        "    return total;\n"
        "  }\n"
        "  return 0;\n"
        "}\n"
    )
    modern_ts = (
        "export function calc(items: number[], applyDiscount: boolean): number {\n"
        "  if (!applyDiscount) return 0;\n"
        "  return items.length;\n"
        "}\n"
        "export function formatLabel(raw?: string): string {\n"
        "  return raw ?? 'none';\n"
        "}\n"
    )

    score = compute_quality_scorecard(legacy_js, modern_ts, is_js=True)
    assert score.before_complexity == 5
    assert score.after_complexity == 2
    assert score.complexity_delta_pct == -60.0
    assert score.before_type_coverage_pct == 0.0
    assert score.after_type_coverage_pct == 100.0
    assert score.after_maintainability > score.before_maintainability


def test_quality_scorecard_js_ts_handles_regex_literals_grouped_exprs_and_expression_arrows():
    legacy_js = (
        "function sanitize(raw) {\n"
        "  var pattern = /['\"]|https?:\\/\\//g;\n"
        "  var total = (1 + 2) * 3;\n"
        "  if (pattern.test(raw)) {\n"
        "    return raw.replace(pattern, '') + total;\n"
        "  }\n"
        "  return raw;\n"
        "}\n"
    )
    modern_ts = (
        "const mapper: (n: number) => number = (n: number): number => n * 2;\n"
        "export const add = (a: number, b: number): number => a + b;\n"
        "export function sanitize(raw: string): string {\n"
        "  const pattern: RegExp = /['\"]|https?:\\/\\//g;\n"
        "  const total: number = (1 + 2) * 3;\n"
        "  return pattern.test(raw) ? `${raw.replace(pattern, '')}${total}` : raw;\n"
        "}\n"
    )
    score = compute_quality_scorecard(legacy_js, modern_ts, is_js=True)
    # Only `if` in legacy_js (not `https?` ternary inside regex literal) -> complexity = 2
    assert score.before_complexity == 2
    # In modern_ts: only 1 `?` ternary (not `https?` inside regex) -> complexity = 2
    assert score.after_complexity == 2
    # All params & return annotations on mapper, add, and sanitize are typed (total = (1+2)*3 ignored)
    assert score.after_type_coverage_pct == 100.0
    assert score.before_type_coverage_pct == 0.0


async def test_api_modernize_run_populates_quality_scorecard(client, monkeypatch):
    monkeypatch.setenv("BASELINEX_OFFLINE_MODE", "true")
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)

    resp = await client.post(
        "/api/modernize/run",
        json={
            "file_path": "scorecard_check.py",
            "legacy_code": "def f(x):\n    if x > 0:\n        return x\n    return 0\nprint(f(3))\n",
            "target_runtime": "Python 3.12",
        },
    )
    assert resp.status_code == 200
    card = resp.json()["quality_scorecard"]
    assert card is not None
    assert set(card.keys()) == {
        "before_complexity",
        "after_complexity",
        "complexity_delta_pct",
        "before_type_coverage_pct",
        "after_type_coverage_pct",
        "before_maintainability",
        "after_maintainability",
    }
    assert card["before_complexity"] == 2
