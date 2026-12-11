import hashlib
import json
import re
import sqlite3
import time
import tracemalloc
from contextlib import closing
from typing import Any

_SEED_SCHEMA_AND_DATA = """
CREATE TABLE customers (
    id INTEGER PRIMARY KEY,
    account_name TEXT NOT NULL,
    region TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE invoices (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL,
    tier TEXT,
    status TEXT,
    subtotal_cents INTEGER NOT NULL,
    discount_cents INTEGER,
    issued_at TEXT NOT NULL
);

CREATE TABLE payments (
    id INTEGER PRIMARY KEY,
    invoice_id INTEGER NOT NULL,
    amount_cents INTEGER NOT NULL,
    paid_at TEXT NOT NULL
);

INSERT INTO customers (id, account_name, region, created_at) VALUES
    (101, 'Acme Freight LLC', 'us-east', '2025-01-10 08:00:00'),
    (102, 'Northstar Ops', 'eu-west', '2025-02-14 11:30:00'),
    (103, 'Vertex Retail', 'us-west', '2025-03-01 15:45:00');

INSERT INTO invoices (id, customer_id, tier, status, subtotal_cents, discount_cents, issued_at) VALUES
    (1001, 101, 'enterprise', 'paid', 250000, 25000, '2026-01-15 09:30:00'),
    (1002, 101, NULL, 'open', 84000, NULL, '2026-02-01 14:15:00'),
    (1003, 102, 'growth', 'open', 120000, 10000, '2026-02-10 10:00:00'),
    (1004, 103, 'standard', 'void', 50000, 0, '2026-02-12 16:45:00');

INSERT INTO payments (id, invoice_id, amount_cents, paid_at) VALUES
    (5001, 1001, 150000, '2026-01-16 12:00:00'),
    (5002, 1001, 75000, '2026-01-20 12:00:00'),
    (5003, 1003, 60000, '2026-02-11 09:15:00');
"""

_CAST_TS_RE = re.compile(
    r"\bCAST\s*\(\s*([^)]+?)\s+AS\s+TIMESTAMP(?:TZ)?\s*\)",
    re.IGNORECASE,
)
_PG_TS_COLON_RE = re.compile(
    r"([A-Za-z0-9_.\"`]+)\s*::\s*TIMESTAMP(?:TZ)?\b",
    re.IGNORECASE,
)
_PG_INT_COLON_RE = re.compile(
    r"([A-Za-z0-9_.\"`]+)\s*::\s*(?:BIGINT|INTEGER|INT|SMALLINT)\b",
    re.IGNORECASE,
)
_PG_TEXT_COLON_RE = re.compile(
    r"([A-Za-z0-9_.\"`]+)\s*::\s*(?:TEXT|VARCHAR(?:\(\d+\))?)\b",
    re.IGNORECASE,
)
_PG_NUMERIC_COLON_RE = re.compile(
    r"([A-Za-z0-9_.\"`]+)\s*::\s*(?:NUMERIC|DECIMAL|REAL|DOUBLE PRECISION)(?:\(\d+(?:,\s*\d+)?\))?\b",
    re.IGNORECASE,
)


def _normalize_sql_tokens(pg_sql: str) -> str:
    """Translate PostgreSQL dialect constructs cleanly into an executable SQLite projection."""
    out = pg_sql
    out = _CAST_TS_RE.sub(r"DATETIME(\1)", out)
    out = _PG_TS_COLON_RE.sub(r"DATETIME(\1)", out)
    out = _PG_INT_COLON_RE.sub(r"CAST(\1 AS INTEGER)", out)
    out = _PG_TEXT_COLON_RE.sub(r"CAST(\1 AS TEXT)", out)
    out = _PG_NUMERIC_COLON_RE.sub(r"CAST(\1 AS REAL)", out)
    out = re.sub(r"\bSTRING_AGG\s*\(", "GROUP_CONCAT(", out, flags=re.IGNORECASE)
    out = re.sub(r"\bILIKE\b", "LIKE", out, flags=re.IGNORECASE)
    out = re.sub(r"\bNOW\s*\(\s*\)", "CURRENT_TIMESTAMP", out, flags=re.IGNORECASE)
    out = re.sub(r"\bTRUE\b", "1", out, flags=re.IGNORECASE)
    out = re.sub(r"\bFALSE\b", "0", out, flags=re.IGNORECASE)
    out = re.sub(r"\bNULLS\s+(?:FIRST|LAST)\b", "", out, flags=re.IGNORECASE)
    return out


def normalize_postgres_for_sqlite_exec(pg_sql: str) -> str:
    protected = re.compile(r"('(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|--[^\n]*|/\*.*?\*/)", re.DOTALL)
    return "".join(part if i % 2 else _normalize_sql_tokens(part)
                   for i, part in enumerate(protected.split(pg_sql)))


def _split_sql_statements(sql_text: str) -> list[str]:
    statements: list[str] = []
    buf: list[str] = []
    in_single = False
    in_double = False
    in_line_comment = False
    i = 0
    n = len(sql_text)
    while i < n:
        ch = sql_text[i]
        nxt = sql_text[i + 1] if i + 1 < n else ""
        if in_line_comment:
            buf.append(ch)
            if ch == "\n":
                in_line_comment = False
            i += 1
            continue
        if not in_single and not in_double and ch == "-" and nxt == "-":
            in_line_comment = True
            buf.append(ch)
            i += 1
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == ";" and not in_single and not in_double:
            stmt = "".join(buf).strip()
            if stmt:
                statements.append(stmt)
            buf.clear()
            i += 1
            continue
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        statements.append(tail)
    return statements


def _run_sql_in_memory(sql_text: str) -> tuple[int, str, float, int]:
    """Execute SQL statements in a seeded in-memory sqlite3 DB and return canonical JSON result rows."""
    statements = _split_sql_statements(sql_text)
    if not statements:
        return 1, "SQL error: no executable statements found.", 0.01, 1

    tracemalloc.start()
    t0 = time.perf_counter()
    try:
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.executescript(_SEED_SCHEMA_AND_DATA)
            initial_state = tuple(conn.iterdump())
            result_sets: list[dict[str, Any]] = []
            for stmt in statements:
                cur = conn.execute(stmt)
                if cur.description is not None:
                    cols = [desc[0] for desc in cur.description]
                    rows = [list(row) for row in cur.fetchall()]
                    result_sets.append({"columns": cols, "rows": rows})
                cur.close()
            final_state = tuple(conn.iterdump())
            if final_state != initial_state:
                digest = hashlib.sha256(json.dumps(final_state).encode()).hexdigest()
                result_sets.append({"database_state_sha256": digest})
        duration_ms = max(0.01, round((time.perf_counter() - t0) * 1000.0, 2))
        _, peak = tracemalloc.get_traced_memory()
        peak_kb = max(1, peak // 1024)
        if not result_sets:
            return 0, json.dumps({"columns": [], "rows": []}), duration_ms, peak_kb
        payload = result_sets[-1] if len(result_sets) == 1 else result_sets
        return 0, json.dumps(payload, ensure_ascii=False), duration_ms, peak_kb
    except sqlite3.Error as exc:
        duration_ms = max(0.01, round((time.perf_counter() - t0) * 1000.0, 2))
        _, peak = tracemalloc.get_traced_memory()
        return 1, f"SQLite parity execution error: {exc}", duration_ms, max(1, peak // 1024)
    finally:
        tracemalloc.stop()
