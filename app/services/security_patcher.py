"""Automated security advisory scanner and patch generator for web ecosystems."""

from __future__ import annotations

import asyncio
import difflib
import inspect
import json
import os
import re
import time
import tomllib
import uuid
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from collections.abc import Awaitable, Callable
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from app.services.security_gate import prepare_deployable_code
from app.cloud.gcp_sync import _get_audit_db_path, _sqlite_session
from app.core.tenant import (
    DEFAULT_ACTOR,
    DEFAULT_ORG_ID,
    DEFAULT_WORKSPACE_ID,
    TenantContext,
)
from app.services.llm_provider import LlmRuntimeConfig, call_openai_compatible_chat_sync, resolve_llm_config
from app.services.repo_scanner import MAX_FILE_CHARS, MAX_REPO_FILES, MAX_UNCOMPRESSED_BYTES, MAX_ZIP_BYTES, SKIP_DIR_PARTS
from app.services.security_gate import (
    redact_secrets,
    scrub_text_of_secrets,
    truncate_output,
)
from app.services.usage_meter import enforce_monthly_module_quota, record_usage_event

OSV_API_BASE = "https://api.osv.dev"
OSV_TIMEOUT_SECONDS = 15.0
DEFAULT_OSV_CACHE_TTL_SECONDS = 3600
OSV_CACHE_TTL_ENV_VAR = "BASELINEX_OSV_CACHE_TTL_SECONDS"
MAX_SECURITY_FILES = 50

Ecosystem = Literal["npm", "PyPI", "Packagist", "Maven"]
SeverityLevel = Literal["CRITICAL", "HIGH", "MODERATE", "LOW"]

SUPPORTED_MANIFEST_NAMES: dict[str, Ecosystem] = {
    "package.json": "npm",
    "requirements.txt": "PyPI",
    "pyproject.toml": "PyPI",
    "composer.json": "Packagist",
    "pom.xml": "Maven",
}
SUPPORTED_CODE_EXTENSIONS = frozenset({".py", ".js", ".ts", ".php"})

_SEMVER_PREFIX_RE = re.compile(r"^([~^>=<]*\s*)")
_PINNED_VERSION_RE = re.compile(r"[0-9]+(?:\.[0-9A-Za-z-]+)*")
_REQ_LINE_RE = re.compile(
    r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]+\])?\s*(===|==|~=|>=|<=|>|<)\s*([^;\s#,]+)(.*)$"
)
_PYPROJECT_DEP_STR_RE = re.compile(
    r"""(["'])([A-Za-z0-9][A-Za-z0-9._-]*(?:\[[^\]]+\])?\s*(?:===|==|~=|>=|<=|>|<)\s*[^;"'\r\n]+)((?:;[^"'\r\n]*)?)\1"""
)
_POETRY_DEP_RE = re.compile(
    r"""^(\s*)([A-Za-z0-9][A-Za-z0-9._-]*)\s*=\s*(["'])(\^|~|>=|==|<=|>|<)?([0-9][^"'\r\n]*)\3(.*)$"""
)
_TOML_VERSION_EXTRACT_RE = re.compile(
    r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]+\])?\s*(?:===|==|~=|>=|<=|>|<)\s*([^;\s,]+)"
)
_XML_PROP_RE = re.compile(r"^\$\{([A-Za-z0-9_.-]+)\}$")

_SAMPLE_MANIFESTS: dict[str, tuple[str, str]] = {
    "npm": (
        "package.json",
        json.dumps(
            {
                "name": "baselinex-web-portal",
                "version": "1.0.0",
                "dependencies": {
                    "lodash": "^4.17.19",
                    "express": "^4.17.1",
                    "axios": "^0.21.1",
                },
            },
            indent=2,
        )
        + "\n",
    ),
    "PyPI": (
        "requirements.txt",
        (
            "PyYAML==5.3.1\n"
            "requests==2.25.0\n"
            "urllib3==1.26.4\n"
            "Django==4.2.10\n"
        ),
    ),
    "Packagist": (
        "composer.json",
        json.dumps(
            {
                "name": "acme/php-portal",
                "require": {
                    "php": "^8.2",
                    "guzzlehttp/guzzle": "^7.4.0",
                    "symfony/http-kernel": "^6.4.0",
                },
            },
            indent=2,
        )
        + "\n",
    ),
    "Maven": (
        "pom.xml",
        """<project xmlns="http://maven.apache.org/POM/4.0.0">
  <modelVersion>4.0.0</modelVersion>
  <groupId>com.acme</groupId>
  <artifactId>legacy-gateway</artifactId>
  <version>1.0.0</version>
  <dependencies>
    <dependency>
      <groupId>org.apache.logging.log4j</groupId>
      <artifactId>log4j-core</artifactId>
      <version>2.14.1</version>
    </dependency>
    <dependency>
      <groupId>com.fasterxml.jackson.core</groupId>
      <artifactId>jackson-databind</artifactId>
      <version>2.13.4</version>
    </dependency>
  </dependencies>
</project>
""",
    ),
}

_OFFLINE_CVE_CATALOG: dict[tuple[Ecosystem, str], list[dict[str, Any]]] = {
    ("npm", "lodash"): [
        {
            "id": "CVE-2021-23337",
            "aliases": ["GHSA-35jh-r3h4-6jhm"],
            "severity": "HIGH",
            "fixed_version": "4.17.21",
            "summary": "Command injection vulnerability in lodash template via variable option.",
        }
    ],
    ("npm", "minimist"): [
        {
            "id": "CVE-2021-44906",
            "aliases": ["GHSA-xvch-5gv4-984h"],
            "severity": "CRITICAL",
            "fixed_version": "1.2.6",
            "summary": "Prototype pollution vulnerability in minimist argument parsing.",
        }
    ],
    ("npm", "axios"): [
        {
            "id": "CVE-2023-45857",
            "aliases": ["GHSA-wf5p-g6vw-rhxx"],
            "severity": "HIGH",
            "fixed_version": "1.6.0",
            "summary": "Cross-site request forgery token exposure in axios headers.",
        }
    ],
    ("npm", "express"): [
        {
            "id": "CVE-2024-29041",
            "aliases": ["GHSA-rv95-896h-c2vc"],
            "severity": "MODERATE",
            "fixed_version": "4.19.2",
            "summary": "Open redirect vulnerability via malformed URLs in express response redirect.",
        }
    ],
    ("PyPI", "pyyaml"): [
        {
            "id": "CVE-2020-14343",
            "aliases": ["GHSA-8q59-q68h-6hv4"],
            "severity": "CRITICAL",
            "fixed_version": "5.4.0",
            "summary": "Arbitrary code execution in PyYAML full_load/load untrusted YAML parsing.",
        }
    ],
    ("PyPI", "requests"): [
        {
            "id": "CVE-2024-35195",
            "aliases": ["GHSA-9wx4-h78v-vm56"],
            "severity": "MODERATE",
            "fixed_version": "2.32.2",
            "summary": "Session verify=False setting reused across subsequent HTTPS requests.",
        }
    ],
    ("PyPI", "urllib3"): [
        {
            "id": "CVE-2024-37891",
            "aliases": ["GHSA-34jh-p97f-mpxf"],
            "severity": "MODERATE",
            "fixed_version": "2.2.2",
            "summary": "Proxy-Authorization header not stripped cleanly on cross-origin redirect.",
        }
    ],
    ("PyPI", "django"): [
        {
            "id": "CVE-2024-39614",
            "aliases": ["GHSA-p64x-8rxx-g246"],
            "severity": "HIGH",
            "fixed_version": "4.2.14",
            "summary": "Denial of service in Django get_supported_language_variant().",
        }
    ],
    ("Packagist", "guzzlehttp/guzzle"): [
        {
            "id": "CVE-2022-31042",
            "aliases": ["GHSA-f232-jwff-6835"],
            "severity": "CRITICAL",
            "fixed_version": "7.8.0",
            "summary": "Authorization and Cookie headers forwarded across host redirects.",
        }
    ],
    ("Packagist", "symfony/http-kernel"): [
        {
            "id": "CVE-2024-50342",
            "aliases": ["GHSA-cg23-hhp7-g67c"],
            "severity": "HIGH",
            "fixed_version": "6.4.8",
            "summary": "Improper input handling in Symfony HttpKernel Request path.",
        }
    ],
    ("Packagist", "laravel/framework"): [
        {
            "id": "CVE-2024-52301",
            "aliases": ["GHSA-3p32-j457-pg5x"],
            "severity": "HIGH",
            "fixed_version": "10.48.22",
            "summary": "Environment manipulation via query strings under register_argc_argv.",
        }
    ],
    ("Maven", "org.apache.logging.log4j:log4j-core"): [
        {
            "id": "CVE-2021-44228",
            "aliases": ["GHSA-jfh8-c2jp-5v3q"],
            "severity": "CRITICAL",
            "fixed_version": "2.17.1",
            "summary": "Remote code execution via JNDI lookup injection (Log4Shell).",
        }
    ],
    ("Maven", "com.fasterxml.jackson.core:jackson-databind"): [
        {
            "id": "CVE-2022-42003",
            "aliases": ["GHSA-jjjh-jjxp-wpff"],
            "severity": "HIGH",
            "fixed_version": "2.15.2",
            "summary": "Resource exhaustion and unsafe nested value deserialization.",
        }
    ],
    ("Maven", "org.springframework:spring-webmvc"): [
        {
            "id": "CVE-2024-38816",
            "aliases": ["GHSA-cx7f-g6mp-7hqm"],
            "severity": "HIGH",
            "fixed_version": "6.1.14",
            "summary": "Path traversal vulnerability in static resource serving.",
        }
    ],
}


