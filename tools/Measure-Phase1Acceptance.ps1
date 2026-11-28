param(
    [Parameter(Mandatory=$true)][string]$Executable,
    [Parameter(Mandatory=$true)][string]$OutputDirectory,
    [int]$Port = 5058
)
$ErrorActionPreference = 'Stop'
$artifact = (Resolve-Path -LiteralPath $Executable).Path
$ocrRuntime = Join-Path (Split-Path -Parent $artifact) 'OCR_Runtime'
if (!(Test-Path -LiteralPath (Join-Path $ocrRuntime 'tesseract.exe'))) { throw 'The offline OCR_Runtime folder is missing.' }
$env:PATH = $ocrRuntime + [IO.Path]::PathSeparator + $env:PATH
$trialRoot = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputDirectory)
if (Test-Path -LiteralPath $trialRoot) { throw 'Use a new acceptance directory; existing data is never reused.' }
New-Item -ItemType Directory -Path $trialRoot | Out-Null
$env:ARABIC_APP_DATA_DIR = Join-Path $trialRoot 'Data'
$env:HOST = '127.0.0.1'
$env:SINGLE_EXE_WORKERS = '1'
$env:SCAN_EXECUTOR_WORKERS = '1'
$env:MAX_CONCURRENT_SCANS = '1'
$env:MAX_CONCURRENT_OCR_JOBS = '1'
$env:PDF_OCR_WORKERS = '1'
$env:HF_HUB_OFFLINE = '1'
$env:TRANSFORMERS_OFFLINE = '1'
$env:HF_HUB_DISABLE_TELEMETRY = '1'
$env:OMP_NUM_THREADS = '2'
$env:MKL_NUM_THREADS = '2'
$env:OPENBLAS_NUM_THREADS = '2'
$hardware = @{
    collected_utc = [DateTime]::UtcNow.ToString('o')
    computer = Get-CimInstance Win32_ComputerSystem | Select-Object Model,TotalPhysicalMemory
    windows = Get-CimInstance Win32_OperatingSystem | Select-Object Caption,Version,BuildNumber
    cpu = @(Get-CimInstance Win32_Processor | Select-Object Name,NumberOfLogicalProcessors)
    artifact = Get-FileHash -Algorithm SHA256 -LiteralPath $artifact
    physical_8gb_acceptance = 'PENDING: operator must verify installed RAM and complete the checklist'
}
try { $hardware.defender = Get-MpComputerStatus | Select-Object AMServiceEnabled,AntivirusEnabled,RealTimeProtectionEnabled,AntivirusSignatureLastUpdated }
catch { $hardware.defender = 'Unavailable: record approved antivirus details manually' }
$hardware | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $trialRoot 'hardware.json') -Encoding UTF8
Write-Host 'Keep this PowerShell session open. Complete PHASE1_ACCEPTANCE.md in the application.'
Write-Host "Trial data: $env:ARABIC_APP_DATA_DIR"
Write-Host 'Use the application administration panel to stop safely; do not use End Task.'
$timer = [Diagnostics.Stopwatch]::StartNew()
# The operator explicitly needs the visible administration panel for acceptance.
$process = Start-Process -FilePath $artifact -ArgumentList '--show-console',"--port=$Port" -PassThru -WindowStyle Normal
$known = [Collections.Generic.HashSet[int]]::new()
$null = $known.Add($process.Id)
$csv = Join-Path $trialRoot 'process-tree-memory.csv'
$readySeconds = $null
$peerEvidence = [Collections.Generic.HashSet[string]]::new()
while (!$process.HasExited) {
    $all = @(Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId)
    do {
        $changed = $false
        foreach ($item in $all) {
            if ($known.Contains([int]$item.ParentProcessId) -and $known.Add([int]$item.ProcessId)) { $changed = $true }
        }
    } while ($changed)
    $rss = [long]0; $privateBytes = [long]0; $active = 0
    foreach ($ownedId in $known) {
        $child = Get-Process -Id $ownedId -ErrorAction SilentlyContinue
        if ($child) { $rss += $child.WorkingSet64; $privateBytes += $child.PrivateMemorySize64; $active++ }
    }
    $available = (Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory * 1024
    [pscustomobject]@{seconds=$timer.Elapsed.TotalSeconds;processes=$active;working_set_bytes=$rss;private_bytes=$privateBytes;available_ram_bytes=$available} |
        Export-Csv -LiteralPath $csv -Append -NoTypeInformation
    foreach ($connection in @(Get-NetTCPConnection -State Established -ErrorAction SilentlyContinue)) {
        if ($known.Contains([int]$connection.OwningProcess) -and
            $connection.RemoteAddress -notin @('127.0.0.1','::1','0.0.0.0','::')) {
            $null = $peerEvidence.Add("$($connection.OwningProcess):$($connection.RemoteAddress):$($connection.RemotePort)")
        }
    }
    if ($null -eq $readySeconds) {
        try {
            $ping = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/api/system/ping" -TimeoutSec 1 -UseBasicParsing
            if ($ping.StatusCode -eq 200) { $readySeconds = $timer.Elapsed.TotalSeconds }
        } catch { }
    }
    Start-Sleep -Milliseconds 500
    $process.Refresh()
}
$process.WaitForExit()
$survivors = @($known | ForEach-Object { Get-Process -Id $_ -ErrorAction SilentlyContinue } | Select-Object Id,ProcessName)
@{cold_ready_seconds=$readySeconds;exit_code=$process.ExitCode;owned_survivors=$survivors;
  observed_non_loopback_tcp_peers=@($peerEvidence);
  acceptance='PENDING OPERATOR REVIEW';note='Word COM may be outside the process tree: record its separate RAM and shutdown lifecycle.'} |
    ConvertTo-Json -Depth 4 | Set-Content -LiteralPath (Join-Path $trialRoot 'shutdown.json') -Encoding UTF8
Write-Host "Measurements saved to $trialRoot. Review every acceptance criterion before sign-off."
