import argparse
import asyncio
import json
import os
import sys
import uuid
from pathlib import Path
from dotenv import load_dotenv

from app.core.tenant import TenantContext, resolve_tenant_context
from app.services.modernizer import (
    ModernizationReport,
    ModernizerServiceError,
    ParityCheckResult,
    modernize_and_verify_module,
)
from app.services.policy_engine import (
    PolicyConfig,
    PolicyParseError,
    parse_policy_yaml,
)
from app.services.repo_scanner import RepoScanResponse, scan_directory_sync


def _format_ascii_table(scan_result: RepoScanResponse) -> str:
    """Render a clean pure-ASCII topological scan table for terminal and CI logs."""
    headers = ["Order", "File", "Lang", "Lines", "Risk", "Deps"]
    rows: list[list[str]] = []
    for entry in scan_result.files:
        rows.append(
            [
                str(entry.modernization_order),
                entry.relative_path,
                entry.language,
                str(entry.line_count),
                str(entry.risk_score),
                str(len(entry.dependencies)),
            ]
        )

    widths = [len(h) for h in headers]
    for row in rows:
        for idx, val in enumerate(row):
            widths[idx] = max(widths[idx], len(val))

    border = "+" + "+".join("-" * (w + 2) for w in widths) + "+"
    header_line = "| " + " | ".join(headers[i].ljust(widths[i]) for i in range(len(headers))) + " |"
    lines = [border, header_line, border]
    for row in rows:
        lines.append("| " + " | ".join(row[i].ljust(widths[i]) for i in range(len(row))) + " |")
    lines.append(border)
    return "\n".join(lines)


def _build_cli_failure_report(
    file_path: str,
    legacy_code: str,
    target_runtime: str,
    detail: str,
    tenant: TenantContext | None = None,
) -> ModernizationReport:
    active_tenant = tenant or TenantContext()
    return ModernizationReport(
        run_id=uuid.uuid4().hex[:12],
        org_id=active_tenant.org_id,
        workspace_id=active_tenant.workspace_id,
        actor=active_tenant.actor,
        file_path=file_path,
        target_runtime=target_runtime,
        module_summary=detail,
        valid_citations=[],
        rejected_citations=[],
        unified_diff="",
        modernized_code=legacy_code,
        characterization_tests="",
        migration_notes=[detail],
        parity=ParityCheckResult(
            baseline_exit_code=1,
            modernized_exit_code=1,
            baseline_stdout="",
            modernized_stdout="",
            stdout_exact_match=False,
            tests_passed=False,
            parity_verified=False,
            runner_backend="local_isolated_subprocess",
            test_output=detail,
        ),
        attempts=[],
        gcp_sync_status="skipped",
        status="PARITY_FAILED",
    )


async def _verify_scanned_repo(
    scan_result: RepoScanResponse,
    policy: PolicyConfig | None = None,
    tenant: TenantContext | None = None,
) -> tuple[list[dict[str, object]], int, int]:
    """Run parity verification in topological order across all scanned modules."""
    active_tenant = tenant or TenantContext()
    repo_files = {entry.relative_path: entry.source_code for entry in scan_result.files}
    total = len(scan_result.files)
    verified_count = 0
    failed_count = 0
    reports_payload: list[dict[str, object]] = []

    _lang_runtime_map = {
        "python": "Python 3.12",
        "javascript": "Node 22 + TypeScript",
        "java": "java21",
        "csharp": "dotnet8",
    }

    for idx, entry in enumerate(scan_result.files, start=1):
        target_runtime = _lang_runtime_map.get(entry.language, "Python 3.12")
        run_id = uuid.uuid4().hex[:12]
        try:
            report = await modernize_and_verify_module(
                run_id=run_id,
                file_path=entry.relative_path,
                legacy_code=entry.source_code,
                target_runtime=target_runtime,
                repo_files=repo_files,
                policy=policy,
                tenant=active_tenant,
            )
        except ModernizerServiceError as exc:
            report = _build_cli_failure_report(
                entry.relative_path,
                entry.source_code,
                target_runtime,
                exc.detail,
                tenant=active_tenant,
            )

        policy_ok = (
            report.policy_evaluation.passed
            if report.policy_evaluation is not None
            else True
        )
        passed = report.parity.parity_verified and report.status == "VERIFIED_PARITY" and policy_ok
        if passed:
            verified_count += 1
        else:
            failed_count += 1

        card = report.quality_scorecard
        delta_str = f"{card.complexity_delta_pct:+.1f}%" if card is not None else "N/A"
        policy_suffix = ""
        if report.policy_evaluation is not None:
            if report.policy_evaluation.passed:
                policy_suffix = " | policy=PASS"
            else:
                rules = ",".join(v.rule for v in report.policy_evaluation.violations)
                policy_suffix = f" | policy=FAIL({rules})"
        print(
            f"[{idx}/{total}] {entry.relative_path} -> {report.status} | "
            f"attempts={len(report.attempts)} | complexity_delta={delta_str}{policy_suffix}"
        )
        reports_payload.append(report.model_dump())

    return reports_payload, verified_count, failed_count


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="baselinex",
        description="BaseLineX headless CI/CD legacy scanner and parity verifier.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    scan_cmd = subparsers.add_parser(
        "scan",
        help="Scan a directory in topological order and optionally verify parity.",
    )
    scan_cmd.add_argument("target_dir", help="Target directory containing legacy source modules.")
    scan_cmd.add_argument(
        "--verify",
        action="store_true",
        help="Execute modernization and baseline parity verification on every scanned file.",
    )
    scan_cmd.add_argument(
        "--offline",
        action="store_true",
        help="Force deterministic offline mode without external LLM calls.",
    )
    scan_cmd.add_argument(
        "--json-out",
        default=None,
        help="Optional path to write structured JSON scan/verification output.",
    )
    scan_cmd.add_argument(
        "--max-files",
        type=int,
        default=None,
        help="Maximum number of source files to include in the scan.",
    )
    scan_cmd.add_argument(
        "--policy",
        default=None,
        help="Optional path to a .baselinex.yml Policy-as-Code compliance file.",
    )
    scan_cmd.add_argument(
        "--org-id",
        default=None,
        help="Optional tenant organization identifier (defaults to org_default).",
    )
    scan_cmd.add_argument(
        "--workspace-id",
        default=None,
        help="Optional tenant workspace identifier (defaults to ws_default).",
    )
    scan_cmd.add_argument(
        "--actor",
        default=None,
        help="Optional actor identifier attributed to CLI runs (defaults to local_dev).",
    )
    return parser


