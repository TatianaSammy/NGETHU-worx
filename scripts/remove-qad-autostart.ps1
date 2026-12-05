$ErrorActionPreference = "Continue"

$TaskName = "QAD Auto Start"
$LogDirectory = Join-Path $env:LOCALAPPDATA "QAD\logs"
$PortForwardPidPath = Join-Path $LogDirectory "qad-port-forward.pid"

Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
Start-Sleep -Seconds 2

if (Test-Path -LiteralPath $PortForwardPidPath) {
    $processId = 0
    [void][int]::TryParse((Get-Content -LiteralPath $PortForwardPidPath -Raw), [ref]$processId)
    if ($processId -gt 0) {
        $processInfo = Get-CimInstance Win32_Process -Filter "ProcessId = $processId" -ErrorAction SilentlyContinue
        if (
            $processInfo -and
            $processInfo.Name -ieq "kubectl.exe" -and
            $processInfo.CommandLine -like "*port-forward*svc/qad-nginx*8000:80*"
        ) {
            Stop-Process -Id $processId -Force -ErrorAction SilentlyContinue
        }
    }
    Remove-Item -LiteralPath $PortForwardPidPath -Force -ErrorAction SilentlyContinue
}

Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
Write-Host "QAD autostart was removed." -ForegroundColor Yellow
