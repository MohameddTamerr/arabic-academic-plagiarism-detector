# Incremental processing and SSE implementation report

Implemented in the existing checkout, 19 November 2026. Existing unrelated working-tree changes were preserved.

**Outcome.** The existing Analyze workflow now exposes measured stage progress and validated paragraph summaries through authenticated, resumable SSE batches. Plagiarism algorithms, thresholds, retrieval, token coverage mathematics, final report fields and AI validation policy remain unchanged. No runtime dependency was added.

## Architecture inspected

- Flask routes are assembled by `app.create_app`; production serving uses Waitress with a fixed thread pool (eight threads by default).
- `scan_service` already submits single, thesis and batch scans to bounded executors. `JobRecord` provides persistent lifecycle/ownership/cancellation; `ScanJob` provides the existing progress/report compatibility API. There was no continuous scan retry dispatcher.
- `extract_document_pages` handles PDF native text, local OCR and extraction caches. PDF page callbacks already existed. DOCX extraction tries the existing local office preview path; native paragraph/table extraction is the fallback and has no stable page numbers.
- `analyze_academic_document` performs normalization, segmentation, cached/persistent candidate retrieval, lexical/semantic matching, bibliography suppression, citation enrichment, token-union aggregation, page allowance reporting and independent AI status/research handling.
- Matching-loop results cannot safely be published immediately: the subsequent whole-document bibliography pass can suppress them. The new integration reports matching counts incrementally and publishes summaries only after bibliography/citation validation. Segments are the existing detector's sentence/paragraph units, not a new segmentation algorithm.

## Implementation

**Pipeline.** An optional synchronous callback emits measured matching counts and stage boundaries. Indeterminate stages have `percentage: null`; stage-weight estimates from the legacy polling API are not displayed as completed work. Each validated summary has a stable one-based paragraph ID, similarity score, classification, bibliography flag and page number. No document-level percentage is derived from partial summaries.

**Persistence.** The additive `scan_stream_records` table has a composite `(job_id, paragraph_id)` key: paragraph zero holds only the latest progress snapshot; remaining rows contain one compact summary per validated segment. No document text, corpus or embeddings are copied into this table. Callback buffering is limited to 32 summaries, flushed at a stage boundary or when subsequent callback activity reaches 250 ms. Progress writes are coalesced to approximately four per second, with additional stage/final-count updates. Streaming never waits for a subscriber or runs analysis in a request.

**Wire protocol.** `GET /api/tasks/<task_id>/events` returns `text/event-stream`, no-cache/no-store headers, a current job/stage snapshot and up to 100 paragraph events. It ends promptly; native EventSource reconnects after one second with `Last-Event-ID: <attempt-generation>:<last-paragraph>`. A generation is derived from the persisted start timestamp. Only summaries after that cursor are replayed. A fresh subscriber can replay retained summaries from zero. Stage snapshots may repeat; they are not an event audit log. Terminal completion is emitted after the replay backlog has drained. Failed, cancelled and interrupted states have distinct terminal events.

This is intentionally **bounded SSE**, not one WSGI request held for the whole analysis. It preserves SSE framing and browser reconnection while freeing Waitress request slots between updates. It is a lightweight polling/replay compromise: updates have roughly one-second transport latency, and a large replay backlog takes multiple batches. No WebSocket or asynchronous server was introduced.

**Authorization.** Every connection rechecks the existing research-view permission, scan owner scope and completed-report access policy. Existing report endpoints still sanitize AI output. Event URLs contain no authentication token.

**Execution reliability.** Executor-owned scans now atomically enter persisted running state subject to the existing scan capacity. The existing semaphore covers single, thesis and batch scan pipelines. Queue rejection stops submission. Scans have one execution attempt because this direct-executor path has no automatic redispatcher; failures cannot remain in a phantom automatic retry queue. Reconnecting never submits work. Restart recovery also marks pending direct-executor scan jobs interrupted. No new retry dispatcher was built; interrupted scans can be resubmitted through Analyze. Completed/error paths release the in-memory active report. Stream rows follow job retention, including interrupted jobs; startup invokes retention cleanup. Existing shutdown/executor draining remains in place.

