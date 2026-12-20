# ==============================================================================
# QAD — Quick Start & Launch Script
# ==============================================================================
# Usage:
#   .\start.ps1
# ==============================================================================
param(
    [switch]$NoBrowser,
    [switch]$SkipPortForward
)

function Sync-ExchangeCredentialsFromEnv {
    $envFile = Join-Path $PSScriptRoot ".env"
    if (-not (Test-Path -LiteralPath $envFile)) {
        Write-Host "[WARN] .env was not found; keeping the current Kubernetes mail credentials." -ForegroundColor Yellow
        return
    }

    $mailValues = @{}
    foreach ($line in Get-Content -LiteralPath $envFile) {
        if ($line -match '^\s*(EXCHANGE_USERNAME|EXCHANGE_PASSWORD)\s*=(.*)$') {
            $mailValues[$Matches[1]] = $Matches[2].Trim()
        }
    }

    if (-not $mailValues.EXCHANGE_USERNAME -or -not $mailValues.EXCHANGE_PASSWORD) {
        Write-Host "[WARN] .env must contain EXCHANGE_USERNAME and EXCHANGE_PASSWORD; keeping the current Kubernetes mail credentials." -ForegroundColor Yellow
        return
    }

    $desiredData = @{
        EXCHANGE_USERNAME = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($mailValues.EXCHANGE_USERNAME))
        EXCHANGE_PASSWORD = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($mailValues.EXCHANGE_PASSWORD))
    }
    $patchJson = @{ data = $desiredData } | ConvertTo-Json -Compress
    $patchFile = Join-Path ([IO.Path]::GetTempPath()) ("qad-mail-secret-" + [guid]::NewGuid().ToString("N") + ".json")

    try {
        [IO.File]::WriteAllText($patchFile, $patchJson, [Text.UTF8Encoding]::new($false))

        $secretJson = & kubectl.exe --context kind-qad -n qad get secret qad-secrets -o json
        if ($LASTEXITCODE -ne 0) {
            throw "Could not read Kubernetes Secret qad-secrets."
        }
        $currentSecret = ($secretJson -join "`n") | ConvertFrom-Json

        if ($currentSecret.data.EXCHANGE_USERNAME -eq $desiredData.EXCHANGE_USERNAME -and
            $currentSecret.data.EXCHANGE_PASSWORD -eq $desiredData.EXCHANGE_PASSWORD) {
            Write-Host "[OK] Kubernetes mail credentials already match .env." -ForegroundColor Green
            return
        }

        & kubectl.exe --context kind-qad -n qad patch secret qad-secrets --type merge --patch-file $patchFile | Out-Null
        if ($LASTEXITCODE -ne 0) {
            throw "Could not sync .env mail credentials to Kubernetes."
        }
        Write-Host "[INFO] Synced Exchange credentials from .env." -ForegroundColor Cyan

        foreach ($deployment in @("qad-web", "qad-daphne", "qad-celery", "qad-beat")) {
            & kubectl.exe --context kind-qad -n qad rollout restart "deployment/$deployment" | Out-Null
            if ($LASTEXITCODE -ne 0) {
                throw "Could not restart deployment/$deployment after the mail credential update."
            }
        }
        foreach ($deployment in @("qad-web", "qad-daphne", "qad-celery", "qad-beat")) {
            & kubectl.exe --context kind-qad -n qad rollout status "deployment/$deployment" --timeout=180s | Out-Null
            if ($LASTEXITCODE -ne 0) {
                throw "deployment/$deployment did not become ready after the mail credential update."
            }
        }
    } finally {
        Remove-Item -LiteralPath $patchFile -Force -ErrorAction SilentlyContinue
    }
}

$global:QADStartupSucceeded = $false

Write-Host "=============================================================" -ForegroundColor Cyan
Write-Host "  Launching QAD (Quality Assurance Department) System" -ForegroundColor Cyan
Write-Host "=============================================================" -ForegroundColor Cyan

# Docker Desktop must have its Linux engine running before Kind can be queried.
if (-not (Get-Command docker.exe -ErrorAction SilentlyContinue)) {
    Write-Host "`n[ERROR] Docker CLI was not found. Start or install Docker Desktop, then reopen PowerShell." -ForegroundColor Red
    return
}
$dockerServerVersion = & docker.exe info --format '{{.ServerVersion}}' 2>$null
if ($LASTEXITCODE -ne 0 -or -not $dockerServerVersion) {
    Write-Host "`n[ERROR] Docker Desktop's Linux engine is unavailable. Start/restart Docker Desktop, wait for Engine running, then verify with 'docker version'." -ForegroundColor Red
    return
}

# 1. Check if Kind cluster is running
$clusterList = (& kind.exe get clusters 2>$null)
if ($clusterList -notcontains "qad") {
    Write-Host "`n[INFO] Kind cluster 'qad' not found. Starting deployment..." -ForegroundColor Yellow
    & .\k8s\deploy-local.ps1
    if ($LASTEXITCODE -ne 0) {
        Write-Host "`n[ERROR] Deployment failed." -ForegroundColor Red
        return
    }
} else {
    Write-Host "`n[OK] Kubernetes cluster 'qad' is active." -ForegroundColor Green
}

# 2. Ensure kubectl context is set
kubectl.exe config use-context kind-qad | Out-Null

# Keep the cluster's mail credentials in sync with the local .env on each QAD start.
Sync-ExchangeCredentialsFromEnv

# 3. Wait for the user-facing deployments before opening the app
foreach ($deployment in @("qad-web", "qad-nginx")) {
    Write-Host "[INFO] Waiting for deployment/$deployment..." -ForegroundColor Cyan
    kubectl.exe --context kind-qad -n qad rollout status "deployment/$deployment" --timeout=180s
    if ($LASTEXITCODE -ne 0) {
        Write-Host "`n[ERROR] deployment/$deployment is not ready; the app was not opened." -ForegroundColor Red
        kubectl.exe --context kind-qad -n qad get pods
        return
    }
}

# 4. Verify pods
Write-Host "[INFO] Checking pod statuses..." -ForegroundColor Cyan
kubectl.exe --context kind-qad -n qad get pods

Write-Host @"

=============================================================
  App is LIVE and Ready!
=============================================================
  Application URL:        http://localhost:8000
  Django Admin URL:       http://localhost:8000/admin/
  Use your configured QAD account to sign in.
=============================================================
"@ -ForegroundColor Green

# 5. Signal readiness to the automatic supervisor.
$global:QADStartupSucceeded = $true

if ($SkipPortForward) {
    return
}

# 6. Open default browser to admin login unless running unattended.
if (-not $NoBrowser) {
    Start-Process "http://localhost:8000/admin/"
}

# 7. Start port-forwarding
kubectl.exe --context kind-qad -n qad port-forward svc/qad-nginx 8000:80

