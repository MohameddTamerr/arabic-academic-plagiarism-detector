# Phase 1: authoritative single-PC installation guide

Applies to the new Phase 1 Windows x64 candidate prepared on 17 November 2026.
This guide supersedes the launch paths, dependency claims and LAN instructions in
README-FIRST.txt, README.md, DEPLOYMENT.md, OFFLINE_DEPENDENCIES.md and older release
guides. Historical reports describe their own artifacts, not this candidate.
Production acceptance is conditional on the physical target checks in
[PHASE1_ACCEPTANCE.md](PHASE1_ACCEPTANCE.md).

## Scope and prerequisites

- One offline Windows x64 PC with 8 GB physical RAM, a local writable disk and a
  local browser. Keep the Windows page file enabled. Capacity must be measured
  using the institution's authorized reference corpus and representative papers.
- Python and pip are not required on the operator PC. The executable carries
  Waitress, SQLite, PDF/DOCX extraction, OCR models, E5 ONNX, CAMeL normalization/tokenizer
  primitives, recovery dependencies and the experimental Nawaf ONNX assets.
- Keep the supplied `OCR_Runtime` folder beside the executable. It contains the
  verified local Tesseract engine and its native DLL dependencies, original
  provider documentation and NATIVE_MANIFEST.json. Start-Phase1.ps1 selects this
  folder through PATH; a system-wide Tesseract installation is not required for
  this distribution. Preserve the provider's notices and approved distribution
  provenance together with the native files. Verify every native checksum too.
- A functioning local Windows Defender or approved supported ClamAV engine is
  required. Uploads fail closed when the scanner is unavailable, fails or times
  out. Update signatures through the institution's approved offline process.
- DOCX text extraction uses python-docx. Faithful PDF previews require a working
  local Microsoft Word or LibreOffice installation. Their installation and use
  rights are separate from the executable. Test the exact Office build.
- CAMeL morphology/disambiguation databases are optional and not downloaded.
  Phase 1 uses the explicitly named `arabic-camel-primitives` wheel: unchanged
  normalization/tokenizer files from CAMeL 1.6 with MIT license and upstream file
  hashes. It is not the full CAMeL Tools distribution. Morphology/neural modules
  are excluded; existing fallback behavior applies. The original vendor remains
  preserved in the workspace. This avoids requiring an unused native editdistance
  compiler or neural components on the operator PC.

## Required distribution files

Keep Arabic-Plagiarism-System-Windows8GB-RC.exe, RELEASE_MANIFEST.json,
SHA256SUMS.txt, Start-Phase1.ps1, PHASE1_INSTALLATION.md,
PHASE1_ACCEPTANCE.md, Measure-Phase1Acceptance.ps1 and OCR_Runtime together. The executable is
unsigned; obtain the expected checksum through a trusted institutional channel.
No research database, user credentials, original papers or backups belong in the
distribution directory. The separate build kit is for maintainers, not operators.

## Install and run

1. Preserve the previous executable and its manifest/checksum. Verify an existing
   installation's full backup by restoring it into a separate acceptance data
   directory before migrating. Do not copy a live SQLite database by itself.
2. Copy the new distribution to a local folder such as C:\ArabicAcademicPhase1.
   Do not run from a ZIP, network share, protected system directory or shared NAS.
3. Open PowerShell in that folder and compare the executable's SHA-256 with
   SHA256SUMS.txt: `Get-FileHash -Algorithm SHA256 -LiteralPath
   .\Arabic-Plagiarism-System-Windows8GB-RC.exe`.
4. Run the physical acceptance procedure with a NEW data directory. Never use an
   existing user's data or recovery card for testing.
5. After acceptance, run `powershell -NoProfile -File .\Start-Phase1.ps1`.
   Follow institutional PowerShell policy; do not change machine-wide execution
   policy. The script binds to 127.0.0.1 and limits scans, OCR and queue workers to
   one. Open http://127.0.0.1:5000 when ready. Cold one-file extraction may take
   tens of seconds; record actual target timing.
6. On a new installation create the first administrator using the existing setup
   screen. Save its recovery card and PIN in approved separate secure storage.
   Complete first-login password/recovery enrollment for other accounts.

The default persistent data root is
`%LOCALAPPDATA%\ArabicAcademicPlagiarismSystem\Data`, containing Database, Config,
Storage, Logs, Backups and Diagnostics. A deliberate ARABIC_APP_DATA_DIR override
selects a different installation. Use the SAME Windows account and data root for
each normal launch. Config's hidden attribute is a convenience, not encryption.
Protect the local disk and backups using Windows access controls and institutional
disk encryption. Avoid concurrent installations writing the same data root.

## Operation, recovery and shutdown

Use the application's existing Analyze action, reports, evidence, PDF viewer and
review workflow. Source documents remain intact if a preview fails. Preview
conversion runs in a timed private helper; only verified newly owned converter
processes may be contained and stopped. A pre-existing Word process is never
intentionally terminated. Close user Word documents before acceptance trials.

Use the launcher's administration panel **إنهاء وإغلاق المنظومة** to stop. Allow
accepted work to drain. If shutdown reports incomplete, let work finish and retry;
do not delete locks, force-close the application, or delete SQLite WAL files.
Restart and verify reports, originals and thesis previews remain accessible.