class SecurityPatchError(Exception):
    """Typed security scanner or patcher error mapped cleanly to HTTP responses."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class ParsedDependency(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    ecosystem: Ecosystem
    name: str
    current_version: str
    version_spec: str
    manifest_path: str
    line: int = Field(ge=1)
    group_id: str = ""
    artifact_id: str = ""


class AdvisoryVulnerability(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    advisory_id: str
    aliases: list[str] = Field(default_factory=list)
    ecosystem: Ecosystem
    package_name: str
    current_version: str
    fixed_version: str | None = None
    severity: SeverityLevel
    summary: str
    cache_hit: bool = False
    source: Literal["osv_live", "sqlite_cache", "offline_catalog"] = "osv_live"


class ManifestPatchResult(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    manifest_path: str
    ecosystem: Ecosystem
    dependencies_scanned: int = Field(ge=0)
    vulnerabilities: list[AdvisoryVulnerability] = Field(default_factory=list)
    severity_counts: dict[str, int] = Field(default_factory=dict)
    original_content: str
    patched_content: str
    unified_diff: str
    patched_count: int = Field(ge=0)


class CodeSinkFix(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    file_path: str
    rule_id: str
    attack_class: str
    severity: SeverityLevel
    line: int = Field(ge=1)
    description: str


class CodePatchResult(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    file_path: str
    language: str
    findings: list[CodeSinkFix] = Field(default_factory=list)
    original_content: str
    patched_content: str
    unified_diff: str
    parity_verified: bool | None = None
    parity_status: str = "not_run"
    run_id: str | None = None


class SecurityScanResponse(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    org_id: str = DEFAULT_ORG_ID
    workspace_id: str = DEFAULT_WORKSPACE_ID
    actor: str = DEFAULT_ACTOR
    scanned_files: int = Field(ge=0)
    dependencies_count: int = Field(ge=0)
    vulnerabilities_count: int = Field(ge=0)
    code_sinks_count: int = Field(default=0, ge=0)
    severity_counts: dict[str, int] = Field(default_factory=dict)
    cache_hits: int = Field(default=0, ge=0)
    offline_fallback: bool = False
    manifest_results: list[ManifestPatchResult] = Field(default_factory=list)
    code_results: list[CodePatchResult] = Field(default_factory=list)
    combined_diff: str = ""


class SecurityAutoPatchResponse(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    org_id: str = DEFAULT_ORG_ID
    workspace_id: str = DEFAULT_WORKSPACE_ID
    actor: str = DEFAULT_ACTOR
    scanned_files: int = Field(ge=0)
    dependencies_count: int = Field(ge=0)
    vulnerabilities_count: int = Field(ge=0)
    patched_dependencies_count: int = Field(ge=0)
    code_fixes_count: int = Field(ge=0)
    verified_code_files: int = Field(default=0, ge=0)
    failed_code_files: int = Field(default=0, ge=0)
    severity_counts: dict[str, int] = Field(default_factory=dict)
    cache_hits: int = Field(default=0, ge=0)
    offline_fallback: bool = False
    manifest_results: list[ManifestPatchResult] = Field(default_factory=list)
    code_results: list[CodePatchResult] = Field(default_factory=list)
    patched_files: dict[str, str] = Field(default_factory=dict)
    combined_diff: str = ""


AdvisoryFetcher = Callable[
    [list[ParsedDependency]],
    Awaitable[list[list[dict[str, Any]]]] | list[list[dict[str, Any]]],
]


def _is_offline_mode() -> bool:
    return os.getenv("BASELINEX_OFFLINE_MODE", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def get_osv_cache_ttl_seconds() -> int:
    raw = os.getenv(OSV_CACHE_TTL_ENV_VAR, "").strip()
    if not raw:
        return DEFAULT_OSV_CACHE_TTL_SECONDS
    try:
        val = int(raw)
        return max(0, val)
    except ValueError:
        return DEFAULT_OSV_CACHE_TTL_SECONDS


def get_sample_manifest(ecosystem: str = "npm") -> dict[str, str]:
    key = ecosystem.strip()
    if key not in _SAMPLE_MANIFESTS:
        raise SecurityPatchError(
            400,
            f"Unsupported manifest sample ecosystem '{ecosystem}'. Choose from npm, PyPI, Packagist, Maven.",
        )
    filename, content = _SAMPLE_MANIFESTS[key]
    return {"ecosystem": key, "filename": filename, "content": content}


def validate_safe_security_path(raw_path: str) -> str:
    cleaned = raw_path.strip().replace("\\", "/")
    if not cleaned or "\x00" in cleaned or len(cleaned) > 400:
        raise SecurityPatchError(400, f"Invalid security scan path: {raw_path!r}")
    if cleaned.startswith("/"):
        raise SecurityPatchError(400, f"Scan path must be relative: {raw_path!r}")
    win_drive = PureWindowsPath(cleaned).drive
    if win_drive or (len(cleaned) >= 2 and cleaned[1] == ":"):
        raise SecurityPatchError(400, f"Scan path cannot contain a drive prefix: {raw_path!r}")
    parts = PurePosixPath(cleaned).parts
    if not parts or any(part == ".." for part in parts):
        raise SecurityPatchError(400, f"Scan path cannot contain '..': {raw_path!r}")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned or "manifest"


def _normalize_pkg_name(ecosystem: Ecosystem, name: str) -> str:
    cleaned = name.strip().lower()
    if ecosystem == "PyPI":
        return re.sub(r"[-_.]+", "-", cleaned)
    return cleaned


def _parse_version_tuple(raw: str) -> tuple[tuple[int, ...], str]:
    cleaned = raw.strip().lstrip("vV")
    base = re.split(r"[+\s]", cleaned, maxsplit=1)[0]
    parts: list[int] = []
    for seg in re.split(r"[.-]", base):
        m = re.match(r"^(\d+)", seg)
        if m:
            parts.append(int(m.group(1)))
        elif parts:
            break
    return (tuple(parts) if parts else (0,)), base


def _version_lt(a: str, b: str) -> bool:
    ta, _ = _parse_version_tuple(a)
    tb, _ = _parse_version_tuple(b)
    max_len = max(len(ta), len(tb))
    pa = ta + (0,) * (max_len - len(ta))
    pb = tb + (0,) * (max_len - len(tb))
    return pa < pb


def _version_ge(a: str, b: str) -> bool:
    return not _version_lt(a, b)


def _extract_pin_version(spec: str) -> str | None:
    stripped = spec.strip()
    if not stripped or stripped in {"*", "latest"} or stripped.startswith("http"):
        return None
    m = _PINNED_VERSION_RE.search(stripped)
    return m.group(0) if m else None


def _preserve_semver_spec(old_spec: str, fixed_version: str) -> str:
    trimmed = old_spec.strip()
    if trimmed.startswith("^"):
        return f"^{fixed_version}"
    if trimmed.startswith("~"):
        return f"~{fixed_version}"
    if trimmed.startswith(">="):
        return f">={fixed_version}"
    return fixed_version


def parse_manifest_dependencies(filename: str, content: str) -> tuple[Ecosystem, list[ParsedDependency]]:
    """Parse npm, PyPI, Packagist, or Maven manifests into structured ParsedDependency entries."""
    norm_path = validate_safe_security_path(filename)
    basename = PurePosixPath(norm_path).name.lower()
    if basename not in SUPPORTED_MANIFEST_NAMES:
        raise SecurityPatchError(
            400,
            f"Unsupported manifest '{filename}'. Expected one of: {', '.join(sorted(SUPPORTED_MANIFEST_NAMES))}.",
        )
    ecosystem = SUPPORTED_MANIFEST_NAMES[basename]
    lines = content.splitlines()

    if basename == "package.json":
        try:
            data = json.loads(content)
        except json.JSONDecodeError as exc:
            raise SecurityPatchError(400, f"Invalid JSON in '{norm_path}': {exc.msg}") from exc
        if not isinstance(data, dict):
            raise SecurityPatchError(400, f"'{norm_path}' must contain a JSON object.")

        deps: list[ParsedDependency] = []
        for section in ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies"):
            sec_obj = data.get(section)
            if not isinstance(sec_obj, dict):
                continue
            for pkg, raw_spec in sec_obj.items():
                if not isinstance(pkg, str) or not isinstance(raw_spec, str):
                    continue
                ver = _extract_pin_version(raw_spec)
                if not ver:
                    continue
                line_no = _find_line_number(lines, f'"{pkg}"')
                deps.append(
                    ParsedDependency(
                        ecosystem="npm",
                        name=pkg,
                        current_version=ver,
                        version_spec=raw_spec,
                        manifest_path=norm_path,
                        line=line_no,
                    )
                )
        return ecosystem, deps

    if basename == "requirements.txt":
        deps = []
        for idx, line in enumerate(lines, start=1):
            clean_line = line.strip()
            if not clean_line or clean_line.startswith(("#", "-r", "--", "-e", "git+")):
                continue
            m = _REQ_LINE_RE.match(clean_line)
            if not m:
                continue
            pkg, op, ver_raw, _rest = m.groups()
            ver = _extract_pin_version(ver_raw.split(",", 1)[0])
            if not ver:
                continue
            deps.append(
                ParsedDependency(
                    ecosystem="PyPI",
                    name=pkg,
                    current_version=ver,
                    version_spec=f"{op}{ver_raw}",
                    manifest_path=norm_path,
                    line=idx,
                )
            )
        return ecosystem, deps

    if basename == "pyproject.toml":
        try:
            toml_data = tomllib.loads(content)
        except tomllib.TOMLDecodeError as exc:
            raise SecurityPatchError(400, f"Invalid TOML in '{norm_path}': {exc}") from exc
        deps = []
        project_obj = toml_data.get("project")
        if isinstance(project_obj, dict):
            raw_list = list(project_obj.get("dependencies") or [])
            opt = project_obj.get("optional-dependencies")
            if isinstance(opt, dict):
                for vals in opt.values():
                    if isinstance(vals, list):
                        raw_list.extend(vals)
            for item in raw_list:
                if not isinstance(item, str):
                    continue
                m = _TOML_VERSION_EXTRACT_RE.match(item)
                if not m:
                    continue
                pkg, ver_raw = m.group(1), m.group(2)
                ver = _extract_pin_version(ver_raw)
                if ver:
                    deps.append(
                        ParsedDependency(
                            ecosystem="PyPI",
                            name=pkg,
                            current_version=ver,
                            version_spec=item,
                            manifest_path=norm_path,
                            line=_find_line_number(lines, pkg),
                        )
                    )
        poetry_deps = toml_data.get("tool", {}).get("poetry", {}).get("dependencies")
        if isinstance(poetry_deps, dict):
            for pkg, spec_val in poetry_deps.items():
                if not isinstance(pkg, str) or pkg.lower() == "python":
                    continue
                spec_str = spec_val if isinstance(spec_val, str) else (
                    str(spec_val.get("version", "")) if isinstance(spec_val, dict) else ""
                )
                ver = _extract_pin_version(spec_str)
                if ver:
                    deps.append(
                        ParsedDependency(
                            ecosystem="PyPI",
                            name=pkg,
                            current_version=ver,
                            version_spec=spec_str,
                            manifest_path=norm_path,
                            line=_find_line_number(lines, pkg),
                        )
                    )
        return ecosystem, deps

    if basename == "composer.json":
        try:
            data = json.loads(content)
        except json.JSONDecodeError as exc:
            raise SecurityPatchError(400, f"Invalid JSON in '{norm_path}': {exc.msg}") from exc
        if not isinstance(data, dict):
            raise SecurityPatchError(400, f"'{norm_path}' must contain a JSON object.")
        deps = []
        for section in ("require", "require-dev"):
            sec_obj = data.get(section)
            if not isinstance(sec_obj, dict):
                continue
            for pkg, raw_spec in sec_obj.items():
                if not isinstance(pkg, str) or not isinstance(raw_spec, str):
                    continue
                if pkg == "php" or pkg.startswith(("ext-", "lib-")) or "/" not in pkg:
                    continue
                ver = _extract_pin_version(raw_spec)
                if not ver:
                    continue
                deps.append(
                    ParsedDependency(
                        ecosystem="Packagist",
                        name=pkg,
                        current_version=ver,
                        version_spec=raw_spec,
                        manifest_path=norm_path,
                        line=_find_line_number(lines, f'"{pkg}"'),
                    )
                )
        return ecosystem, deps

    # pom.xml (Maven) with explicit XXE DTD prohibition
    if re.search(r"<!(?:DOCTYPE|ENTITY)\b", content, re.IGNORECASE):
        raise SecurityPatchError(400, f"XML DOCTYPE/ENTITY declarations are rejected in '{norm_path}'.")
    try:
        root = ET.fromstring(content)
    except ET.ParseError as exc:
        raise SecurityPatchError(400, f"Invalid XML in '{norm_path}': {exc}") from exc

    props: dict[str, str] = {}
    for elem in root.iter():
        if _local_xml_tag(elem.tag) == "properties":
            for child in elem:
                if child.text and child.text.strip():
                    props[_local_xml_tag(child.tag)] = child.text.strip()

    deps = []
    for elem in root.iter():
        if _local_xml_tag(elem.tag) != "dependency":
            continue
        group_id = ""
        artifact_id = ""
        version_raw = ""
        for child in elem:
            tag = _local_xml_tag(child.tag)
            text = (child.text or "").strip()
            if tag == "groupId":
                group_id = text
            elif tag == "artifactId":
                artifact_id = text
            elif tag == "version":
                version_raw = text
        if not group_id or not artifact_id or not version_raw:
            continue
        prop_match = _XML_PROP_RE.match(version_raw)
        resolved_ver = props.get(prop_match.group(1), "") if prop_match else version_raw
        ver = _extract_pin_version(resolved_ver)
        if not ver:
            continue
        coord = f"{group_id}:{artifact_id}"
        deps.append(
            ParsedDependency(
                ecosystem="Maven",
                name=coord,
                current_version=ver,
                version_spec=resolved_ver,
                manifest_path=norm_path,
                line=_find_line_number(lines, artifact_id),
                group_id=group_id,
                artifact_id=artifact_id,
            )
        )
    return ecosystem, deps


def _local_xml_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _find_line_number(lines: list[str], needle: str) -> int:
    low_needle = needle.lower()
    for idx, line in enumerate(lines, start=1):
        if low_needle in line.lower():
            return idx
    return 1


def _normalize_severity(vuln: dict[str, Any]) -> SeverityLevel:
    raw_sev = vuln.get("severity")
    if isinstance(raw_sev, str) and raw_sev.strip().upper() in {"CRITICAL", "HIGH", "MODERATE", "LOW"}:
        return raw_sev.strip().upper()  # type: ignore[return-value]

    db_spec = vuln.get("database_specific")
    if isinstance(db_spec, dict):
        sev_label = str(db_spec.get("severity") or "").strip().upper()
        if sev_label == "MEDIUM":
            return "MODERATE"
        if sev_label in {"CRITICAL", "HIGH", "MODERATE", "LOW"}:
            return sev_label  # type: ignore[return-value]

    if isinstance(raw_sev, list):
        for entry in raw_sev:
            if not isinstance(entry, dict):
                continue
            score_raw = str(entry.get("score") or "").strip()
            if score_raw.replace(".", "", 1).isdigit():
                score = float(score_raw)
                return _cvss_to_severity(score)
    return "HIGH"


def _cvss_to_severity(score: float) -> SeverityLevel:
    if score >= 9.0:
        return "CRITICAL"
    if score >= 7.0:
        return "HIGH"
    if score >= 4.0:
        return "MODERATE"
    return "LOW"


def _extract_fixed_version_from_osv(vuln: dict[str, Any], dep: ParsedDependency) -> str | None:
    if isinstance(vuln.get("fixed_version"), str) and vuln["fixed_version"].strip():
        candidate = vuln["fixed_version"].strip()
        return candidate if _version_lt(dep.current_version, candidate) else None

    target_norm = _normalize_pkg_name(dep.ecosystem, dep.name)
    fixed_candidates: list[str] = []
    for affected in vuln.get("affected") or []:
        if not isinstance(affected, dict):
            continue
        pkg_obj = affected.get("package")
        if isinstance(pkg_obj, dict) and pkg_obj.get("name"):
            aff_eco = str(pkg_obj.get("ecosystem") or dep.ecosystem)
            aff_name = _normalize_pkg_name(
                dep.ecosystem, str(pkg_obj.get("name"))
            )
            if aff_eco.lower() != dep.ecosystem.lower() or aff_name != target_norm:
                continue
        for rng in affected.get("ranges") or []:
            if not isinstance(rng, dict):
                continue
            for ev in rng.get("events") or []:
                if not isinstance(ev, dict):
                    continue
                fixed = ev.get("fixed")
                if isinstance(fixed, str) and fixed.strip():
                    fixed_clean = fixed.strip()
                    if _version_lt(dep.current_version, fixed_clean):
                        fixed_candidates.append(fixed_clean)

    if not fixed_candidates:
        return None
    fixed_candidates.sort(key=lambda v: _parse_version_tuple(v)[0])
    return fixed_candidates[0]


def _normalize_osv_vuln(
    raw_vuln: dict[str, Any],
    dep: ParsedDependency,
    *,
    cache_hit: bool,
    source: Literal["osv_live", "sqlite_cache", "offline_catalog"],
) -> AdvisoryVulnerability:
    aliases = [str(a) for a in (raw_vuln.get("aliases") or []) if a]
    adv_id = str(raw_vuln.get("id") or "OSV-UNKNOWN")
    fixed_ver = _extract_fixed_version_from_osv(raw_vuln, dep)
    severity = _normalize_severity(raw_vuln)
    summary = str(raw_vuln.get("summary") or raw_vuln.get("details") or f"Advisory {adv_id} affecting {dep.name}@{dep.current_version}").strip()
    return AdvisoryVulnerability(
        advisory_id=adv_id,
        aliases=aliases,
        ecosystem=dep.ecosystem,
        package_name=dep.name,
        current_version=dep.current_version,
        fixed_version=fixed_ver,
        severity=severity,
        summary=summary[:400],
        cache_hit=cache_hit,
        source=source,
    )


def _read_cached_advisories(dep: ParsedDependency, ttl_seconds: int) -> list[dict[str, Any]] | None:
    if ttl_seconds <= 0:
        return None
    norm_name = _normalize_pkg_name(dep.ecosystem, dep.name)
    now_epoch = time.time()
    with _sqlite_session(_get_audit_db_path()) as conn:
        row = conn.execute(
            """
            SELECT advisories_json, fetched_at_epoch
            FROM security_advisory_cache
            WHERE ecosystem = ? AND package_name = ? AND package_version = ?
            """,
            (dep.ecosystem, norm_name, dep.current_version),
        ).fetchone()
    if row is None:
        return None
    fetched_at = float(row["fetched_at_epoch"])
    if (now_epoch - fetched_at) > ttl_seconds:
        return None
    try:
        parsed = json.loads(str(row["advisories_json"]))
        return parsed if isinstance(parsed, list) else None
    except ValueError:
        return None


def _write_cached_advisories(dep: ParsedDependency, raw_vulns: list[dict[str, Any]]) -> None:
    norm_name = _normalize_pkg_name(dep.ecosystem, dep.name)
    now_epoch = time.time()
    payload_json = json.dumps(raw_vulns)
    with _sqlite_session(_get_audit_db_path()) as conn:
        with conn:
            conn.execute(
                """
                INSERT INTO security_advisory_cache (
                    ecosystem, package_name, package_version, advisories_json, fetched_at_epoch
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(ecosystem, package_name, package_version) DO UPDATE SET
                    advisories_json = excluded.advisories_json,
                    fetched_at_epoch = excluded.fetched_at_epoch
                """,
                (dep.ecosystem, norm_name, dep.current_version, payload_json, now_epoch),
            )


def _query_offline_catalog(dep: ParsedDependency) -> list[dict[str, Any]]:
    norm_name = _normalize_pkg_name(dep.ecosystem, dep.name)
    entries = _OFFLINE_CVE_CATALOG.get((dep.ecosystem, norm_name), [])
    matched: list[dict[str, Any]] = []
    for entry in entries:
        fixed_ver = str(entry["fixed_version"])
        if _version_lt(dep.current_version, fixed_ver):
            matched.append(dict(entry))
    return matched


async def _fetch_osv_batch_live(
    deps: list[ParsedDependency],
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[list[dict[str, Any]]]:
    if not deps:
        return []
    queries = [
        {
            "package": {"ecosystem": d.ecosystem, "name": d.name},
            "version": d.current_version,
        }
        for d in deps
    ]
    async with httpx.AsyncClient(
        base_url=OSV_API_BASE,
        timeout=OSV_TIMEOUT_SECONDS,
        transport=transport,
    ) as client:
        resp = await client.post("/v1/querybatch", json={"queries": queries})
        if resp.status_code >= 400:
            raise SecurityPatchError(
                502,
                f"OSV.dev querybatch API returned HTTP {resp.status_code}.",
            )
        data = resp.json()
        results = data.get("results") if isinstance(data, dict) else None
        if not isinstance(results, list):
            raise SecurityPatchError(502, "Unexpected OSV.dev querybatch response format.")

        details_cache: dict[str, dict[str, Any]] = {}
        hydrated: list[list[dict[str, Any]]] = []
        for entry in results:
            vulns = entry.get("vulns") if isinstance(entry, dict) else None
            if not isinstance(vulns, list):
                hydrated.append([])
                continue
            item_list: list[dict[str, Any]] = []
            for v in vulns:
                if not isinstance(v, dict):
                    continue
                if "affected" in v or "fixed_version" in v:
                    item_list.append(v)
                    continue
                vid = str(v.get("id") or "").strip()
                if not vid:
                    continue
                if vid not in details_cache:
                    det_resp = await client.get(f"/v1/vulns/{vid}")
                    if det_resp.status_code == 200 and isinstance(det_resp.json(), dict):
                        details_cache[vid] = det_resp.json()
                    else:
                        details_cache[vid] = v
                item_list.append(details_cache[vid])
            hydrated.append(item_list)
        return hydrated


async def query_advisories_for_dependencies(
    deps: list[ParsedDependency],
    *,
    use_cache: bool = True,
    transport: httpx.AsyncBaseTransport | None = None,
    advisory_fetcher: AdvisoryFetcher | None = None,
) -> tuple[dict[tuple[str, str, str], list[AdvisoryVulnerability]], int, bool]:
    """Resolve advisories across SQLite cache, live OSV.dev batch API, or offline catalog."""
    if not deps:
        return {}, 0, False

    ttl_seconds = get_osv_cache_ttl_seconds() if use_cache else 0
    offline_active = _is_offline_mode() and transport is None and advisory_fetcher is None

    resolved_map: dict[tuple[str, str, str], list[AdvisoryVulnerability]] = {}
    uncached_deps: list[ParsedDependency] = []
    cache_hits = 0

    for dep in deps:
        key = (dep.ecosystem, _normalize_pkg_name(dep.ecosystem, dep.name), dep.current_version)
        if key in resolved_map:
            continue
        if use_cache and ttl_seconds > 0:
            cached = await asyncio.to_thread(_read_cached_advisories, dep, ttl_seconds)
            if cached is not None:
                cache_hits += 1
                resolved_map[key] = [
                    _normalize_osv_vuln(v, dep, cache_hit=True, source="sqlite_cache")
                    for v in cached
                ]
                continue
        uncached_deps.append(dep)

    if not uncached_deps:
        return resolved_map, cache_hits, offline_active

    if offline_active:
        for dep in uncached_deps:
            key = (dep.ecosystem, _normalize_pkg_name(dep.ecosystem, dep.name), dep.current_version)
            raw_list = _query_offline_catalog(dep)
            resolved_map[key] = [
                _normalize_osv_vuln(v, dep, cache_hit=False, source="offline_catalog")
                for v in raw_list
            ]
        return resolved_map, cache_hits, True

    used_offline_fallback = False
    if advisory_fetcher is not None:
        raw_res = advisory_fetcher(uncached_deps)
        if inspect.isawaitable(raw_res):
            batch_lists = await raw_res
        else:
            batch_lists = raw_res
    else:
        try:
            batch_lists = await _fetch_osv_batch_live(uncached_deps, transport=transport)
        except httpx.HTTPError:
            used_offline_fallback = True
            batch_lists = [_query_offline_catalog(d) for d in uncached_deps]

    source_kind: Literal["osv_live", "offline_catalog"] = (
        "offline_catalog" if used_offline_fallback else "osv_live"
    )
    for dep, raw_vulns in zip(uncached_deps, batch_lists):
        key = (dep.ecosystem, _normalize_pkg_name(dep.ecosystem, dep.name), dep.current_version)
        vulns_clean = [dict(v) for v in raw_vulns if isinstance(v, dict)]
        resolved_map[key] = [
            _normalize_osv_vuln(v, dep, cache_hit=False, source=source_kind)
            for v in vulns_clean
        ]
        if use_cache and ttl_seconds > 0 and not used_offline_fallback:
            await asyncio.to_thread(_write_cached_advisories, dep, vulns_clean)

    return resolved_map, cache_hits, used_offline_fallback


def _compute_target_bumps(
    deps: list[ParsedDependency],
    vulnerabilities: list[AdvisoryVulnerability],
) -> dict[str, str]:
    """Compute highest required minimal safe fixed_version per normalized package name."""
    bumps: dict[str, str] = {}
    for vuln in vulnerabilities:
        if not vuln.fixed_version:
            continue
        norm_pkg = _normalize_pkg_name(vuln.ecosystem, vuln.package_name)
        existing = bumps.get(norm_pkg)
        if existing is None or _version_lt(existing, vuln.fixed_version):
            bumps[norm_pkg] = vuln.fixed_version
    return bumps


def patch_manifest_content(
    manifest_path: str,
    ecosystem: Ecosystem,
    original_content: str,
    deps: list[ParsedDependency],
    vulnerabilities: list[AdvisoryVulnerability],
) -> tuple[str, str, int]:
    """Apply minimal version bumps to manifest content and return (patched, unified_diff, patched_count)."""
    target_bumps = _compute_target_bumps(deps, vulnerabilities)
    if not target_bumps:
        return original_content, "", 0

    basename = PurePosixPath(manifest_path).name.lower()
    patched_content = original_content
    patched_names: set[str] = set()

    if basename in {"package.json", "composer.json"}:
        data = json.loads(original_content)
        sections = (
            ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies")
            if basename == "package.json"
            else ("require", "require-dev")
        )
        for sec in sections:
            sec_obj = data.get(sec)
            if not isinstance(sec_obj, dict):
                continue
            for pkg, raw_spec in list(sec_obj.items()):
                norm_pkg = _normalize_pkg_name(ecosystem, str(pkg))
                if norm_pkg in target_bumps and isinstance(raw_spec, str):
                    fixed = target_bumps[norm_pkg]
                    new_spec = _preserve_semver_spec(raw_spec, fixed)
                    if new_spec != raw_spec:
                        sec_obj[pkg] = new_spec
                        patched_names.add(norm_pkg)
        patched_content = json.dumps(data, indent=2) + "\n"

    elif basename == "requirements.txt":
        new_lines: list[str] = []
        for line in original_content.splitlines(keepends=True):
            line_ending = "\r\n" if line.endswith("\r\n") else ("\n" if line.endswith("\n") else "")
            raw_no_nl = line[:-len(line_ending)] if line_ending else line
            m = _REQ_LINE_RE.match(raw_no_nl.strip())
            if m:
                pkg, _op, _ver, rest = m.groups()
                norm_pkg = _normalize_pkg_name("PyPI", pkg)
                if norm_pkg in target_bumps:
                    fixed = target_bumps[norm_pkg]
                    rebuilt = f"{pkg}=={fixed}{rest}"
                    if rebuilt != raw_no_nl.strip():
                        patched_names.add(norm_pkg)
                    new_lines.append(rebuilt + line_ending)
                    continue
            new_lines.append(line)
        patched_content = "".join(new_lines)

    elif basename == "pyproject.toml":
        def _sub_pep508(match: re.Match[str]) -> str:
            quote, body, marker = match.groups()
            m_pkg = _TOML_VERSION_EXTRACT_RE.match(body)
            if not m_pkg:
                return match.group(0)
            pkg = m_pkg.group(1)
            norm_pkg = _normalize_pkg_name("PyPI", pkg)
            if norm_pkg in target_bumps:
                patched_names.add(norm_pkg)
                return f"{quote}{pkg}>={target_bumps[norm_pkg]}{marker}{quote}"
            return match.group(0)

        out = _PYPROJECT_DEP_STR_RE.sub(_sub_pep508, original_content)
        out_lines: list[str] = []
        for line in out.splitlines(keepends=True):
            line_ending = "\r\n" if line.endswith("\r\n") else ("\n" if line.endswith("\n") else "")
            body = line[:-len(line_ending)] if line_ending else line
            mp = _POETRY_DEP_RE.match(body)
            if mp:
                indent, pkg, q, prefix, _ver, tail = mp.groups()
                norm_pkg = _normalize_pkg_name("PyPI", pkg)
                if norm_pkg in target_bumps and pkg.lower() != "python":
                    patched_names.add(norm_pkg)
                    new_prefix = prefix or "^"
                    out_lines.append(f"{indent}{pkg} = {q}{new_prefix}{target_bumps[norm_pkg]}{q}{tail}{line_ending}")
                    continue
            out_lines.append(line)
        patched_content = "".join(out_lines)

    elif basename == "pom.xml":
        out = original_content
        for dep in deps:
            norm_pkg = _normalize_pkg_name("Maven", dep.name)
            if norm_pkg not in target_bumps or not dep.group_id or not dep.artifact_id:
                continue
            fixed = target_bumps[norm_pkg]
            block_re = re.compile(
                rf"(<dependency>\s*.*?<groupId>\s*{re.escape(dep.group_id)}\s*</groupId>\s*"
                rf"<artifactId>\s*{re.escape(dep.artifact_id)}\s*</artifactId>\s*"
                rf"<version>\s*)([^<]+?)(\s*</version>)",
                re.DOTALL,
            )
            new_out, count = block_re.subn(rf"\g<1>{fixed}\g<3>", out)
            if count > 0 and new_out != out:
                out = new_out
                patched_names.add(norm_pkg)
        patched_content = out

    diff = "".join(
        difflib.unified_diff(
            original_content.splitlines(keepends=True),
            patched_content.splitlines(keepends=True),
            fromfile=f"a/{manifest_path}",
            tofile=f"b/{manifest_path}",
        )
    )
    return patched_content, diff, len(patched_names)


def _patch_python_sinks(file_path: str, content: str) -> tuple[str, list[CodeSinkFix]]:
    lines = content.splitlines(keepends=True)
    fixes: list[CodeSinkFix] = []
    out_lines: list[str] = []
    needs_shlex = False
    needs_ast = False
    has_shlex = bool(re.search(r"^\s*import\s+shlex\b", content, re.MULTILINE))
    has_ast = bool(re.search(r"^\s*import\s+ast\b", content, re.MULTILINE))

    for line_no, raw_line in enumerate(lines, start=1):
        ending = "\r\n" if raw_line.endswith("\r\n") else ("\n" if raw_line.endswith("\n") else "")
        line = raw_line[:-len(ending)] if ending else raw_line
        stripped = line.strip()
        if stripped.startswith("#"):
            out_lines.append(raw_line)
            continue
        indent = line[: len(line) - len(line.lstrip())]
        updated = line

        # 1. Unsafe yaml.load -> yaml.safe_load
        m_yaml = re.search(r"\byaml\.load\s*\(\s*([^,)]+?)(?:,\s*Loader\s*=[^)]+)?\s*\)", updated)
        if m_yaml:
            arg = m_yaml.group(1).strip()
            updated = updated[: m_yaml.start()] + f"yaml.safe_load({arg})" + updated[m_yaml.end() :]
            fixes.append(
                CodeSinkFix(
                    file_path=file_path,
                    rule_id="py-unsafe-yaml-load",
                    attack_class="unsafe_deserialization",
                    severity="HIGH",
                    line=line_no,
                    description="Replaced unsafe yaml.load() with yaml.safe_load().",
                )
            )

        # 2. Unsafe eval() -> ast.literal_eval()
        m_eval = re.search(r"(?<!literal_)\beval\s*\(([^)\n]+)\)", updated)
        if m_eval:
            arg = m_eval.group(1).strip()
            updated = updated[: m_eval.start()] + f"ast.literal_eval({arg})" + updated[m_eval.end() :]
            needs_ast = True
            fixes.append(
                CodeSinkFix(
                    file_path=file_path,
                    rule_id="py-unsafe-eval",
                    attack_class="unsafe_eval_or_prototype",
                    severity="CRITICAL",
                    line=line_no,
                    description="Replaced arbitrary code eval() with ast.literal_eval().",
                )
            )

        # 3. Command injection: subprocess(..., shell=True) -> shell=False with shlex.split
        m_sub = re.search(
            r"\bsubprocess\.(run|Popen|call|check_output|check_call)\s*\(\s*([^,)]+)\s*,\s*([^)]*?)shell\s*=\s*True([^)]*)\)",
            updated,
        )
        if m_sub:
            fn_name, cmd_arg, pre_kw, post_kw = m_sub.groups()
            cmd_expr = cmd_arg.strip()
            if not cmd_expr.startswith("["):
                cmd_expr = f"shlex.split({cmd_expr})"
                needs_shlex = True
            kw_tail = (pre_kw + "shell=False" + post_kw).strip(", ")
            updated = (
                updated[: m_sub.start()]
                + f"subprocess.{fn_name}({cmd_expr}, {kw_tail})"
                + updated[m_sub.end() :]
            )
            fixes.append(
                CodeSinkFix(
                    file_path=file_path,
                    rule_id="py-command-injection",
                    attack_class="command_injection",
                    severity="CRITICAL",
                    line=line_no,
                    description="Enforced shell=False with tokenized argument list on subprocess call.",
                )
            )

        # 4. SQL injection: cursor.execute(f"SELECT ... {var}") -> parameterized execute(..., (var,))
        m_sql_f = re.search(
            r"""\b(\w+\.execute)\s*\(\s*f(['"])([^'"]*\{([^}]+)\}[^'"]*)\2\s*\)""",
            updated,
        )
        if m_sql_f:
            call_target, quote, sql_body, _first_var = m_sql_f.groups()
            vars_found = re.findall(r"\{([^}]+)\}", sql_body)
            param_sql = re.sub(r"\{[^}]+\}", "?", sql_body)
            params_tuple = (
                f"({vars_found[0].strip()},)"
                if len(vars_found) == 1
                else "(" + ", ".join(v.strip() for v in vars_found) + ")"
            )
            updated = f"{indent}{updated[len(indent):m_sql_f.start()]}{call_target}({quote}{param_sql}{quote}, {params_tuple}){updated[m_sql_f.end():]}"
            fixes.append(
                CodeSinkFix(
                    file_path=file_path,
                    rule_id="py-sql-injection",
                    attack_class="sql_injection",
                    severity="CRITICAL",
                    line=line_no,
                    description="Converted f-string SQL query into parameterized cursor.execute().",
                )
            )
        else:
            m_sql_cat = re.search(
                r"""\b(\w+\.execute)\s*\(\s*(['"])([^'"]*\b(?:SELECT|INSERT|UPDATE|DELETE)\b[^'"]*)\2\s*\+\s*(?:str\s*\(\s*)?([A-Za-z_][A-Za-z0-9_.\[\]'"]*)\s*\)?\s*\)""",
                updated,
                re.IGNORECASE,
            )
            if m_sql_cat:
                call_target, quote, sql_prefix, var_expr = m_sql_cat.groups()
                updated = (
                    updated[: m_sql_cat.start()]
                    + f"{call_target}({quote}{sql_prefix}?{quote}, ({var_expr.strip()},))"
                    + updated[m_sql_cat.end() :]
                )
                fixes.append(
                    CodeSinkFix(
                        file_path=file_path,
                        rule_id="py-sql-injection",
                        attack_class="sql_injection",
                        severity="CRITICAL",
                        line=line_no,
                        description="Converted string-concatenated SQL query into parameterized execution.",
                    )
                )

        out_lines.append(updated + ending)

    extra_imports: list[str] = []
    if needs_ast and not has_ast:
        extra_imports.append("import ast\n")
    if needs_shlex and not has_shlex:
        extra_imports.append("import shlex\n")
    if extra_imports:
        out_lines = extra_imports + out_lines

    return "".join(out_lines), fixes


def _patch_js_ts_sinks(file_path: str, content: str) -> tuple[str, list[CodeSinkFix]]:
    lines = content.splitlines(keepends=True)
    fixes: list[CodeSinkFix] = []
    out_lines: list[str] = []

    for line_no, raw_line in enumerate(lines, start=1):
        ending = "\r\n" if raw_line.endswith("\r\n") else ("\n" if raw_line.endswith("\n") else "")
        line = raw_line[:-len(ending)] if ending else raw_line
        if line.strip().startswith("//"):
            out_lines.append(raw_line)
            continue
        updated = line

        # 1. XSS: .innerHTML = -> .textContent =
        if ".innerHTML" in updated and "=" in updated:
            new_u, cnt = re.subn(r"\.innerHTML\s*=", ".textContent =", updated)
            if cnt > 0:
                updated = new_u
                fixes.append(
                    CodeSinkFix(
                        file_path=file_path,
                        rule_id="js-dom-xss",
                        attack_class="xss",
                        severity="HIGH",
                        line=line_no,
                        description="Replaced unsafe DOM innerHTML assignment with textContent.",
                    )
                )

        # 2. SQL injection: db.query(`SELECT ... ${id}`) -> db.query("SELECT ... $1", [id])
        m_tpl = re.search(
            r"\b(\w+\.(?:query|execute))\s*\(\s*`([^`]*\b(?:SELECT|INSERT|UPDATE|DELETE)\b[^`]*)`\s*\)",
            updated,
            re.IGNORECASE,
        )
        if m_tpl and "${" in m_tpl.group(2):
            call_target, tpl_body = m_tpl.groups()
            params = [p.strip() for p in re.findall(r"\$\{([^}]+)\}", tpl_body)]
            param_idx = 0

            def _pg_placeholder(_m: re.Match[str]) -> str:
                nonlocal param_idx
                param_idx += 1
                return f"${param_idx}"

            clean_sql = re.sub(r"\$\{[^}]+\}", _pg_placeholder, tpl_body)
            updated = (
                updated[: m_tpl.start()]
                + f'{call_target}("{clean_sql}", [{", ".join(params)}])'
                + updated[m_tpl.end() :]
            )
            fixes.append(
                CodeSinkFix(
                    file_path=file_path,
                    rule_id="js-sql-injection",
                    attack_class="sql_injection",
                    severity="CRITICAL",
                    line=line_no,
                    description="Converted interpolated template SQL into parameterized query.",
                )
            )
        else:
            m_cat = re.search(
                r"""\b(\w+\.(?:query|execute))\s*\(\s*(['"])([^'"]*\b(?:SELECT|INSERT|UPDATE|DELETE)\b[^'"]*)\2\s*\+\s*([A-Za-z_$][\w$.]*)\s*\)""",
                updated,
                re.IGNORECASE,
            )
            if m_cat:
                call_target, quote, sql_prefix, var_expr = m_cat.groups()
                updated = (
                    updated[: m_cat.start()]
                    + f"{call_target}({quote}{sql_prefix}$1{quote}, [{var_expr.strip()}])"
                    + updated[m_cat.end() :]
                )
                fixes.append(
                    CodeSinkFix(
                        file_path=file_path,
                        rule_id="js-sql-injection",
                        attack_class="sql_injection",
                        severity="CRITICAL",
                        line=line_no,
                        description="Converted concatenated SQL string into parameterized query.",
                    )
                )

        # 3. Command injection: execSync/exec("cmd " + arg) -> execFileSync/execFile("cmd", [arg])
        m_cmd = re.search(
            r"""\b(execSync|exec)\s*\(\s*(['"])([A-Za-z0-9_./-]+)\s+\2\s*\+\s*([A-Za-z_$][\w$.]*)\s*\)""",
            updated,
        )
        if m_cmd:
            fn, quote, binary_cmd, var_expr = m_cmd.groups()
            safe_fn = "execFileSync" if fn == "execSync" else "execFile"
            updated = (
                updated[: m_cmd.start()]
                + f"{safe_fn}({quote}{binary_cmd}{quote}, [{var_expr.strip()}])"
                + updated[m_cmd.end() :]
            )
            fixes.append(
                CodeSinkFix(
                    file_path=file_path,
                    rule_id="js-command-injection",
                    attack_class="command_injection",
                    severity="CRITICAL",
                    line=line_no,
                    description=f"Replaced shell {fn}() concatenation with {safe_fn}() argument array.",
                )
            )

        # 4. Unsafe eval -> JSON.parse
        m_eval = re.search(r"\beval\s*\(([^)\n]+)\)", updated)
        if m_eval:
            updated = updated[: m_eval.start()] + f"JSON.parse({m_eval.group(1).strip()})" + updated[m_eval.end() :]
            fixes.append(
                CodeSinkFix(
                    file_path=file_path,
                    rule_id="js-unsafe-eval",
                    attack_class="unsafe_eval_or_prototype",
                    severity="CRITICAL",
                    line=line_no,
                    description="Replaced arbitrary eval() execution with JSON.parse().",
                )
            )

        # 5. Prototype pollution guard inside object property merge loops
        m_proto = re.search(r"^(\s*)([A-Za-z_$][\w$]*)\[([A-Za-z_$][\w$]*)\]\s*=\s*([^;\n]+);", updated)
        if m_proto and "merge" in content.lower() and "__proto__" not in content:
            ind, obj_name, key_var, rhs = m_proto.groups()
            guard = (
                f'{ind}if ({key_var} === "__proto__" || {key_var} === "constructor" || {key_var} === "prototype") continue;\n'
                f"{ind}{obj_name}[{key_var}] = {rhs};"
            )
            updated = guard
            fixes.append(
                CodeSinkFix(
                    file_path=file_path,
                    rule_id="js-prototype-pollution",
                    attack_class="unsafe_eval_or_prototype",
                    severity="HIGH",
                    line=line_no,
                    description="Added __proto__/constructor/prototype guard to object merge assignment.",
                )
            )

        out_lines.append(updated + ending)

    return "".join(out_lines), fixes


def _patch_php_sinks(file_path: str, content: str) -> tuple[str, list[CodeSinkFix]]:
    lines = content.splitlines(keepends=True)
    fixes: list[CodeSinkFix] = []
    out_lines: list[str] = []

    for line_no, raw_line in enumerate(lines, start=1):
        ending = "\r\n" if raw_line.endswith("\r\n") else ("\n" if raw_line.endswith("\n") else "")
        line = raw_line[:-len(ending)] if ending else raw_line
        if line.strip().startswith(("//", "#")):
            out_lines.append(raw_line)
            continue
        updated = line

        # 1. XSS: echo $_GET[...] / $_POST[...]
        m_xss = re.search(r"\becho\s+(\$_(?:GET|POST|REQUEST)\[[^;\]]+\])\s*;", updated)
        if m_xss:
            expr = m_xss.group(1)
            updated = (
                updated[: m_xss.start()]
                + f"echo htmlspecialchars((string) ({expr} ?? ''), ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8');"
                + updated[m_xss.end() :]
            )
            fixes.append(
                CodeSinkFix(
                    file_path=file_path,
                    rule_id="php-reflected-xss",
                    attack_class="xss",
                    severity="HIGH",
                    line=line_no,
                    description="Escaped superglobal echo output using htmlspecialchars(..., ENT_QUOTES).",
                )
            )

        # 2. SQL injection: $pdo->query("SELECT ... " . $var)
        m_sql = re.search(
            r"""(\$[A-Za-z_]\w*)->query\s*\(\s*(['"])([^'"]*\b(?:SELECT|INSERT|UPDATE|DELETE)\b[^'"]*)\2\s*\.\s*(\$[A-Za-z_]\w*(?:\[[^\]]+\])?)\s*\)\s*;""",
            updated,
            re.IGNORECASE,
        )
        if m_sql:
            pdo_var, quote, sql_prefix, input_var = m_sql.groups()
            stmt_code = f'$stmt = {pdo_var}->prepare({quote}{sql_prefix}?{quote}); $stmt->execute([{input_var}]);'
            updated = updated[: m_sql.start()] + stmt_code + updated[m_sql.end() :]
            fixes.append(
                CodeSinkFix(
                    file_path=file_path,
                    rule_id="php-sql-injection",
                    attack_class="sql_injection",
                    severity="CRITICAL",
                    line=line_no,
                    description="Converted concatenated PHP PDO query into prepared statement with bound parameter.",
                )
            )

        # 3. Command injection: shell_exec("cmd " . $arg) -> shell_exec("cmd " . escapeshellarg($arg))
        m_sh = re.search(
            r"""\b(shell_exec|exec|system)\s*\(\s*(['"][^'"]+['"])\s*\.\s*(\$[A-Za-z_]\w*(?:\[[^\]]+\])?)\s*\)""",
            updated,
        )
        if m_sh and "escapeshellarg" not in updated:
            fn, prefix_cmd, arg_var = m_sh.groups()
            updated = (
                updated[: m_sh.start()]
                + f"{fn}({prefix_cmd} . escapeshellarg((string) {arg_var}))"
                + updated[m_sh.end() :]
            )
            fixes.append(
                CodeSinkFix(
                    file_path=file_path,
                    rule_id="php-command-injection",
                    attack_class="command_injection",
                    severity="CRITICAL",
                    line=line_no,
                    description=f"Wrapped shell argument in escapeshellarg() inside {fn}() call.",
                )
            )

        # 4. Unsafe deserialization: unserialize($raw) -> json_decode(..., true, 512, JSON_THROW_ON_ERROR)
        m_unser = re.search(r"\bunserialize\s*\(\s*([^)]+?)\s*\)", updated)
        if m_unser:
            updated = (
                updated[: m_unser.start()]
                + f"json_decode((string) {m_unser.group(1)}, true, 512, JSON_THROW_ON_ERROR)"
                + updated[m_unser.end() :]
            )
            fixes.append(
                CodeSinkFix(
                    file_path=file_path,
                    rule_id="php-unsafe-unserialize",
                    attack_class="unsafe_deserialization",
                    severity="CRITICAL",
                    line=line_no,
                    description="Replaced unsafe unserialize() with strict json_decode(..., JSON_THROW_ON_ERROR).",
                )
            )

        out_lines.append(updated + ending)

    return "".join(out_lines), fixes


class _LlmSecurityPatchPlan(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    patched_code: str
    summary: str
    rules_applied: list[str] = Field(default_factory=list)


def patch_code_security_sinks(
    file_path: str,
    original_content: str,
    *,
    use_llm: bool = False,
    llm_config: LlmRuntimeConfig | None = None,
) -> CodePatchResult:
    """Detect and remediate common web security sinks in .py, .js, .ts, and .php source files."""
    norm_path = validate_safe_security_path(file_path)
    suffix = Path(norm_path).suffix.lower()
    if suffix not in SUPPORTED_CODE_EXTENSIONS:
        raise SecurityPatchError(
            400,
            f"Unsupported source extension for security sink patching: '{file_path}'.",
        )

    redacted_source, secret_map, _ = redact_secrets(original_content, norm_path)
    secret_scrub_map = dict(secret_map)

    try:
        if suffix == ".py":
            lang = "python"
            patched_redacted, fixes = _patch_python_sinks(norm_path, redacted_source)
        elif suffix == ".php":
            lang = "php"
            patched_redacted, fixes = _patch_php_sinks(norm_path, redacted_source)
        else:
            lang = "typescript" if suffix == ".ts" else "javascript"
            patched_redacted, fixes = _patch_js_ts_sinks(norm_path, redacted_source)

        if (
            use_llm
            and not _is_offline_mode()
            and llm_config is not None
            and llm_config.api_key
            and llm_config.provider == "openai_compatible"
        ):
            secret_scrub_map["[REDACTED]"] = llm_config.api_key
            try:
                llm_plan = call_openai_compatible_chat_sync(
                    file_path=norm_path,
                    llm_config=llm_config,
                    system_instruction=(
                        "You are BaseLineX Security Patcher. Remediate SQLi, XSS, command injection, "
                        "prototype pollution, eval, and unsafe deserialization cleanly while keeping "
                        "`__BASELINEX_SECRET_N__` placeholders intact."
                    ),
                    user_prompt=patched_redacted,
                    plan_schema_cls=_LlmSecurityPatchPlan,
                )
                if llm_plan.patched_code.strip():
                    patched_redacted = llm_plan.patched_code
            except Exception:
                # Deterministic security rules still hold cleanly on LLM failure
                pass

        patched_safe = scrub_text_of_secrets(patched_redacted, secret_scrub_map, norm_path)
        diff = "".join(
            difflib.unified_diff(
                redacted_source.splitlines(keepends=True),
                patched_safe.splitlines(keepends=True),
                fromfile=f"a/{norm_path}",
                tofile=f"b/{norm_path}",
            )
        )
        return CodePatchResult(
            file_path=norm_path,
            language=lang,
            findings=fixes,
            original_content=redacted_source,
            patched_content=patched_safe,
            unified_diff=diff,
        )
    finally:
        secret_map.clear()
        secret_scrub_map.clear()


def extract_security_files_from_zip(zip_bytes: bytes) -> list[tuple[str, str]]:
    """Safely extract supported dependency manifests and web source files from an uploaded archive."""
    if not zip_bytes:
        raise SecurityPatchError(400, "Uploaded archive is empty.")
    if len(zip_bytes) > MAX_ZIP_BYTES:
        raise SecurityPatchError(413, "Archive exceeds the 10 MB upload limit.")

    extracted: list[tuple[str, str]] = []
    total_uncompressed = 0
    tmp_path: Path | None = None

    import tempfile

    try:
        with tempfile.TemporaryDirectory(prefix="baselinex_sec_zip_") as tmp_dir:
            tmp_path = Path(tmp_dir) / "upload.zip"
            tmp_path.write_bytes(zip_bytes)
            try:
                with zipfile.ZipFile(tmp_path, "r") as zf:
                    for info in zf.infolist():
                        if ((info.external_attr >> 16) & 0o170000) == 0o120000:
                            raise SecurityPatchError(
                                400,
                                f"Zip-slip blocked: symbolic link '{info.filename}' is not allowed.",
                            )
                        if info.is_dir():
                            continue
                        norm = validate_safe_security_path(info.filename)
                        parts = PurePosixPath(norm).parts
                        if any(part in SKIP_DIR_PARTS for part in parts[:-1]):
                            continue
                        basename = PurePosixPath(norm).name.lower()
                        suffix = PurePosixPath(norm).suffix.lower()
                        if basename not in SUPPORTED_MANIFEST_NAMES and suffix not in SUPPORTED_CODE_EXTENSIONS:
                            continue
                        if len(extracted) >= MAX_SECURITY_FILES:
                            break
                        if info.file_size > MAX_UNCOMPRESSED_BYTES - total_uncompressed:
                            raise SecurityPatchError(413, "Uncompressed archive exceeds the 30 MB safety limit.")
                        chunks = []
                        with zf.open(info) as member:
                            while chunk := member.read(65536):
                                total_uncompressed += len(chunk)
                                if total_uncompressed > MAX_UNCOMPRESSED_BYTES:
                                    raise SecurityPatchError(413, "Uncompressed archive exceeds the 30 MB safety limit.")
                                chunks.append(chunk)
                        raw = b"".join(chunks)
                        if total_uncompressed > MAX_UNCOMPRESSED_BYTES:
                            raise SecurityPatchError(
                                413, "Uncompressed archive exceeds the 30 MB safety limit."
                            )
                        if b"\x00" in raw:
                            continue
                        text = raw.decode("utf-8", errors="replace")
                        if len(text) > MAX_FILE_CHARS:
                            continue
                        extracted.append((norm, text))
            except zipfile.BadZipFile as exc:
                raise SecurityPatchError(400, "Uploaded file is not a valid .zip archive.") from exc
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)

    return extracted


async def run_security_scan(
    files: list[tuple[str, str]],
    *,
    tenant: TenantContext | None = None,
    use_cache: bool = True,
    transport: httpx.AsyncBaseTransport | None = None,
    advisory_fetcher: AdvisoryFetcher | None = None,
) -> SecurityScanResponse:
    """Scan manifests against OSV/cache/offline CVEs and detect web security code sinks."""
    active_tenant = tenant or TenantContext()
    if not files:
        raise SecurityPatchError(400, "Provide at least one manifest or source file to scan.")

    parsed_manifests: list[tuple[str, Ecosystem, str, list[ParsedDependency]]] = []
    all_deps: list[ParsedDependency] = []
    code_inputs: list[tuple[str, str]] = []

    for raw_name, content in files:
        norm = validate_safe_security_path(raw_name)
        basename = PurePosixPath(norm).name.lower()
        suffix = PurePosixPath(norm).suffix.lower()
        if basename in SUPPORTED_MANIFEST_NAMES:
            eco, deps = parse_manifest_dependencies(norm, content)
            parsed_manifests.append((norm, eco, content, deps))
            all_deps.extend(deps)
        elif suffix in SUPPORTED_CODE_EXTENSIONS:
            code_inputs.append((norm, content))
        else:
            raise SecurityPatchError(
                400,
                f"Unsupported file '{raw_name}'. Supported manifests: {', '.join(sorted(SUPPORTED_MANIFEST_NAMES))}; "
                f"code files: {', '.join(sorted(SUPPORTED_CODE_EXTENSIONS))}.",
            )

    resolved_map, cache_hits, offline_used = await query_advisories_for_dependencies(
        all_deps,
        use_cache=use_cache,
        transport=transport,
        advisory_fetcher=advisory_fetcher,
    )

    manifest_results: list[ManifestPatchResult] = []
    total_vulns = 0
    severity_counter: Counter[str] = Counter({"CRITICAL": 0, "HIGH": 0, "MODERATE": 0, "LOW": 0})
    diff_chunks: list[str] = []

    for manifest_path, eco, orig_content, deps in parsed_manifests:
        vulns: list[AdvisoryVulnerability] = []
        manifest_sev: Counter[str] = Counter({"CRITICAL": 0, "HIGH": 0, "MODERATE": 0, "LOW": 0})
        for dep in deps:
            key = (dep.ecosystem, _normalize_pkg_name(dep.ecosystem, dep.name), dep.current_version)
            for v in resolved_map.get(key, []):
                vulns.append(v)
                manifest_sev[v.severity] += 1
                severity_counter[v.severity] += 1
                total_vulns += 1
        patched_manifest, manifest_diff, patched_count = patch_manifest_content(
            manifest_path, eco, orig_content, deps, vulns
        )
        if manifest_diff:
            diff_chunks.append(manifest_diff)
        manifest_results.append(
            ManifestPatchResult(
                manifest_path=manifest_path,
                ecosystem=eco,
                dependencies_scanned=len(deps),
                vulnerabilities=vulns,
                severity_counts=dict(manifest_sev),
                original_content=orig_content,
                patched_content=patched_manifest,
                unified_diff=manifest_diff,
                patched_count=patched_count,
            )
        )

    code_results: list[CodePatchResult] = []
    total_sinks = 0
    for code_path, code_content in code_inputs:
        c_res = patch_code_security_sinks(code_path, code_content)
        for f in c_res.findings:
            severity_counter[f.severity] += 1
            total_sinks += 1
        if c_res.unified_diff:
            diff_chunks.append(c_res.unified_diff)
        code_results.append(c_res)

    return SecurityScanResponse(
        org_id=active_tenant.org_id,
        workspace_id=active_tenant.workspace_id,
        actor=active_tenant.actor,
        scanned_files=len(files),
        dependencies_count=len(all_deps),
        vulnerabilities_count=total_vulns,
        code_sinks_count=total_sinks,
        severity_counts=dict(severity_counter),
        cache_hits=cache_hits,
        offline_fallback=offline_used,
        manifest_results=manifest_results,
        code_results=code_results,
        combined_diff=truncate_output("\n".join(diff_chunks)),
    )


async def run_security_auto_patch(
    files: list[tuple[str, str]],
    *,
    tenant: TenantContext | None = None,
    use_cache: bool = True,
    verify_parity: bool = True,
    use_llm: bool = False,
    llm_config: LlmRuntimeConfig | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    advisory_fetcher: AdvisoryFetcher | None = None,
) -> SecurityAutoPatchResponse:
    """Apply manifest bumps + code sink remediations and run BaseLineX parity checks on supported code."""
    active_tenant = tenant or TenantContext()
    await asyncio.to_thread(enforce_monthly_module_quota, active_tenant)

    scan_res = await run_security_scan(
        files,
        tenant=active_tenant,
        use_cache=use_cache,
        transport=transport,
        advisory_fetcher=advisory_fetcher,
    )

    patched_files: dict[str, str] = {}
    patched_deps_count = 0
    for m in scan_res.manifest_results:
        patched_files[m.manifest_path] = m.patched_content
        patched_deps_count += m.patched_count

    updated_code_results: list[CodePatchResult] = []
    code_fixes_count = 0
    verified_code_files = 0
    failed_code_files = 0
    diff_chunks = [m.unified_diff for m in scan_res.manifest_results if m.unified_diff]

    # Re-run code patcher cleanly (with optional LLM pass if requested) and verify .py/.js/.ts files
    from app.services.modernizer import ModernizerServiceError, modernize_and_verify_module

    for raw_path, raw_content in files:
        norm = validate_safe_security_path(raw_path)
        suffix = Path(norm).suffix.lower()
        if suffix not in SUPPORTED_CODE_EXTENSIONS:
            continue

        c_res = patch_code_security_sinks(
            norm,
            raw_content,
            use_llm=use_llm,
            llm_config=llm_config,
        )
        code_fixes_count += len(c_res.findings)
        patched_files[norm] = c_res.patched_content
        if c_res.unified_diff:
            diff_chunks.append(c_res.unified_diff)

        if verify_parity and suffix in {".py", ".js", ".ts"}:
            target_runtime = (
                "Node 22 + TypeScript" if suffix in {".js", ".ts"} else "Python 3.12"
            )
            run_id = uuid.uuid4().hex[:12]
            try:
                report = await modernize_and_verify_module(
                    run_id=run_id,
                    file_path=norm,
                    legacy_code=raw_content,
                    candidate_code=prepare_deployable_code(raw_content, c_res.patched_content),
                    target_runtime=target_runtime,
                    tenant=active_tenant,
                    llm_config=llm_config,
                )
                parity_ok = report.parity.parity_verified and report.status == "VERIFIED_PARITY"
                c_res = c_res.model_copy(
                    update={
                        "parity_verified": parity_ok,
                        "parity_status": report.status,
                        "run_id": run_id,
                    }
                )
                if parity_ok:
                    verified_code_files += 1
                else:
                    failed_code_files += 1
            except ModernizerServiceError as exc:
                c_res = c_res.model_copy(
                    update={
                        "parity_verified": False,
                        "parity_status": f"ERROR: {exc.detail[:120]}",
                        "run_id": run_id,
                    }
                )
                failed_code_files += 1
        elif verify_parity and suffix == ".php":
            c_res = c_res.model_copy(
                update={
                    "parity_verified": False,
                    "parity_status": "UNVERIFIED_PHP_RUNTIME",
                }
            )
            failed_code_files += 1

        updated_code_results.append(c_res)

    if patched_deps_count > 0 or code_fixes_count > 0:
        await asyncio.to_thread(
            record_usage_event,
            org_id=active_tenant.org_id,
            workspace_id=active_tenant.workspace_id,
            verified_modules=0,  # settled per verified module
            parity_runs=max(1, verified_code_files + failed_code_files),
        )

    return SecurityAutoPatchResponse(
        org_id=active_tenant.org_id,
        workspace_id=active_tenant.workspace_id,
        actor=active_tenant.actor,
        scanned_files=scan_res.scanned_files,
        dependencies_count=scan_res.dependencies_count,
        vulnerabilities_count=scan_res.vulnerabilities_count,
        patched_dependencies_count=patched_deps_count,
        code_fixes_count=code_fixes_count,
        verified_code_files=verified_code_files,
        failed_code_files=failed_code_files,
        severity_counts=scan_res.severity_counts,
        cache_hits=scan_res.cache_hits,
        offline_fallback=scan_res.offline_fallback,
        manifest_results=scan_res.manifest_results,
        code_results=updated_code_results,
        patched_files=patched_files,
        combined_diff=truncate_output("\n".join(diff_chunks)),
    )
