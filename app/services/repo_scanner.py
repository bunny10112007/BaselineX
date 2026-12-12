import ast
import os
import posixpath
import re
import subprocess
import tempfile
import uuid
import zipfile
from collections import defaultdict, deque
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field

MAX_ZIP_BYTES = 10 * 1024 * 1024  # 10 MB compressed upload cap
MAX_UNCOMPRESSED_BYTES = 30 * 1024 * 1024  # Zip-bomb safeguard
MAX_REPO_FILES = 100
MAX_GITHUB_FILES = MAX_REPO_FILES
MAX_FILE_CHARS = 50_000
GITHUB_CLONE_TIMEOUT_SECONDS = 30.0
GITHUB_HTTPS_URL_RE = re.compile(
    r"^https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?$"
)
GIT_BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]{1,120}$")

SKIP_DIR_PARTS = {
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".git",
    "dist",
    "build",
    ".pytest_cache",
}

JS_IMPORT_FROM_RE = re.compile(
    r"""(?:import|export)\s+(?:[^'"]*?\s+from\s+)?['"]([^'"]+)['"]"""
)
JS_REQUIRE_RE = re.compile(r"""\brequire\s*\(\s*['"]([^'"]+)['"]\s*\)""")
JS_VAR_RE = re.compile(r"""\bvar\s+[A-Za-z_$]""")
JS_EVAL_RE = re.compile(r"""\beval\s*\(""")
JS_NEW_FUNCTION_RE = re.compile(r"""\bnew\s+Function\s*\(""")
JS_LOOSE_EQ_RE = re.compile(r"""(?<![=!<>])==(?!=)|(?<![!])!=(?!=)""")
JS_MODULE_EXPORTS_RE = re.compile(r"""\bmodule\.exports\b""")

JAVA_PACKAGE_RE = re.compile(r"^\s*package\s+([A-Za-z_][A-Za-z0-9_.]*)\s*;", re.MULTILINE)
JAVA_IMPORT_RE = re.compile(
    r"^\s*import\s+(?:static\s+)?([A-Za-z_][A-Za-z0-9_.]*(?:\.\*)?)\s*;",
    re.MULTILINE,
)
JAVA_TYPE_RE = re.compile(
    r"\b(?:public\s+)?(?:abstract\s+|final\s+|sealed\s+|static\s+)*"
    r"(?:class|record|interface|enum)\s+([A-Za-z_][A-Za-z0-9_]*)\b"
)
CS_NAMESPACE_RE = re.compile(r"^\s*namespace\s+([A-Za-z_][A-Za-z0-9_.]*)\b", re.MULTILINE)
CS_USING_RE = re.compile(
    r"^\s*(?:global\s+)?using\s+(?:static\s+)?([A-Za-z_][A-Za-z0-9_.]*)\s*;",
    re.MULTILINE,
)


