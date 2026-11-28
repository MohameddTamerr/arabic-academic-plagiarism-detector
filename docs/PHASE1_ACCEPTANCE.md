# Clean physical Windows 8 GB acceptance

Status: NOT RUN on the target physical 8 GB PC. Development-host results cannot
replace this procedure. LAN concurrency is Phase 2 and is outside this sign-off.
Use a network-disconnected Windows x64 machine with 8 GB installed RAM. Record
CPU, Windows/Office versions, free disk, page-file settings and antivirus status.
Obtain institutional authorization for all corpus and research inputs.

1. Preserve the current installation and verified independent backup. Copy the
   distribution through approved offline media; compare its SHA-256 with the
   trusted release manifest. Disconnect Ethernet/Wi-Fi before the first launch.
2. Reboot. Ensure no prior application/converter process is running. From a
   PowerShell session in the distribution folder run:

   ```powershell
   .\Measure-Phase1Acceptance.ps1 `
     -Executable .\Arabic-Plagiarism-System-Windows8GB-RC.exe `
     -OutputDirectory C:\Phase1Acceptance\Trial-001 -Port 5058
   ```

   The output directory must not already exist. Keep this session running while
   exercising the app. It records cold readiness and process-tree working/private
   memory. COM Word may live outside that tree: record new Word PIDs and their
   peak memory separately. Record whole-machine memory, paging and responsiveness.
3. Create a test administrator and recovery card. Login/logout; verify anonymous
   access fails. Create an employee and reviewer in one department and another
   employee in a different department. Verify cross-department direct report,
   task, batch and thesis reads/mutations fail and listings hide restricted rows.
4. Load an authorized REALISTIC reference corpus, recording documents, pages,
   extracted words, bytes and index size. Do not substitute millions of empty or
   synthetic DB rows for a representative search/index workload. Record indexing
   time and memory. Include known overlaps and independent negative examples
   reviewed by an Arabic academic specialist.
5. Upload native Arabic PDF, ordinary DOCX, raster Arabic PDF and mixed Arabic/
   English documents. Exercise fast and accurate OCR. Confirm exactly one primary
   Analyze action, no duplicate submissions, working progress/error states and
   the existing Police Academy branding/layout. Record each source hash, page/
   paragraph count, extraction count, scan time, evidence and source links.
6. Open PDF previews and highlights, navigate evidence/sources, export reports,
   close/reopen them and compare persisted results. Confirm trustworthy rectangles
   stay within page bounds; record raster pages whose anchors cannot support
   coordinates. Verify DOCX previews and source file hashes/handles.
7. Analyze a thesis with ordered PDF and DOCX parts. Verify every part, file index,
   page, eligible paragraph and weighted totals are accounted for. Use a long
   document, a damaged document and an empty one. Failures must preserve originals
   and not claim successful complete analysis.
8. Under explicit authorization run a SEPARATE generated-text experimental check:

   ```powershell
   & .\Arabic-Plagiarism-System-Windows8GB-RC.exe --release-self-test C:\Phase1Acceptance\research-runtime-001.json
   ```

   Measure its process tree and RAM too. Check E5/CAMeL/Nawaf CPU execution with
   external connects blocked, all submitted paragraph outcomes, empty abstention
   and long-input truncation disclosure. This diagnostic has 11 generated inputs,
   including 9 ordinary paragraphs, one empty and one long. Separately compare
   authorized real paragraph counts/offsets against a human-checked inventory.
   Research scores are NOT academically validated percentages. Production reports
   MUST stay unavailable/no_validated_model with no invented authorship scores.
9. Verify Defender or approved local AV is operational and scans benign PDF/DOCX.
   Record signature date and scanner result. Test unavailable/failed-scanner
   handling in an approved isolated trial; rejection must preserve stored data.
   Do not disable production protection or introduce live malware. Check offline
   signature update and institutional removable-media procedures.
10. Exercise a long DOCX preview conversion. Stop the application through the
    administration panel while work is active. Accepted work must either finish
    and persist before clean exit or report an incomplete shutdown for retry.
    Confirm no owned converter/worker survives, no user's pre-existing Word is
    closed, the listener is released and source hashes are unchanged. Separately
    test a converter timeout/interruption with disposable documents. Do not use
    End Task on a production installation as an acceptance technique.
11. Create and validate a FULL backup. Restore it to a DIFFERENT isolated data
    directory. Verify SQLite integrity, reports, reference/thesis originals by
    hash, previews and evidence. Record settings explicitly. Never restore a drill
    over live data. Verify the recovered login, recovery card+PIN, token expiry,
    one-time use, old-session invalidation and an unauthorized emergency reset
    denial. Use only temporary test accounts. Elevated emergency recovery must
    select only the explicit trial data root.
12. Restart the same trial directory with the same Windows user. Reopen all
    reports and thesis parts. Repeat representative scans to distinguish cold and
    warm times. Verify no model or package download is attempted, no external
    network peer is observed and all workflows remain available without internet.
13. Keep hardware.json, process-tree-memory.csv, shutdown.json, application logs,
    converter evidence, corpus inventory, source/file hashes, timings, test
    outcomes and the exact executable manifest in the acceptance record. Protect
    recovery cards, passwords, originals and full databases from diagnostic export.

Acceptance requires every mandatory workflow to pass with the institution's
agreed timing and capacity limits, responsive UI, no OOM/forced termination or
unbounded paging, valid full restoration, no owned orphan processes and correct
authorization. Record operator/reviewer, date, artifact SHA-256, workload and each
exception. Any missing check remains PENDING, not PASS. Obtain institutional
sign-off before using live data for Phase 1. Production AI scoring and Phase 2 LAN
need separate approvals and evidence.
