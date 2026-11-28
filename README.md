# RAASID | راصد

**v1.0.0** · Offline Arabic academic similarity review · مراجعة التشابه الأكاديمي العربي محلياً

راصد يقارن ملفات PDF وWord بمجموعة مراجع مؤسسية معتمدة ويعرض المقاطع المتشابهة ومصادرها للمراجعة البشرية. يدعم فحص الرسائل متعددة الملفات والاستيراد الدفعي للمراجع وعرض تقدم المعالجة.

RAASID compares PDF and Word documents against an approved local reference corpus. Reviewers can inspect aligned passages and their sources. The application supports multi-file theses, bulk reference ingestion, and scan progress updates.

| المطلوب / Task | الدليل / Guide |
| --- | --- |
| تشغيل Windows / Run on Windows | [دليل التشغيل / Operator guide](docs/README.md#windows) |
| فهم التصميم والتقييم / Read the technical paper | [العربية](docs/paper/RAASID-v1-ar.md) · [English](docs/paper/RAASID-v1-en.md) |
| التطوير والتوسع / Develop and scale | [Architecture, operations, and validation](docs/README.md) |

## Run from source · التشغيل من المصدر

Use Python 3.13 x64 on Windows for release parity. The commands below start a local development instance in a separate data directory.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:ARABIC_APP_DATA_DIR = Join-Path $PWD '.dev-data'
.\.venv\Scripts\python.exe -m flask --app server run --host 127.0.0.1 --port 5000
```

Open `http://127.0.0.1:5000` and complete first-administrator setup. Uploads require a supported local antivirus. OCR, semantic retrieval and Word preview conversion depend on the local components described in the [documentation index](docs/README.md).

## Repository layout · هيكل المشروع

| Path | Purpose |
| --- | --- |
| `app/` | Flask routes, application services, persistence, job execution, and Windows integration |
| `plagiarism_detector/` | Extraction, Arabic normalization, retrieval, matching, and reporting |
| `templates/`, `static/`, `assets/` | Application interface and bundled source assets |
| `tests/`, `tools/` | Verification, benchmarks, build and maintenance tooling |
| `docs/` | Operator guidance, paper, architectural records, and evaluation evidence |

Similarity is evidence for academic review. AI-writing analysis is an experimental workflow with separate access controls.
