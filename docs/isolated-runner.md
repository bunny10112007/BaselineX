# Isolated execution deployment

The public API sends parity and trace jobs to an operator-configured HTTPS gateway. The gateway starts one disposable gVisor (runsc) container per task; Python, Node and SQLite work execute inside it. No host mounts, gateway credentials or network access are provided to jobs. Container CPU, memory, process count, temporary filesystem, output size, runtime and concurrent jobs are bounded. No local execution fallback exists in cloud mode.

## Deployment requirements

1. Provision a dedicated Linux VM with Docker and the registered gVisor `runsc` runtime. Do not share the VM with production data, API secrets or other sensitive services. Restrict gateway access with a firewall and TLS reverse proxy; apply request limits, rate limiting, monitoring and a bounded disk/log quota. Verify container cleanup after failures and restarts.
2. From the same trusted repository revision, build the job image: `docker build -f Dockerfile.runner -t baselinex-runner:phase7b .`. Verify the image and the gVisor runtime on the host.
3. Install the gateway dependencies with `uv sync --frozen`. Generate a high-entropy service token (at least 32 characters) and set `BASELINEX_RUNNER_TOKEN` and `BASELINEX_RUNNER_IMAGE=baselinex-runner:phase7b` in the gateway process environment. Launch `uv run uvicorn app.runner_gateway:app --host 127.0.0.1 --port 8090` behind the TLS reverse proxy. Keep the gateway credential separate from the job container.
4. In Render, configure `BASELINEX_RUNNER_URL=https://<trusted-runner-origin>` and the same `BASELINEX_RUNNER_TOKEN`. Do not mount the Docker socket in Render. Deploy only after the runner is reachable.
5. Validate with a small trusted Python module, then test network denial, filesystem isolation, CPU/memory limits, timeout, cleanup and concurrency on the dedicated host. Verify failure returns a controlled error rather than executing locally.

## Limitations

- Without a provisioned gateway, hosted modernization intentionally fails closed; the UI, authentication and non-execution operations remain available.
- This is an isolation implementation, not an audited security boundary. Deployment tests and independent security review are required before accepting untrusted repositories. Container isolation is not the same as proof that generated tests or results are trustworthy.
- The job contains source files (including any secrets they contain) and is transmitted to the trusted runner over TLS. Use only a runner under your control; remove credentials from repositories before submission.
- The job image includes Java 21 and .NET 8. Missing SDKs and offline structural checks remain unverified. PostgreSQL is not installed: SQL results are SQLite projections and do not establish PostgreSQL parity.
- A full durable job queue, per-tenant scheduling, restart cleanup/reconciliation and stronger result integrity are follow-up work.

## Verification integrity update

Python and Node parity requests now collect baseline and candidate observations in separate disposable containers. The trusted gateway compares those observations and also requires the original characterization/fuzz suite to pass. Source/test mutation is rejected by the worker. This needs deployment testing on the actual gVisor host; mocked transport tests do not establish isolation.

The job image now includes Java 21 and the .NET 8 SDK. Structural fallback is explicitly unverified. SQL remains a SQLite projection, not PostgreSQL execution. Native toolchain checks currently compare program output; they do not prove all methods equivalent.

## Service configuration details

Use the same high-entropy `BASELINEX_RUNNER_TOKEN` on gateway and public API. HMAC signing uses that token unless `BASELINEX_RUNNER_SIGNING_SECRET` is set; a separate signing secret must match on both services. The URL must be an HTTPS origin without a path/query or embedded credentials. Set `BASELINEX_RUNNER_REVISION` on the gateway to its executing build/commit identity. Run one Uvicorn gateway worker on each dedicated Docker host because startup orphan cleanup operates on that host’s runner-labelled containers. A caller disconnect does not free its concurrency slot until execution actually ends.
