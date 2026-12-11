# Integrated audit — 11 December 2026

The integration combines the verification branch with teammate work through `origin/main` commit `d5db2c8`. The older audits remain historical records. This revision is suitable for review and a controlled web demonstration after configuration; live repository execution is not deployment-validated.

## Corrected during integration

| Area | Finding | Result |
| --- | --- | --- |
| Verification | Incoming modernization code did not retain independent observation and executable regression exports. | Preserved independent baseline/candidate processes, async Python observations, failure on empty/import-only evidence, and runnable golden assertions. Native unexecuted tests remain explicitly unverified. |
| Receipt handoff | Report metadata could infer cases from process success/import-only tests and hash only displayed artifacts. | Real verifier output populates exact original, display, deployable and executed-test UTF-8 hashes, case counts, scope, policy, optional snapshots and runner revision. The route calls `save_receipt` once; the store owns ID/tenant/time. |
| PR checks | Original and candidate could both be taken from the PR head. | Compare base source against fixed submitted candidate with separate dependency maps. Missing baseline fails. Changed-file context is partial, not a complete repository snapshot. |
| GitHub trust | Caller-supplied files/SHAs or limited evidence could authorize successful publication. | Manual/prefetched checks never publish trusted Check Runs. Successful webhook checks require immutable base binding, tenant-scoped receipts, supported behavioral scope and complete checked-file coverage. |
| Export | Client golden wrappers/paths could diverge from executed tests; unavailable source could bypass exact reconstruction. | Fetch source at immutable GitHub base, bind original/candidate/test hashes, regenerate golden wrapper/path from bound executed tests, reject unavailable or stale source, and use actual GitHub `draft: true` without trusted evidence. |
| Tenant authorization | Webhook scope came from caller headers/query values. | Resolve a unique authorized repository/workspace mapping; conflicting query scope is rejected. Connected-token writes require explicit live push permission. |
| Account/storage | Merge lost safe OAuth linking and left SQLite-only calls behind. | Preserve server-generated tenant identities and explicit linking for pre-existing password accounts. Central database sessions support PostgreSQL. |
| Quota | PostgreSQL rows/transactions were incompatible and route telemetry charged success a second time. | Atomic tenant/month locks, idempotent scoped settlement, cancellation cleanup and one verified-module charge. |
| GitHub encryption | Missing secret could fall back to a public/default key. | Cloud storage requires an explicit stable key; new writes use Fernet, legacy v1 reads remain supported. Local secrets use restricted file permissions. |
| Runner concurrency | Disconnect could release a tenant slot while its container still ran. | Keep the slot until the worker completes. HMAC request/response signing remains active. |
| Readiness/UI | A nonempty invalid runner URL/token could appear ready; AI key source labels were inaccurate; hosted Run pytest invoked a disabled shell. | Validate runner configuration, identify key source independently of model overrides, show setup guidance, disable hosted shell controls, and block unconfigured batch execution before the first file. |
| Frontend load | Main bundle exceeded 500 kB. | Load audit dashboard on demand; main bundle is about 449 kB. |

## Validation

- Full backend suite passed before the final deployment regressions: 316 tests on the local Python 3.14 environment.
- Final full suite: **322 passed** on Python 3.12.16 in 169.78 seconds, including the real PostgreSQL test. Local Node is v26; CI and Docker target Node 22. The frontend production build passed with a 449 kB main bundle.
- Real local PostgreSQL 18 disposable-cluster smoke test passed for schema initialization, account/session lifecycle, encrypted connection round-trip, receipt isolation and eight simultaneous quota reservations with exactly one winner. This is a real database test, not the SQLite-backed PostgreSQL adapter tests.
- TypeScript/Vite production build, complete OpenAPI snapshot check and whitespace checks pass.
- GitHub transport tests are mocked; no live branch/PR writes were made by the application during tests. Repository PR work for this integration is separate from exercising the product's GitHub feature.
- Docker/Podman are unavailable here. Neither application image nor gVisor isolation was exercised locally. Native Java/.NET container toolchains also require live validation.

## Deployment verdict and remaining work

The public web service can be built from the Dockerfile and deployed with `render.yaml`. The Blueprint uses one paid instance and a persistent disk for SQLite. Render documents that its default filesystem is ephemeral and disks require paid services: <https://render.com/docs/disks>. PostgreSQL is also implemented and tested locally; migrating an existing SQLite dataset is an operator task, not an automatic conversion.

The hosted screenshots show missing execution infrastructure, not a missing AI key. Provision a separate trusted HTTPS runner with Docker/gVisor and configure matching runner token/signing settings on both services. See [Render setup](RENDER_DEPLOYMENT.md) and [runner setup](isolated-runner.md). Never enable the public terminal or mount a Docker socket in the public web API to work around it.

For a limited public single-file demonstration, configure `BASELINEX_ONLINECOMPILER_API_KEY`, select Python 3.14 public compiler and explicitly consent. Repository batches and private code require the dedicated runner. Provider availability and actual LLM/model credentials need live validation.

Readiness describes validated configuration; it does not probe runner or AI provider connectivity. Receipts describe observed cases, not proof of arbitrary equivalence. SQL results are SQLite projections, structural/native-unexecuted tests are insufficient, and neither gets a trusted verified PR badge.

Known product limits remain: no durable background queue/restart recovery, no guarantee of complete dependency context for PR checks, no single whole-repository modernization PR, no LLM-spend budget/rate limiter, and no comprehensive security review for arbitrary hostile repositories. Keep the demonstration access controlled; do not call it a finished multi-tenant production service.
