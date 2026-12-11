# Team integration contracts — submission v1

Owner: Person C, integrator. A = verification, B = GitHub/publication, C = frontend/integration. Deadline: 8:00 pm IST, 11 December 2026. Read with [submission plan](/home/satwik/projects/hackathons/baselinex/BaselineX/docs/SUBMISSION_PLAN.md).

## 1. Current API wire contract is executable

The approved current wire shapes are captured in [api-v1.json](/home/satwik/projects/hackathons/baselinex/BaselineX/docs/contracts/api-v1.json). This captures the complete published OpenAPI document; it is not a claim that all authorization, status codes or semantics are represented by OpenAPI.

Run from the repository root:

```sh
uv run python scripts/check_contracts.py
uv run pytest -q
npm --prefix frontend run build
```

CI runs the contract check before tests. The pytest suite also compares the snapshot. GitHub connection responses now have explicit Pydantic response models and shared frontend types.

Only C may deliberately regenerate an approved schema after A/B agree on the payload and update callers/tests:

```sh
uv run python scripts/check_contracts.py --write
```

Do not run `--write` merely to make a failing check pass. New routes are included automatically in the full OpenAPI snapshot. A snapshot detects drift, not incorrect implementation.

## 2. Authentication and credential invariants

- Protected routes continue to use the existing authentication dependency. Session users determine organization/workspace scope; headers do not override them.
- User GitHub connections require a user session. Operator API keys are not user connection identities.
- GET connection returns `{ "connected": true, "login": "example-user" }` or `{ "connected": false, "login": null }`. Never return a credential.
- Repository list returns `{ "repositories": [{ "full_name": "owner/repo", "default_branch": "main", "private": false }], "page": 1, "has_more": false }`.
- A saved GitHub token is encrypted at rest and checked for current repository access before use. No token enters an evidence record, PR body or screenshot. Cloud connections require the stable operator encryption key.
- LLM request keys may override the operator key; absence of an API key is not automatically an error in offline mode. Cloud provider destinations remain operator-controlled.
- No teammate changes allowlist or signup policy during a recording without rechecking/revoking affected sessions.

## 3. Existing result and SSE compatibility

Current `ModernizationReport.status` values stay `VERIFIED_PARITY`, `PARITY_FAILED`, `CITATION_ERROR`. Existing runtime scope values stay `executable`, `sqlite_projection`, `structural_only` until C coordinates an explicit schema change.

Semantic corrections must be truthful: insufficient behavior cannot be green merely because an import worked. While the old status vocabulary remains, use `PARITY_FAILED` plus a clear detail for insufficient/unavailable evidence; do not invent a verified result. C may approve a new additive evidence object with the states below without renaming old fields.

SSE remains UTF-8 `event: <name>\ndata: <JSON>\n\n`. Retain `file_started`, `file_completed`, `batch_paused`, `batch_finished`. Preserve existing payload keys used by the frontend. Errors after stream start use a typed event; do not silently close as a successful batch. Disconnect handling must release job/quota resources.

## 4. Integrated behavioral-evidence contract

A produces independent observations; B owns their server-side storage and publication lookup; C owns the shared model and display types. The integrated API uses this shape:

```json
{
  "schema_version": 1,
  "receipt_id": "server-generated-id",
  "run_id": "server-run-id",
  "org_id": "server-session-org",
  "workspace_id": "server-session-workspace",
  "file_path": "billing/tax.py",
  "repo_full_name": "owner/demo-repo",
  "base_commit_sha": "immutable-git-commit-sha-or-null",
  "source_sha256": "hash-of-exact-original-utf8-bytes",
  "display_candidate_sha256": "hash-of-redacted-display-candidate",
  "candidate_sha256": "hash-of-exact-deployable-candidate",
  "tests_sha256": "hash-of-executed-test-artifact",
  "baseline_snapshot_sha256": "hash-of-baseline-repository-snapshot",
  "candidate_snapshot_sha256": "hash-of-candidate-repository-snapshot",
  "runtime": "python",
  "verification_scope": "independent_callable_cases",
  "outcome": "pass",
  "cases_run": 50,
  "cases_passed": 50,
  "policy_passed": true,
  "runner_revision": "runner-build-id",
  "created_at": "UTC-ISO8601"
}
```

These fields are now returned and persisted by the integrated implementation. `repo_full_name` and `base_commit_sha` may be null for local source analysis; that receipt alone cannot establish the identity of a remote revision. Server storage binds receipt IDs to the authenticated tenant. A client cannot choose result fields or repair a receipt by posting modified JSON.

