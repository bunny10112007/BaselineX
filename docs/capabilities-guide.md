# BaseLineX, from everyday use to implementation

BaseLineX helps developers update old code and inspect evidence about whether tested behavior was preserved. It produces proposed changes for human review. It does not automatically prove every behavior, install every application dependency, or turn any repository into a production-ready system.

## 1. Repository analysis

**Everyday:** Upload a folder of code as a ZIP, or give the app a public GitHub address. It creates an inventory and highlights files that deserve attention.

**Developer:** The scanner extracts supported sources, detects imports, flags selected risky/legacy patterns, and builds a dependency graph. A file depending on another file is connected to it. Processing dependencies first reduces the chance of changing a caller before understanding what it calls.

**Advanced:** Python uses AST analysis; other supported languages use language-specific parsing/regular expressions. A topological order processes dependency leaves first, with deterministic cycle handling. Archive path and size checks protect extraction. Static risk scores prioritize inspection; they are not exhaustive security findings. The repository scanner is not a complete compiler or package resolver.

## 2. AI modernization

**Everyday:** The app proposes a cleaner version of an old file while trying to keep its useful behavior.

**Developer:** It sends numbered, secret-redacted source to a configured LLM. The output includes candidate code, explanations, source-line citations and characterization tests. Examples of intended changes include clearer types, updated APIs and simpler code.

**Advanced:** Structured response validation enforces the expected plan shape. Citation bounds are checked against the selected file. Citation validation confirms location validity, not the truth of every model explanation. Provider/model configuration and endpoint restrictions control outbound LLM requests.

## 3. Behavior verification, fuzzing and repair

**Everyday:** Run the old and new versions and check whether they do the same things for the tested examples. If an AI-generated change fails, ask the AI to try repairing it.

**Developer:** Python and Node checks compare execution results and run generated characterization suites. Suitable Python functions also receive deterministic boundary inputs. Python traces can help locate a divergence. Batch processing streams progress to the UI.

**Advanced:** Supported pure Python functions can receive 50 deterministic cases per function, including boundary values inferred from signatures and usage. Unsupported functions may receive no fuzz cases. Cloud baseline/candidate observations run in separate containers and the gateway compares their evidence. Workers reject detected source/test mutation. A generated candidate can receive a second repair attempt; an explicitly supplied security patch or PR candidate remains fixed. Tests sample behavior and cannot establish mathematical equivalence for arbitrary programs.

## 4. Security scanning and patch proposals

**Everyday:** Look for known vulnerable libraries and selected unsafe code patterns, then propose changes.

**Developer:** Dependency manifests are queried against OSV advisories, with cache/offline behavior recorded. Deterministic rules can suggest safer alternatives to selected dangerous sinks. A security fix may intentionally reject malicious input that the old code accepted.

**Advanced:** Regex/AST rules are heuristic. Behavioral verification compares original source with the actual proposed patch. Failed requested verification blocks security-bot publication. Version updates can still require dependency-resolution, lockfile and application-level testing. An offline advisory catalog is incomplete and must not be treated as a clean live scan.

## 5. Exports, tests and GitHub PRs

**Everyday:** Download proposed changes or put them into a GitHub review request so someone can inspect them before merging.

**Developer:** Exports include patch text, PR descriptions and generated regression tests. The GitHub exporter creates a branch, commits the module and optional test file, then opens a PR. It does not merge the PR.

**Advanced:** The new reusable connection encrypts credentials on the server, scopes them to the signed-in user/workspace and rechecks repository write access. The repository picker supports pagination. Secret placeholders must be resolved against original source before deployment; unknown placeholders are rejected. Current PR export covers one module/report plus its optional test, rather than automatically bundling a whole repository into one PR.

See [GitHub connection setup](/home/satwik/projects/hackathons/baselinex/BaselineX/docs/github-connection.md).

## 6. Accounts, workspaces, audit history and quotas

**Everyday:** Keep different users' work separate and see a history of runs and usage.

**Developer:** Authenticated sessions determine tenant scope, rather than trusting user-supplied organization headers. The audit ledger records results and telemetry; usage quotas can limit verified modules.

**Advanced:** Authentication and usage currently use SQLite. Transactional reservations prevent concurrent jobs from taking the same remaining quota slot, and failures release reservations. Audit artifacts can sync to configured GCP services, with local fallback. The supported persistent Render setup uses one instance and a disk; multi-instance authentication needs shared transactional storage.

## 7. CLI and automation

**Everyday:** Developers can run scans without clicking through the website.

**Developer:** The CLI scans a local checkout, can request verification, writes JSON output and returns an exit code usable by CI.

**Advanced:** Failed verification or policy checks can block a pipeline. Local execution is for trusted source. Headless execution does not remove dependency/runtime requirements or guarantee that the application works in production.

## 8. Offline mode and configuration

**Everyday:** Without an AI key, some demos and deterministic checks work, but the app cannot perform full AI refactoring.

**Developer:** Offline transformations are limited. Generic Python or JavaScript may be preserved unchanged. Cloud execution still needs the configured runner, even when the LLM is offline.

**Advanced:** Offline generation and execution availability are separate concerns. Missing verification infrastructure must produce an unavailable/unverified result rather than a simulated pass.

## 9. Runtime boundaries

**Python/Node:** Executable observations and generated tests are supported; application dependencies must exist in the runner environment. External-service-dependent programs need a suitable test harness.

**Java/.NET:** The job image includes native SDKs. Structural-only fallback remains unverified. Native checks currently compare program output, not every method contract.

**SQL:** The harness translates selected PostgreSQL syntax into a SQLite projection against seeded fixtures. API/UI label this scope explicitly. It does not establish actual PostgreSQL execution or compatibility with arbitrary schemas.

## 10. Deployment readiness

Passing the test suite and frontend build establish local repository checks. They do not prove the deployed service has the new code, valid provider credentials, a functioning runner, correct external permissions, or adequate production monitoring. Those must be validated against the actual deployment.
