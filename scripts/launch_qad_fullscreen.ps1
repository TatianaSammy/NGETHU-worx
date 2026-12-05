param(
    [Parameter(Position = 0)]
    [ValidatePattern('^https?://')]
    [string]$AppUrl = 'http://127.0.0.1:8000/',

    [switch]$SkipCompose
)

$projectRoot = Split-Path -Parent $PSScriptRoot

if (-not $SkipCompose) {
    if (-not (Get-Command docker.exe -ErrorAction SilentlyContinue)) {
        throw 'Docker Desktop was not found. Start Docker Desktop and try again.'
    }

    Push-Location $projectRoot
    try {
        & docker compose up -d
        if ($LASTEXITCODE -ne 0) {
            throw 'docker compose up failed; check the Compose output above.'
        }
    } finally {
        Pop-Location
    }

    $appUri = [Uri]$AppUrl
    $healthUrl = '{0}://{1}/health/ready/' -f $appUri.Scheme, $appUri.Authority
    $ready = $false
    for ($attempt = 0; $attempt -lt 90; $attempt++) {
        try {
            $response = Invoke-WebRequest -Uri $healthUrl -UseBasicParsing -TimeoutSec 3
            if ($response.StatusCode -ge 200 -and $response.StatusCode -lt 400) {
                $ready = $true
                break
            }
        } catch {
            # Keep waiting while Compose starts the web and proxy services.
        }
        if ($attempt -lt 89) {
            Start-Sleep -Seconds 2
        }
    }
    if (-not $ready) {
        throw "QAD did not become ready at $healthUrl within 3 minutes."
    }
}

$firefoxCandidates = @(
    (Get-Command firefox.exe -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -First 1),
    (Join-Path $env:ProgramFiles 'Mozilla Firefox\firefox.exe'),
    (Join-Path ${env:ProgramFiles(x86)} 'Mozilla Firefox\firefox.exe'),
    (Join-Path $env:LOCALAPPDATA 'Mozilla Firefox\firefox.exe')
) | Where-Object { $_ -and (Test-Path -LiteralPath $_) }

if (-not $firefoxCandidates) {
    $appPathKeys = @(
        'HKCU:\Software\Microsoft\Windows\CurrentVersion\App Paths\firefox.exe',
        'HKLM:\Software\Microsoft\Windows\CurrentVersion\App Paths\firefox.exe',
        'HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\App Paths\firefox.exe'
    )
    foreach ($key in $appPathKeys) {
        try {
            $registeredPath = (Get-ItemProperty -LiteralPath $key -ErrorAction Stop).'(default)'
            if ($registeredPath -and (Test-Path -LiteralPath $registeredPath)) {
                $firefoxCandidates += $registeredPath
                break
            }
        } catch {
            # Continue checking other standard Firefox install locations.
        }
    }
}

if (-not $firefoxCandidates) {
    throw 'Firefox was not found. Install Firefox or add firefox.exe to PATH.'
}

Start-Process -FilePath $firefoxCandidates[0] -ArgumentList @('-kiosk', $AppUrl)