Outcome vocabulary: `pass`, `fail`, `insufficient`, `unavailable`. Scope examples: `independent_callable_cases`, `stdout_only`, `sqlite_projection`, `structural_only`. They describe different evidence, not different spellings of the same guarantee. Explicit schema changes are approved before C regenerates the API snapshot.

A behavior pass requires at least one meaningful exercised case, all required cases passing, intact evidence and no skipped required checks. Zero cases is insufficient. Stdout-only evidence must be displayed as stdout-only. A mathematical proof, code-coverage percentage, or probability of correctness is never inferred from a pass count.

Hash rules: SHA-256 of exact UTF-8 artifact bytes, with no hidden trim/newline conversion. Snapshot hashes cover sorted normalized relative paths plus file-byte hashes with unambiguous framing. Baseline and head include their own dependencies; neither reuses the other's map. Do not hash only displayed/redacted code and then claim those are the deployed bytes.

## 5. Service handoff contracts

- A supplies verification outcome and immutable artifact/snapshot identities to B. A does not edit B's storage or GitHub transport files.
- B supplies a storage interface in its own module: `save_receipt(tenant, receipt) -> receipt_id` and `get_receipt(tenant, receipt_id) -> server_receipt`. B sends C the exact implementation signature before A imports it. Unavailable storage must fail explicitly, not fall back to accepting posted receipts.
- B publication compares server receipt + current repository base/source + reconstructed deployable candidate. Candidate/base differences return 409. Only the current tenant may retrieve/use a receipt.
- A owns golden characterization generation. B specifies which immutable baseline fixture files must accompany the tests and transports those exact artifacts. No silent removal/commenting of assertions.
- C owns route wiring. A/B submit minimal call-site patches to C instead of editing the same route file concurrently.

If this full receipt interface is not integrated by 5:45 pm, use the conservative fallback: old report-based exports are unverified review drafts and cannot attach trusted verified badges; manual/prefetched analysis cannot publish trusted Check Runs. The fallback must be implemented and tested, not merely described in the UI.

## 6. Publication rules

- A branch/PR is created only after the user's explicit action in the app or an explicitly configured bot policy. No auto-merge.
- Never publish a trusted GitHub status for caller-supplied unrelated files and an unvalidated SHA.
- Recheck access for the connected token; receipt ownership does not grant repository permission.
- Preserve concurrent human changes. Use expected original hash/base revision; a current blob SHA alone is not proof that the candidate was verified against that content.
- A failed policy cannot appear as a successful verified migration. An unverified review draft is explicitly labelled as such.
- The module and optional tests shown to the user must be the same artifacts in the PR, after controlled secret restoration.

## 7. Error behavior

| Condition | Required behavior |
| --- | --- |
| Missing authentication | 401 from protected API; no automatic server-key fallback |
| Authenticated but unauthorized repository/workspace | 403 |
| Missing saved connection / expired connection / stale input / mismatched receipt | 409 with actionable reconnect/reverify instruction |
| Invalid or empty request/source | 422 with serializable field locations |
| Quota or concurrency limit | 429; no hidden local execution fallback |
| Missing required runner or encryption configuration | 503 |
| SQL projection / structural / zero exercised behavior | Explicit scope and incomplete/insufficient outcome; no unsupported native claim |

## 8. Contract tests that matter

A: wrong Node/async Python function cannot pass imports-only; shared-module mutation cannot alter the baseline; distinct dependencies stay distinct; invalid native test is not test success; cancelled quota reservation is released.

B: fake manual SHA cannot receive a trusted Check Run; altered candidate and stale base are rejected; another user cannot use a receipt or connection; exported behavioral test fails when the target is changed; real demo PR bytes match receipt.

C: frontend compiles against shared types; scope/counts/error states render honestly; empty source cannot reject an otherwise valid repo batch; cloud missing runner/key is a setup state; mock results never appear as live evidence.

## 9. Safe handoff

Each handoff includes commit SHA, owned files, contract changes, exact tests, mock/live scope and known issues. C records the integrated revision and reruns all three gate commands. Do not resolve a conflict by replacing another person's complete file. No ownership rule authorizes erasing the existing working tree.

## Integration update

`ManualPrFileInput.baseline_source` is additive and required for meaningful analysis of caller-supplied candidates. Missing original source produces an error result, never self-comparison. The UI supplies the original editor source and the proposed modernization together. Manual analysis never publishes a trusted Check Run. Live webhook publication requires a uniquely configured repository-to-workspace mapping through `BASELINEX_GITHUB_REPOSITORIES`, immutable base identity and passing server receipts. Snapshot hashes cover supplied context, which can be a partial changed-file set; they do not claim a complete repository checkout.

Parity results may include `runner_revision`; the gateway supplies its own revision through `BASELINEX_RUNNER_REVISION`. The public API does not substitute its Render deployment commit as the runner revision.
