param(
    [string]$DataRoot = $(if ($env:ARABIC_APP_DATA_DIR) { $env:ARABIC_APP_DATA_DIR } else {
        Join-Path $env:LOCALAPPDATA 'ArabicAcademicPlagiarismSystem\Data'
    }),
    [string]$OutputPath = (Join-Path (Get-Location) ('raasid-incident-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.json'))
)

$ErrorActionPreference = 'Stop'

function Get-ProcessSnapshot {
    $all = @(Get-CimInstance Win32_Process)
    $ids = @($all | Where-Object { $_.Name -match 'raasid|plagiarism|tesseract' } | ForEach-Object ProcessId)
    do {
        $size = $ids.Count
        $ids = @($ids + @($all | Where-Object { $_.ParentProcessId -in $ids } | ForEach-Object ProcessId) | Sort-Object -Unique)
    } while ($ids.Count -gt $size)
    foreach ($row in $all | Where-Object { $_.ProcessId -in $ids }) {
        $p = Get-Process -Id $row.ProcessId -ErrorAction SilentlyContinue
        if ($null -ne $p) {
            [pscustomobject]@{
                pid = $row.ProcessId
                parent_pid = $row.ParentProcessId
                name = $row.Name
                started_at_utc = $(if ($row.CreationDate) { $row.CreationDate.ToUniversalTime().ToString('o') })
                executable = ($row.ExecutablePath -replace [regex]::Escape($env:USERPROFILE), '%USERPROFILE%')
                cpu_seconds = $p.CPU
                working_set_bytes = $p.WorkingSet64
                private_bytes = $p.PrivateMemorySize64
            }
        }
    }
}

# Windows ships WinSQLite3. Open with SQLITE_OPEN_READONLY, and select only
# operational fields. Job payloads, document paths and report data stay local.
if (-not ('RaasidIncidentSqlite' -as [type])) {
    Add-Type @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;
public static class RaasidIncidentSqlite {
    [DllImport("winsqlite3.dll", CallingConvention=CallingConvention.Cdecl)]
    static extern int sqlite3_open_v2(byte[] path, out IntPtr db, int flags, IntPtr vfs);
    [DllImport("winsqlite3.dll", CallingConvention=CallingConvention.Cdecl)]
    static extern int sqlite3_busy_timeout(IntPtr db, int ms);
    [DllImport("winsqlite3.dll", CallingConvention=CallingConvention.Cdecl)]
    static extern int sqlite3_prepare_v2(IntPtr db, byte[] sql, int bytes, out IntPtr stmt, IntPtr tail);
    [DllImport("winsqlite3.dll", CallingConvention=CallingConvention.Cdecl)]
    static extern int sqlite3_step(IntPtr stmt);
    [DllImport("winsqlite3.dll", CallingConvention=CallingConvention.Cdecl)]
    static extern IntPtr sqlite3_column_text(IntPtr stmt, int col);
    [DllImport("winsqlite3.dll", CallingConvention=CallingConvention.Cdecl)]
    static extern int sqlite3_column_bytes(IntPtr stmt, int col);
    [DllImport("winsqlite3.dll", CallingConvention=CallingConvention.Cdecl)]
    static extern int sqlite3_column_count(IntPtr stmt);
    [DllImport("winsqlite3.dll", CallingConvention=CallingConvention.Cdecl)]
    static extern int sqlite3_finalize(IntPtr stmt);
    [DllImport("winsqlite3.dll", CallingConvention=CallingConvention.Cdecl)]
    static extern int sqlite3_close(IntPtr db);
    static byte[] Utf8(string s) { return Encoding.UTF8.GetBytes(s + "\0"); }
    public static List<string[]> Read(string path, string sql) {
        IntPtr db = IntPtr.Zero, stmt = IntPtr.Zero;
        var rows = new List<string[]>();
        try {
            int rc = sqlite3_open_v2(Utf8(path), out db, 1, IntPtr.Zero);
            if (rc != 0) throw new InvalidOperationException("SQLite open code " + rc);
            sqlite3_busy_timeout(db, 1000);
            rc = sqlite3_prepare_v2(db, Utf8(sql), -1, out stmt, IntPtr.Zero);
            if (rc != 0) throw new InvalidOperationException("SQLite prepare code " + rc);
            while ((rc = sqlite3_step(stmt)) == 100) {
                var row = new string[sqlite3_column_count(stmt)];
                for (int col = 0; col < row.Length; col++) {
                    IntPtr p = sqlite3_column_text(stmt, col);
                    if (p == IntPtr.Zero) continue;
                    var data = new byte[sqlite3_column_bytes(stmt, col)];
                    Marshal.Copy(p, data, 0, data.Length);
                    row[col] = Encoding.UTF8.GetString(data);
                }
                rows.Add(row);
            }
            if (rc != 101) throw new InvalidOperationException("SQLite step code " + rc);
            return rows;
        } finally {
            if (stmt != IntPtr.Zero) sqlite3_finalize(stmt);
            if (db != IntPtr.Zero) sqlite3_close(db);
        }
    }
}
'@
}

