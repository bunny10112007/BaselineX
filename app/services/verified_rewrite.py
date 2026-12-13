"""Recover a prior candidate, never a prior parity verdict, within one actor/workspace."""
import hashlib
import re

from app.core.db import _get_audit_db_path, database_session, storage_exists
from app.core.tenant import TenantContext
from app.services.receipt_store import _ensure_receipts_table
from app.services.security_gate import redact_secrets


def _restore_candidate(source: str, patch: str, expected_hash: str) -> str | None:
    if not patch:
        return source if hashlib.sha256(source.encode()).hexdigest() == expected_hash else None
    lines = patch.splitlines(keepends=True)
    if len(lines) < 3 or not lines[0].startswith('--- ') or not lines[1].startswith('+++ '):
        return None
    original = source.splitlines(keepends=True)
    output = []
    cursor = 0
    index = 2
    while index < len(lines):
        header = re.match(r'^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@', lines[index])
        if not header:
            return None
        old_start, old_count, new_start, new_count = header.groups()
        old_count = int(old_count) if old_count is not None else 1
        new_count = int(new_count) if new_count is not None else 1
        start = int(old_start) - (1 if old_count else 0)
        if start < cursor or start > len(original):
            return None
        output.extend(original[cursor:start])
        cursor = start
        if len(output) != int(new_start) - (1 if new_count else 0):
            return None
        removed = added = 0
        index += 1
        while index < len(lines) and not lines[index].startswith('@@ '):
            line = lines[index]
            prefix, content = line[:1], line[1:]
            if prefix in (' ', '-'):
                if cursor >= len(original) or original[cursor] != content:
                    return None
                cursor += 1
                removed += 1
            if prefix in (' ', '+'):
                output.append(content)
                added += 1
            if prefix not in (' ', '+', '-'):
                return None
            index += 1
        if (removed, added) != (old_count, new_count):
            return None
    output.extend(original[cursor:])
    candidate = ''.join(output)
    return candidate if hashlib.sha256(candidate.encode()).hexdigest() == expected_hash else None


def find_verified_rewrite(tenant: TenantContext, file_path: str, source: str, runtime: str) -> str | None:
    """Return only exact-source, receipt-bound candidates; callers must execute fresh checks."""
    _, secrets, _ = redact_secrets(source, file_path)
    if secrets or '__BASELINEX_' in source:
        return None
    path = _get_audit_db_path()
    if not storage_exists(path):
        return None
    try:
        with database_session(path) as conn:
            _ensure_receipts_table(conn)
            rows = conn.execute('''
                SELECT a.unified_diff, r.display_candidate_sha256
                FROM modernization_runs a JOIN verification_receipts r
                  ON a.run_id = r.run_id AND a.org_id = r.org_id
                  AND a.workspace_id = r.workspace_id AND a.file_path = r.file_path
                WHERE a.org_id = ? AND a.workspace_id = ? AND a.actor = ?
                  AND a.file_path = ? AND a.target_runtime = ? AND r.source_sha256 = ?
                  AND a.status = 'VERIFIED_PARITY' AND a.parity_verified = 1
                  AND r.outcome = 'pass' AND r.policy_passed = 1
                  AND r.cases_run > 0 AND r.cases_run = r.cases_passed
                ORDER BY a.created_at DESC LIMIT 10
            ''', (tenant.org_id, tenant.workspace_id, tenant.actor, file_path, runtime,
                  hashlib.sha256(source.encode()).hexdigest())).fetchall()
    except Exception:
        # A recovery lookup must never expose database credentials or replace
        # the original provider error when no usable history is available.
        return None
    for row in rows:
        candidate = _restore_candidate(source, row['unified_diff'], row['display_candidate_sha256'])
        if candidate is not None and '__BASELINEX_' not in candidate:
            _, candidate_secrets, _ = redact_secrets(candidate, file_path)
            if not candidate_secrets:
                return candidate
    return None