def _write_json_output(out_path: str, payload: dict[str, object]) -> None:
    dest = Path(out_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _run_scan(args: argparse.Namespace) -> int:
    try:
        tenant = resolve_tenant_context(
            org_id=getattr(args, "org_id", None),
            workspace_id=getattr(args, "workspace_id", None),
            actor=getattr(args, "actor", None),
        )
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    if args.max_files is not None and args.max_files <= 0:
        print("Error: --max-files must be a positive integer.", file=sys.stderr)
        return 2

    target_dir = Path(args.target_dir).resolve()
    if not target_dir.exists() or not target_dir.is_dir():
        print(f"Error: target directory does not exist: {target_dir}", file=sys.stderr)
        return 2

    policy_cfg: PolicyConfig | None = None
    if getattr(args, "policy", None):
        policy_path = Path(args.policy).resolve()
        if not policy_path.is_file():
            print(f"Error: policy file does not exist: {policy_path}", file=sys.stderr)
            return 2
        try:
            policy_cfg = parse_policy_yaml(policy_path.read_text(encoding="utf-8"))
        except (OSError, PolicyParseError) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2

    scan_result = scan_directory_sync(target_dir, max_files=args.max_files)
    if scan_result.total_files == 0:
        print(f"No .py, .js, .java, or .cs source files found under {target_dir}")
        if args.json_out:
            _write_json_output(
                args.json_out,
                {
                    "target_dir": str(target_dir),
                    "org_id": tenant.org_id,
                    "workspace_id": tenant.workspace_id,
                    "actor": tenant.actor,
                    "total_files": 0,
                    "verified_count": 0,
                    "failed_count": 0,
                    "scan": scan_result.model_dump(),
                    "reports": [],
                },
            )
        return 0

    print(
        f"BaseLineX Scan: {target_dir} ({scan_result.total_files} file(s), "
        f"{len(scan_result.dependency_edges)} edge(s), org={tenant.org_id}, ws={tenant.workspace_id})"
    )
    print(_format_ascii_table(scan_result))

    if not args.verify:
        if args.json_out:
            _write_json_output(
                args.json_out,
                {
                    "target_dir": str(target_dir),
                    "org_id": tenant.org_id,
                    "workspace_id": tenant.workspace_id,
                    "actor": tenant.actor,
                    "total_files": scan_result.total_files,
                    "scan": scan_result.model_dump(),
                },
            )
        return 0

    prev_offline = os.environ.get("BASELINEX_OFFLINE_MODE")
    if args.offline:
        os.environ["BASELINEX_OFFLINE_MODE"] = "true"
    try:
        reports_payload, verified_count, failed_count = asyncio.run(
            _verify_scanned_repo(scan_result, policy=policy_cfg, tenant=tenant)
        )
    finally:
        if args.offline:
            if prev_offline is None:
                os.environ.pop("BASELINEX_OFFLINE_MODE", None)
            else:
                os.environ["BASELINEX_OFFLINE_MODE"] = prev_offline

    print(
        f"Summary: {verified_count} passed parity, {failed_count} failed parity "
        f"(total {scan_result.total_files})."
    )
    if args.json_out:
        _write_json_output(
            args.json_out,
            {
                "target_dir": str(target_dir),
                "org_id": tenant.org_id,
                "workspace_id": tenant.workspace_id,
                "actor": tenant.actor,
                "total_files": scan_result.total_files,
                "verified_count": verified_count,
                "failed_count": failed_count,
                "scan": scan_result.model_dump(),
                "reports": reports_payload,
            },
        )
    return 0 if failed_count == 0 else 1


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command == "scan":
        return _run_scan(args)
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
