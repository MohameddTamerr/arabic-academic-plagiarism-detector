$ErrorActionPreference = 'Stop'
$exe = Join-Path $PSScriptRoot 'Arabic-Plagiarism-System-Windows8GB-RC.exe'
if (!(Test-Path -LiteralPath $exe)) { throw 'Place this script beside the Phase 1 executable.' }
$ocrRuntime = Join-Path $PSScriptRoot 'OCR_Runtime'
if (!(Test-Path -LiteralPath (Join-Path $ocrRuntime 'tesseract.exe'))) { throw 'The offline OCR_Runtime folder is missing.' }
$env:PATH = $ocrRuntime + [IO.Path]::PathSeparator + $env:PATH
$env:HOST = '127.0.0.1'
$env:SINGLE_EXE_WORKERS = '1'
$env:SCAN_EXECUTOR_WORKERS = '1'
$env:MAX_CONCURRENT_SCANS = '1'
$env:MAX_CONCURRENT_OCR_JOBS = '1'
$env:PDF_OCR_WORKERS = '1'
$env:OMP_NUM_THREADS = '2'
$env:MKL_NUM_THREADS = '2'
$env:OPENBLAS_NUM_THREADS = '2'
$env:HF_HUB_OFFLINE = '1'
$env:TRANSFORMERS_OFFLINE = '1'
$env:HF_HUB_DISABLE_TELEMETRY = '1'
& $exe --show-console
