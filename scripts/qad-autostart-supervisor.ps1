$ErrorActionPreference = "Continue"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$StartScript = Join-Path $ProjectRoot "start.ps1"
$LogDirectory = Join-Path $env:LOCALAPPDATA "QAD\logs"
$LogPath = Join-Path $LogDirectory "qad-autostart.log"
$PortForwardPidPath = Join-Path $LogDirectory "qad-port-forward.pid"
$DockerCli = (Get-Command docker.exe -ErrorAction SilentlyContinue).Source
$PowerShellExe = Join-Path $env:WINDIR "System32\WindowsPowerShell\v1.0\powershell.exe"
$Mutex = [System.Threading.Mutex]::new($false, "Local\QADAutoStartSupervisor")
$MutexAcquired = $false
$PortForwardProcess = $null
$PortForwardErrorPath = $null

New-Item -ItemType Directory -Path $LogDirectory -Force | Out-Null

function Write-Log {
    param([Parameter(Mandatory = $true)][string]$Message)

    if ((Test-Path $LogPath) -and (Get-Item $LogPath).Length -gt 1048576) {
        Move-Item -LiteralPath $LogPath -Destination "$LogPath.1" -Force
    }
    Add-Content -LiteralPath $LogPath -Encoding UTF8 -Value "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $Message"
}

function Test-DockerEngine {
    if (-not $DockerCli) {
        return $false
    }

    $serverVersion = & $DockerCli info --format '{{.ServerVersion}}' 2>$null
    return ($LASTEXITCODE -eq 0 -and -not [string]::IsNullOrWhiteSpace(($serverVersion | Out-String).Trim()))
}

function Invoke-QadPreparation {
    $global:QADStartupSucceeded = $false
    $runLog = Join-Path $LogDirectory ("qad-start-{0}.log" -f (Get-Date -Format "yyyyMMdd-HHmmss"))
    Write-Log "Preparing QAD deployments."
    & $StartScript -NoBrowser -SkipPortForward *> $runLog

    if ($global:QADStartupSucceeded) {
        Write-Log "QAD web and nginx deployments are ready."
        return $true
    }

    Write-Log "QAD preparation did not complete. Recent output follows."
    if (Test-Path $runLog) {
        Get-Content -LiteralPath $runLog -Tail 12 | ForEach-Object { Write-Log ([string]$_) }
    }
    return $false
}

function Stop-QadPortForward {
    if ($PortForwardProcess -and -not $PortForwardProcess.HasExited) {
        Stop-Process -Id $PortForwardProcess.Id -Force -ErrorAction SilentlyContinue
        try { $PortForwardProcess.WaitForExit(5000) } catch { }
    }
    $script:PortForwardProcess = $null
    if (Test-Path $PortForwardPidPath) {
        Remove-Item -LiteralPath $PortForwardPidPath -Force -ErrorAction SilentlyContinue
    }
}

function Start-QadPortForward {
    $kubectlCommand = Get-Command kubectl.exe -ErrorAction SilentlyContinue
    if (-not $kubectlCommand) {
        Write-Log "kubectl.exe was not found; will retry after a short delay."
        return $null
    }

    $runId = Get-Date -Format "yyyyMMdd-HHmmss"
    $stdoutPath = Join-Path $LogDirectory "qad-port-forward-$runId.out.log"
    $stderrPath = Join-Path $LogDirectory "qad-port-forward-$runId.err.log"
    try {
        $process = Start-Process `
            -FilePath $kubectlCommand.Source `
            -ArgumentList @("--context", "kind-qad", "-n", "qad", "port-forward", "svc/qad-nginx", "8000:80", "--address", "127.0.0.1") `
            -WorkingDirectory $ProjectRoot `
            -WindowStyle Hidden `
            -RedirectStandardOutput $stdoutPath `
            -RedirectStandardError $stderrPath `
            -PassThru
        Set-Content -LiteralPath $PortForwardPidPath -Value $process.Id -Encoding ASCII
        $script:PortForwardErrorPath = $stderrPath
        return $process
    } catch {
        Write-Log "Could not start the QAD port-forward: $($_.Exception.Message)"
        return $null
    }
}

try {
    $MutexAcquired = $Mutex.WaitOne(0)
    if (-not $MutexAcquired) {
        Write-Log "Another QAD autostart supervisor is already running."
        return
    }

    Write-Log "QAD autostart supervisor started; waiting for Docker Desktop's Linux engine."
    $waitingForDocker = $false
    $prepared = $false

    while ($true) {
        if (-not (Test-DockerEngine)) {
            if ($PortForwardProcess) {
                Stop-QadPortForward
            }
            if ($prepared -or -not $waitingForDocker) {
                Write-Log "Docker's Linux engine is unavailable; QAD is paused until it returns."
            }
            $prepared = $false
            $waitingForDocker = $true
            Start-Sleep -Seconds 10
            continue
        }

        if ($waitingForDocker) {
            Write-Log "Docker's Linux engine is available."
            $waitingForDocker = $false
        }

        if (-not $prepared) {
            if (-not (Invoke-QadPreparation)) {
                Start-Sleep -Seconds 15
                continue
            }
            $prepared = $true
        }

        if ($PortForwardProcess -and $PortForwardProcess.HasExited) {
            Write-Log "QAD port-forward exited with code $($PortForwardProcess.ExitCode)."
            if ($PortForwardErrorPath -and (Test-Path $PortForwardErrorPath)) {
                Get-Content -LiteralPath $PortForwardErrorPath -Tail 8 | ForEach-Object { Write-Log ([string]$_) }
            }
            Stop-QadPortForward
            $prepared = $false
            Start-Sleep -Seconds 5
            continue
        }

        if (-not $PortForwardProcess) {
            $PortForwardProcess = Start-QadPortForward
            if (-not $PortForwardProcess) {
                $prepared = $false
                Start-Sleep -Seconds 10
                continue
            }
            Start-Sleep -Seconds 2
            if ($PortForwardProcess.HasExited) {
                Write-Log "QAD port-forward could not bind localhost:8000."
                if ($PortForwardErrorPath -and (Test-Path $PortForwardErrorPath)) {
                    Get-Content -LiteralPath $PortForwardErrorPath -Tail 8 | ForEach-Object { Write-Log ([string]$_) }
                }
                Stop-QadPortForward
                $prepared = $false
                Start-Sleep -Seconds 10
                continue
            }
            Write-Log "QAD is available at http://localhost:8000."
        }

        Start-Sleep -Seconds 10
    }
} finally {
    Stop-QadPortForward
    if ($MutexAcquired) {
        try { $Mutex.ReleaseMutex() } catch { }
    }
    $Mutex.Dispose()
}
