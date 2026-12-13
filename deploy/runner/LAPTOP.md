# Laptop-hosted execution runner

This setup keeps the website and PostgreSQL on Render. An authenticated gateway
on this laptop runs verification inside disposable Docker/gVisor containers in a
separate WSL2 Linux distribution. A free Cloudflare Quick Tunnel forwards HTTPS
requests to the gateway. It does not expose an interactive terminal.

## Windows prerequisites

`install-windows-prerequisites.ps1` installs Microsoft's WSL runtime, enables
Virtual Machine Platform, and installs `cloudflared`. Run it as Administrator.
It never restarts Windows automatically. The current setup status is written to
`.baselinex-artifacts/runner-setup/windows-prerequisites.json`.

If Windows requests a restart, save your work and restart manually before setting
up Linux. A completed Windows prerequisite step does not mean the runner is ready.

## Remaining Linux setup and verification

1. Create a dedicated Ubuntu 24.04 WSL2 distribution for BaseLineX. Keep Windows
   drive automount and Windows executable interoperability disabled in this
   distribution. Do not copy Windows credentials, the public app's `.env`, OAuth
   secrets, database URLs, or AI keys into it.
2. Install Docker Engine and gVisor's `runsc` runtime inside Linux. Build the
   `Dockerfile.runner` job image from the same release as the web app. Set up the
   gateway using the dedicated service account and systemd unit in this folder.
   The gateway's service token must be random, at least 32 characters, and stored
   only in its protected environment file and Render's secret environment panel.
3. Verify gVisor execution, network denial, no host mounts, bounded resources,
   timeout handling, and cleanup. Execute trusted test modules for each runtime.
   Never replace this with plain host subprocess execution or turn off cloud mode
   on the public site.
4. Start a Quick Tunnel to the gateway's loopback HTTP port. Bind the gateway to
   loopback, require its bearer token and HMAC signature, and expose only the
   runner service. Do not enable the tunnel's interactive email login because
   Render is a non-interactive client.
5. Configure the public Render service's `BASELINEX_RUNNER_URL` with the tunnel's
   HTTPS origin and `BASELINEX_RUNNER_TOKEN` with the matching protected token.
   Redeploy, then verify actual execution from the authenticated website before
   reporting the setup as complete.

The laptop must remain on and connected to the internet. Closing WSL or stopping
the gateway/tunnel makes hosted execution unavailable. Quick Tunnels have no
uptime guarantee and receive a new hostname when restarted; that requires updating
Render's runner URL. They are intended for demonstrations and development.

References:
- https://learn.microsoft.com/windows/wsl/install
- https://gvisor.dev/docs/user_guide/install/
- https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/

## Starting again after a Windows restart

Run `.\deploy\runner\start-laptop-runner.cmd` from PowerShell or Command Prompt.
The launcher uses a process-only PowerShell execution policy exception and does
not change any saved Windows execution policies. It starts the
installed Linux gateway, waits for its authentication boundary, and starts a
hidden Quick Tunnel. It prints only the public tunnel URL. Update that URL in
Render and redeploy whenever it changes. The protected service token remains in
`/etc/baselinex-runner/runner.env` inside `BaseLineXRunner`; never paste it into
chat or commit it. No automatic Windows startup task is installed.

The launcher checks and starts the gateway even when the tunnel is already
running. Re-running it reuses the existing tunnel and keep-alive process, and
prints the current public URL so it can be compared with Render's configuration.
A healthy tunnel process alone does not mean the Linux gateway is available.
The launcher also checks the tunnel's public authentication response. If the
temporary hostname has expired, it replaces only the verified BaseLineX tunnel
process and prints a new URL. That new URL must be saved in Render before hosted
verification can run again; the existing service token stays unchanged.

The .NET JIT needs a sparse memory-backed file without a finite RLIMIT_FSIZE.
The gateway retains its read-only root, 128 MB writable temporary filesystem,
768 MB memory limit, network denial, non-root user, and gVisor runtime. Keep W^X
enabled. `verify-laptop-isolation.py` checks these boundaries against the actual
job image, including startup of Node, Java and .NET.

## Verification limits on this laptop

Local Python and Node executable parity checks pass. SQL checks pass with the
existing SQLite projection semantics, not native PostgreSQL execution. Java's
sample compiles and executes with matching output; its existing adapter does not
execute the characterization suite and therefore leaves parity unverified.
The .NET SDK starts, but its NuGet first-run named mutex fails under the current
gVisor setup. Native .NET repository execution is not ready; do not represent its
failed or structural-only results as verified. This setup does not bypass the
sandbox or silently fall back to host execution for those jobs.