**Frontend.** Text Analyze uses the existing asynchronous endpoint. Thesis scans and the selected running batch item subscribe to EventSource. The existing report area displays current stage, a native accessible progress bar, processed/remaining counts and the latest 100 validated paragraphs. RTL is inherited; new messages have Arabic/English labels selected from the document language. A completed event fetches and renders the saved final report. Errors and connection loss have explicit states. Switching jobs closes the previous subscription, and delayed completion fetches cannot replace a newly selected job.

**AI policy.** Both detectors remain in the same Analyze workflow. Existing authorization and research-mode flags are preserved; no model is enabled by streaming. The normal unvalidated state remains `no_validated_model`, with null AI percentages. The callback has an AI-stage boundary for future validated instrumentation; no fabricated AI progress or predictions are produced.

## Files changed for this feature

| File | Purpose |
|---|---|
| `app/__init__.py` | Invoke existing retention cleanup at startup |
| `app/models/schema.py` | Add compact stream-record table |
| `app/services/scan_stream_service.py` | Coalesced/batched persistence, resumable SSE encoding |
| `app/services/scan_service.py` | Pipeline callbacks, execution capacity/lifecycle, cleanup |
| `app/services/job_queue_service.py` | Restart handling and stream-row retention |
| `app/routes/scan_routes.py` | Authenticated events endpoint |
| `plagiarism_detector/reporting/report_builder.py` | Observational callbacks after safe checkpoints |
| `static/js/scan-progress.js` | EventSource subscription and accessible progress/results UI |
| `templates/index.html` | Connect existing Analyze flows to streaming |
| `tests/test_incremental_streaming.py` | Streaming, cursor, lifecycle, scoring and offline integration tests |
| `tests/test_batch.py` | Update two test doubles/direct calls to create the required job contract |
| `tools/measure_incremental_processing.py` | Repeatable isolated pre-change comparison and synthetic-file measurements |
| `docs/INCREMENTAL_PROCESSING.md` | This implementation/validation report |

Existing database initialization creates the additive table. Existing SQLite backup/restore and extraction/model infrastructure are reused. No existing deployment executable was rebuilt.

## Verification actually executed

**Baseline:** 21 tests passed before changes, covering weighted aggregation, plagiarism, citations and AI integration.

**Final targeted suite:** **177 passed**, 1,142 warnings, in **95.88 seconds**. Command:

```powershell
python -m pytest tests/test_incremental_streaming.py tests/test_job_management.py tests/test_batch.py tests/test_thesis_workflow.py tests/test_ai_analysis_integration.py tests/test_detection.py tests/test_citations.py tests/test_weighted_aggregation_math.py tests/test_span_aligner.py tests/test_report_integrity.py tests/test_report_reproducibility.py tests/test_frontend_production_ux.py tests/test_shutdown_deadline.py tests/test_offline_and_freeze.py -q --disable-warnings
```

New automated coverage includes SSE MIME/headers, measured progress, validation-before-publication, complete report equality with/without callbacks, cursor reconnects, idempotent records, bounded replay, generation resets, malformed cursors, authentication/ownership, failure/cancellation/interruption, bounded progress storage, queue capacity, retention cleanup, actual asynchronous completion, no duplicate jobs on reconnect, offline socket prohibition and AI fail-closed behavior. Earlier failing test-fixture assumptions were corrected; the final targeted suite has no failures. Warnings are predominantly existing datetime/pytest deprecations.

**Browser on Windows:** Playwright drove the actual text Analyze flow against an isolated test database served by real Waitress (four request threads). A test-only callback delay made the stages observable; its timings are excluded from measurements. Observed matching progress was 534/1,200 (44.5%), 666 remaining, zero prematurely published paragraphs and no final report ID. Later, the browser showed 100 unique rows numbered 801–900 while catching up, with the final report still pending. Finally it rendered the saved 1,200-segment report, with AI status unavailable, `validation_status=no_validated_model` and null AI percentage. Screenshots are in `output/playwright/scan-matching.png`, `scan-paragraphs.png` and `scan-completed.png`. The browser console recorded a missing favicon and a PDF-preview request for the text-only report (404 because no original PDF exists); no streaming JavaScript exception was observed.

