import io
import zipfile
import httpx
import pytest

from app.main import app
from app.services.repo_scanner import MAX_ZIP_BYTES


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


def _make_zip_bytes(entries: dict[str, bytes | str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in entries.items():
            data = content.encode("utf-8") if isinstance(content, str) else content
            zf.writestr(name, data)
    return buf.getvalue()


async def test_upload_zip_scans_python_and_js_and_sorts_topologically(client):
    archive = _make_zip_bytes(
        {
            "app.py": (
                "from services import payroll\n"
                "def run():\n"
                "    try:\n"
                '        return "%s" % payroll.calc(100)\n'
                "    except:\n"
                "        return 'err'\n"
            ),
            "services/payroll.py": (
                "from utils import tax\n"
                "def calc(x, items=[]):\n"
                "    return tax.compute(x) + len(items)\n"
            ),
            "utils/tax.py": "def compute(v):\n    return int(v * 0.9)\n",
            "web/main.js": (
                'var helper = require("./helper");\n'
                "module.exports = { run: function () { return helper.ok(); } };\n"
            ),
            "web/helper.js": "function ok() { return true; }\nmodule.exports = { ok: ok };\n",
            "node_modules/ignored/bad.js": "var x = 1; eval('1+1');\n",
            "README.md": "# ignored\n",
        }
    )

    res = await client.post(
        "/api/modernize/upload-zip",
        files={"file": ("legacy_repo.zip", archive, "application/zip")},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["total_files"] == 5

    by_path = {f["relative_path"]: f for f in body["files"]}
    assert "node_modules/ignored/bad.js" not in by_path

    # Leaf-first topological ordering
    assert by_path["utils/tax.py"]["modernization_order"] < by_path["services/payroll.py"]["modernization_order"]
    assert by_path["services/payroll.py"]["modernization_order"] < by_path["app.py"]["modernization_order"]
    assert by_path["web/helper.js"]["modernization_order"] < by_path["web/main.js"]["modernization_order"]

    # Risk scores & findings
    assert by_path["utils/tax.py"]["risk_score"] == 0
    assert by_path["services/payroll.py"]["risk_score"] >= 1
    assert any("Mutable default" in f for f in by_path["services/payroll.py"]["risk_findings"])
    assert by_path["app.py"]["risk_score"] >= 2
    assert by_path["web/main.js"]["risk_score"] >= 2

    edge_pairs = {(e["source"], e["target"]) for e in body["dependency_edges"]}
    assert ("app.py", "services/payroll.py") in edge_pairs
    assert ("services/payroll.py", "utils/tax.py") in edge_pairs
    assert ("web/main.js", "web/helper.js") in edge_pairs


@pytest.mark.parametrize(
    "bad_member",
    [
        "../../escape.py",
        "subdir/../../../escape.py",
        "/etc/passwd.py",
        "\\Windows\\System32\\evil.py",
        "C:\\evil.py",
    ],
)
async def test_upload_zip_blocks_zip_slip_traversal(client, bad_member: str):
    archive = _make_zip_bytes({bad_member: "print('pwn')\n"})
    res = await client.post(
        "/api/modernize/upload-zip",
        files={"file": ("malicious.zip", archive, "application/zip")},
    )
    assert res.status_code == 400
    assert "zip-slip" in res.json()["detail"].lower()


async def test_upload_zip_blocks_symlinks_and_non_zip_and_oversized(client):
    # Symlink member
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        info = zipfile.ZipInfo("link.py")
        info.create_system = 3
        info.external_attr = 0o120777 << 16
        zf.writestr(info, "/etc/passwd")

    sym_res = await client.post(
        "/api/modernize/upload-zip",
        files={"file": ("sym.zip", buf.getvalue(), "application/zip")},
    )
    assert sym_res.status_code == 400
    assert "symbolic link" in sym_res.json()["detail"].lower()

    # Wrong extension
    txt_res = await client.post(
        "/api/modernize/upload-zip",
        files={"file": ("notes.txt", b"hello", "text/plain")},
    )
    assert txt_res.status_code == 400

    # Corrupt zip bytes
    bad_zip_res = await client.post(
        "/api/modernize/upload-zip",
        files={"file": ("broken.zip", b"not-a-zip", "application/zip")},
    )
    assert bad_zip_res.status_code == 400

    # Oversized (> 10 MB)
    oversized = b"0" * (MAX_ZIP_BYTES + 10)
    big_res = await client.post(
        "/api/modernize/upload-zip",
        files={"file": ("huge.zip", oversized, "application/zip")},
    )
    assert big_res.status_code == 413


async def test_upload_zip_handles_cyclic_imports_deterministically(client):
    archive = _make_zip_bytes(
        {
            "a.py": "import b\n",
            "b.py": "import a\n",
        }
    )
    res = await client.post(
        "/api/modernize/upload-zip",
        files={"file": ("cycle.zip", archive, "application/zip")},
    )
    assert res.status_code == 200
    orders = sorted(f["modernization_order"] for f in res.json()["files"])
    assert orders == [1, 2]


async def test_upload_zip_handles_non_utf8_and_skips_binary_files(client):
    archive = _make_zip_bytes(
        {
            "latin1_mod.py": b"# \xe9\xe0\xfc legacy comment\nprint('ok')\n",
            "binary_nul.py": b"\x00\x01\x02\x03",
            ".git/hooks/pre-commit.py": "print('ignored')\n",
        }
    )
    res = await client.post(
        "/api/modernize/upload-zip",
        files={"file": ("mixed_bytes.zip", archive, "application/zip")},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["total_files"] == 1
    assert body["files"][0]["relative_path"] == "latin1_mod.py"
    assert "print('ok')" in body["files"][0]["source_code"]


async def test_upload_zip_blocks_spoofed_header_zip_bomb(client, monkeypatch):
    from app.services import repo_scanner

    monkeypatch.setattr(repo_scanner, "MAX_UNCOMPRESSED_BYTES", 1024)
    archive = _make_zip_bytes({"bomb.py": "x = 1\n" * 800})  # 4800 bytes uncompressed

    orig_zipfile = repo_scanner.zipfile.ZipFile

    class SpoofedHeaderZipFile(orig_zipfile):
        def infolist(self):
            infos = super().infolist()
            spoofed = []
            for info in infos:
                clone = repo_scanner.zipfile.ZipInfo(info.filename)
                clone.compress_type = info.compress_type
                clone.compress_size = info.compress_size
                clone.header_offset = info.header_offset
                clone.external_attr = info.external_attr
                clone.CRC = info.CRC
                clone.file_size = 10  # Spoofed tiny header size
                spoofed.append(clone)
            return spoofed

        def open(self, name, mode="r", pwd=None, *, force_zip64=False):
            # Open real member by filename so decompression emits all 4800 bytes
            target_name = name.filename if isinstance(name, repo_scanner.zipfile.ZipInfo) else name
            return super().open(target_name, mode=mode, pwd=pwd, force_zip64=force_zip64)

    monkeypatch.setattr(repo_scanner.zipfile, "ZipFile", SpoofedHeaderZipFile)

    res = await client.post(
        "/api/modernize/upload-zip",
        files={"file": ("spoofed_bomb.zip", archive, "application/zip")},
    )
    assert res.status_code == 413
    assert "limit" in res.json()["detail"].lower()


async def test_upload_zip_enforces_aligned_file_and_char_limits(client, monkeypatch):
    from app.services import repo_scanner

    monkeypatch.setattr(repo_scanner, "MAX_REPO_FILES", 2)
    archive = _make_zip_bytes(
        {
            "a.py": "x = 1\n",
            "b.py": "x = 2\n",
            "c.py": "x = 3\n",
            "huge.py": "x = 1\n" * 10_000,  # 60,000 chars > 50,000 limit
        }
    )
    res = await client.post(
        "/api/modernize/upload-zip",
        files={"file": ("many.zip", archive, "application/zip")},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["total_files"] == 2
    assert body["truncated"] is True
    assert body["skipped_files"] == 2
    assert all(len(f["source_code"]) <= 50_000 for f in body["files"])
