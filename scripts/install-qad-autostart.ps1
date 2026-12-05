$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$SupervisorScript = Join-Path $PSScriptRoot "qad-autostart-supervisor.ps1"
$TaskName = "QAD Auto Start"
$PowerShellExe = Join-Path $env:WINDIR "System32\WindowsPowerShell\v1.0\powershell.exe"
$CurrentUser = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name

if (-not (Test-Path -LiteralPath $SupervisorScript)) {
    throw "The QAD autostart supervisor was not found: $SupervisorScript"
}

$arguments = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$SupervisorScript`""
$action = New-ScheduledTaskAction -Execute $PowerShellExe -Argument $arguments -WorkingDirectory $ProjectRoot
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $CurrentUser
$principal = New-ScheduledTaskPrincipal -UserId $CurrentUser -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -Hidden

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $action `
    -Trigger $trigger `
    -Principal $principal `
    -Settings $settings `
    -Description "Waits for Docker Desktop, starts QAD on Kind, and maintains its localhost port-forward." `
    -Force | Out-Null

Start-ScheduledTask -TaskName $TaskName
Write-Host "QAD autostart was installed and started for $CurrentUser." -ForegroundColor Green
Write-Host "It waits for Docker and serves the application at http://localhost:8000." -ForegroundColor Cyan
Write-Host "Logs: $env:LOCALAPPDATA\QAD\logs" -ForegroundColor Cyan
