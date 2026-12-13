$ErrorActionPreference = 'Stop'
$runnerRoot = Split-Path (Split-Path $PSScriptRoot -Parent) -Parent
$runnerStateDir = Join-Path $runnerRoot '.baselinex-artifacts\runner-setup'
New-Item -ItemType Directory -Force -Path $runnerStateDir | Out-Null
$runnerStatePath = Join-Path $runnerStateDir 'laptop-processes.json'
$runnerPrevious = $null
$runnerExisting = $null
if (Test-Path -LiteralPath $runnerStatePath) {
    $runnerPrevious = Get-Content -Raw -LiteralPath $runnerStatePath | ConvertFrom-Json
    $runnerExisting = Get-Process -Id $runnerPrevious.tunnel_pid -ErrorAction SilentlyContinue
}
$runnerKeepAlive = $null
if ($runnerPrevious -and $runnerPrevious.keep_alive_pid) {
    $runnerKeepAlive = Get-Process -Id $runnerPrevious.keep_alive_pid -ErrorAction SilentlyContinue
    if ($runnerKeepAlive -and $runnerKeepAlive.ProcessName -ne 'wsl') { $runnerKeepAlive = $null }
}
if (-not $runnerKeepAlive) {
    $runnerKeepAlive = Start-Process wsl.exe -ArgumentList @('-d', 'BaseLineXRunner', '-u', 'root', '--exec', 'sleep', 'infinity') -WindowStyle Hidden -PassThru
}
wsl.exe -d BaseLineXRunner -u root --exec systemctl start baselinex-runner.service
if ($LASTEXITCODE -ne 0) { throw 'The Linux gateway could not start.' }
$runnerReady = $false
for ($runnerAttempt = 0; $runnerAttempt -lt 20; $runnerAttempt++) {
    try {
        Invoke-WebRequest -Uri 'http://127.0.0.1:8090/v1/execute' -Method Post -Body '{}' -ContentType application/json -UseBasicParsing -TimeoutSec 2 | Out-Null
    } catch {
        if ($_.Exception.Response -and [int]$_.Exception.Response.StatusCode -eq 401) { $runnerReady = $true; break }
    }
    Start-Sleep -Milliseconds 500
}
if (-not $runnerReady) { throw 'The gateway is not ready; the tunnel was not started.' }
$runnerTunnelLog = Join-Path $runnerStateDir 'tunnel-stderr.log'
$runnerTunnel = $runnerExisting
if (-not $runnerTunnel -or $runnerTunnel.ProcessName -ne 'cloudflared') {
    $runnerTunnelExe = (Get-Command cloudflared -ErrorAction Stop).Source
    $runnerTunnel = Start-Process $runnerTunnelExe -ArgumentList @('tunnel', '--url', 'http://127.0.0.1:8090', '--protocol', 'http2', '--no-autoupdate') -WindowStyle Hidden -RedirectStandardOutput (Join-Path $runnerStateDir 'tunnel.log') -RedirectStandardError $runnerTunnelLog -PassThru
}
@{ keep_alive_pid = $runnerKeepAlive.Id; tunnel_pid = $runnerTunnel.Id } | ConvertTo-Json | Set-Content -LiteralPath $runnerStatePath
for ($runnerAttempt = 0; $runnerAttempt -lt 40; $runnerAttempt++) {
    $runnerLog = Get-Content -Raw -LiteralPath $runnerTunnelLog -ErrorAction SilentlyContinue
    $runnerMatch = [regex]::Match([string]$runnerLog, 'https://[a-z0-9-]+\.trycloudflare\.com')
    if ($runnerMatch.Success) {
        Write-Output ('Runner URL: ' + $runnerMatch.Value)
        Write-Output 'If the URL changed, update BASELINEX_RUNNER_URL on Render and redeploy. Keep the existing token private.'
        exit 0
    }
    Start-Sleep -Milliseconds 500
}
throw 'The tunnel did not return a URL. Check its non-secret diagnostic log.'
