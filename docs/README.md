# RAASID v1.0.0 documentation · توثيق راصد

| Topic | Reference |
| --- | --- |
| Scientific paper / الورقة العلمية | [العربية](paper/RAASID-v1-ar.md) · [English](paper/RAASID-v1-en.md) |
| Scan and bulk import / الفحص والاستيراد | [Incremental processing](INCREMENTAL_PROCESSING.md) · [Historical RC6 research-mode guide](RESEARCH_MODE_USER_GUIDE.md) |
| Data and capacity / البيانات والسعة | [Retrieval architecture](RETRIEVAL_ARCHITECTURE.md) · [Database scaling limits](DATABASE_SCALING_LIMITS.md) |
| Backup and recovery / النسخ والاستعادة | [Backup and restore](BACKUP_AND_RESTORE.md) · [Disaster recovery](DISASTER_RECOVERY.md) |
| Dependencies and build inputs / الاعتماديات والبناء | [Offline dependencies](OFFLINE_DEPENDENCIES.md) · [Build notes](#build-and-verification) |
| Scientific evidence / أدلة التقييم | [Similarity benchmark](ACADEMIC_VALIDATION_BENCHMARK_REPORT.json) · [Evaluation limitations](DETECTOR_LIMITATIONS.md) |

## Windows

1. Verify the archive SHA-256 against its separately supplied checksum, then extract it locally. Keep `_internal` and `OCR_Runtime` alongside `RAASID-1.0.0-Windows-x64.exe`.
2. Launch the executable and follow the first-administrator setup. Keep recovery credentials in separate approved storage. A supported local antivirus is required for uploads. High-fidelity DOCX previews require local Microsoft Word or LibreOffice.
3. Keep SQLite on a local writable disk. The normal Windows data root is `%LOCALAPPDATA%\ArabicAcademicPlagiarismSystem\Data`. Retain the same account and data root across runs. Before upgrading an existing installation, verify a restore in a separate data directory using an application backup.
4. Shut down through the launcher and allow active jobs to drain. Institutional acceptance still needs a run on the physical target with representative files and authorized references. The [Phase 1 checklist](PHASE1_ACCEPTANCE.md) lists the types of checks to repeat with the current package.

بالعربي، فك ضغط الحزمة بالكامل بعد التحقق من بصمتها، ثم شغّل الملف التنفيذي من مكانه على القرص المحلي. أكمل إعداد المسؤول، واترك قاعدة البيانات على قرص الجهاز. قبل ترقية تثبيت قائم، جرّب استعادة النسخة الاحتياطية في مسار منفصل. اعتمد التشغيل المؤسسي بعد إجراء اختبارات القبول على الجهاز الفعلي.

## Build and verification

The application version is defined in [the version registry](../app/versioning.py). The [runtime manifest](../release_manifest.json) supplies package metadata. The [source manifest](../release_source_manifest.json) records critical input hashes, including separately provisioned offline model files.

Use Windows x64 with CPython 3.13 and the reviewed dependency lock and wheelhouse. Run the commands from the repository root with an isolated build environment. The Windows icon asset is supplied as `scratch/app.ico`. Provision the local model, vendor DLLs and build assets described in [Offline dependencies](OFFLINE_DEPENDENCIES.md). Build into a fresh staging directory using the existing PyInstaller and Tesseract bundlers:

```powershell
python -c "from tools.build_single_exe import build_single_exe; build_single_exe(output_name='RAASID-1.0.0-Windows-x64', terminate_running=False, one_folder=True)"
python -m tools.bundle_tesseract_runtime 'C:\Program Files\Tesseract-OCR' '.\dist\RAASID-1.0.0-Windows-x64\OCR_Runtime'
```

Run the focused tests below before packaging. Test the assembled executable from a new, isolated data directory, then archive the verified distribution with its SHA-256 inventory. Keep the build inputs and test results with the package.

```powershell
python -m tools.phase1_packaged_acceptance '.\dist\RAASID-1.0.0-Windows-x64\RAASID-1.0.0-Windows-x64.exe' '.\output\v1-acceptance'
python -m tools.package_windows_distribution '.\dist\RAASID-1.0.0-Windows-x64' '.\FINAL_RELEASE'
```

```powershell
python -m pytest -q tests/test_bulk_corpus_and_embeddings.py tests/test_incremental_streaming.py tests/test_release_candidate.py tests/test_release_provenance.py
```

## Scaling and validation

- Measure reference segments per document, not only document counts. Record corpus and index size, import documents per minute, p50/p95 scan time, peak process memory and queue wait.
- Reuse stored embeddings when extending the reference corpus. Measure both the lexical FTS5 path and the semantic path with the intended queries and metadata filters. Recheck recall after tuning candidate limits or changing a model revision.
- Keep queue admission bounded by measured RAM, CPU and disk throughput. Validate SQLite write contention before increasing worker counts. Evaluate PostgreSQL, the chosen retrieval backend, and shared storage together before adopting a multi-host deployment.
- Validate recovery by comparing file hashes and report counts after an isolated restore. Record configuration, corpus revision, OCR/runtime versions and hardware with each acceptance run.

The repository includes historical evaluations for their original artifacts. Treat their figures as historical observations and use the technical paper for interpretation and reproducibility.