Create and validate a full backup from the administrator backup workflow. Keep an
independent copy on approved offline media. Test restore only into a separate
data directory, then compare original-file hashes, report counts and previews.
Document settings separately: do not assume restore automatically applies every
runtime setting. Do not restore over an active user's database for a drill.

For ordinary offline account recovery, use the existing recovery screen with the
correct account's recovery card/code AND PIN. Tokens are temporary and single use;
successful recovery revokes older sessions and rotates credentials as designed.

For emergency administrator recovery, close the application and open an elevated
Windows Administrator PowerShell under the installation owner's account. Set the
intended ARABIC_APP_DATA_DIR explicitly, then invoke the SAME executable with
`--recover-admin --user=ACCOUNT --confirm-emergency-reset`. In an attached console,
enter a new strong password when prompted. If the GUI build cannot read a secure
interactive console, use the documented `--password=NEW_STRONG_PASSWORD` argument
only in a controlled private administrator session; command-line secrets can be
visible to local administrators and shell history. Never save these commands or
their output in support logs. An optional `--pin=NEW_PIN` sets the replacement
card PIN. Store the replacement card securely and verify the old card and session
no longer authorize access. No test elevation-bypass flag is supported by the
executable. Recovery only selects the specified installation's database; it no
longer walks through unrelated legacy databases. A different elevated Windows
account MUST set the original installation's data root explicitly.

## Plagiarism and experimental AI boundaries

Lexical matches and E5 semantic similarity are assistance for human academic
review. Local corpus coverage limits what can be found. Neither similarity nor
experimental authorship inference establishes misconduct on its own.

Production AI authorship scoring remains unavailable/no_validated_model. No
validated AI/human percentages are supplied in production reports, including when
an experimental setting is enabled. E5 is a similarity encoder, not an authorship
classifier. Nawaf ONNX INT8 is an uncalibrated research artifact. The explicit
`--release-self-test NEW_OUTPUT_JSON` diagnostic checks local CPU inference and
paragraph accounting using generated text; it does not activate production AI or
measure accuracy. Run it only with authorization, and record RAM separately.
Research inference uses a maximum 512 tokens per paragraph: long inputs are
explicitly flagged as truncated; empty and over-limit paragraphs abstain. Do not
claim the unprocessed tail of a long paragraph was analyzed. No scientific
production authorship approval is included in Phase 1.

## Troubleshooting

- Upload returns antivirus unavailable/failed: verify Defender service/signatures
  or approved ClamAV, executable discovery and local scanner operation. Do not
  disable scanning to make acceptance pass.
- DOCX report exists but preview fails: verify the local converter installation,
  close Word dialogs, retry with a trusted DOCX and inspect Logs. A timeout or
  native Office fault is confined to the helper. Original DOCX files are retained.
- OCR is empty or highlights absent: verify Arabic/English OCR models and sample
  quality. Precise rectangles require reliable text anchors; raster recognition
  alone does not establish trustworthy coordinates.
- Port busy: stop the intended instance safely or select an unused `--port=...`.
  Do not terminate every process with the same executable filename.
- Startup/import failure: preserve Logs/early_startup_crash.log and the manifest,
  verify all executable/native checksums, disk space and Windows x64 compatibility. Do not install random
  Python packages on the operator machine to repair a self-contained executable.
- Wrong account/empty repository: verify Windows user and ARABIC_APP_DATA_DIR.
  Do not reset credentials or delete databases while diagnosing a path mismatch.

## Reproducible maintenance build

Use Windows AMD64 CPython 3.13, the supplied hash-locked requirements and wheelhouse
from the build kit, and the exact source/model snapshot recorded by the manifest.
Create a NEW venv without system-site-packages. Install with
`python -m pip install --no-index --find-links WHEELHOUSE --require-hashes -r
requirements-phase1.lock.txt`, then require `python -m pip check` to pass.
Build using `python -m tools.package_windows_candidate NEW_BUILD_DIRECTORY
--dependency-site VENV\Lib\site-packages`. All critical source pins must match;
do not bypass a provenance failure. Preserve old build outputs. The manifest
records source/model identities and package versions. Reproducible inputs do not
promise a byte-identical timestamped PyInstaller executable across builds.

Prepare the native sidecar from the approved local Tesseract provider using
`python -m tools.bundle_tesseract_runtime APPROVED_TESSERACT_DIRECTORY
NEW_BUILD_DIRECTORY\OCR_Runtime`, or copy the exact verified OCR_Runtime from the
build kit. The utility checks the native PE import closure and runs `--version`
with only that runtime and Windows system directories on PATH. Keep its separate
manifest and the provider documentation. Never substitute unverified DLLs.

## Phase 2: separate LAN deployment

Phase 1 is loopback-only. Do not open a firewall port or bind 0.0.0.0 for Phase 1.
Multi-client LAN operation needs its own workload/concurrency tests, authorization
and department-isolation acceptance, TLS/reverse-proxy and firewall review,
capacity limits, recovery drills and operational approval. Historical LAN and
PostgreSQL guides are planning/reference material until those checks pass.
