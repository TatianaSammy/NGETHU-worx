<#
.SYNOPSIS
    Fast code-only rebuild and Kind rollout for QAD backend.
.DESCRIPTION
    Rebuilds qad-backend:latest in seconds using Dockerfile.fast on top of the
    existing qad-backend:latest image, loads it into Kind, and restarts the
    backend deployments. Pass -Full to run a full Dockerfile build instead.
#>
param(
    [switch]$Full,
    [switch]$SkipKindLoad
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$ClusterName = "qad"
$KubeContext = "kind-$ClusterName"
$Namespace = "qad"
$Image = "qad-backend:latest"

Push-Location $ProjectRoot
try {
    $env:DOCKER_BUILDKIT = "1"

    $dockerServerVersion = & docker.exe info --format '{{.ServerVersion}}' 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $dockerServerVersion) {
        throw "Docker Desktop's Linux engine is unavailable. Start/restart Docker Desktop, wait for Engine running, then verify with 'docker version'."
    }

    if ($Full) {
        Write-Host "[INFO] Running full Docker build from Dockerfile..." -ForegroundColor Cyan
        docker build -t $Image .
    } else {
        $existing = docker images -q $Image
        if (-not $existing) {
            Write-Host "[WARN] Base image '$Image' not found locally; running full build..." -ForegroundColor Yellow
            docker build -t $Image .
        } else {
            Write-Host "[INFO] Running fast code-only build from Dockerfile.fast..." -ForegroundColor Cyan
            docker build -f Dockerfile.fast --build-arg BASE_IMAGE=$Image -t $Image .
        }
    }

    if ($LASTEXITCODE -ne 0) {
        throw "Docker build failed with exit code $LASTEXITCODE."
    }

    docker tag $Image qad-backend:stable

    if (-not $SkipKindLoad) {
        $tarPath = Join-Path $env:TEMP "qad-backend-fast.tar"
        Write-Host "[INFO] Saving $Image and qad-backend:stable to archive for Kind cluster '$ClusterName'..." -ForegroundColor Cyan
        docker save $Image qad-backend:stable -o $tarPath
        if ($LASTEXITCODE -ne 0) { throw "docker save failed." }
        try {
            Write-Host "[INFO] Loading image archive into Kind cluster '$ClusterName'..." -ForegroundColor Cyan
            kind load image-archive $tarPath --name $ClusterName
            if ($LASTEXITCODE -ne 0) { throw "kind load failed." }
        } finally {
            Remove-Item $tarPath -Force -ErrorAction SilentlyContinue
        }

        Write-Host "[INFO] Restarting backend deployments in namespace '$Namespace'..." -ForegroundColor Cyan
        kubectl --context $KubeContext -n $Namespace rollout restart `
            deployment/qad-web `
            deployment/qad-celery `
            deployment/qad-beat `
            deployment/qad-daphne

        Write-Host "[INFO] Waiting for qad-web rollout..." -ForegroundColor Cyan
        kubectl --context $KubeContext -n $Namespace rollout status deployment/qad-web --timeout=180s
    }

    Write-Host "[OK] Rebuild and rollout complete." -ForegroundColor Green
}
finally {
    Pop-Location
}

