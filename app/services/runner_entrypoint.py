"""Run one verification task inside a disposable network-disabled container."""
import sys

from app.services.runner_client import MAX_RUNNER_REQUEST, MAX_RUNNER_RESPONSE, RunnerRequest


def main() -> int:
    from app.services import modernizer
    from app.services.security_gate import build_safe_sandbox_env
    from app.services.tracer import capture_python_execution_trace_sync

    try:
        raw = sys.stdin.buffer.read(MAX_RUNNER_REQUEST + 1)
        if len(raw) > MAX_RUNNER_REQUEST:
            return 2
        job = RunnerRequest.model_validate_json(raw)
        if job.operation == "trace":
            if job.runtime != "python":
                return 2
            result = capture_python_execution_trace_sync(
                job.legacy_code, job.modernized_code,
                env=build_safe_sandbox_env(), parity_verified=job.parity_verified,
                file_path=job.file_path, repo_files=job.repo_files,
            )
        elif job.operation == "observe":
            result = modernizer.observe_source_sync(job.legacy_code, job.file_path, job.repo_files, job.runtime)
        else:
            runner = {
                "python": modernizer._execute_python_parity_sync,
                "node": modernizer._execute_node_parity_sync,
                "sql": modernizer._execute_sql_parity_sync,
                "java": modernizer._execute_java_parity_sync,
                "dotnet": modernizer._execute_dotnet_parity_sync,
            }[job.runtime]
            result = runner(job.legacy_code, job.modernized_code, job.test_code,
                            job.file_path, job.repo_files,
                            **({"baseline_repo_files": job.baseline_repo_files} if job.baseline_repo_files is not None and job.runtime in {"python", "node"} else {}))
        output = result.model_dump_json().encode("utf-8")
        if len(output) > MAX_RUNNER_RESPONSE:
            return 2
        sys.stdout.buffer.write(output)
        return 0
    except Exception:
        # Never print submitted code, exception details or credentials.
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