function Get-JobSnapshot {
    $db = Join-Path $DataRoot 'Database\papers.db'
    if (-not (Test-Path -LiteralPath $db -PathType Leaf)) { return @{ error = 'Database not found' } }
    try {
        $rows = [RaasidIncidentSqlite]::Read($db, @"
SELECT j.id, j.job_type, j.status, j.progress, j.worker_pid, j.queued_at, j.started_at,
       j.heartbeat_at, j.finished_at, j.report_id, j.error_code,
       CASE WHEN json_valid(j.payload_json) THEN json_extract(j.payload_json, '$.enable_ai_research') END,
       CASE WHEN json_valid(j.payload_json) THEN json_extract(j.payload_json, '$.ocr_mode') END,
       r.scan_status, EXISTS (SELECT 1 FROM reports p WHERE p.id = j.report_id)
FROM job_records j LEFT JOIN research r ON r.id = j.research_id
ORDER BY CASE WHEN j.status IN ('running','queued','processing','cancel_requested') THEN 0 ELSE 1 END,
         j.created_at DESC LIMIT 20
"@)
        foreach ($row in $rows) {
            if ($row[0] -notmatch '^[a-zA-Z0-9_-]{1,64}$') { continue }
            $item = [ordered]@{
                job_id = $row[0]; type = $row[1]; status = $row[2]; progress = $row[3]
                worker_pid = $row[4]; queued_at_utc = $row[5]; started_at_utc = $row[6]
                heartbeat_at_utc = $row[7]; finished_at_utc = $row[8]; report_id = $row[9]
                error_code = $row[10]; experimental_ai = $row[11]; ocr_mode = $row[12]
                research_status = $row[13]; report_row_exists = $row[14] -eq '1'
            }
            try {
                $state = [RaasidIncidentSqlite]::Read($db, "SELECT json_extract(data_json, '$.stage'), json_extract(data_json, '$.completed'), json_extract(data_json, '$.total') FROM scan_stream_records WHERE job_id = '$($row[0])' AND paragraph_id = 0")
                if ($state.Count -gt 0 -and $state[0][0] -match '^[a-z_]{1,48}$') {
                    $item.stream_stage = $state[0][0]; $item.stage_completed = $state[0][1]; $item.stage_total = $state[0][2]
                }
            } catch { $item.stream_state = 'Unavailable' }
            [pscustomobject]$item
        }
    } catch {
        # Legacy builds may predate durable jobs or Windows may lack JSON SQL functions.
        try {
            foreach ($row in [RaasidIncidentSqlite]::Read($db, 'SELECT id,status,progress,created_at,completed_at FROM scan_jobs ORDER BY created_at DESC LIMIT 20')) {
                [pscustomobject]@{ job_id = $row[0]; status = $row[1]; progress = $row[2]; created_at_utc = $row[3]; finished_at_utc = $row[4] }
            }
        } catch { @{ error = $_.Exception.GetBaseException().Message } }
    }
}

function Get-WorkloadCounts {
    $db = Join-Path $DataRoot 'Database\papers.db'
    if (-not (Test-Path -LiteralPath $db -PathType Leaf)) { return @{ error = 'Database not found' } }
    $counts = [ordered]@{}
    try {
        $rows = [RaasidIncidentSqlite]::Read($db, @'
SELECT COUNT(*),
       COALESCE(SUM(CASE WHEN json_valid(report_json) THEN
          COALESCE(NULLIF(json_array_length(report_json, '$.segments'), 0),
                   json_array_length(report_json, '$.matches'), 0) ELSE 0 END), 0)
FROM reports
WHERE scan_status = 'completed' AND review_status IN ('preliminary_accepted','rejected')
  AND COALESCE(artifact_status,'') <> 'voided'
'@)
        $counts.review_history_reports = [long]$rows[0][0]
        $counts.review_history_stored_segments = [long]$rows[0][1]
    } catch { $counts.review_history_counts = 'Unavailable' }
    try {
        $rows = [RaasidIncidentSqlite]::Read($db, @'
SELECT COUNT(*), COUNT(DISTINCT s.document_id)
FROM document_segments s JOIN documents d ON s.document_id = d.id
WHERE d.current_status = 'active'
'@)
        $counts.active_reference_segments = [long]$rows[0][0]
        $counts.active_reference_documents = [long]$rows[0][1]
    } catch { $counts.reference_counts = 'Unavailable' }
    return $counts
}

# Only fixed event classifications are emitted. Raw log lines can contain names and text.
$rules = [ordered]@{
    pdf_extraction = 'page_extractor|pdfplumber'
    ocr = 'ocr_engine|tesseract|OCR'
    embeddings = 'embedding_store_service|semantic_matcher|onnxruntime'
    reference_index = 'persistent_retrieval|retrieval_index|pipeline_index'
    scan_pipeline = 'scan_service'
    progress_stream = 'scan_stream_service|/events\b'
    scan_timing = 'plagiarism_detector\.scan_timing'
    sqlite_busy = 'database is locked|database is busy|SQLITE_BUSY'
    job_queue = 'job_queue_service'
}
$first = @(Get-ProcessSnapshot)
$firstJobs = @(Get-JobSnapshot)
$timer = [Diagnostics.Stopwatch]::StartNew()
Start-Sleep -Seconds 8
$second = @(Get-ProcessSnapshot)
$sampleSeconds = $timer.Elapsed.TotalSeconds
$secondJobs = @(Get-JobSnapshot)
$beforeByPid = @{}
foreach ($sample in $first) { $beforeByPid[[string]$sample.pid] = $sample }
foreach ($sample in $second) {
    $prior = $beforeByPid[[string]$sample.pid]
    if ($prior -and $sample.started_at_utc -eq $prior.started_at_utc -and
        $null -ne $sample.cpu_seconds -and $null -ne $prior.cpu_seconds) {
        $sample | Add-Member -NotePropertyName cpu_one_core_pct -NotePropertyValue (
            [Math]::Round(100 * ($sample.cpu_seconds - $prior.cpu_seconds) / $sampleSeconds, 1))
    }
}

$binaries = foreach ($sample in $first | Where-Object { $_.executable -and $_.name -match 'raasid|plagiarism' } | Sort-Object executable -Unique) {
    try {
        $file = Get-Item -LiteralPath ($sample.executable.Replace('%USERPROFILE%', $env:USERPROFILE))
        [pscustomobject]@{
            path = $sample.executable; file_version = $file.VersionInfo.FileVersion
            product_version = $file.VersionInfo.ProductVersion
            sha256 = (Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash
        }
    } catch { @{ path = $sample.executable; identity = 'Unavailable' } }
}
$logEvents = foreach ($name in 'application.log','server.log','workers.log','errors.log') {
    $log = Join-Path $DataRoot ('Logs\' + $name)
    if (-not (Test-Path -LiteralPath $log -PathType Leaf)) { continue }
    $file = Get-Item -LiteralPath $log
    $markers = foreach ($line in Get-Content -LiteralPath $log -Tail 200 -Encoding UTF8) {
        if ($line -notmatch '\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:[.,]\d+)?Z?') { continue }
        $stamp = $Matches[0]
        $categories = @($rules.Keys | Where-Object { $line -match $rules[$_] })
        if ($categories.Count -eq 0) { continue }
        $job = @($secondJobs | Where-Object { $_.job_id -and $line.Contains($_.job_id) } | ForEach-Object job_id)
        $marker = [ordered]@{ timestamp = $stamp; categories = $categories; job_ids = $job }
        if ('scan_timing' -in $categories) {
            try {
                $message = (ConvertFrom-Json -InputObject $line).message
                $timing = ConvertFrom-Json -InputObject ($message.Substring('scan_timing '.Length))
                if ($timing.stage -match '^[a-z0-9_]{1,48}$' -and $timing.status -in 'started','completed','error') {
                    $marker.timing = $timing | Select-Object stage,status,wall_ms,thread_cpu_ms,rss_bytes,page,page_number,segments,pages,candidates,hit
                }
            } catch { }
        }
        [pscustomobject]$marker
    }
    [pscustomobject]@{ file = $name; last_write_utc = $file.LastWriteTimeUtc.ToString('o'); markers = @($markers | Select-Object -Last 45) }
}
$system = Get-CimInstance Win32_ComputerSystem
$payload = [ordered]@{
    captured_utc = [DateTime]::UtcNow.ToString('o')
    logical_processors = $system.NumberOfLogicalProcessors
    physical_memory_bytes = $system.TotalPhysicalMemory
    cpu_sample_seconds = $sampleSeconds
    processes_before = $first; processes_after = $second; binaries = @($binaries)
    jobs_before = $firstJobs; jobs_after = $secondJobs; workload_counts = Get-WorkloadCounts; log_events = @($logEvents)
}
$payload | ConvertTo-Json -Depth 9 | Set-Content -LiteralPath $OutputPath -Encoding UTF8
Write-Output (Resolve-Path -LiteralPath $OutputPath)
