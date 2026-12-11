# Free public Python runner

Set BASELINEX_ONLINECOMPILER_API_KEY as a secret on Render. Keep cloud mode enabled. Do not paste the key into the browser or repository. Select Python 3.14 (public compiler) and consent to the disclosure warning before running a public, non-sensitive single Python file. The API accepts allow_public_compiler=true only for that runtime and no repository context. The operator is responsible for ensuring authorized source disclosure.

OnlineCompiler's API runs legacy and candidate separately, then executes the supplied pytest suite. It reports stdout equality and test results, not full equivalence. Fuzzing and tracing are not available in this adapter. Other languages, private source and repository batches still require the dedicated runner; no unsafe local fallback. The provider's Python 3.14 is not Python 3.12/3.13. Existing local verification is unchanged.

The provider advertises a free no-card plan, 100,000 runs/month, and four concurrent runs. Each verification attempt uses three calls; retries may double usage. Configure an account/key quota and rate limit before public access. The provider retains ordinary run source/input/output/IP for 365 days and Free judged submissions for 90 days. Never send private source, credentials or personal data. The credential scanner is best-effort, not a privacy guarantee. See https://onlinecompiler.io/security and https://onlinecompiler.io/docs/run-code and https://onlinecompiler.io/docs/run-tests.

Verify using the built-in payroll sample with Python 3.14. CI mocks the API, so a live smoke test is required after configuration. The provider is not independently security-audited.