class RepoScanError(Exception):
    """Typed archive validation error mapped to HTTP 400/413."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class RepoFileEntry(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    relative_path: str
    language: Literal["python", "javascript", "java", "csharp"]
    line_count: int = Field(ge=0)
    imports: list[str]
    dependencies: list[str]
    risk_score: int = Field(ge=0)
    risk_findings: list[str]
    modernization_order: int = Field(ge=1)
    source_code: str


class DependencyEdge(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    source: str
    target: str


class RepoScanResponse(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    repo_id: str
    total_files: int = Field(ge=0)
    files: list[RepoFileEntry]
    dependency_edges: list[DependencyEdge]
    truncated: bool = False
    skipped_files: int = Field(default=0, ge=0)


def _validate_zip_member_path(raw_name: str, extract_root: Path) -> Path:
    if not raw_name or "\x00" in raw_name:
        raise RepoScanError(400, "Invalid archive member name.")
    if raw_name.startswith(("/", "\\")):
        raise RepoScanError(400, f"Zip-slip blocked: absolute path '{raw_name}' is not allowed.")

    win_drive = PureWindowsPath(raw_name).drive
    if win_drive or (len(raw_name) >= 2 and raw_name[1] == ":"):
        raise RepoScanError(400, f"Zip-slip blocked: drive-qualified path '{raw_name}' is not allowed.")

    normalized = raw_name.replace("\\", "/")
    parts = PurePosixPath(normalized).parts
    if any(part == ".." for part in parts):
        raise RepoScanError(400, f"Zip-slip blocked: parent traversal in '{raw_name}'.")

    root_resolved = extract_root.resolve()
    dest = (root_resolved / normalized).resolve()
    if dest != root_resolved and root_resolved not in dest.parents:
        raise RepoScanError(400, f"Zip-slip blocked: '{raw_name}' escapes extraction root.")
    return dest


def _safe_extract_zip(zip_bytes: bytes, extract_root: Path) -> None:
    if len(zip_bytes) > MAX_ZIP_BYTES:
        raise RepoScanError(413, "Archive exceeds the 10 MB upload limit.")
    if not zip_bytes:
        raise RepoScanError(400, "Uploaded archive is empty.")

    tmp_zip = extract_root / "__upload__.zip"
    tmp_zip.write_bytes(zip_bytes)

    try:
        with zipfile.ZipFile(tmp_zip, "r") as zf:
            total_uncompressed = 0
            for info in zf.infolist():
                # Reject symlinks (POSIX mode 0o120000)
                if ((info.external_attr >> 16) & 0o170000) == 0o120000:
                    raise RepoScanError(
                        400, f"Zip-slip blocked: symbolic link '{info.filename}' is not allowed."
                    )

                dest = _validate_zip_member_path(info.filename, extract_root)
                if info.is_dir():
                    continue

                rel_parts = PurePosixPath(info.filename.replace("\\", "/")).parts
                if any(part in SKIP_DIR_PARTS for part in rel_parts):
                    continue
                if PurePosixPath(info.filename).suffix.lower() not in {
                    ".py",
                    ".js",
                    ".cjs",
                    ".java",
                    ".cs",
                }:
                    continue

                dest.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src, dest.open("wb") as dst:
                    while chunk := src.read(65536):
                        total_uncompressed += len(chunk)
                        if total_uncompressed > MAX_UNCOMPRESSED_BYTES:
                            raise RepoScanError(
                                413, "Uncompressed archive exceeds the 30 MB safety limit."
                            )
                        dst.write(chunk)
    except zipfile.BadZipFile as exc:
        raise RepoScanError(400, "Uploaded file is not a valid .zip archive.") from exc
    finally:
        if tmp_zip.exists():
            tmp_zip.unlink()


def _analyze_python_source(source: str) -> tuple[list[str], int, list[str]]:
    imports: list[str] = []
    findings: list[str] = []

    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return [], 1, [f"SyntaxError at line {exc.lineno or 1}: {exc.msg}"]

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            prefix = "." * node.level
            mod = f"{prefix}{node.module or ''}"
            if mod:
                imports.append(mod)
            for alias in node.names:
                if alias.name != "*":
                    if node.module:
                        imports.append(f"{prefix}{node.module}.{alias.name}")
                    else:
                        imports.append(f"{prefix}{alias.name}")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            all_defaults = list(node.args.defaults) + [
                d for d in node.args.kw_defaults if d is not None
            ]
            for default_node in all_defaults:
                if isinstance(default_node, (ast.List, ast.Dict, ast.Set)):
                    findings.append(
                        f"L{default_node.lineno}: Mutable default argument in '{node.name}()'"
                    )
        elif isinstance(node, ast.ExceptHandler) and node.type is None:
            findings.append(f"L{node.lineno}: Bare 'except:' clause")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in {"eval", "exec"}:
                findings.append(f"L{node.lineno}: Dynamic '{node.func.id}()' execution")
        elif (
            isinstance(node, ast.BinOp)
            and isinstance(node.op, ast.Mod)
            and isinstance(node.left, ast.Constant)
            and isinstance(node.left.value, str)
        ):
            findings.append(f"L{node.lineno}: Legacy '%' string formatting")

    # Preserve order while deduplicating imports
    dedup_imports = list(dict.fromkeys(imports))
    return dedup_imports, len(findings), findings


def _analyze_js_source(source: str) -> tuple[list[str], int, list[str]]:
    imports: list[str] = []
    for match in JS_IMPORT_FROM_RE.finditer(source):
        imports.append(match.group(1))
    for match in JS_REQUIRE_RE.finditer(source):
        imports.append(match.group(1))

    findings: list[str] = []
    for line_no, line in enumerate(source.splitlines(), start=1):
        stripped = line.strip()
        if stripped.startswith("//"):
            continue
        if JS_VAR_RE.search(line):
            findings.append(f"L{line_no}: Legacy 'var' declaration")
        if JS_EVAL_RE.search(line):
            findings.append(f"L{line_no}: Dynamic 'eval()' call")
        if JS_NEW_FUNCTION_RE.search(line):
            findings.append(f"L{line_no}: Dynamic 'new Function()' call")
        if JS_LOOSE_EQ_RE.search(line):
            findings.append(f"L{line_no}: Loose equality ('==' / '!=')")
        if JS_MODULE_EXPORTS_RE.search(line):
            findings.append(f"L{line_no}: CommonJS 'module.exports'")

    dedup_imports = list(dict.fromkeys(imports))
    return dedup_imports, len(findings), findings


def _analyze_java_source(source: str) -> tuple[list[str], int, list[str]]:
    imports = [m.group(1) for m in JAVA_IMPORT_RE.finditer(source)]
    findings: list[str] = []
    for line_no, line in enumerate(source.splitlines(), start=1):
        stripped = line.strip()
        if stripped.startswith("//"):
            continue
        if "SimpleDateFormat" in line or re.search(r"\bjava\.util\.Date\b|\bnew\s+Date\s*\(", line):
            findings.append(f"L{line_no}: Legacy java.util.Date / SimpleDateFormat usage")
        if re.search(r"\b(?:Vector|Hashtable)\b", line):
            findings.append(f"L{line_no}: Legacy Vector / Hashtable collection")
        if re.search(r"\bnew\s+Comparator\s*<", line):
            findings.append(f"L{line_no}: Verbose anonymous Comparator implementation")
        if "Runtime.getRuntime().exec" in line or re.search(r"\bnew\s+ProcessBuilder\s*\(", line):
            findings.append(f"L{line_no}: Dynamic OS process execution sink")
    return list(dict.fromkeys(imports)), len(findings), findings


def _analyze_csharp_source(source: str) -> tuple[list[str], int, list[str]]:
    imports = [m.group(1) for m in CS_USING_RE.finditer(source)]
    findings: list[str] = []
    for line_no, line in enumerate(source.splitlines(), start=1):
        stripped = line.strip()
        if stripped.startswith("//"):
            continue
        if re.search(r"\bnamespace\s+[A-Za-z_][A-Za-z0-9_.]*\s*(?:\{|$)", stripped) and not stripped.endswith(";"):
            findings.append(f"L{line_no}: Block-scoped .NET Framework namespace")
        if re.search(r"\b(?:ArrayList|Hashtable)\b", line):
            findings.append(f"L{line_no}: Non-generic ArrayList / Hashtable collection")
        if re.search(r"\b(?:WebClient|HttpWebRequest)\b", line):
            findings.append(f"L{line_no}: Legacy WebClient / HttpWebRequest usage")
        if ".Result" in line or ".Wait()" in line:
            findings.append(f"L{line_no}: Synchronous blocking .Result / .Wait() call")
        if re.search(r"\bProcess\.Start\s*\(|\bBinaryFormatter\b", line):
            findings.append(f"L{line_no}: High-risk .NET process or BinaryFormatter sink")
    return list(dict.fromkeys(imports)), len(findings), findings


def _resolve_python_import(importer_path: str, spec: str, known_files: set[str]) -> str | None:
    importer_dir = posixpath.dirname(importer_path)
    if spec.startswith("."):
        dots = len(spec) - len(spec.lstrip("."))
        remainder = spec[dots:].replace(".", "/")
        base_dir = importer_dir
        for _ in range(max(0, dots - 1)):
            base_dir = posixpath.dirname(base_dir)
        joined = posixpath.normpath(posixpath.join(base_dir, remainder)) if remainder else base_dir
        candidates = [f"{joined}.py", posixpath.join(joined, "__init__.py")]
    else:
        mod_path = spec.replace(".", "/")
        candidates = [
            f"{mod_path}.py",
            posixpath.join(mod_path, "__init__.py"),
        ]
        if importer_dir:
            rel_mod = posixpath.join(importer_dir, mod_path)
            candidates.extend([f"{rel_mod}.py", posixpath.join(rel_mod, "__init__.py")])

    for cand in candidates:
        cand_norm = cand.lstrip("./")
        if cand_norm in known_files and cand_norm != importer_path:
            return cand_norm
    return None


def _resolve_js_import(importer_path: str, spec: str, known_files: set[str]) -> str | None:
    if not spec.startswith("."):
        return None
    importer_dir = posixpath.dirname(importer_path)
    base = posixpath.normpath(posixpath.join(importer_dir, spec))
    candidates = [
        base,
        f"{base}.js",
        f"{base}.cjs",
        f"{base}.mjs",
        posixpath.join(base, "index.js"),
        posixpath.join(base, "index.cjs"),
    ]
    for cand in candidates:
        cand_norm = cand.lstrip("./")
        if cand_norm in known_files and cand_norm != importer_path:
            return cand_norm
    return None


def _resolve_java_import(
    importer_path: str,
    spec: str,
    known_files: set[str],
    java_fqcn_map: dict[str, list[str]],
    java_pkg_map: dict[str, list[str]],
) -> list[str]:
    if spec.startswith(("java.", "javax.", "sun.", "jdk.")):
        return []
    matches: list[str] = []
    if spec.endswith(".*"):
        pkg = spec[:-2]
        matches.extend(java_pkg_map.get(pkg, []))
    else:
        matches.extend(java_fqcn_map.get(spec, []))
        # Also resolve static member imports (`pkg.Class.method`) via parent FQCN
        if "." in spec and not matches:
            parent_fqcn = spec.rsplit(".", 1)[0]
            matches.extend(java_fqcn_map.get(parent_fqcn, []))
        suffix_cand = f"{spec.replace('.', '/')}.java"
        for known in known_files:
            if known == suffix_cand or known.endswith(f"/{suffix_cand}"):
                matches.append(known)
    return [m for m in dict.fromkeys(matches) if m != importer_path]


def _resolve_csharp_using(
    importer_path: str,
    spec: str,
    cs_ns_map: dict[str, list[str]],
) -> list[str]:
    if spec == "System" or spec.startswith(("System.", "Microsoft.", "Windows.")):
        return []
    matches = list(cs_ns_map.get(spec, []))
    if "." in spec and not matches:
        # Handle `using static Namespace.TypeName;`
        matches = list(cs_ns_map.get(spec.rsplit(".", 1)[0], []))
    return [m for m in dict.fromkeys(matches) if m != importer_path]


def _topological_modernization_order(
    rel_paths: list[str],
    deps_by_file: dict[str, list[str]],
    risk_by_file: dict[str, int],
) -> dict[str, int]:
    """Computes leaf-first modernization order (1 = leaf module with zero unresolved dependencies)."""
    in_degree: dict[str, int] = {p: len(deps_by_file.get(p, [])) for p in rel_paths}
    dependents: dict[str, list[str]] = defaultdict(list)
    for src, targets in deps_by_file.items():
        for tgt in targets:
            dependents[tgt].append(src)

    ready = sorted(
        [p for p in rel_paths if in_degree[p] == 0],
        key=lambda p: (-risk_by_file.get(p, 0), p),
    )
    queue: deque[str] = deque(ready)
    ordered: list[str] = []
    seen: set[str] = set()

    while len(ordered) < len(rel_paths):
        if not queue:
            # Break mutual-import cycles deterministically by fewest remaining dependencies
            remaining = [p for p in rel_paths if p not in seen]
            remaining.sort(key=lambda p: (in_degree[p], -risk_by_file.get(p, 0), p))
            queue.append(remaining[0])

        current = queue.popleft()
        if current in seen:
            continue
        seen.add(current)
        ordered.append(current)

        newly_ready: list[str] = []
        for dep_src in dependents.get(current, []):
            if dep_src in seen:
                continue
            in_degree[dep_src] = max(0, in_degree[dep_src] - 1)
            if in_degree[dep_src] == 0:
                newly_ready.append(dep_src)

        if newly_ready:
            newly_ready.sort(key=lambda p: (-risk_by_file.get(p, 0), p))
            queue.extend(newly_ready)

    return {path: idx for idx, path in enumerate(ordered, start=1)}


def _scan_directory_sync(
    extract_root: Path,
    *,
    max_files: int | None = MAX_REPO_FILES,
    max_file_chars: int = MAX_FILE_CHARS,
) -> RepoScanResponse:
    """Shared AST/JS dependency scanner, risk scorer, and topological sorter over a repo directory."""
    repo_id = uuid.uuid4().hex[:10]
    raw_records: list[dict[str, object]] = []
    truncated = False
    skipped_files = 0

    for path in sorted(extract_root.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        rel = path.relative_to(extract_root).as_posix()
        parts = PurePosixPath(rel).parts
        if any(part in SKIP_DIR_PARTS for part in parts):
            continue

        suffix = path.suffix.lower()
        if suffix == ".py":
            language: Literal["python", "javascript", "java", "csharp"] = "python"
        elif suffix in {".js", ".cjs"}:
            language = "javascript"
        elif suffix == ".java":
            language = "java"
        elif suffix == ".cs":
            language = "csharp"
        else:
            continue

        if max_files is not None and len(raw_records) >= max_files:
            truncated = True
            skipped_files += 1
            continue

        raw_bytes = path.read_bytes()
        if b"\x00" in raw_bytes:
            continue
        source = raw_bytes.decode("utf-8", errors="replace")
        if max_file_chars > 0 and len(source) > max_file_chars:
            truncated = True
            skipped_files += 1
            continue

        if not source.strip():
            continue
        line_count = len(source.splitlines())
        if language == "python":
            imports, risk_score, risk_findings = _analyze_python_source(source)
        elif language == "javascript":
            imports, risk_score, risk_findings = _analyze_js_source(source)
        elif language == "java":
            imports, risk_score, risk_findings = _analyze_java_source(source)
        else:
            imports, risk_score, risk_findings = _analyze_csharp_source(source)

        raw_records.append(
            {
                "relative_path": rel,
                "language": language,
                "line_count": line_count,
                "imports": imports,
                "risk_score": risk_score,
                "risk_findings": risk_findings,
                "source_code": source,
            }
        )

    known_files = {str(r["relative_path"]) for r in raw_records}
    java_fqcn_map: dict[str, list[str]] = defaultdict(list)
    java_pkg_map: dict[str, list[str]] = defaultdict(list)
    cs_ns_map: dict[str, list[str]] = defaultdict(list)

    for rec in raw_records:
        rel_path = str(rec["relative_path"])
        src = str(rec["source_code"])
        if rec["language"] == "java":
            pkg_match = JAVA_PACKAGE_RE.search(src)
            pkg = pkg_match.group(1) if pkg_match else ""
            if pkg:
                java_pkg_map[pkg].append(rel_path)
            type_names = JAVA_TYPE_RE.findall(src) or [PurePosixPath(rel_path).stem]
            for type_name in type_names:
                fqcn = f"{pkg}.{type_name}" if pkg else type_name
                java_fqcn_map[fqcn].append(rel_path)
        elif rec["language"] == "csharp":
            for ns_match in CS_NAMESPACE_RE.finditer(src):
                cs_ns_map[ns_match.group(1)].append(rel_path)

    deps_by_file: dict[str, list[str]] = {}
    risk_by_file: dict[str, int] = {}
    edges: list[DependencyEdge] = []
    seen_edges: set[tuple[str, str]] = set()

    for rec in raw_records:
        rel_path = str(rec["relative_path"])
        lang = rec["language"]
        risk_by_file[rel_path] = int(rec["risk_score"])  # type: ignore[arg-type]
        resolved_deps: list[str] = []

        for spec in rec["imports"]:  # type: ignore[attr-defined]
            spec_str = str(spec)
            if lang == "python":
                single = _resolve_python_import(rel_path, spec_str, known_files)
                targets = [single] if single else []
            elif lang == "javascript":
                single = _resolve_js_import(rel_path, spec_str, known_files)
                targets = [single] if single else []
            elif lang == "java":
                targets = _resolve_java_import(
                    rel_path, spec_str, known_files, java_fqcn_map, java_pkg_map
                )
            else:
                targets = _resolve_csharp_using(rel_path, spec_str, cs_ns_map)

            for target in targets:
                if target and target not in resolved_deps:
                    resolved_deps.append(target)
                    edge_key = (rel_path, target)
                    if edge_key not in seen_edges:
                        seen_edges.add(edge_key)
                        edges.append(DependencyEdge(source=rel_path, target=target))

        deps_by_file[rel_path] = resolved_deps

    order_map = _topological_modernization_order(
        [str(r["relative_path"]) for r in raw_records],
        deps_by_file,
        risk_by_file,
    )

    entries = [
        RepoFileEntry(
            relative_path=str(rec["relative_path"]),
            language=rec["language"],  # type: ignore[arg-type]
            line_count=int(rec["line_count"]),  # type: ignore[arg-type]
            imports=list(rec["imports"]),  # type: ignore[arg-type]
            dependencies=deps_by_file[str(rec["relative_path"])],
            risk_score=int(rec["risk_score"]),  # type: ignore[arg-type]
            risk_findings=list(rec["risk_findings"]),  # type: ignore[arg-type]
            modernization_order=order_map[str(rec["relative_path"])],
            source_code=str(rec["source_code"]),
        )
        for rec in raw_records
    ]
    entries.sort(key=lambda e: (e.modernization_order, e.relative_path))

    return RepoScanResponse(
        repo_id=repo_id,
        total_files=len(entries),
        files=entries,
        dependency_edges=edges,
        truncated=truncated,
        skipped_files=skipped_files,
    )


def scan_directory_sync(root_dir: Path, *, max_files: int | None = None) -> RepoScanResponse:
    """Scan a checked-out local repository directory and sort modules leaf-first."""
    return _scan_directory_sync(root_dir, max_files=max_files)


def scan_zip_archive_sync(zip_bytes: bytes) -> RepoScanResponse:
    """Extracts a .zip archive into an isolated TemporaryDirectory and maps dependencies & risk."""
    with tempfile.TemporaryDirectory(prefix="baselinex_repo_") as tmp_dir:
        extract_root = Path(tmp_dir)
        _safe_extract_zip(zip_bytes, extract_root)
        return _scan_directory_sync(
            extract_root,
            max_files=MAX_REPO_FILES,
            max_file_chars=MAX_FILE_CHARS,
        )


def validate_github_repo_url(repo_url: str) -> str:
    """Strictly allow only https://github.com/<owner>/<repo>[.git] URLs."""
    cleaned = repo_url.strip()
    if not cleaned or cleaned.startswith("-"):
        raise RepoScanError(400, "Invalid GitHub repository URL.")
    match = GITHUB_HTTPS_URL_RE.match(cleaned)
    if not match:
        raise RepoScanError(
            400,
            "Only public https://github.com/<owner>/<repo> URLs are supported.",
        )
    owner, repo = match.group(1), match.group(2)
    if owner.startswith("-") or repo.startswith("-") or owner in {".", ".."} or repo in {".", ".."}:
        raise RepoScanError(400, "Invalid GitHub owner or repository name.")
    return f"https://github.com/{owner}/{repo}.git"


