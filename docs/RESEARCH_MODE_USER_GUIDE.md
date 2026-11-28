# Arabic Academic Plagiarism & AI Research Detector
## User & Operator Guide: AI Research Mode (Isolated Experimental)

**Release Target:** Windows 2.5.0-RC6 (Controlled Pilot)
**Classification:** EXPERIMENTAL / RESEARCH ONLY — NOT FOR DISCIPLINARY SANCTIONS
**Security Policy:** Strict Production Fail-Closed (`validation_status: no_validated_model` for standard reports)

---

## 1. Executive Summary & Purpose

The **AI Research Mode** provides authorized academic reviewers and administrators with offline, privacy-preserving research diagnostics to study Arabic machine-generated text characteristics.

### Fundamental Operational Principles:
1. **Complete Separation from Plagiarism Detection:** Plagiarism lexical/semantic similarity scoring is 100% independent. Plagiarism results remain fully authoritative, tamper-evident, and unaffected by AI analysis.
2. **Strict Production Fail-Closed:** Standard reports (`/api/reports/<id>` and `/api/reports/<id>/summary`) remain fail-closed with `validation_status: "no_validated_model"` and `estimated_ai_percentage: null`. Unmonitored production scoring is prohibited.
3. **Role-Based Access Control:** Only authorized senior roles (`system_admin`, `senior_reviewer`, `unit_manager`, `admin`) can access research diagnostics via the dedicated endpoint `/api/reports/<id>/ai_research`.
4. **No Disciplinary Misconduct Accusations:** Automated detection scores **must never** be used as evidence for academic misconduct, plagiarism allegations, or disciplinary penalties.

---

## 2. Frozen Model Architecture

The frozen release model is a CPU-optimized, offline **Hybrid Ensemble**:
- **70% Domain-Robust Stylometric TF-IDF:** Word (1-2) + Character (3-5) n-grams combined with stylometric features (lexical diversity, TTR, punctuation density, sentence length variance, Arabic function word distribution) trained with L2 logistic regression and meta-discourse neutralization.
- **30% AraBERT ONNX INT8:** 8-bit quantized sequence transformer model (`nawaf11570/AraBERT-Arabic-AI-Generated-Text-Detector`) running via ONNX Runtime without PyTorch overhead.
- **Offline & Low Footprint:** Operates completely offline with zero network connectivity and under 500 MB peak RAM, fully compatible with 8 GB RAM Windows systems.

---

## 3. Four-Tier Decision Policy & Thresholds

To prevent false accusations on Arabic academic text, the ensemble enforces an **Uncertainty & Abstention Policy**:

| Score Range | Classification | Action / Advisory |
| :--- | :--- | :--- |
| **0.00 – 0.30** | **Human-Authored** | High confidence human scholarly writing. |
| **0.30 – 0.70** | **UNCERTAIN (Abstained)** | **Model withholds judgment.** Statistical evidence is ambiguous or mixed. No conclusion is drawn. |
| **0.70 – 1.00** | **Suspected AI-Generated** | Stylometric distribution aligns with synthetic generators. Requires manual expert review. |

### Domain Validation Evidence (Independent Benchmark, N=500):
- **Clinical Medicine:** 0.0% False Positive Rate (0/50 false positives at $\ge 0.70$).
- **Educational Sciences:** 0.0% False Positive Rate (0/50 false positives at $\ge 0.70$).
- **Overall Non-Abstained Accuracy:** 97.26%.
- **Zero Human False Positives:** At threshold 0.70, zero human academic abstracts out of 250 were misclassified as AI.

---

## 4. Critical Limitation: AI-Polished Writing

### Explicit Disclosure:
Scientific validation revealed that **12.0% (6/50)** of human-authored Arabic academic texts polished or edited by LLMs (grammar correction, sentence flow improvement) cross the 0.70 threshold.

> [!WARNING]
> **Language polishing, grammar correction, and copy-editing do NOT constitute machine authorship.**
> Reviewers are explicitly instructed:
> - Never treat stylistic polishing as academic misconduct or generative fabrication.
> - An elevated score on polished text indicates AI linguistic refinement, not intellectual dishonesty.
> - Scores reflect statistical stylometric proximity, not literal percentages of machine-written words.

---

## 5. API Reference & Authentication

### Endpoint
`GET /api/reports/<report_id>/ai_research`

### Authorization
- Requires active authenticated session.
- User role must be one of: `system_admin`, `senior_reviewer`, `unit_manager`, `admin`.
- Unauthorized roles (`employee`, `data_entry`, `reviewer`) or anonymous requests receive **401 Unauthorized** or **403 Forbidden**.

### Sample Response Payload
```json
{
  "report_id": "rep-abc12345",
  "title": "دراسة تجريبية في الفقه المقارن",
  "status": "completed",
  "mode": "research_experimental",
  "disclaimer": "EXPERIMENTAL RESEARCH ONLY - NOT FOR DISCIPLINARY SANCTIONS",
  "disclaimer_ar": "نتائج بحثية استكشافية فقط - لا تستخدم في الإدانة الأكاديمية أو الإجراءات التأديبية",
  "plagiarism_independent_status": "completed",
  "plagiarism_overall_pct": 12.4,
  "polishing_advisory": "Language polishing and grammar editing do not constitute machine generation and must not be treated as academic misconduct.",
  "no_misconduct_assertion": "Automated scores cannot be used as proof of academic misconduct.",
  "tier_policy": {
    "tier_1_human_threshold": 0.30,
    "tier_2_uncertain_abstain_range": [0.30, 0.70],
    "tier_3_suspected_ai_threshold": 0.70,
    "abstention_explanation": "Scores between 0.30 and 0.70 fall within the uncertainty band where decision is abstained."
  },
  "ai_analysis": {
    "status": "completed",
    "mode": "research_experimental",
    "validation_status": "preliminary_academic_validation",
    "model": "Hybrid-AraBERT-INT8-DomainRobust-TFIDF-Ensemble-Offline (w=0.3/0.7)",
    "total_words_analyzed": 450,
    "paragraphs_count": 3,
    "estimated_ai_percentage": 0.0,
    "estimated_human_percentage": 66.7,
    "uncertain_percentage": 33.3,
    "unanalyzed_percentage": 0.0,
    "paragraphs": [
      {
        "paragraph_id": "p-1",
        "page_number": 1,
        "word_count": 150,
        "ai_probability": 0.1245,
        "classification": "HUMAN",
        "confidence": "HIGH"
      }
    ]
  }
}
```

---

## 6. Audit Trail & Governance

Every request to `/api/reports/<report_id>/ai_research` is recorded in the append-only SQLite audit log (`AuditLog`):
- `report.ai_research_accessed` (Success: true) with username, role, report ID, reference number, and model variant.
- `report.ai_research_denied` (Success: false) on any unauthorized or forbidden access attempt.

---
**Document Status:** Approved for Windows 2.5.0-RC6 Controlled Pilot
**Date:** 20 November 2026
