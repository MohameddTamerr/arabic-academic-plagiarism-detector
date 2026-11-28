param(
    [Parameter(Mandatory=$true)][string]$Wheelhouse,
    [Parameter(Mandatory=$true)][string]$EnvironmentDirectory,
    [Parameter(Mandatory=$true)][string]$BuildDirectory
)
$ErrorActionPreference = 'Stop'
if (Test-Path -LiteralPath $EnvironmentDirectory) { throw 'Use a new isolated environment directory.' }
if (Test-Path -LiteralPath $BuildDirectory) { throw 'Use a new build directory; preserve previous releases.' }
$projectRoot = Split-Path -Parent $PSScriptRoot
Push-Location $projectRoot
try {
    python -m venv $EnvironmentDirectory
    if ($LASTEXITCODE -ne 0) { throw 'Venv creation failed' }
    $python = Join-Path $EnvironmentDirectory 'Scripts/python.exe'
    & $python -m pip install --no-index --find-links $Wheelhouse --require-hashes -r requirements-phase1.lock.txt
    if ($LASTEXITCODE -ne 0) { throw 'Offline dependency installation failed' }
    & $python -m pip check
    if ($LASTEXITCODE -ne 0) { throw 'Dependency compatibility gate failed' }
    $site = Join-Path $EnvironmentDirectory 'Lib/site-packages'
    & $python -m tools.package_windows_candidate $BuildDirectory --dependency-site $site
    if ($LASTEXITCODE -ne 0) { throw 'Candidate build/provenance verification failed' }
} finally { Pop-Location }