def _validate_branch_name(branch: str | None) -> str | None:
    if branch is None:
        return None
    cleaned = branch.strip()
    if not cleaned:
        return None
    if cleaned.startswith("-") or ".." in cleaned or not GIT_BRANCH_RE.match(cleaned):
        raise RepoScanError(400, "Invalid Git branch name.")
    return cleaned


def scan_github_repo(repo_url: str, branch: str | None = None) -> RepoScanResponse:
    """Shallow-clone a public GitHub repository into TemporaryDirectory and scan dependencies."""
    canonical_url = validate_github_repo_url(repo_url)
    clean_branch = _validate_branch_name(branch)

    with tempfile.TemporaryDirectory(prefix="baselinex_gh_") as tmp_dir:
        clone_dir = Path(tmp_dir) / "repo"
        cmd = ["git", "clone", "--depth", "1", "--single-branch"]
        if clean_branch:
            cmd.extend(["--branch", clean_branch])
        cmd.extend(["--", canonical_url, str(clone_dir)])
        env = {
            **os.environ,
            "GIT_TERMINAL_PROMPT": "0",
            "GCM_INTERACTIVE": "never",
        }
        try:
            proc = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=GITHUB_CLONE_TIMEOUT_SECONDS,
                env=env,
                shell=False,
            )
        except FileNotFoundError as exc:
            raise RepoScanError(500, "git CLI is not installed on this server.") from exc
        except subprocess.TimeoutExpired as exc:
            raise RepoScanError(504, "GitHub repository clone timed out after 30s.") from exc

        if proc.returncode != 0:
            stderr = (proc.stderr or proc.stdout or "").strip()
            lowered = stderr.lower()
            if any(
                hint in lowered
                for hint in (
                    "not found",
                    "repository",
                    "could not read username",
                    "authentication failed",
                    "remote branch",
                    "did not match any",
                )
            ):
                raise RepoScanError(
                    404,
                    f"Public GitHub repository or branch was not found or is private: {canonical_url}",
                )
            raise RepoScanError(400, f"Failed to clone GitHub repository: {stderr[:220]}")

        return _scan_directory_sync(
            clone_dir,
            max_files=MAX_REPO_FILES,
            max_file_chars=MAX_FILE_CHARS,
        )
