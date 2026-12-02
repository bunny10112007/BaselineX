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
├── Dockerfile                  # Multi-stage hardened Cloud Run container
└── cloudbuild.yaml             # Automated GCP Cloud Build pipeline
