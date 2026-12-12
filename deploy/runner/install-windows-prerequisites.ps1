# Run as Administrator. Installs prerequisites only; does not expose a network service.
# This script never restarts Windows automatically or changes execution policy.
$ErrorActionPreference = 'Stop'
$runnerIdentity = [Security.Principal.WindowsIdentity]::GetCurrent()
$runnerPrincipal = [Security.Principal.WindowsPrincipal]::new($runnerIdentity)
if (-not $runnerPrincipal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Run this script from an administrator PowerShell window.'
}

$runnerRepo = Split-Path (Split-Path $PSScriptRoot -Parent) -Parent
$runnerStateDir = Join-Path $runnerRepo '.baselinex-artifacts\runner-setup'
New-Item -ItemType Directory -Path $runnerStateDir -Force | Out-Null
$runnerStatePath = Join-Path $runnerStateDir 'windows-prerequisites.json'

function Save-RunnerSetupState([string]$Stage, [bool]$Complete, [bool]$RestartNeeded) {
    $script:runnerLastStage = $Stage
    [pscustomobject]@{
        stage = $Stage
        complete = $Complete
        restart_needed = $RestartNeeded
        updated_at = [DateTime]::UtcNow.ToString('o')
    } | ConvertTo-Json | Set-Content -LiteralPath $runnerStatePath -Encoding utf8
}

$runnerRestartNeeded = $false
try {
    Save-RunnerSetupState 'installing_wsl' $false $false
    $runnerMsi = Join-Path $runnerStateDir 'wsl.3.0.5.0.x64.msi'
    if (Test-Path -LiteralPath $runnerMsi) {
        $runnerExpectedHash = '2313efc5873e3f8552f42e77f950fabd913c0289078fa89d2100f3421a525eaa'
        if ((Get-FileHash -LiteralPath $runnerMsi -Algorithm SHA256).Hash -ne $runnerExpectedHash) {
            throw 'WSL installer hash verification failed.'
        }
        if ((Get-AuthenticodeSignature -LiteralPath $runnerMsi).Status -ne 'Valid') {
            throw 'WSL installer signature verification failed.'
        }
        $runnerMsiLog = Join-Path $runnerStateDir 'wsl-msi-install.log'
        $runnerInstall = Start-Process -FilePath "$env:WINDIR\System32\msiexec.exe" -WindowStyle Hidden -Wait -PassThru -ArgumentList '/i', ('"' + $runnerMsi + '"'), '/qn', '/norestart', '/L*v', ('"' + $runnerMsiLog + '"')
        if ($runnerInstall.ExitCode -notin @(0,3010)) {
            throw ('WSL standalone installation failed. Installer exit code: ' + $runnerInstall.ExitCode)
        }
        $runnerRestartNeeded = $runnerInstall.ExitCode -eq 3010
    } else {
        & winget install --id Microsoft.WSL --exact --source winget --silent --disable-interactivity --no-upgrade *> (Join-Path $runnerStateDir 'wsl-install.log')
        if ($LASTEXITCODE -ne 0) {
            throw ('WSL installation did not complete. Installer exit code: ' + $LASTEXITCODE)
        }
    }

    Save-RunnerSetupState 'enabling_virtual_machine_platform' $false $false
    $runnerFeature = Enable-WindowsOptionalFeature -Online -FeatureName VirtualMachinePlatform -All -NoRestart
    $runnerRestartNeeded = $runnerRestartNeeded -or [bool]$runnerFeature.RestartNeeded

    Save-RunnerSetupState 'installing_tunnel_client' $false $runnerRestartNeeded
    & winget list --id Cloudflare.cloudflared --exact --source winget --disable-interactivity *> (Join-Path $runnerStateDir 'tunnel-check.log')
    if ($LASTEXITCODE -ne 0) {
        & winget install --id Cloudflare.cloudflared --exact --source winget --silent --disable-interactivity *> (Join-Path $runnerStateDir 'tunnel-install.log')
        if ($LASTEXITCODE -ne 0) {
            throw ('Tunnel client installation did not complete. Installer exit code: ' + $LASTEXITCODE)
        }
    }

    Save-RunnerSetupState 'prerequisites_installed' $true $runnerRestartNeeded
} catch {
    [pscustomobject]@{
        stage = 'installation_failed'
        failed_step = $script:runnerLastStage
        complete = $false
        restart_needed = $runnerRestartNeeded
        error = $_.Exception.Message
        updated_at = [DateTime]::UtcNow.ToString('o')
    } | ConvertTo-Json | Set-Content -LiteralPath $runnerStatePath -Encoding utf8
    throw
}
