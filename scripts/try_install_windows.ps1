# A real run of install.ps1 on Windows with Docker Desktop running. From the repository folder:
#   powershell -ExecutionPolicy Bypass -File scripts\try_install_windows.ps1
# Installs into a new temporary folder, checks that the app answers, runs the installer again, then stops
# the container and removes that folder. It stops at once if a "holoburn" container exists already.
$root = Split-Path $PSScriptRoot -Parent
$dir = Join-Path $env:TEMP ('holoburn-try-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
$port = 18765

function Check([string]$what, [bool]$ok) {
    if ($ok) { Write-Host "PASS  $what" -ForegroundColor Green }
    else { Write-Host "FAIL  $what" -ForegroundColor Red; $script:failed = $true }
}

function Answers {
    try { return (Invoke-WebRequest -UseBasicParsing -TimeoutSec 5 "http://localhost:$port/healthz").StatusCode -eq 200 }
    catch { return $false }
}

$null = docker inspect holoburn 2>&1
if ($LASTEXITCODE -eq 0) { Write-Host 'A holoburn container exists already. Remove it first.'; exit 1 }

Write-Host "PowerShell $($PSVersionTable.PSVersion), folder $dir"
& "$root\install.ps1" -Yes -Dir $dir -Port $port
Check 'installed and the app answers' (Answers)

$settings = Join-Path $dir '.env'
$before = Get-Content -Raw $settings
$env:HOLOBURN_YES = '1'
$env:HOLOBURN_DIR = $dir
Get-Content -Raw "$root\install.ps1" | Invoke-Expression
Remove-Item Env:HOLOBURN_YES, Env:HOLOBURN_DIR
Check 'run again through iex: the app answers' (Answers)
Check 'run again: the settings are the same' ((Get-Content -Raw $settings) -eq $before)

Push-Location $dir
docker compose down
Pop-Location
Remove-Item -Recurse -Force $dir
if ($script:failed) { exit 1 }
Write-Host 'All passed. Also try the questions by hand: .\install.ps1'
