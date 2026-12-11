<#
.SYNOPSIS
  Builds and deploys BaseLineX as a single-origin container to Google Cloud Run (asia-south1).
  Secrets are passed at deploy time via runtime env vars / Secret Manager and never baked into the image.
#>
$ErrorActionPreference = "Stop"
throw "Cloud Run deployment is disabled while authentication and quota storage use local SQLite. Use the persistent single-instance Render blueprint, or migrate these tables to a shared database before re-enabling Cloud Run."

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $RepoRoot

# 1. Verify gcloud CLI
$Gcloud = Get-Command gcloud -ErrorAction SilentlyContinue
if (-not $Gcloud) {
    throw "Google Cloud CLI ('gcloud') was not found on PATH. Install Google Cloud SDK first."
}

# 2. Validate required environment configuration
$ProjectId = $env:GCP_PROJECT_ID
if ([string]::IsNullOrWhiteSpace($ProjectId)) {
    $ProjectId = (gcloud config get-value project 2>$null).Trim()
}
if ([string]::IsNullOrWhiteSpace($ProjectId)) {
    throw "Set `$env:GCP_PROJECT_ID or run 'gcloud config set project <PROJECT_ID>' before deploying."
}

$Region = if ($env:BASELINEX_REGION) { $env:BASELINEX_REGION } else { "asia-south1" }
$ServiceName = if ($env:BASELINEX_SERVICE) { $env:BASELINEX_SERVICE } else { "baselinex" }
$ArRepo = if ($env:BASELINEX_AR_REPO) { $env:BASELINEX_AR_REPO } else { "baselinex" }
$GeminiModel = if ($env:GEMINI_MODEL) { $env:GEMINI_MODEL } else { "gemini-4-hydrogen" }
$FirestoreCol = if ($env:BASELINEX_FIRESTORE_COLLECTION) { $env:BASELINEX_FIRESTORE_COLLECTION } else { "modernization_runs" }

Write-Host ""
Write-Host "BaseLineX Cloud Run Deployment" -ForegroundColor Cyan
Write-Host "  Project : $ProjectId"
Write-Host "  Region  : $Region"
Write-Host "  Service : $ServiceName"
Write-Host "  AR Repo : $ArRepo"
Write-Host ""

# 3. Enable required Google Cloud APIs
Write-Host "[1/4] Enabling Cloud Build, Artifact Registry, Cloud Run, Firestore, and Storage APIs..." -ForegroundColor Cyan
gcloud services enable `
    run.googleapis.com `
    cloudbuild.googleapis.com `
    artifactregistry.googleapis.com `
    firestore.googleapis.com `
    storage.googleapis.com `
    --project $ProjectId

# 4. Ensure Artifact Registry repository exists
Write-Host "[2/4] Ensuring Artifact Registry Docker repository '$ArRepo' exists in $Region..." -ForegroundColor Cyan
$prevErrorAction = $ErrorActionPreference
$ErrorActionPreference = "Continue"
$repoExists = gcloud artifacts repositories describe $ArRepo --location $Region --project $ProjectId 2>$null
$describeExitCode = $LASTEXITCODE
$ErrorActionPreference = $prevErrorAction
if ($describeExitCode -ne 0) {
    gcloud artifacts repositories create $ArRepo `
        --repository-format=docker `
        --location=$Region `
        --description="BaseLineX container images" `
        --project=$ProjectId
}

# 5. Run Cloud Build (pytest + multi-stage Docker build + push)
Write-Host "[3/4] Submitting build & push pipeline via cloudbuild.yaml..." -ForegroundColor Cyan
gcloud builds submit `
    --config cloudbuild.yaml `
    --project $ProjectId `
    --substitutions "_REGION=$Region,_REPO=$ArRepo,_SERVICE=$ServiceName" `
    .

# 6. Deploy single Cloud Run revision with runtime environment configuration (never baked into image)
Write-Host "[4/4] Deploying Cloud Run service with runtime environment configuration..." -ForegroundColor Cyan
$EnvPairs = @(
    "BASELINEX_CLOUD_MODE=true",
    "GCP_PROJECT_ID=$ProjectId",
    "GEMINI_MODEL=$GeminiModel",
    "BASELINEX_FIRESTORE_COLLECTION=$FirestoreCol"
)
if (-not [string]::IsNullOrWhiteSpace($env:BASELINEX_GCS_BUCKET)) {
    $EnvPairs += "BASELINEX_GCS_BUCKET=$($env:BASELINEX_GCS_BUCKET)"
}
if (-not [string]::IsNullOrWhiteSpace($env:GEMINI_API_KEY)) {
    $EnvPairs += "GEMINI_API_KEY=$($env:GEMINI_API_KEY)"
} else {
    Write-Host "  Note: GEMINI_API_KEY not set in shell; bind it via Secret Manager (--set-secrets GEMINI_API_KEY=gemini-api-key:latest) or deterministic offline mode will run." -ForegroundColor Yellow
}

$EnvArg = $EnvPairs -join ","
$ImageUri = "$Region-docker.pkg.dev/$ProjectId/$ArRepo/${ServiceName}:latest"
gcloud run deploy $ServiceName `
    --image $ImageUri `
    --region $Region `
    --platform managed `
    --allow-unauthenticated `
    --port 8080 `
    --project $ProjectId `
    --set-env-vars $EnvArg

$ServiceUrl = (gcloud run services describe $ServiceName --region $Region --project $ProjectId --format="value(status.url)").Trim()
Write-Host ""
Write-Host "Deployment complete!" -ForegroundColor Green
Write-Host "  Live URL : $ServiceUrl"
Write-Host "  Health   : $ServiceUrl/health"
