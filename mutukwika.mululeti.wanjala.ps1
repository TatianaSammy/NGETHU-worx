[CmdletBinding()]
param()

# One invocation always rebuilds, rolls out, and starts QAD.
$ErrorActionPreference = "Stop"
$ProjectRoot = $PSScriptRoot

function Invoke-CheckedCommand {
    param(
        [Parameter(Mandatory = $true)][string]$Program,
        [Parameter(Mandatory = $true)][string[]]$Arguments,
        [Parameter(Mandatory = $true)][string]$Step
    )

    Write-Host "`n==> $Step" -ForegroundColor Cyan
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$Step failed with exit code $LASTEXITCODE."
    }
}

function Show-QADStartupDiagnostics {
    Write-Host "`n==> QAD startup diagnostics" -ForegroundColor Yellow
    try {
        & kubectl.exe --context kind-qad -n qad get deployments,pods -o wide
        foreach ($deployment in @("qad-web", "qad-daphne", "qad-celery", "qad-beat", "qad-nginx")) {
            Write-Host "`nRecent logs: deployment/$deployment" -ForegroundColor Yellow
            & kubectl.exe --context kind-qad -n qad logs "deployment/$deployment" --all-containers=true --tail=60
        }
        Write-Host "`nMigration job details and logs:" -ForegroundColor Yellow
        & kubectl.exe --context kind-qad -n qad describe job qad-migrate
        & kubectl.exe --context kind-qad -n qad logs job/qad-migrate -c migrate --tail=120
        & kubectl.exe --context kind-qad -n qad logs job/qad-migrate -c wait-for-postgres --tail=60
        Write-Host "`nRecent Kubernetes events:" -ForegroundColor Yellow
        & kubectl.exe --context kind-qad -n qad get events --sort-by=.lastTimestamp
    } catch {
        Write-Host "Could not collect Kubernetes diagnostics: $($_.Exception.Message)" -ForegroundColor Yellow
    }
}

function Start-QADSupervisor {
    $startupTask = Get-ScheduledTask -TaskName "QAD Auto Start" -ErrorAction SilentlyContinue
    if ($startupTask -and $startupTask.State -ne "Running") {
        Start-ScheduledTask -TaskName "QAD Auto Start"
    }
}

Push-Location $ProjectRoot
try {
    Write-Host "Preparing Docker and the QAD Kind cluster..." -ForegroundColor Cyan
    $dockerServerVersion = & docker.exe info --format '{{.ServerVersion}}' 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $dockerServerVersion) {
        throw "Docker Desktop's Linux engine is unavailable. Start Docker Desktop and retry."
    }

    $clusters = @((& kind.exe get clusters 2>$null) -split "[\r\n]+" | Where-Object { $_ })
    if ($clusters -notcontains "qad") {
        Write-Host "Kind cluster 'qad' is missing; creating it with the local deployment script..." -ForegroundColor Cyan
        & (Join-Path $ProjectRoot "k8s\deploy-local.ps1")
        $clusters = @((& kind.exe get clusters 2>$null) -split "[\r\n]+" | Where-Object { $_ })
        if ($clusters -notcontains "qad") {
            throw "Could not create the Kind cluster 'qad'. See the deployment output above."
        }
    }
    Invoke-CheckedCommand "kubectl.exe" @("config", "use-context", "kind-qad") "Selecting the QAD Kubernetes context"

    Invoke-CheckedCommand "docker.exe" @("build", "--network=host", "-t", "qad-backend:latest", ".") "Building the QAD backend image"
    Invoke-CheckedCommand "docker.exe" @("build", "--network=host", "-f", "Dockerfile.nginx", "-t", "qad-nginx:stable", ".") "Building the Nginx image"

    Invoke-CheckedCommand "kind.exe" @("load", "docker-image", "qad-backend:latest", "--name", "qad") "Loading the backend image into Kind"
    Invoke-CheckedCommand "kind.exe" @("load", "docker-image", "qad-nginx:stable", "--name", "qad") "Loading the Nginx image into Kind"

    Invoke-CheckedCommand "kubectl.exe" @("--context", "kind-qad", "-n", "qad", "delete", "job/qad-migrate", "--ignore-not-found=true", "--wait=true") "Removing the previous migration job"
    Invoke-CheckedCommand "kubectl.exe" @("--context", "kind-qad", "apply", "-k", "k8s/overlays/local") "Applying the local Kubernetes manifests"
    Invoke-CheckedCommand "kubectl.exe" @("--context", "kind-qad", "-n", "qad", "wait", "--for=condition=complete", "job/qad-migrate", "--timeout=660s") "Waiting for database migrations and static files"

    $deployments = @("qad-web", "qad-daphne", "qad-celery", "qad-beat", "qad-nginx")
    foreach ($deployment in $deployments) {
        Invoke-CheckedCommand "kubectl.exe" @("--context", "kind-qad", "-n", "qad", "rollout", "restart", "deployment/$deployment") "Restarting deployment/$deployment"
    }
    foreach ($deployment in $deployments) {
        Invoke-CheckedCommand "kubectl.exe" @("--context", "kind-qad", "-n", "qad", "rollout", "status", "deployment/$deployment", "--timeout=240s") "Waiting for deployment/$deployment"
    }

    # Run the startup checks only after the rebuilt images are rolled out.
    Write-Host "`nSyncing .env mail credentials and confirming app startup..." -ForegroundColor Cyan
    $global:QADStartupSucceeded = $false
    & (Join-Path $ProjectRoot "start.ps1") -SkipPortForward
    if (-not $global:QADStartupSucceeded) {
        throw "The new containers rolled out, but the QAD startup check did not pass."
    }

    # The rollout can replace nginx and interrupt its existing port-forward.
    # Ensure the supervisor is running and verify both health and the login page.
    Start-QADSupervisor

    $ready = $false
    $readyDeadline = (Get-Date).AddMinutes(2)
    while ((Get-Date) -lt $readyDeadline) {
        try {
            $healthResponse = Invoke-WebRequest -UseBasicParsing -Uri "http://localhost:8000/health/ready/" -TimeoutSec 4
            $loginResponse = Invoke-WebRequest -UseBasicParsing -Uri "http://localhost:8000/accounts/login/?next=/" -TimeoutSec 8
            if ([int]$healthResponse.StatusCode -eq 200 -and [int]$loginResponse.StatusCode -eq 200) {
                $ready = $true
                break
            }
        } catch {
            Start-Sleep -Seconds 3
        }
    }
    if (-not $ready) {
        throw "The Kubernetes rollout completed, but the health check or login page did not return HTTP 200 at localhost:8000."
    }

    Write-Host "`nQAD rebuild and rollout completed. Open http://localhost:8000." -ForegroundColor Green
} catch {
    Show-QADStartupDiagnostics
    Write-Error $_
    exit 1
} finally {
    Pop-Location
}
