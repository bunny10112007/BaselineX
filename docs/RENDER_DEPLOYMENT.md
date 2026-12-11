# Render deployment readiness

The frontend and API can be deployed using the repository's Dockerfile and Render Blueprint. A successful web deployment does not by itself make modernization execution available or close the integrity findings in the follow-up audit.

## Deploy this review revision

1. In Render, create a Blueprint from the pushed review branch, or explicitly set an existing service's branch to that revision. The default `main` branch does not contain these changes until reviewed/merged.
2. Use the Docker runtime and the repository-root Dockerfile. It builds the frontend, starts Uvicorn on Render's supplied `PORT`, and exposes `/health` for the health check.
3. The Blueprint selects a paid Starter instance, one instance, and a 1 GB disk mounted at `/app/.baselinex-artifacts`. Accounts, sessions, quotas and saved GitHub connections use SQLite here. Retain this disk across deploys. Render's free filesystem is ephemeral and is not a durable account store.
4. Set the environment variables appropriate to the mode below in Render's secret settings. Do not put real keys in YAML, commits, screenshots or logs.
5. Deploy and inspect the build/runtime logs. The Docker image was not built locally because a Docker CLI/daemon was unavailable in this workspace. A Render build and startup smoke test are still required.

## Configuration by capability

| Capability | Required configuration |
| --- | --- |
| UI, account login, repository ZIP/static scanning | Cloud mode is enabled by the Blueprint. Keep one instance and the persistent disk. Configure signup/allowlists appropriately for the demo audience. |
| Hosted Gemini generation | `GEMINI_API_KEY`; confirm `GEMINI_MODEL` names an available model for that account. The configured name alone does not establish availability. |
| Hosted OpenAI-compatible generation | `BASELINEX_LLM_PROVIDER=openai_compatible`, trusted HTTPS `BASELINEX_LLM_BASE_URL`, `BASELINEX_LLM_MODEL`, `BASELINEX_LLM_API_KEY`. |
| Reusable GitHub connection | Stable `BASELINEX_CONNECTION_ENCRYPTION_KEY` generated once and retained across deployments. Users connect their own appropriately scoped GitHub token inside the app. A one-time token export does not require saved-token encryption. |
| Repository/Python/Node modernization execution | A separately provisioned trusted HTTPS Docker/gVisor gateway: `BASELINEX_RUNNER_URL` and `BASELINEX_RUNNER_TOKEN`. Building only the public Render web service does not create this gateway. Never mount a Docker socket in the public API service. |
| Optional public single-file Python verification | `BASELINEX_ONLINECOMPILER_API_KEY`; Python 3.14; explicit user opt-in; public non-sensitive single-file code only. No repository context, private-source execution, fuzzing or trace claims. |
| OAuth login | Provider client ID/secret and `BASELINEX_PUBLIC_BASE_URL` matching the real Render URL. This is separate from repository-write authorization. |
| GCP audit synchronization | Optional project/bucket/credentials configured appropriately; local audit fallback is available. |

Generate a connection encryption key in your trusted terminal, then copy it directly into Render's secret settings:

```sh
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

## Acceptance smoke test on Render

- `/health` returns 200 and `cloud_mode: true`; the frontend loads.
- An unauthenticated protected route returns 401, and a legitimate user can sign in.
- An account and its audit data survive a redeploy on the persistent disk.
- A saved GitHub connection can list permitted repositories, and a user-approved PR to a disposable repository contains the expected file. No automatic merge.
- Without the dedicated runner, repository execution returns a clear 503 instead of executing on the public API host. Do not present API readiness as runner readiness.
- With the runner, exercise the real parity path and its negative cases. Mocked tests do not establish deployment isolation or exact PR evidence integrity.

## What can be promised now?

A review/demo web deployment can be attempted immediately after push and configuration. No deployment completion time is guaranteed: Render build time, account access and runtime configuration are external dependencies. Full repository-execution availability additionally depends on provisioning and testing the dedicated runner.

The remaining verification/publication blockers are documented in the [follow-up audit](fix-audit-followup-2026-12-11.md). Hosting the site does not resolve them. Use the app as a controlled demonstration/review environment until those acceptance conditions are met.

Official references: [Render persistent disks](https://render.com/docs/disks), [Blueprint reference](https://render.com/docs/blueprint-spec), and [Docker deployment](https://render.com/docs/docker).
