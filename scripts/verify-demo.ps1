<#
.SYNOPSIS
  End-to-end pre-demo verification gate for BaseLineX.
  Runs pytest, builds frontend/dist, checks demo-repos/*.zip, boots uvicorn temporarily,
  probes /health, /api/modernize/sample, /api/modernize/run, and /api/audit/metrics,
  and prints a green DEMO READY checklist.
#>
$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$FrontendDir = Join-Path $RepoRoot "frontend"
$DemoReposDir = Join-Path $RepoRoot "demo-repos"
$VerifyPort = 18080
$BaseUrl = "http://127.0.0.1:$VerifyPort"

function Fail-Step([string]$StepName, [string]$Reason) {
    Write-Host ""
    Write-Host "[FAIL] $StepName" -ForegroundColor Red
    Write-Host "       $Reason" -ForegroundColor Red
    exit 1
}

function Pass-Step([string]$StepName, [string]$Detail = "") {
    if ($Detail) {
        Write-Host "[PASS] $StepName - $Detail" -ForegroundColor Green
    } else {
        Write-Host "[PASS] $StepName" -ForegroundColor Green
    }
}

# Resolve uv executable
$UvCmd = Get-Command uv -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source
if (-not $UvCmd) {
    $WingetUv = Get-ChildItem "$env:LOCALAPPDATA\Microsoft\WinGet\Packages" -Filter "uv.exe" -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty FullName
    if ($WingetUv) { $UvCmd = $WingetUv }
}
if (-not $UvCmd) {
    Fail-Step "Locate uv" "Could not find uv executable on PATH or in WinGet packages."
}

# Resolve npm.cmd and ensure Node.js directory is on PATH
if ((Test-Path "C:\Program Files\nodejs") -and ($env:PATH -notlike "*C:\Program Files\nodejs*")) {
    $env:PATH = "C:\Program Files\nodejs;$env:PATH"
}
$NpmCmd = Get-Command npm.cmd -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source
if (-not $NpmCmd) {
    Fail-Step "Locate npm.cmd" "Could not find Node.js npm.cmd."
}

$Checklist = New-Object System.Collections.Generic.List[string]

Write-Host ""
Write-Host "BaseLineX Pre-Demo Verification" -ForegroundColor Cyan
Write-Host "===============================" -ForegroundColor Cyan

# Step 1: Run pytest
Set-Location $RepoRoot
& $UvCmd run pytest -v
if ($LASTEXITCODE -ne 0) {
    Fail-Step "Backend pytest suite" "uv run pytest -v exited with code $LASTEXITCODE."
}
Pass-Step "Backend pytest suite" "All tests passed"
$Checklist.Add("Backend pytest suite (uv run pytest -v)")

# Step 2: Build frontend/dist
if (-not (Test-Path (Join-Path $FrontendDir "node_modules"))) {
    Fail-Step "Frontend build" "frontend/node_modules missing. Run 'npm install' in frontend/."
}
Push-Location $FrontendDir
try {
    & $NpmCmd run build
    if ($LASTEXITCODE -ne 0) {
        Fail-Step "Frontend build" "npm run build exited with code $LASTEXITCODE."
    }
} finally {
    Pop-Location
}
$DistIndex = Join-Path $FrontendDir "dist\index.html"
if (-not (Test-Path $DistIndex)) {
    Fail-Step "Frontend build" "Expected $DistIndex was not created."
}
Pass-Step "Frontend production build" "frontend/dist built cleanly"
$Checklist.Add("Frontend TypeScript + Vite build (frontend/dist)")

# Step 3: Verify demo-repos/*.zip benchmarks
$ExpectedZips = @(
    "legacy_payroll_py.zip",
    "legacy_invoice_js.zip",
    "legacy_etl_pipeline.zip"
)
foreach ($zipName in $ExpectedZips) {
    $zipPath = Join-Path $DemoReposDir $zipName
    if (-not (Test-Path $zipPath)) {
        Fail-Step "Demo benchmark pack" "Missing $zipPath"
    }
}
Pass-Step "Demo benchmark pack" "All 3 legacy .zip archives present"
$Checklist.Add("Curated demo-repos/ benchmark pack (3 .zip repos)")

# Step 4: Boot temporary uvicorn and probe live endpoints
$TempAuditDb = Join-Path $env:TEMP ("baselinex_verify_" + [guid]::NewGuid().ToString("N") + ".db")
$PrevAuditDb = $env:BASELINEX_AUDIT_DB
$env:BASELINEX_AUDIT_DB = $TempAuditDb

$StdoutLog = Join-Path $env:TEMP ("baselinex_uvicorn_out_" + [guid]::NewGuid().ToString("N") + ".log")
$StderrLog = Join-Path $env:TEMP ("baselinex_uvicorn_err_" + [guid]::NewGuid().ToString("N") + ".log")
$VenvPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$UvicornProc = $null

function Stop-VerifyServer {
    if ($UvicornProc -and -not $UvicornProc.HasExited) {
        Stop-Process -Id $UvicornProc.Id -Force -ErrorAction SilentlyContinue
    }
    $listeners = Get-NetTCPConnection -LocalPort $VerifyPort -State Listen -ErrorAction SilentlyContinue
    foreach ($conn in $listeners) {
        if ($conn.OwningProcess -and $conn.OwningProcess -ne 0) {
            Stop-Process -Id $conn.OwningProcess -Force -ErrorAction SilentlyContinue
        }
    }
}

function Start-VerifyServer {
    if (Test-Path $VenvPython) {
        return Start-Process -FilePath $VenvPython `
            -ArgumentList @("-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "$VerifyPort") `
            -WorkingDirectory $RepoRoot `
            -RedirectStandardOutput $StdoutLog `
            -RedirectStandardError $StderrLog `
            -NoNewWindow `
            -PassThru
    }
    return Start-Process -FilePath $UvCmd `
        -ArgumentList @("run", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "$VerifyPort") `
        -WorkingDirectory $RepoRoot `
        -RedirectStandardOutput $StdoutLog `
        -RedirectStandardError $StderrLog `
        -NoNewWindow `
        -PassThru
}

try {
    Stop-VerifyServer
    $UvicornProc = Start-VerifyServer

    $Healthy = $false
    for ($i = 0; $i -lt 30; $i++) {
        if ($UvicornProc.HasExited) {
            $errText = if (Test-Path $StderrLog) { Get-Content $StderrLog -Raw } else { "" }
            Fail-Step "Boot temporary uvicorn" "Server exited early with code $($UvicornProc.ExitCode): $errText"
        }
        try {
            $healthResp = Invoke-RestMethod -Uri "$BaseUrl/health" -Method Get -TimeoutSec 2
            if ($healthResp.status -eq "ok") {
                $Healthy = $true
                break
            }
        } catch {
            Start-Sleep -Milliseconds 500
        }
    }

    if (-not $Healthy) {
        Fail-Step "GET /health" "Server did not become healthy on $BaseUrl/health within 15 seconds."
    }
    Pass-Step "GET /health" "status=ok, model=$($healthResp.model), cloud_mode=$($healthResp.cloud_mode)"
    $Checklist.Add("Live GET /health endpoint")

    # Probe GET /api/modernize/sample
    try {
        $sampleResp = Invoke-RestMethod -Uri "$BaseUrl/api/modernize/sample" -Method Get -TimeoutSec 10
    } catch {
        Fail-Step "GET /api/modernize/sample" $_.Exception.Message
    }
    if ($sampleResp.file_path -ne "legacy_payroll_calc.py") {
        Fail-Step "GET /api/modernize/sample" "Unexpected sample file_path: $($sampleResp.file_path)"
    }
    Pass-Step "GET /api/modernize/sample" "Loaded $($sampleResp.file_path)"
    $Checklist.Add("Live GET /api/modernize/sample endpoint")

    # Probe POST /api/modernize/run (if live Gemini is unavailable or rate-limited, verify offline deterministic pipeline too)
    $runBody = @{
        file_path      = $sampleResp.file_path
        legacy_code    = $sampleResp.legacy_code
        target_runtime = $sampleResp.target_runtime
    } | ConvertTo-Json -Depth 4

    $UsedOfflineFallback = $false
    try {
        $runResp = Invoke-RestMethod -Uri "$BaseUrl/api/modernize/run" -Method Post -ContentType "application/json" -Body $runBody -TimeoutSec 60
    } catch {
        $statusCode = $null
        if ($_.Exception.Response -and $_.Exception.Response.StatusCode) {
            $statusCode = [int]$_.Exception.Response.StatusCode
        }
        $detail = $_.ErrorDetails.Message
        if (-not $detail) { $detail = $_.Exception.Message }

        $isUpstreamUnavailable = ($statusCode -in @(400, 401, 403, 429, 503, 504)) -or ($detail -match "timed out|aborted")
        if ($isUpstreamUnavailable) {
            Write-Host "[WARN] Live Gemini API unavailable ($detail). Verifying offline deterministic parity pipeline..." -ForegroundColor Yellow
            $UsedOfflineFallback = $true

            Stop-VerifyServer
            Start-Sleep -Milliseconds 400

            $PrevOfflineMode = $env:BASELINEX_OFFLINE_MODE
            $env:BASELINEX_OFFLINE_MODE = "true"
            try {
                $UvicornProc = Start-VerifyServer

                $HealthyOffline = $false
                for ($j = 0; $j -lt 30; $j++) {
                    try {
                        $h2 = Invoke-RestMethod -Uri "$BaseUrl/health" -Method Get -TimeoutSec 2
                        if ($h2.status -eq "ok") { $HealthyOffline = $true; break }
                    } catch {
                        Start-Sleep -Milliseconds 500
                    }
                }
                if (-not $HealthyOffline) {
                    Fail-Step "POST /api/modernize/run (offline fallback)" "Offline uvicorn did not become healthy."
                }
                $runResp = Invoke-RestMethod -Uri "$BaseUrl/api/modernize/run" -Method Post -ContentType "application/json" -Body $runBody -TimeoutSec 60
            } finally {
                if ($null -eq $PrevOfflineMode) {
                    Remove-Item Env:BASELINEX_OFFLINE_MODE -ErrorAction SilentlyContinue
                } else {
                    $env:BASELINEX_OFFLINE_MODE = $PrevOfflineMode
                }
            }
        } else {
            Fail-Step "POST /api/modernize/run" $detail
        }
    }
    if ($runResp.status -ne "VERIFIED_PARITY" -or -not $runResp.parity.parity_verified) {
        Fail-Step "POST /api/modernize/run" "Parity did not verify: status=$($runResp.status)"
    }
    $modeLabel = if ($UsedOfflineFallback) { "offline deterministic fallback (live Gemini unavailable)" } else { "live Gemini" }
    Pass-Step "POST /api/modernize/run" "status=$($runResp.status), attempts=$($runResp.attempts.Count), duration=$($runResp.duration_ms) ms ($modeLabel)"
    $Checklist.Add("POST /api/modernize/run parity verification ($modeLabel)")

    # Probe GET /api/audit/metrics
    try {
        $metricsResp = Invoke-RestMethod -Uri "$BaseUrl/api/audit/metrics" -Method Get -TimeoutSec 10
    } catch {
        Fail-Step "GET /api/audit/metrics" $_.Exception.Message
    }
    if ($metricsResp.total_runs -lt 1) {
        Fail-Step "GET /api/audit/metrics" "Expected total_runs >= 1, got $($metricsResp.total_runs)"
    }
    Pass-Step "GET /api/audit/metrics" "total_runs=$($metricsResp.total_runs), parity_pass_rate=$($metricsResp.parity_pass_rate)%"
    $Checklist.Add("Live GET /api/audit/metrics endpoint")
} finally {
    Stop-VerifyServer
    if ($null -eq $PrevAuditDb) {
        Remove-Item Env:BASELINEX_AUDIT_DB -ErrorAction SilentlyContinue
    } else {
        $env:BASELINEX_AUDIT_DB = $PrevAuditDb
    }
    Remove-Item $TempAuditDb, $StdoutLog, $StderrLog -Force -ErrorAction SilentlyContinue
}

Write-Host ""
Write-Host "========================================" -ForegroundColor Green
Write-Host "               DEMO READY               " -ForegroundColor Green
Write-Host "========================================" -ForegroundColor Green
foreach ($item in $Checklist) {
    Write-Host "  [OK] $item" -ForegroundColor Green
}
Write-Host ""
exit 0
