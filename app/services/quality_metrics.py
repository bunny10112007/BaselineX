import ast
import math
import re
from pydantic import BaseModel, ConfigDict, Field


class QualityScorecard(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    before_complexity: int = Field(ge=1)
    after_complexity: int = Field(ge=1)
    complexity_delta_pct: float
    before_type_coverage_pct: float = Field(ge=0.0, le=100.0)
    after_type_coverage_pct: float = Field(ge=0.0, le=100.0)
    before_maintainability: float = Field(ge=0.0, le=100.0)
    after_maintainability: float = Field(ge=0.0, le=100.0)


_JS_BRANCH_RE = re.compile(r"\b(?:if|for|while|case|catch)\b")
_JS_LOGICAL_RE = re.compile(r"&&|\|\|")
_JS_TERNARY_RE = re.compile(r"(?<!\?)\?(?![?:.])")
_PY_FALLBACK_BRANCH_RE = re.compile(r"\b(?:if|elif|for|while|except|with|and|or)\b")
_JS_FN_HEADER_RE = re.compile(
    r"(?:"
    r"(?P<fn_kw>(?:export\s+(?:default\s+)?)?(?:async\s+)?function\s*(?:[A-Za-z_$][\w$]*)?)"
    r"|(?P<var_kw>(?:export\s+)?(?:const|let|var)\s+[A-Za-z_$][\w$]*\s*(?::(?:[^=]|=>)+)?=\s*(?:async\s+)?)"
    r")\s*(?:<[^>{}()]*>)?\s*\("
)
_JS_REGEX_PREFIX_WORDS = {
    "return",
    "throw",
    "case",
    "typeof",
    "void",
    "delete",
    "await",
    "yield",
    "in",
    "of",
    "else",
    "do",
    "new",
    "export",
    "default",
}
_JS_REGEX_PREFIX_CHARS = set("([{,;:=!&|?~^+-*/%<>\n")


def _count_non_blank_lines(source: str) -> int:
    return max(1, sum(1 for line in source.splitlines() if line.strip()))


def _compute_maintainability(loc: int, complexity: int, avg_fn_len: float) -> float:
    raw = (
        100.0
        - 9.5 * math.log1p(loc / 10.0)
        - 2.4 * max(0, complexity - 1)
        - 0.45 * max(0.0, avg_fn_len - 12.0)
    )
    return round(max(0.0, min(100.0, raw)), 1)


def _analyze_python_metrics(source: str) -> tuple[int, float, float]:
    """Return (cyclomatic_complexity, type_coverage_pct, maintainability) for Python source."""
    loc = _count_non_blank_lines(source)
    try:
        tree = ast.parse(source)
    except SyntaxError:
        branches = len(_PY_FALLBACK_BRANCH_RE.findall(source))
        complexity = max(1, 1 + branches)
        return complexity, 0.0, _compute_maintainability(loc, complexity, float(loc))

    complexity = 1
    annotated_slots = 0
    total_slots = 0
    fn_lengths: list[int] = []

    for node in ast.walk(tree):
        if isinstance(
            node,
            (
                ast.If,
                ast.For,
                ast.AsyncFor,
                ast.While,
                ast.ExceptHandler,
                ast.With,
                ast.AsyncWith,
                ast.IfExp,
            ),
        ):
            complexity += 1
        elif hasattr(ast, "match_case") and isinstance(node, ast.match_case):  # type: ignore[attr-defined]
            complexity += 1
        elif isinstance(node, ast.comprehension):
            complexity += 1 + len(node.ifs)
        elif isinstance(node, ast.BoolOp):
            complexity += max(0, len(node.values) - 1)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            end_line = getattr(node, "end_lineno", None) or node.lineno
            fn_lengths.append(max(1, end_line - node.lineno + 1))

            positional = list(node.args.posonlyargs) + list(node.args.args)
            for idx, arg in enumerate(positional):
                if idx == 0 and arg.arg in {"self", "cls"} and arg.annotation is None:
                    continue
                total_slots += 1
                if arg.annotation is not None:
                    annotated_slots += 1

            for arg in node.args.kwonlyargs:
                total_slots += 1
                if arg.annotation is not None:
                    annotated_slots += 1

            for star_arg in (node.args.vararg, node.args.kwarg):
                if star_arg is not None:
                    total_slots += 1
                    if star_arg.annotation is not None:
                        annotated_slots += 1

            total_slots += 1  # Return annotation slot
            if node.returns is not None:
                annotated_slots += 1

    if total_slots == 0:
        for node in tree.body:
            if isinstance(node, ast.AnnAssign):
                total_slots += 1
                annotated_slots += 1
            elif isinstance(node, ast.Assign):
                total_slots += 1

    type_cov = round((annotated_slots / total_slots) * 100.0, 1) if total_slots > 0 else 0.0
    avg_fn_len = sum(fn_lengths) / len(fn_lengths) if fn_lengths else float(loc)
    maintainability = _compute_maintainability(loc, complexity, avg_fn_len)
    return complexity, type_cov, maintainability


def _strip_js_comments_and_strings(source: str) -> str:
    """Replace comments, string literals, and regex literals while preserving line counts."""
    out: list[str] = []
    i = 0
    n = len(source)
    last_sig_char = ""
    word_buf: list[str] = []

    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""
        if ch == "/" and nxt == "/":
            i += 2
            while i < n and source[i] != "\n":
                i += 1
            continue
        if ch == "/" and nxt == "*":
            i += 2
            while i + 1 < n and not (source[i] == "*" and source[i + 1] == "/"):
                if source[i] == "\n":
                    out.append("\n")
                i += 1
            i += 2
            word_buf.clear()
            continue
        if ch == "/":
            prev_word = "".join(word_buf)
            is_regex = (
                last_sig_char == ""
                or last_sig_char in _JS_REGEX_PREFIX_CHARS
                or prev_word in _JS_REGEX_PREFIX_WORDS
            )
            if is_regex:
                out.append('""')
                i += 1
                in_class = False
                while i < n:
                    rc = source[i]
                    if rc == "\\":
                        i += 2
                        continue
                    if rc == "[":
                        in_class = True
                    elif rc == "]" and in_class:
                        in_class = False
                    elif rc == "/" and not in_class:
                        i += 1
                        while i < n and source[i].isalpha():
                            i += 1
                        break
                    elif rc == "\n":
                        out.append("\n")
                        i += 1
                        break
                    i += 1
                last_sig_char = "r"
                word_buf.clear()
                continue
        if ch in {"'", '"', "`"}:
            quote = ch
            out.append('""')
            i += 1
            while i < n:
                if source[i] == "\\":
                    i += 2
                    continue
                if source[i] == "\n":
                    out.append("\n")
                if source[i] == quote:
                    i += 1
                    break
                i += 1
            last_sig_char = '"'
            word_buf.clear()
            continue

        out.append(ch)
        if ch == "\n":
            last_sig_char = "\n"
            word_buf.clear()
        elif not ch.isspace():
            last_sig_char = ch
            if ch.isalnum() or ch in {"_", "$"}:
                word_buf.append(ch)
            else:
                word_buf.clear()
        elif word_buf:
            # Keep last_sig_char intact across horizontal spaces after keywords
            pass
        i += 1
    return "".join(out)


def _split_top_level_params(param_text: str) -> list[str]:
    if not param_text.strip():
        return []
    parts: list[str] = []
    depth = 0
    start = 0
    for idx, ch in enumerate(param_text):
        if ch in "([{<":
            depth += 1
        elif ch in ")]}>":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            segment = param_text[start:idx].strip()
            if segment:
                parts.append(segment)
            start = idx + 1
    tail = param_text[start:].strip()
    if tail:
        parts.append(tail)
    return parts


def _param_has_ts_annotation(param: str) -> bool:
    depth = 0
    for ch in param:
        if ch in "([{<":
            depth += 1
        elif ch in ")]}>":
            depth = max(0, depth - 1)
        elif depth == 0:
            if ch == "=":
                return False
            if ch == ":":
                return True
    return False


def _match_balanced(text: str, open_idx: int, open_ch: str, close_ch: str) -> int:
    depth = 0
    for idx in range(open_idx, len(text)):
        if text[idx] == open_ch:
            depth += 1
        elif text[idx] == close_ch:
            depth -= 1
            if depth == 0:
                return idx
    return -1


def _scan_post_params(text: str, start_idx: int) -> tuple[bool, str, int]:
    """Scan optional TypeScript return annotation after ')' to find '=>' or '{' or ';'."""
    cursor = start_idx
    n = len(text)
    while cursor < n and text[cursor].isspace():
        cursor += 1

    has_return_type = False
    if cursor < n and text[cursor] == ":":
        has_return_type = True
        cursor += 1
        depth = 0
        while cursor < n:
            if depth == 0 and text.startswith("=>", cursor):
                return True, "=>", cursor
            ch = text[cursor]
            if depth == 0 and ch in {"{", ";"}:
                return True, ch, cursor
            if ch in "([{<":
                depth += 1
            elif ch in ")]}>":
                if not (ch == ">" and cursor > 0 and text[cursor - 1] == "="):
                    depth = max(0, depth - 1)
            cursor += 1
        return True, "", cursor

    if text.startswith("=>", cursor):
        return has_return_type, "=>", cursor
    if cursor < n and text[cursor] in {"{", ";"}:
        return has_return_type, text[cursor], cursor
    return has_return_type, "", cursor


def _analyze_js_ts_metrics(source: str) -> tuple[int, float, float]:
    """Return (cyclomatic_complexity, type_coverage_pct, maintainability) for JS/TS source."""
    loc = _count_non_blank_lines(source)
    stripped = _strip_js_comments_and_strings(source)

    branches = (
        len(_JS_BRANCH_RE.findall(stripped))
        + len(_JS_LOGICAL_RE.findall(stripped))
        + len(_JS_TERNARY_RE.findall(stripped))
    )
    complexity = max(1, 1 + branches)

    total_slots = 0
    annotated_slots = 0
    fn_lengths: list[int] = []

    for match in _JS_FN_HEADER_RE.finditer(stripped):
        is_fn_kw = match.group("fn_kw") is not None
        open_paren = match.end() - 1
        close_paren = _match_balanced(stripped, open_paren, "(", ")")
        if close_paren == -1:
            continue

        has_return_type, body_tok, body_tok_idx = _scan_post_params(stripped, close_paren + 1)
        if not is_fn_kw and body_tok != "=>":
            continue

        param_str = stripped[open_paren + 1 : close_paren]
        for param in _split_top_level_params(param_str):
            total_slots += 1
            if _param_has_ts_annotation(param):
                annotated_slots += 1

        total_slots += 1
        if has_return_type:
            annotated_slots += 1

        if body_tok == "=>":
            body_start = body_tok_idx + 2
            while body_start < len(stripped) and stripped[body_start].isspace():
                body_start += 1
            if body_start < len(stripped) and stripped[body_start] == "{":
                end_brace = _match_balanced(stripped, body_start, "{", "}")
                if end_brace != -1:
                    fn_lengths.append(max(1, stripped[body_start : end_brace + 1].count("\n") + 1))
            else:
                depth = 0
                end_expr = body_start
                while end_expr < len(stripped):
                    ch = stripped[end_expr]
                    if ch in "([{":
                        depth += 1
                    elif ch in ")]}":
                        depth = max(0, depth - 1)
                    elif depth == 0 and ch in {";", "\n"}:
                        break
                    end_expr += 1
                fn_lengths.append(max(1, stripped[body_start:end_expr].count("\n") + 1))
        elif body_tok == "{":
            end_brace = _match_balanced(stripped, body_tok_idx, "{", "}")
            if end_brace != -1:
                fn_lengths.append(max(1, stripped[body_tok_idx : end_brace + 1].count("\n") + 1))

    type_cov = round((annotated_slots / total_slots) * 100.0, 1) if total_slots > 0 else 0.0
    avg_fn_len = sum(fn_lengths) / len(fn_lengths) if fn_lengths else float(loc)
    maintainability = _compute_maintainability(loc, complexity, avg_fn_len)
    return complexity, type_cov, maintainability


def _analyze_sql_metrics(source: str) -> tuple[int, float, float]:
    """Compute complexity, ANSI cast/COALESCE coverage %, and maintainability for SQL."""
    loc = _count_non_blank_lines(source)
    branches = len(
        re.findall(
            r"\b(?:WHERE|AND|OR|WHEN|HAVING|UNION|INTERSECT|EXCEPT)\b",
            source,
            flags=re.IGNORECASE,
        )
    )
    # Count correlated nested SELECTs outside top-level statement
    nested_selects = max(0, len(re.findall(r"\bSELECT\b", source, flags=re.IGNORECASE)) - 1)
    complexity = max(1, 1 + branches + nested_selects)

    ansi_exprs = len(
        re.findall(
            r"\b(?:COALESCE|CAST\s*\(|INNER\s+JOIN|LEFT\s+JOIN|RIGHT\s+JOIN|FULL\s+JOIN)\b",
            source,
            flags=re.IGNORECASE,
        )
    )
    legacy_exprs = len(
        re.findall(
            r"\b(?:IFNULL|NVL|DATETIME)\s*\(|`[A-Za-z_][\w]*`",
            source,
            flags=re.IGNORECASE,
        )
    )
    total_slots = ansi_exprs + legacy_exprs
    type_cov = round((ansi_exprs / total_slots) * 100.0, 1) if total_slots > 0 else 100.0
    maintainability = _compute_maintainability(loc, complexity, float(loc))
    return complexity, type_cov, maintainability


def _analyze_enterprise_metrics(source: str, *, kind: str) -> tuple[int, float, float]:
    """Compute cyclomatic complexity, modern type/API coverage %, and maintainability for Java/C#."""
    stripped = _strip_js_comments_and_strings(source)
    loc = _count_non_blank_lines(source)
    branches = (
        len(_JS_BRANCH_RE.findall(stripped))
        + len(_JS_LOGICAL_RE.findall(stripped))
        + len(_JS_TERNARY_RE.findall(stripped))
    )
    complexity = max(1, 1 + branches)

    if kind == "java":
        modern_hits = len(
            re.findall(
                r"\b(?:record|List\s*<|Map\s*<|ArrayList\s*<|HashMap\s*<|LocalDate|DateTimeFormatter|Instant)\b|->",
                source,
            )
        )
        legacy_hits = len(
            re.findall(
                r"\b(?:Vector|Hashtable|SimpleDateFormat|java\.util\.Date|new\s+Date\s*\()\b|new\s+Comparator\s*<",
                source,
            )
        )
    else:
        modern_hits = len(
            re.findall(
                r"\b(?:record|List\s*<|Dictionary\s*<|HttpClient|async|await|Task<)\b|namespace\s+[A-Za-z_][A-Za-z0-9_.]*\s*;",
                source,
            )
        )
        legacy_hits = len(
            re.findall(
                r"\b(?:ArrayList|Hashtable|WebClient|HttpWebRequest)\b|\.Result\b|\.Wait\s*\(\s*\)",
                source,
            )
        )

    total_slots = modern_hits + legacy_hits
    type_cov = round((modern_hits / total_slots) * 100.0, 1) if total_slots > 0 else 100.0
    maintainability = _compute_maintainability(loc, complexity, float(loc))
    return complexity, type_cov, maintainability


def compute_quality_scorecard(
    legacy_code: str,
    modernized_code: str,
    is_js: bool,
    is_sql: bool = False,
    *,
    is_java: bool = False,
    is_dotnet: bool = False,
) -> QualityScorecard:
    """Compute cyclomatic complexity, type annotation coverage %, and maintainability before/after."""
    if is_java:
        before_cc, before_types, before_mi = _analyze_enterprise_metrics(legacy_code, kind="java")
        after_cc, after_types, after_mi = _analyze_enterprise_metrics(modernized_code, kind="java")
    elif is_dotnet:
        before_cc, before_types, before_mi = _analyze_enterprise_metrics(legacy_code, kind="dotnet")
        after_cc, after_types, after_mi = _analyze_enterprise_metrics(modernized_code, kind="dotnet")
    else:
        analyzer = (
            _analyze_sql_metrics
            if is_sql
            else _analyze_js_ts_metrics
            if is_js
            else _analyze_python_metrics
        )
        before_cc, before_types, before_mi = analyzer(legacy_code)
        after_cc, after_types, after_mi = analyzer(modernized_code)
    delta_pct = round(((after_cc - before_cc) / before_cc) * 100.0, 1)

    return QualityScorecard(
        before_complexity=before_cc,
        after_complexity=after_cc,
        complexity_delta_pct=delta_pct,
        before_type_coverage_pct=before_types,
        after_type_coverage_pct=after_types,
        before_maintainability=before_mi,
        after_maintainability=after_mi,
    )
