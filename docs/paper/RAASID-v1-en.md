# RAASID v1.0.0 — Offline Arabic academic text similarity with passage-level evidence

Technical paper · 28 November 2026

## Abstract

RAASID is an offline review system for Arabic academic material. It extracts text from PDF and DOCX submissions, retrieves candidate passages from an approved local corpus, verifies textual evidence, and presents source-linked matches to reviewers. The system combines lexical and semantic retrieval with separate passage alignment and citation handling. This paper describes the v1 architecture, reports historical benchmark observations with their sample sizes, and defines the measurements required for institutional validation.

**Keywords** · Arabic text similarity, academic integrity, OCR, hybrid retrieval, offline processing

## 1. Introduction

Academic reviewers need to identify where passages overlap, which reference supplied the evidence, and whether the overlap is quoted, cited or conventional. RAASID supports that investigation inside a local installation. Its corpus determines which sources can be retrieved. Reviewers interpret the passages and make the academic decision.

## 2. Materials and methods

1. **Document preparation.** A submission can contain one document or multiple thesis files. Native text extraction is preferred where usable. Local optical character recognition (OCR) is available for scanned PDF pages. DOCX can be parsed directly. Page-faithful preview depends on local office conversion. Arabic normalization and segmentation prepare passages for comparison while the report retains source locations when available.
2. **Candidate retrieval.** The disk-backed SQLite path queries FTS5 for lexical candidates and can rank stored passage embeddings by dot product. When both rankings are available, reciprocal rank fusion combines them. Multilingual E5 supplies the semantic representation when the offline model is available. Retrieval limits bound the candidates sent to detailed matching. [SQLite FTS5](https://sqlite.org/fts5.html) · [Cormack et al., 2009](https://doi.org/10.1145/1571941.1572114) · [Wang et al., 2024](https://arxiv.org/abs/2402.05672)
3. **Evidence and reporting.** Shingle overlap, TF-IDF and semantic signals help identify candidate spans. Alignment and evidence rules verify and classify overlaps. Academic section, bibliography, common phrase and citation rules inform reporting. Token coverage aggregates overlapping spans without counting the same token repeatedly. The report links matching passages to the underlying sources for human review.
4. **Corpus and job lifecycle.** Authorized reference ingestion is a separate workflow. Content hashes identify identical files. Persisted, model-specific embeddings allow unchanged passages to be reused. Scan and import progress is served independently of analysis. Bounded reconnecting server-sent events can replay validated scan summaries.

Implementation references. [Disk retrieval](../../plagiarism_detector/detection/disk_retrieval_engine.py) · [Embedding store](../../app/services/embedding_store_service.py) · [Report builder](../../plagiarism_detector/reporting/report_builder.py) · [Scan progress](../INCREMENTAL_PROCESSING.md)

## 3. Results

The repository records a historical developer benchmark for similarity detection. The table transcribes the baseline confusion counts and metrics for two strata. Precision is TP/(TP+FP). Recall is TP/(TP+FN). The false-positive rate is FP/(FP+TN).

| Stratum | Pairs | TP / FP / FN / TN | Precision | Recall | 95% interval for false-positive rate |
| --- | ---: | --- | ---: | ---: | ---: |
| Deduplicated overlap set | 71 | 46 / 0 / 15 / 10 | 100% | 75.41% | 0–27.75% |
| Hard academic set | 10 | 4 / 0 / 1 / 5 | 100% | 80.00% | 0–43.45% |

The small negative samples leave substantial uncertainty despite zero observed false positives. These results refer to the recorded developer benchmark. Institutional accuracy and v1 performance require their own measurements. AI-writing analysis is a separate experimental workflow. [Recorded benchmark](../ACADEMIC_VALIDATION_BENCHMARK_REPORT.json) · [Evaluation code](../../tools/academic_validation_benchmark.py)

### Verification of the v1 implementation

The source suite completed with 1,116 passed and 6 skipped tests. A headless Windows package run on a host reporting 31.7 GiB of RAM exercised native PDF, DOCX, scanned PDF with OCR, a two-file thesis, review, and backup/restore using generated fixtures. Five reports reopened after restart. The package records the executable SHA-256 and the workflow results in `PACKAGE_VERIFICATION.json`. These checks measure functional behavior on the test host. Memory and throughput acceptance for the physical 8 GB target remains pending.

## 4. Scalability and reproducibility

The Windows deployment uses a local application service, SQLite and filesystem content storage. Disk-backed lexical retrieval and embedding reuse reduce the need to rebuild representations when the corpus grows. Candidate limits bound downstream matching. Filtered semantic search can still score many stored vectors, so candidate limits alone do not bound retrieval time.

For a reproducible evaluation, record the Git tag, model and OCR revisions, corpus snapshot, settings, OS, CPU, RAM and storage. Use authorized data and keep related source families together when assigning test splits. Include verbatim copying, paraphrases, same-topic negatives, cited quotations, bibliographies, mixed-format theses and scanned pages. Report candidate recall at K, passage-level precision and recall, confidence intervals, OCR character error rate, p50/p95 latency, peak memory and import throughput. Measure cold and warm runs and report failures separately. For the experimental AI workflow, report coverage and abstention along with error metrics.

Evaluate queue throughput and write contention under representative workload before increasing concurrency. Repeat restart and isolated restore checks and compare original file hashes and report counts. [Operational verification](../README.md#scaling-and-validation)

## 5. Limitations and conclusion

Sources outside the approved corpus cannot be attributed through the local index. OCR errors, complex paraphrases, shared terminology and citation ambiguity can affect evidence quality. Release acceptance on a physical target and independent validation on authorized institutional material are separate from developer benchmark results. RAASID v1 provides an inspectable workflow for finding and reviewing evidence of Arabic textual similarity.
