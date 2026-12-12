# BaseLineX

**Verifiable Legacy Modernization Workbench** — an enterprise control plane that modernizes Python, JavaScript/TypeScript, and SQL codebases with automated behavioral parity verification, self-healing retries, pre-LLM secret redaction, and CI/CD-ready exports.

Built for **Code Red '26 (Niveus Solutions Track — Legacy Modernization)**.

---

## Core Capabilities

- **Self-Healing Parity Loop:** Modernizes legacy modules (Python 3.12, TypeScript/ESM, PostgreSQL 16) via Gemini 4 with deterministic offline fallback, executing legacy and modernized code side-by-side in an isolated sandbox and auto-repairing regressions on Attempt 2.
- **50-Case Boundary Fuzzer & Execution Tracer:** Auto-generates 50 deterministic boundary inputs from AST signatures and captures `sys.settrace` execution timelines to pinpoint the exact line where state diverges.
- **Pre-LLM Secret Redaction & Security Gate:** Masks AWS keys, Gemini/GitHub tokens, passwords, and connection strings locally before any LLM call, restores them locally for parity verification, and flags dangerous sinks (`eval`, `exec`, `pickle.loads`, `shell=True`, raw SQL) with exact line citations.
- **Multi-File Repo Scanner & Interactive Dependency DAG:** Ingests `.zip` archives or public GitHub URLs (`--depth 1`), computes leaf-first topological modernization order, and streams live batch progress over Server-Sent Events (SSE).
- **Policy-as-Code & FinOps ROI:** Enforces `.baselinex.yml` governance rules (complexity delta, maintainability floor, type coverage, zero leaked secrets) and estimates engineering hours saved, cost avoided, and blast-radius bottlenecks.
- **Enterprise Export & Rollback:** Generates one-click GitHub Pull Requests (including standalone `pytest` / `node --test` golden characterization suites), downloadable `.patch` bundles, and Strangler-Fig shadow-traffic proxy wrappers.
- **Audit Ledger:** Persists runs, telemetry, and diffs to Google Cloud Firestore + Cloud Storage with automatic local SQLite fallback.

---

## Architecture

| Layer | Stack |
|---|---|
| **Backend API & Engine** | FastAPI, Python 3.12 (`uv`), Pydantic v2 (strict), `httpx` |
| **Frontend Workbench** | React, TypeScript, Vite, Tailwind CSS, `lucide-react` |
| **AI & Verification** | Gemini 4 (with deterministic offline mode), isolated subprocess sandboxes, `sqlite3` SQL parity harness |
| **Cloud & CI/CD** | Google Cloud Run, Cloud Build (`cloudbuild.yaml`), Firestore, GCS, GitHub Actions (`.github/workflows/ci.yml`) |

```text
BaseLineX/
├── app/
│   ├── main.py                 # FastAPI entrypoint & static SPA mount
│   ├── cli.py                  # Headless CI/CD CLI (`baselinex scan`)
│   ├── cloud/gcp_sync.py       # Firestore/GCS persistence + SQLite fallback
│   ├── core/safety_filter.py   # Terminal command safety filter
│   ├── routes/                 # modernize.py, audit.py, terminal.py
│   └── services/               # modernizer, repo_scanner, security_gate, fuzzer,
│                               # tracer, sql_modernizer, shadow_wrapper,
│                               # quality_metrics, policy_engine, roi_estimator, pr_exporter
├── frontend/                   # React + Vite workbench, Dependency DAG, Audit Dashboard
├── demo-repos/                 # Curated multi-file legacy benchmark .zip repos
├── scripts/                    # dev.ps1, verify-demo.ps1, deploy-cloudrun.ps1
├── tests/                      # Full pytest regression suite
├── Dockerfile                  # Multi-stage hardened container (Cloud Run & Render)
├── cloudbuild.yaml             # Automated GCP Cloud Build pipeline
└── render.yaml                 # Persistent single-instance Render Docker Blueprint
```

---

## Deploy to Render

BaseLineX ships with a persistent single-instance Render Blueprint ([`render.yaml`](render.yaml)) built from the multi-stage [`Dockerfile`](Dockerfile), which binds Uvicorn dynamically to `0.0.0.0:${PORT:-8080}` (compatible with Render's default `PORT=10000`) and stores the SQLite fallback ledger in `/app/.baselinex-artifacts`:

The blueprint uses a paid Starter instance and a persistent disk for accounts, sessions, usage, and audit data. Keep one instance; SQLite is not shared between replicas. Cloud Run deployment is blocked until authentication/usage use a shared database.

1. Click **New + -> Blueprint** in the [Render Dashboard](https://dashboard.render.com/) (or connect the GitHub repository).
2. Select `bunny10112007/BaseLineX` (`main` branch) — Render automatically detects `render.yaml`, configures the Docker `web` service (`healthCheckPath: /health`, `BASELINEX_CLOUD_MODE=true`), and provisions the container.
3. When prompted by `sync: false`, enter your `GEMINI_API_KEY` secret value (never committed to Git).
4. Once healthy, visit your `https://<service>.onrender.com` URL and verify `/health` returns `200 OK` with `"cloud_mode": true`.


### Cloud security configuration

- Cloud mode (`BASELINEX_CLOUD_MODE=true`) always requires a valid session or API key for protected API routes. Public health and sign-in endpoints remain accessible. Local development can remain open.
- In cloud mode, OpenAI-compatible LLM requests require an operator-configured HTTPS `BASELINEX_LLM_BASE_URL`; request headers cannot override that destination. Configure only a trusted endpoint and enforce network egress restrictions at the infrastructure layer. Local development can still use custom endpoints. Server LLM credentials are not inherited by alternate endpoints.
- The existing temporary-directory subprocess runner is not a security boundary for untrusted code. Do not expose arbitrary repository execution to untrusted users until isolated workers and network/resource restrictions are deployed.

### Isolated cloud execution (Phase 7B)

Public cloud mode now refuses verification with HTTP 503 if an isolated runner is not configured or fails. Local mode is for trusted code only. See [runner deployment guide](docs/isolated-runner.md) before deploying this release. The public API must never have access to a Docker socket.

### Tenant credential hardening (Phase 7C)

Cloud machine callers must use `BASELINEX_SCOPED_API_KEYS`, a JSON mapping from SHA-256 API key digests to `org_id`, `workspace_id`, and `actor`. Legacy unscoped keys work only in local mode. New registrations receive unique organization IDs even when display names match. Existing accounts are not automatically migrated; audit duplicate tenant assignments before exposing existing data. Browser credentials are kept in memory and login relies on the existing HttpOnly session cookie; refresh requires re-entering API/LLM keys. See [migration guide](docs/tenant-credentials.md).
### Free public-code verification

Optional `BASELINEX_ONLINECOMPILER_API_KEY` enables the explicitly consented Python 3.14 single-file public-code path. No local fallback; private/repository work still needs the dedicated runner. [Setup and limitations](docs/free-public-runner.md).
