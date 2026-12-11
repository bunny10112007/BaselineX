# Person A handoff: verification and behavioral evidence

Scope: verification services/tests only. GitHub routes, publication code, frontend, shared API enums and contract snapshots were not changed.

## Implemented

- Python boundary comparisons execute baseline and candidate in separate interpreters using separate temporary source snapshots. The supervisor reads baseline observations before starting candidate code and compares JSON-safe typed results outside those workers. A candidate changing `sys.modules['legacy_mod']` no longer changes the observed baseline.
- Supported top-level async Python functions are awaited and receive boundary cases. Missing functions, malformed/incomplete observations and worker failures cannot produce a pass.
- Empty stdout plus zero independent callable cases produces `PARITY_FAILED` with `INSUFFICIENT_EVIDENCE` in test output. Import success is not behavioral verification. Library-only Node candidates now remain unverified until a callable observation harness is implemented. Non-empty stdout still establishes only the observed CLI behavior.
- Python golden exports embed the redacted baseline fixture and execute their characterization assertions. Missing required baseline fixtures fail explicitly instead of silently suppressing assertions.
- Node golden exports execute both the stdout contract and the actual characterization suite against a baseline fixture and the checked-out candidate. Assertions are no longer comments. The nested Node test context is cleared for child execution so the child suite actually runs.
- Native Java/.NET observations no longer set tests/behavior verified merely from stdout equality: supplied characterization suites are currently not executed, so these flags remain false with an explicit native-test limitation. This is fail-closed behavior, not a new native test harness.
- Cancellation during reservation waits for a late reservation and releases it without recording verified usage.

## Internal interface for Person B

`modernize_and_verify_module(..., repo_files=head_files, baseline_repo_files=base_files, candidate_code=head_source)` now accepts an optional `baseline_repo_files` keyword. It is supported for Python/Node execution. `repo_files` remains the candidate/head dependency snapshot; the new field is the baseline dependency snapshot. Do not pass only changed files and claim repository-wide parity: both maps must represent the required dependencies at their own immutable revisions.

The optional field is carried through `RunnerRequest`, the gateway's independent observations and the Python/Node worker. The public request schemas and shared status/scope enum values are unchanged. **Deploy API, gateway and runner image together**: older strict-schema workers may reject the new internal request field.

Python tracing is not produced when an explicit baseline dependency snapshot is provided, because the current tracer supports only one context. Do not display a missing trace as evidence that no divergence exists.

The separate-context hook is implemented and tested, but **GitHub fetching/call sites remain Person B's responsibility**. G2 is not closed end-to-end until B supplies both revisions and tests the actual PR path.

`build_golden_test_code(..., baseline_code=...)` adds an optional internal keyword. The normal modernization report already supplies the baseline and carries the complete generated artifact. B should transport that exact artifact. If B regenerates tests from a report without the original baseline, the output must fail explicitly rather than silently lose assertions. Secret-containing baseline/candidate placeholders still require controlled restoration from trusted original source before deployment; never insert raw credentials into audit output.

## Person C display changes needed

Keep existing API status values. Display `INSUFFICIENT_EVIDENCE` as an unverified outcome with the reason; zero cases must not show a green coverage badge. Native Java/.NET test results remain unverified. Library-only offline JavaScript batches can now pause legitimately instead of falsely reporting every module verified.

## Regression coverage

New tests cover the shared-module mutation bypass through both local and actual gateway orchestration (with mocked container transport), changed async function answers, Node import-only false passes, exported Python/Node assertions catching a wrong answer, distinct baseline/head dependency snapshots and cancellation during reservation.

Existing native and demo-batch expectations were corrected where they previously expected unsupported verified outcomes. The approved public API contract remains unchanged.

## Remaining limits

Separate interpreters address the reproduced shared-module-state bypass. They are not a proof of hostile-code containment or mathematical equivalence. Real Docker/gVisor isolation still requires deployed testing. The generated test suite can sample only selected behavior, and external effects/dependency completeness need controlled fixtures.

Person B still owns server-bound receipts, stale-base rejection, manual-source Check Run restrictions, current repository access and PR artifact identity. Person C still owns UI/deployment integration and submission validation.

## Validation

Full backend suite: **258 passed** in 101.70 seconds. After the final Node golden-output adjustment, the 13 export/verification regression tests also passed. The public API contract check and Git whitespace checks passed. No frontend files changed. Real Docker/gVisor execution remains untested; gateway regressions used the real worker orchestration with a mocked container transport.