`node --check static/js/scan-progress.js`, Python compilation of the changed implementation and `git diff --check` also passed.

## Measured comparisons

The benchmark loads the original analysis function from commit **d3ee903ebe7be495daabb6f877b70adafcf5c59c** into the same dependency context, then compares complete report dictionaries to the updated function. **All ten cases matched exactly:** four small/empty/Arabic/bibliography fixtures plus six file-size cases below. The six file cases also persist real streaming summaries in an isolated SQLite database. Semantic inference and OCR were disabled; a small local reference corpus was used. Network socket connections were forbidden in the Python benchmark. DOCX sizes are approximate word-count equivalents, not verified rendered pagination.

| Input | Words | Segments | Extraction s | Baseline analysis s | Incremental analysis s | Sampled analysis RSS MiB |
|---|---:|---:|---:|---:|---:|---:|
| 10-page native PDF | 2,250 | 150 | 0.0602 | 0.3336 | 0.4524 | 660.94 |
| 50-page native PDF | 11,250 | 750 | 0.1649 | 1.7189 | 2.1698 | 665.61 |
| 100-page native PDF | 22,500 | 1,500 | 0.3425 | 3.2269 | 3.5806 | 672.02 |
| ~10-page-equivalent Arabic DOCX | 2,380 | 170 | 13.7284 | 0.4921 | 0.5253 | 677.08 |
| ~50-page-equivalent Arabic DOCX | 11,900 | 850 | 21.6917 | 1.5468 | 1.9206 | 683.55 |
| ~100-page-equivalent Arabic DOCX | 23,800 | 1,700 | 64.7184 | 3.6899 | 4.4551 | 687.88 |

These are single samples in a warm development process, with other regression tests running concurrently. The baseline runs first for each case. RSS was sampled every 20 ms during incremental analysis and includes the existing loaded Python/ML libraries, baseline data and process caches; it does not isolate the streaming feature's memory. The JSON also records endpoint RSS after job completion. Neither a speed improvement nor absence of memory leaks is claimed. Existing DOCX conversion/extraction dominates these DOCX timings.

Raw results: `output/incremental-processing-measurements.json`.

Reproduce with:

```powershell
python tools/measure_incremental_processing.py --baseline-ref d3ee903ebe7be495daabb6f877b70adafcf5c59c
```

## Remaining limits and deployment assessment

- Paragraphs are streamed after document-wide bibliography/citation validation; they are not safe to publish as soon as lexical matching finishes.
- SSE is a latest-state/resumable-summary channel, not a retained history of every progress tick. Slow clients catch up in bounded batches. The UI intentionally displays only the latest 100 summaries; the existing saved report retains every segment.
- Extraction, normalization, reference index/model initialization, bibliography validation and AI execution can have indeterminate intervals. DOCX conversion has no trustworthy paragraph/page completion counter; no estimate is substituted.
- This work does not replace the existing executor or add a durable retry dispatcher. Existing multi-process deployment assumptions and database-specific capacity guarantees need separate deployment validation; testing focused on local Windows/SQLite/Waitress.
- Representative scanned Arabic PDFs/OCR, semantic-model-enabled large corpora, an actual 8 GB computer, packaged EXE acceptance, exhaustive backup/restore acceptance and prolonged load/leak testing were **not** performed. The complete repository-wide test suite was **not** run. Existing shutdown and offline/freeze regression tests were included in the targeted run.

**Assessment:** suitable as a candidate for a supervised, backed-up, single-instance offline pilot using the tested configuration. This evidence does not establish general production readiness. Validate representative institutional documents, the packaged application and long-running behavior on the intended 8 GB machines before wider deployment.
