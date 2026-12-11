# Audit remediation and readiness

The audit describes the pre-remediation working tree. This document describes the changes made afterward.

## Screenshot error

The batch request required every file's source to contain at least one character. Repository scans included empty Python package markers such as `__init__.py`; one empty entry rejected the entire batch with HTTP 422 before the stream started. The scanner now excludes empty modernization targets, the frontend filters empty entries defensively, and validation messages include the field location. Deploy the updated backend and frontend together.

A repository may still fail execution because its dependencies, external services, or required files are unavailable. Those failures must remain visible rather than being converted into verified results.

## Remediation coverage

| Audit finding | Change |
| --- | --- |
| 1. Mutable verification inputs | Workers reject input mutation. The cloud gateway compares observations from separate disposable baseline and candidate containers, outside the combined suite job. Local execution remains for trusted code only. |
| 2. Structural Java/.NET success | Structural checks never set verified/test-success flags. The runner image includes Java 21 and .NET 8 SDKs. Actual container builds and native SDK execution still require deployment validation. |
| 3. SQL literal normalization | Quoted strings, identifiers and comments are protected during normalization. API results and the UI explicitly identify SQLite projection scope; PostgreSQL execution is not claimed. |
| 4. Sibling secrets | All supplied repository sources contribute to output/retry scrubbing. |
| 5. Placeholder deployment | Apply and GitHub writes resolve placeholders against original source; unknown placeholders are rejected. Redaction alone no longer produces a security-bot commit. |
| 6. JavaScript format | Candidate verification uses the original extension. Offline JavaScript preserves its module format, and LLM instructions require compatible output. |
| 7. Security patch baseline | Original source and the fixed security candidate are compared directly; candidate auto-repair is disabled. Unsupported PHP remains unverified. |
| 8. Failed security PRs | Requested verification failures block publication with HTTP 409. Dry runs remain available for inspection. |
| 9. PR baseline | GitHub base source is fetched and compared with head source. Manual checks accept explicit baseline source; missing baselines fail. Webhook base commit SHAs are used when supplied. |
| 10. Partial PR coverage | Pagination beyond the inspected page marks the result incomplete. Skipped/capped/empty coverage cannot publish a successful check. The checker still deliberately caps workload. |
| 11. Upload allocation | Upload reads are bounded, ZIP expansion is checked before allocation and counted while streaming, and extraction runs off the event loop. |
| 12. Quotas | SQLite transactions reserve capacity per module and atomically settle verified successes. Failures release reservations; expired leases recover after crashes. |
| 13. Shadow execution | Default wrappers return the authoritative result without running candidate work. Explicit worker adapters enable asynchronous comparison. Python dispatch is bounded; telemetry accepts configured authentication. |
| 14. Validation HTTP 500 | Validation responses omit nonserializable exception context. |
| 15. Authentication persistence | Render uses one instance with a persistent disk. The Cloud Run script is blocked while auth/usage require local SQLite. Multi-instance deployment requires a shared database migration. |

## Deployment requirements

- The Render blueprint now uses **paid Starter hosting plus a persistent disk**. No deployment or paid resource was created during remediation.
- Build and provision the dedicated Docker/gVisor runner, configure its HTTPS URL and service token, and test real network/filesystem/resource restrictions. Cloud execution deliberately returns 503 without it.
- Configure an LLM key for AI refactoring. Offline mode provides deterministic behavior and may preserve the original code.
- Configure OAuth client credentials and the public callback URL if OAuth login is required.
- SQL verification remains a SQLite projection. Native Java/.NET execution checks program output; it is not a general proof of method equivalence.
- Generated shadow wrappers need an isolated worker adapter (`shadow_submit` in Python, `evaluateShadow` in JavaScript). Python telemetry reads `BASELINEX_SHADOW_API_KEY`; JavaScript accepts `apiKey` in proxy options. Worker infrastructure must provide external-effect isolation; do not point it at production databases.
- External GitHub writes, OAuth provider callbacks, GCP storage, Docker image builds, and deployed end-to-end workflows were not exercised locally.

Passing local tests and the frontend build establish repository-level behavior. They do not establish that an existing hosted revision has these changes or is ready for untrusted public execution.

## Local validation results

- Full backend suite: **243 passed** in 85.30 seconds.
- Frontend TypeScript check and Vite production build: passed.
- Python source/test compilation and Git whitespace checks: passed.
- Generated JavaScript shadow wrapper syntax check: passed.
- Twelve new regression tests cover empty package files, structural false positives, input tampering, SQL literals, secret restoration/scrubbing, invalid scan input, ZIP expansion, quota reservations, default shadow behavior, independent gateway comparison and fixed-candidate verification.
