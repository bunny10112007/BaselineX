<#
.SYNOPSIS
  Starts the BaseLineX FastAPI backend (port 8000) and Vite frontend (port 5173).
#>
$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$FrontendDir = Join-Path $RepoRoot "frontend"
$EnvPath = Join-Path $RepoRoot ".env"
$EnvExamplePath = Join-Path $RepoRoot ".env.example"

Write-Host ""
Write-Host "BaseLineX Local Dev Launcher" -ForegroundColor Cyan

# 1. Check .env
if (-not (Test-Path $EnvPath)) {
    if (Test-Path $EnvExamplePath) {
        Copy-Item $EnvExamplePath $EnvPath
        Write-Host "[env] Created .env from .env.example (offline mode active until GEMINI_API_KEY is set)." -ForegroundColor Yellow
    } else {
        Write-Host "[env] Warning: .env not found; running in offline deterministic mode." -ForegroundColor Yellow
    }
} else {
    Write-Host "[env] Found .env" -ForegroundColor Green
}

# 2. Kill any stale process on port 8000
$staleConnections = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue
if ($staleConnections) {
    $stalePids = $staleConnections | Select-Object -ExpandProperty OwningProcess -Unique
    foreach ($pidToKill in $stalePids) {
        if ($pidToKill -and $pidToKill -ne 0) {
            Write-Host "[port 8000] Stopping stale process PID $pidToKill..." -ForegroundColor Yellow
            Stop-Process -Id $pidToKill -Force -ErrorAction SilentlyContinue
        }
    }
    Start-Sleep -Milliseconds 400
}

# 3. Resolve uv executable
$UvCmd = Get-Command uv -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source
if (-not $UvCmd) {
    $WingetUv = Get-ChildItem "$env:LOCALAPPDATA\Microsoft\WinGet\Packages" -Filter "uv.exe" -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty FullName
    if ($WingetUv) { $UvCmd = $WingetUv }
}
if (-not $UvCmd) {
    throw "Could not locate 'uv'. Install uv or add it to PATH before running scripts/dev.ps1."
}

# 4. Ensure frontend dependencies exist
if (-not (Test-Path (Join-Path $FrontendDir "node_modules"))) {
    Write-Host "[frontend] Installing npm dependencies..." -ForegroundColor Cyan
    Push-Location $FrontendDir
    try {
        npm.cmd install
    } finally {
        Pop-Location
    }
}

$backendProc = $null
$frontendProc = $null

try {
    Write-Host "[backend] Starting FastAPI on http://127.0.0.1:8000 ..." -ForegroundColor Cyan
    $backendProc = Start-Process -FilePath $UvCmd `
        -ArgumentList @("run", "uvicorn", "app.main:app", "--reload", "--port", "8000") `
        -WorkingDirectory $RepoRoot `
        -NoNewWindow `
        -PassThru

    Write-Host "[frontend] Starting Vite dev server on http://localhost:5173 ..." -ForegroundColor Cyan
    $frontendProc = Start-Process -FilePath "npm.cmd" `
        -ArgumentList @("run", "dev") `
        -WorkingDirectory $FrontendDir `
        -NoNewWindow `
        -PassThru

    Write-Host ""
    Write-Host "BaseLineX is running:" -ForegroundColor Green
    Write-Host "  Frontend UI : http://localhost:5173"
    Write-Host "  Backend API : http://127.0.0.1:8000/api/health"
    Write-Host "  OpenAPI Docs: http://127.0.0.1:8000/docs"
    Write-Host "Press Ctrl+C to stop both servers." -ForegroundColor DarkGray
    Write-Host ""

    while (-not $backendProc.HasExited -and -not $frontendProc.HasExited) {
        Start-Sleep -Milliseconds 500
    }
} finally {
    if ($backendProc -and -not $backendProc.HasExited) {
        Stop-Process -Id $backendProc.Id -Force -ErrorAction SilentlyContinue
    }
    if ($frontendProc -and -not $frontendProc.HasExited) {
        Stop-Process -Id $frontendProc.Id -Force -ErrorAction SilentlyContinue
    }
    Write-Host "[dev] Stopped BaseLineX services." -ForegroundColor DarkGray
}
