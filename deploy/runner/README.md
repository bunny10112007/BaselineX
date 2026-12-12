# Dedicated hosted runner deployment

These files prepare the existing runner for a dedicated Ubuntu 24.04 Linux VM.
They do not provision a VM, enable billing, install software, or configure Render.
Use a host with no production database, public API secrets, or unrelated workloads.

## Free-only hosting option

Oracle's Always Free Ampere A1 allocation can be used for this dedicated host,
subject to account eligibility and regional capacity. As checked on 2026-12-12,
Oracle documents a total allocation of 2 OCPUs and 12 GB RAM for Always Free
tenancies, with combined boot/block volumes within the 200 GB free allowance.
Use one Ubuntu ARM64 VM and a 50 GB boot volume, within the account's remaining
free allocation. gVisor supports ARM64; build the multi-runtime image on that host
and verify every runtime before connecting Render.

Provision only resources confirmed as Always Free in the selected account's home
region. Check the complete estimate is zero before creating anything. Do not use
trial-only paid instances, upgrade to Pay As You Go, add paid backups, or select a
paid replacement when free capacity is unavailable. Signup requires identity/card
verification handled directly by the account owner. No account or VM is created by
these templates. Free resources may be reclaimed and have no availability SLA.

References:
- https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm
- https://www.oracle.com/cloud/free/faq/
- https://gvisor.dev/docs/user_guide/install/

## Prepare the host

1. Install Docker Engine from its official Ubuntu repository and register gVisor's
   `runsc` runtime using the official installation instructions. Verify both before
   starting the gateway. Do not substitute the normal Docker runtime for `runsc`.
2. Install Python 3.12, its venv support, Git, uv, and Caddy. Point a hostname you
   control to the VM. Permit HTTPS and certificate validation traffic; restrict SSH
   to administrator access. Port 8090 must remain private.
3. Create a `baselinex-runner` service account and give only that trusted gateway
   account access to Docker. Docker-group membership is host-root-equivalent;
   submitted code must run only in the disposable gVisor containers.
4. Clone the public BaseLineX repository to `/opt/baselinex` and check out the exact
   application release commit. Keep the checkout owned by the administrator and
   readable by the service account. Do not copy `.env` files from another machine.
5. Run `uv sync --frozen` in `/opt/baselinex`. Build the job image from the same
   checkout with `docker build -f Dockerfile.runner -t baselinex-runner:release .`.
   Verify Python, Node, Java, and .NET toolchains inside the image.

## Configure and start the gateway

- Create `/etc/baselinex-runner/runner.env` from `runner.env.example`, owned by root
  with mode `0600`. Generate a random service token with at least 32 characters
  directly into this file without printing it. Set `BASELINEX_RUNNER_REVISION` to
  the full executing commit SHA. Never pass the gateway environment into jobs.
- Install `baselinex-runner.service` in `/etc/systemd/system/`, reload systemd, and
  enable/start the service. Use one Uvicorn worker; startup cleanup is host-wide.
- Replace `runner.example.com` in `Caddyfile` with the verified hostname and install
  it as Caddy's configuration. Validate Caddy's configuration before reloading it.
  Keep access logging off so submitted input and credentials are not recorded.
- Monitor host memory, disk use, and job cleanup. The gateway currently has four
  global job slots, each bounded to 768 MB; account for this when sizing the host.
  The per-tenant limit here is one job. Configure host-level limits and log rotation
  before opening the application to additional tenants.

## Connect Render after the runner is reachable

In the existing public web service's secret Environment settings, set:

- `BASELINEX_RUNNER_URL` to the gateway's HTTPS origin, without a path or query.
- `BASELINEX_RUNNER_TOKEN` to the same token used by the gateway.

Do not use the public web app's own URL. If a separate signing secret is configured
on either side, set the same signing secret on both. Keep cloud mode enabled and
redeploy the public service after saving these variables.

## Acceptance checks before declaring the warning fixed

1. Confirm unsigned/incorrectly authenticated requests are rejected.
2. Execute a small trusted module through the public API and confirm parity and a
   signed result from the expected runner revision.
3. Exercise a multi-file repository and each supported runtime adapter.
4. Verify network denial, no host mounts or host credentials, bounded output,
   timeout enforcement, and container cleanup after failures and restart.
5. Confirm the public service reports runner readiness and its normal authenticated
   workspace flow can run a job. Configuration presence alone is insufficient.

SQL verification retains the existing SQLite projection semantics; this does not
introduce native PostgreSQL execution. Java/.NET structural fallbacks remain
explicitly unverified if native compilation fails. See `docs/isolated-runner.md`.
