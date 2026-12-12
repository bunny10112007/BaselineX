import ast
import os
import re
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field

MAX_CAPTURED_OUTPUT_CHARS = 65_536

_SAFE_SANDBOX_ENV_KEYS = (
    "PATH",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "TEMP",
    "TMP",
    "TMPDIR",
    "PATHEXT",
    "LANG",
    "LC_ALL",
)

_SAFE_TERMINAL_EXTRA_ENV_KEYS = (
    "HOME",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "PROGRAMFILES",
    "PROGRAMFILES(X86)",
    "COMMONPROGRAMFILES",
    "SYSTEMDRIVE",
    "PSMODULEPATH",
    "TERM",
    "COLORTERM",
)


class SecurityFinding(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    category: Literal["secret_redacted", "dangerous_sink"]
    severity: Literal["HIGH", "MEDIUM"]
    line: int = Field(ge=1)
    file_path: str
    rule_id: str
    message: str


_TOKEN_SECRET_PATTERNS: list[tuple[str, re.Pattern[str], str]] = [
    ("aws-access-key", re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "AWS access key ID"),
    ("gemini-api-key", re.compile(r"\bAIza[0-9A-Za-z\-_]{20,}\b"), "Google/Gemini API key"),
    ("gemini-aq-key", re.compile(r"\bAQ\.[A-Za-z0-9\-_]{20,}\b"), "Gemini API key token"),
    (
        "github-token",
        re.compile(r"\b(?:github_pat|ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{20,}\b"),
        "GitHub personal/OAuth access token",
    ),
    ("sk-api-key", re.compile(r"\bsk[-_][A-Za-z0-9\-_]{16,}\b"), "Secret API key (sk_*)"),
    (
        "db-connection-uri",
        re.compile(
            r"\b(?:postgres(?:ql)?|mongodb(?:\+srv)?|mysql|redis)://[^:\s'\"`]+:[^@\s'\"`]+@[^\s'\"`]+"
        ),
        "Database connection URI with embedded credentials",
    ),
]

_ASSIGNMENT_SECRET_RE = re.compile(
    r"""(?i)\b(?:password|passwd|pwd|secret_key|api_secret|private_key|auth_token|access_token)\b\s*[:=]\s*(['"])([^'"\r\n]{4,})\1"""
)

_EXISTING_PLACEHOLDER_RE = re.compile(r"__BASELINEX_SECRET_(\d+)__")

_SQL_CALL_RE = re.compile(
    r"""(?i)\b(?:execute|executemany|raw|query)\s*\(\s*(?:f(['"])|(['"])[^'"\n]*(?:SELECT|INSERT|UPDATE|DELETE)\b[^'"\n]*\2\s*(?:%|\+|(?:\.format\s*\()))"""
)
_JS_RAW_SQL_RE = re.compile(
    r"""(?i)(?:`[^`]*(?:SELECT|INSERT|UPDATE|DELETE)\b[^`]*\$\{[^}]+\}[^`]*`|['"][^'"\n]*(?:SELECT|INSERT|UPDATE|DELETE)\b[^'"\n]*['"]\s*\+)"""
)


def redact_secrets(
    source_code: str, file_path: str = "module.py"
) -> tuple[str, dict[str, str], list[SecurityFinding]]:
    """Masks high-confidence secrets with deterministic placeholders before sending code to an LLM."""
    existing_nums = [int(m.group(1)) for m in _EXISTING_PLACEHOLDER_RE.finditer(source_code)]
    counter = max(existing_nums, default=0)

    value_to_placeholder: dict[str, str] = {}
    placeholder_to_value: dict[str, str] = {}
    findings: list[SecurityFinding] = []
    redacted_lines: list[str] = []

    def _register(secret_val: str, line_no: int, rule_id: str, label: str) -> str:
        nonlocal counter
        if secret_val in value_to_placeholder:
            return value_to_placeholder[secret_val]
        counter += 1
        token = f"__BASELINEX_SECRET_{counter}__"
        value_to_placeholder[secret_val] = token
        placeholder_to_value[token] = secret_val
        findings.append(
            SecurityFinding(
                category="secret_redacted",
                severity="HIGH",
                line=line_no,
                file_path=file_path,
                rule_id=rule_id,
                message=f"Redacted {label} before Gemini call ({token}).",
            )
        )
        return token

    for line_no, line in enumerate(source_code.splitlines(keepends=True), start=1):
        updated = line

        for rule_id, pattern, label in _TOKEN_SECRET_PATTERNS:
            def _sub_token(match: re.Match[str], r_id: str = rule_id, lbl: str = label) -> str:
                raw_secret = match.group(0)
                if "__BASELINEX_SECRET_" in raw_secret:
                    return raw_secret
                return _register(raw_secret, line_no, r_id, lbl)

            updated = pattern.sub(_sub_token, updated)

        def _sub_assign(match: re.Match[str]) -> str:
            quote = match.group(1)
            raw_val = match.group(2)
            if "__BASELINEX_SECRET_" in raw_val:
                return match.group(0)
            token = _register(raw_val, line_no, "hardcoded-secret", "hardcoded credential literal")
            prefix = match.group(0)[: match.start(2) - match.start(0)]
            return f"{prefix}{token}{quote}"

        updated = _ASSIGNMENT_SECRET_RE.sub(_sub_assign, updated)
        redacted_lines.append(updated)

    return "".join(redacted_lines), placeholder_to_value, findings


def restore_secrets(code: str, secret_map: dict[str, str]) -> str:
    """Restores original secrets locally from placeholder map."""
    if not secret_map:
        return code
    restored = code
    for placeholder, original in secret_map.items():
        restored = restored.replace(placeholder, original)
    return restored


def redact_with_known_map(text: str, secret_map: dict[str, str]) -> str:
    """Ensures any known secret literal (e.g. in stdout/feedback) is masked before retry prompts."""
    if not text or not secret_map:
        return text
    masked = text
    for placeholder, original in secret_map.items():
        if original:
            masked = masked.replace(original, placeholder)
    return masked


def scrub_text_of_secrets(
    text: str,
    secret_map: dict[str, str] | None = None,
    file_path: str = "module.py",
) -> str:
    """Scrub known secret literals and pattern-matched secrets without retaining a secret map."""
    if not text:
        return text
    masked = redact_with_known_map(text, secret_map or {})
    temp_map: dict[str, str] = {}
    try:
        scrubbed, temp_map, _ = redact_secrets(masked, file_path=file_path)
        return scrubbed
    finally:
        temp_map.clear()


def truncate_output(text: str, limit: int = MAX_CAPTURED_OUTPUT_CHARS) -> str:
    """Bound captured subprocess stdout/stderr to protect memory, JSON payloads, and DB rows."""
    if len(text) <= limit:
        return text
    suffix = "\n...[truncated to 64 KB]"
    return text[: max(0, limit - len(suffix))] + suffix


def build_safe_sandbox_env(
    extra: dict[str, str] | None = None,
    *,
    base_env: dict[str, str] | None = None,
    terminal_mode: bool = False,
) -> dict[str, str]:
    """Build a strictly allowlisted env so child processes never receive API keys or cloud secrets."""
    source = base_env if base_env is not None else os.environ
    allowed = (
        (*_SAFE_SANDBOX_ENV_KEYS, *_SAFE_TERMINAL_EXTRA_ENV_KEYS)
        if terminal_mode
        else _SAFE_SANDBOX_ENV_KEYS
    )
    safe: dict[str, str] = {}
    for key in allowed:
        val = source.get(key)
        if val:
            safe[key] = val
    if extra:
        safe.update(extra)
    return safe


def _attr_chain(node: ast.AST) -> str:
    parts: list[str] = []
    cur = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
    return ".".join(reversed(parts))


def scan_dangerous_sinks(source_code: str, file_path: str) -> list[SecurityFinding]:
    """Flags dangerous execution sinks with exact line numbers and severity."""
    findings: list[SecurityFinding] = []
    lower_path = file_path.strip().lower()
    is_js = lower_path.endswith((".js", ".cjs", ".mjs", ".ts", ".mts"))
    is_java = lower_path.endswith(".java")
    is_cs = lower_path.endswith(".cs")
    is_sql = lower_path.endswith(".sql")
    is_py = not (is_js or is_java or is_cs or is_sql)

    if is_py:
        try:
            tree = ast.parse(source_code)
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    chain = _attr_chain(node.func)
                    if chain in {"eval", "exec"}:
                        findings.append(
                            SecurityFinding(
                                category="dangerous_sink",
                                severity="HIGH",
                                line=node.lineno,
                                file_path=file_path,
                                rule_id=f"py-{chain}",
                                message=f"Dangerous dynamic code execution via {chain}() at line {node.lineno}.",
                            )
                        )
                    elif chain in {"pickle.loads", "pickle.load"}:
                        findings.append(
                            SecurityFinding(
                                category="dangerous_sink",
                                severity="HIGH",
                                line=node.lineno,
                                file_path=file_path,
                                rule_id="py-pickle",
                                message=f"Unsafe deserialization via {chain}() at line {node.lineno}.",
                            )
                        )
                    elif chain.startswith("subprocess.") and any(
                        kw.arg == "shell"
                        and isinstance(kw.value, ast.Constant)
                        and kw.value.value is True
                        for kw in node.keywords
                    ):
                        findings.append(
                            SecurityFinding(
                                category="dangerous_sink",
                                severity="HIGH",
                                line=node.lineno,
                                file_path=file_path,
                                rule_id="py-subprocess-shell",
                                message=f"Shell command injection sink ({chain}(..., shell=True)) at line {node.lineno}.",
                            )
                        )
        except SyntaxError:
            pass

    for line_no, line in enumerate(source_code.splitlines(), start=1):
        stripped = line.strip()
        if is_js:
            if stripped.startswith("//"):
                continue
            if re.search(r"\beval\s*\(", line):
                findings.append(
                    SecurityFinding(
                        category="dangerous_sink",
                        severity="HIGH",
                        line=line_no,
                        file_path=file_path,
                        rule_id="js-eval",
                        message=f"Dangerous dynamic eval() call at line {line_no}.",
                    )
                )
            if re.search(r"\bnew\s+Function\s*\(", line):
                findings.append(
                    SecurityFinding(
                        category="dangerous_sink",
                        severity="HIGH",
                        line=line_no,
                        file_path=file_path,
                        rule_id="js-new-function",
                        message=f"Dangerous dynamic new Function() call at line {line_no}.",
                    )
                )
            if re.search(r"\b(?:exec|execSync)\s*\(", line):
                findings.append(
                    SecurityFinding(
                        category="dangerous_sink",
                        severity="HIGH",
                        line=line_no,
                        file_path=file_path,
                        rule_id="js-shell-exec",
                        message=f"Shell execution call at line {line_no}.",
                    )
                )
            if _JS_RAW_SQL_RE.search(line):
                findings.append(
                    SecurityFinding(
                        category="dangerous_sink",
                        severity="MEDIUM",
                        line=line_no,
                        file_path=file_path,
                        rule_id="js-raw-sql",
                        message=f"Raw SQL string interpolation/concatenation at line {line_no}.",
                    )
                )
        elif is_java:
            if stripped.startswith("//"):
                continue
            if "Runtime.getRuntime().exec" in line or re.search(r"\bnew\s+ProcessBuilder\s*\(", line):
                findings.append(
                    SecurityFinding(
                        category="dangerous_sink",
                        severity="HIGH",
                        line=line_no,
                        file_path=file_path,
                        rule_id="java-command-exec",
                        message=f"Command execution sink at line {line_no}.",
                    )
                )
            if re.search(r"\bnew\s+ObjectInputStream\s*\(", line):
                findings.append(
                    SecurityFinding(
                        category="dangerous_sink",
                        severity="HIGH",
                        line=line_no,
                        file_path=file_path,
                        rule_id="java-deserialization",
                        message=f"Unsafe Java ObjectInputStream deserialization at line {line_no}.",
                    )
                )
        elif is_cs:
            if stripped.startswith("//"):
                continue
            if re.search(r"\bProcess\.Start\s*\(", line):
                findings.append(
                    SecurityFinding(
                        category="dangerous_sink",
                        severity="HIGH",
                        line=line_no,
                        file_path=file_path,
                        rule_id="dotnet-process-start",
                        message=f"Command execution via Process.Start() at line {line_no}.",
                    )
                )
            if re.search(r"\bBinaryFormatter\b", line):
                findings.append(
                    SecurityFinding(
                        category="dangerous_sink",
                        severity="HIGH",
                        line=line_no,
                        file_path=file_path,
                        rule_id="dotnet-binaryformatter",
                        message=f"Obsolete unsafe BinaryFormatter usage at line {line_no}.",
                    )
                )
        elif is_py:
            if stripped.startswith("#"):
                continue
            if _SQL_CALL_RE.search(line):
                findings.append(
                    SecurityFinding(
                        category="dangerous_sink",
                        severity="MEDIUM",
                        line=line_no,
                        file_path=file_path,
                        rule_id="py-raw-sql",
                        message=f"Raw SQL string formatting passed to query execution at line {line_no}.",
                    )
                )

    findings.sort(key=lambda f: (f.line, f.rule_id))
    return findings


def prepare_deployable_code(original: str, candidate: str) -> str:
    """Resolve display placeholders from the original source, never deploy unknown markers."""
    _, mapping, _ = redact_secrets(original)
    result = restore_secrets(candidate, mapping)
    if re.search(r"__BASELINEX_(?:DEP_)?SECRET_\d+__", result):
        raise ValueError("Cannot deploy unresolved secret placeholders; supply the original source.")
    return result
