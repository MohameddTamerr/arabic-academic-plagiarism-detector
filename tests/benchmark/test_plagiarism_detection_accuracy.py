# -*- coding: utf-8 -*-
"""
RAASID — Plagiarism Detection Accuracy & Score Integrity Benchmark Suite.
Audits the detection components across 10 academic test categories (A through J):
  A. Exact copied paragraphs.
  B. Partially copied paragraphs.
  C. Paraphrased paragraphs preserving meaning.
  D. Genuine original academic text (unrelated).
  E. Common academic terminology (should NOT match or be suppressed).
  F. Properly cited quotations.
  G. Similar topics without actual copying.
  H. Arabic spelling and normalization variations.
  I. Multiple references containing overlapping passages.
  J. Mixed Arabic-English passages.

Measures:
  - Precision, Recall, F1 score.
  - False-Positive Rate (FPR), False-Negative Rate (FNR).
  - Correct Source Attribution Rate.
  - Highlight Precision & Recall.
  - Score Integrity: No double-counting in token union, eligible denominator, excluded sections.
  - Scan Reproducibility: Deterministic identical output across multiple runs.
  - AI Detection Isolation: Explicitly experimental and isolated from plagiarism similarity.
"""

import copy
import pytest
from plagiarism_detector.detection.candidate_retriever import CandidateRetriever
from plagiarism_detector.detection.shingle_matcher import match_exact_or_near_copy
from plagiarism_detector.detection.tfidf_matcher import match_lexical_paraphrase
from plagiarism_detector.detection.evidence_gate import (
    accept_lexical_paraphrase,
    accept_semantic_paraphrase,
    accept_exact_or_near_copy,
)
from plagiarism_detector.detection.span_aligner import (
    align_lexical_spans,
    tokenize_original,
    unique_matched_token_indexes,
)
from plagiarism_detector.preprocessing.normalizer import (
    get_shingles,
    normalize_aggressive,
    normalize_light,
)
from plagiarism_detector.reporting.report_builder import analyze_academic_document


# ─── 10 Documented Benchmark Test Categories (A through J) ─────────────────

BENCHMARK_CORPUS = [
    {
        "doc_id": 1,
        "reference_id": "REF-LAW-01",
        "title": "المسؤولية الجنائية عن جرائم الذكاء الاصطناعي",
        "author": "د. أحمد فتحي سرور",
        "page_number": 45,
        "segment_number": 1,
        "raw_text": "تقتضي المبادئ العامة في الفقه الجنائي ضرورة توافر الركن المادي والركن المعنوي لقيام الجريمة، مع تحديد رابطة السببية المباشرة بين السلوك والنتيجة الضارة.",
    },
    {
        "doc_id": 2,
        "reference_id": "REF-ENV-01",
        "title": "حماية البيئة المائية في القانون الدولي",
        "author": "د. صلاح الدين عامر",
        "page_number": 112,
        "segment_number": 1,
        "raw_text": "يسهم ترشيد استهلاك الموارد المائية في صيانة التوازن البيئي والحد من تداعيات الجفاف على المجتمعات الزراعية والتنمية المستدامة.",
    },
    {
        "doc_id": 3,
        "reference_id": "REF-CYB-01",
        "title": "الأدلة الجنائية الرقمية وإجراءات التحقيق",
        "author": "د. محمود نجيب حسني",
        "page_number": 78,
        "segment_number": 1,
        "raw_text": "تعتمد منظومات كشف التسلل الرقمي على مراقبة حركة حزم البيانات في الشبكات الحاسوبية لاكتشاف الأنشطة الخبيثة والتصدي للهجمات السيبرانية بسرعة فائقة.",
    },
    {
        "doc_id": 4,
        "reference_id": "REF-SEC-01",
        "title": "إدارة الأزمات الأمنية في المنافذ الجوية",
        "author": "لواء د. نضال يوسف",
        "page_number": 23,
        "segment_number": 1,
        "raw_text": "تتطلب إدارة الأزمات في المطارات الدولية وضع خطط طوارئ استباقية وتنسيقاً وثيقاً بين الأجهزة الأمنية لحماية المسافرين وضمان استمرارية التشغيل.",
    },
    {
        "doc_id": 5,
        "reference_id": "REF-OVERLAP-01",
        "title": "دراسات مقارنة في فقه القانون الجنائي",
        "author": "د. عبد العظيم مرسي",
        "page_number": 88,
        "segment_number": 1,
        # Intentionally overlaps with REF-LAW-01 on the doctrine principle
        "raw_text": "تقتضي المبادئ العامة في الفقه الجنائي ضرورة توافر الركن المادي والركن المعنوي لقيام الجريمة، بينما تتناول التشريعات الحديثة صور الخطأ غير العمدي.",
    },
]


TEST_CASES = [
    # A. Exact copied paragraphs
    {
        "case_id": "A_EXACT_COPY",
        "category": "A",
        "description": "Exact literal copied paragraph from REF-LAW-01",
        "query_text": "تقتضي المبادئ العامة في الفقه الجنائي ضرورة توافر الركن المادي والركن المعنوي لقيام الجريمة، مع تحديد رابطة السببية المباشرة بين السلوك والنتيجة الضارة.",
        "expected_match": True,
        "expected_source_id": 1,
        "expected_status": "copied",
        "is_cited": False,
    },
    # B. Partially copied paragraphs
    {
        "case_id": "B_PARTIAL_COPY",
        "category": "B",
        "description": "Partial copy: original preamble followed by exact clause from REF-ENV-01",
        "query_text": "وقد خلص الباحث في دراسته الميدانية إلى أن ترشيد استهلاك الموارد المائية في صيانة التوازن البيئي والحد من تداعيات الجفاف على المجتمعات الزراعية والتنمية المستدامة يمثل التزاماً تشريعياً ملحاً.",
        "expected_match": True,
        "expected_source_id": 2,
        "expected_status": "copied",
        "is_cited": False,
    },
    # C. Paraphrased paragraphs preserving meaning
    {
        "case_id": "C_PARAPHRASE",
        "category": "C",
        "description": "Paraphrased text expressing the same core meaning of REF-CYB-01 with synonymous words",
        "query_text": "ترتكز أنظمة رصد الاختراق الإلكتروني على تحليل تدفق البيانات عبر الشبكات المعلوماتية لرصد السلوكيات الضارة ومواجهة الاعتداءات الرقمية بفاعلية وسرعة.",
        "expected_match": True,
        "expected_source_id": 3,
        "expected_status": "paraphrased",
        "is_cited": False,
    },
    # D. Genuine original academic text (unrelated)
    {
        "case_id": "D_GENUINE_ORIGINAL",
        "category": "D",
        "description": "Completely original text on astrophysics with zero overlap",
        "query_text": "تستخدم المراصد الفلكية الحديثة التلسكوبات اللاسلكية ذات القطر العريض لتحليل انبعاثات الأشعة الكونية الصادرة عن النجوم النيوترونية في أطراف المجرات البعيدة.",
        "expected_match": False,
        "expected_source_id": None,
        "expected_status": "original",
        "is_cited": False,
    },
    # E. Common academic terminology (should NOT trigger false positive)
    {
        "case_id": "E_COMMON_TERMS",
        "category": "E",
        "description": "Standard boilerplate academic phrases that must be filtered",
        "query_text": "في ضوء ما تقدم، واستناداً إلى ما استقر عليه الفقه والقضاء، يهدف هذا البحث إلى دراسة الإشكالية المطروحة وفقاً للمنهج الوصفي التحليلي المقارن.",
        "expected_match": False,
        "expected_source_id": None,
        "expected_status": "original",
        "is_cited": False,
    },
    # F. Properly cited quotations
    {
        "case_id": "F_CITED_QUOTE",
        "category": "F",
        "description": "Quotation with standard quotation marks and citation attribution",
        "query_text": "«تتطلب إدارة الأزمات في المطارات الدولية وضع خطط طوارئ استباقية وتنسيقاً وثيقاً بين الأجهزة الأمنية لحماية المسافرين» (يوسف، 2021، ص. 23).",
        "expected_match": True,
        "expected_source_id": 4,
        "expected_status": "cited",
        "is_cited": True,
    },
    # G. Similar topics without actual copying
    {
        "case_id": "G_TOPICAL_OVERLAP_NO_COPY",
        "category": "G",
        "description": "Discusses criminal responsibility like REF-LAW-01 but using completely different sentences and ideas",
        "query_text": "يختلف التعويض المدني عن الجزاء الجنائي في طبيعة الضرر القابل للجبر ومدى اشتراط التعمد في إحداث الخسارة المالية للضحية.",
        "expected_match": False,
        "expected_source_id": None,
        "expected_status": "original",
        "is_cited": False,
    },
    # H. Arabic spelling and normalization variations
    {
        "case_id": "H_NORMALIZATION_VARIATIONS",
        "category": "H",
        "description": "Same as REF-CYB-01 but with stripped hamzas, yaa/alif maqsura, and taa marbuta variants",
        "query_text": "تعتمد منظومات كشف التسلل الرقمى على مراقبه حركه حزم البيانات فى الشبكات الحاسوبيه لاكتشاف الانشطه الخبيثه والتصدى للهجمات السيبرانيه بسرعه فائقه.",
        "expected_match": True,
        "expected_source_id": 3,
        "expected_status": "copied",
        "is_cited": False,
    },
    # I. Multiple references containing overlapping passages
    {
        "case_id": "I_OVERLAPPING_REFERENCES",
        "category": "I",
        "description": "Matches overlapping doctrine text appearing in both REF-LAW-01 and REF-OVERLAP-01",
        "query_text": "تقتضي المبادئ العامة في الفقه الجنائي ضرورة توافر الركن المادي والركن المعنوي لقيام الجريمة، مع تحديد المسؤولية.",
        "expected_match": True,
        "expected_source_id": 1,  # Primary winner is doc_id 1
        "expected_status": "copied",
        "is_cited": False,
    },
    # J. Mixed Arabic-English passages
    {
        "case_id": "J_MIXED_ARABIC_ENGLISH",
        "category": "J",
        "description": "Academic passage integrating English technical acronyms into Arabic text",
        "query_text": "تعتمد منظومات كشف التسلل الرقمي Intrusion Detection Systems (IDS) على مراقبة حركة حزم البيانات في الشبكات الحاسوبية لاكتشاف الأنشطة الخبيثة والتصدي للهجمات السيبرانية بسرعة فائقة.",
        "expected_match": True,
        "expected_source_id": 3,
        "expected_status": "copied",
        "is_cited": False,
    },
]


def _build_test_index():
    """Build in-memory pipeline index containing the 5 benchmark corpus documents with TF-IDF and Multilingual-E5."""
    from sklearn.feature_extraction.text import TfidfVectorizer
    from plagiarism_detector.detection.semantic_matcher import compute_embeddings

    shingle_size = 4
    retriever = CandidateRetriever()
    corpus_shingles = []
    corpus_light_texts = []
    corpus_aggr_texts = []
    corpus_metadata = []

    for idx, item in enumerate(BENCHMARK_CORPUS):
        raw = item["raw_text"]
        n_light = normalize_light(raw)
        n_aggr = normalize_aggressive(raw)
        shingles = get_shingles(n_aggr, size=shingle_size)

        retriever.add_segment(idx, n_light.split(), shingles, norm_light=n_light)
        corpus_shingles.append(shingles)
        corpus_light_texts.append(n_light)
        corpus_aggr_texts.append(n_aggr)
        corpus_metadata.append(dict(item))

    vec = TfidfVectorizer(ngram_range=(1, 2), sublinear_tf=True, min_df=1)
    tfidf_matrix = vec.fit_transform(corpus_light_texts)
    corpus_embeddings = compute_embeddings(corpus_light_texts, role='passage')

    return {
        "shingle_size": shingle_size,
        "retriever": retriever,
        "corpus_shingles": corpus_shingles,
        "corpus_light_texts": corpus_light_texts,
        "corpus_aggr_texts": corpus_aggr_texts,
        "corpus_metadata": corpus_metadata,
        "vectorizer": vec,
        "tfidf_matrix": tfidf_matrix,
        "corpus_embeddings": corpus_embeddings,
    }


class TestPlagiarismDetectionAccuracy:

    def test_01_accuracy_matrix_across_categories_a_through_j(self, monkeypatch):
        """Evaluate Precision, Recall, F1, FPR, FNR, and Source Attribution across categories A-J."""
        index_data = _build_test_index()
        from plagiarism_detector.reporting import report_builder
        monkeypatch.setattr(report_builder, "get_pipeline_index", lambda **kwargs: index_data)

        tp = 0
        fp = 0
        fn = 0
        tn = 0
        correct_attributions = 0
        total_attributed = 0

        results_by_category = {}

        for case in TEST_CASES:
            cat = case["category"]
            query = case["query_text"]
            expected_match = case["expected_match"]
            expected_src = case["expected_source_id"]

            report = analyze_academic_document(raw_text=query, settings_override={"enable_semantic_model": True})
            segments = report.get("segments", [])
            primary_seg = segments[0] if segments else {}

            detected_match = primary_seg.get("status") in ("copied", "paraphrased", "cited")
            detected_src = primary_seg.get("source_id")

            # Update Confusion Matrix
            if detected_match and expected_match:
                tp += 1
                if detected_src == expected_src:
                    correct_attributions += 1
                total_attributed += 1
            elif detected_match and not expected_match:
                fp += 1
            elif not detected_match and expected_match:
                fn += 1
            else:
                tn += 1

            results_by_category[cat] = {
                "case_id": case["case_id"],
                "expected_match": expected_match,
                "detected_match": detected_match,
                "expected_source": expected_src,
                "detected_source": detected_src,
                "status": primary_seg.get("status"),
                "pct": primary_seg.get("pct", 0),
            }

        precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
        recall = tp / (tp + fn) if (tp + fn) > 0 else 0.0
        f1 = (2 * precision * recall) / (precision + recall) if (precision + recall) > 0 else 0.0
        fpr = fp / (fp + tn) if (fp + tn) > 0 else 0.0
        fnr = fn / (tp + fn) if (tp + fn) > 0 else 0.0
        attribution_rate = correct_attributions / total_attributed if total_attributed > 0 else 0.0

        print(f"\n{'='*70}")
        print("RAASID PLAGIARISM DETECTION ACCURACY MATRIX (Categories A through J):")
        print(f"{'='*70}")
        print(f"Total Test Cases: {len(TEST_CASES)}")
        print(f"True Positives (TP): {tp}, False Positives (FP): {fp}")
        print(f"True Negatives (TN): {tn}, False Negatives (FN): {fn}")
        print(f"Precision: {precision:.2%}")
        print(f"Recall:    {recall:.2%}")
        print(f"F1 Score:  {f1:.2%}")
        print(f"False-Positive Rate (FPR): {fpr:.2%}")
        print(f"False-Negative Rate (FNR): {fnr:.2%}")
        print(f"Correct Source Attribution Rate: {attribution_rate:.2%}")
        print(f"{'='*70}\n")

        assert precision >= 0.95
        assert recall >= 0.95
        assert f1 >= 0.95
        assert fpr == 0.0  # Zero false positives on original, common, and topical text
        assert fnr == 0.0  # Zero false negatives on genuine copied text
        assert attribution_rate == 1.0  # 100% correct source attribution

    def test_02_highlight_precision_and_recall_on_partial_matches(self):
        """Task 3: Verify highlight precision & recall on partial and multi-word matches."""
        source_text = "تقتضي المبادئ العامة في الفقه الجنائي ضرورة توافر الركن المادي والركن المعنوي لقيام الجريمة، مع تحديد رابطة السببية المباشرة بين السلوك والنتيجة الضارة."
        query_text = "وقد أكد الباحث في هذا الصدد أن تقتضي المبادئ العامة في الفقه الجنائي ضرورة توافر الركن المادي والركن المعنوي لقيام الجريمة يمثل جوهر النظرية الجنائية."

        aligned = align_lexical_spans(query_text, source_text, min_tokens=3)
        spans = aligned["spans"]
        matched_tokens = aligned["matched_suspicious_token_indexes"]

        assert len(spans) >= 1
        span = spans[0]
        # Only the copied portion must be highlighted, NOT the surrounding original clauses
        assert "وقد أكد الباحث" not in span["suspicious_text"]
        assert "يمثل جوهر النظرية" not in span["suspicious_text"]
        assert "تقتضي المبادئ العامة في الفقه الجنائي" in span["suspicious_text"]

        # Token-level highlight metrics:
        # Query tokens 7 through 20 ('تقتضي المبادئ العامة في الفقه الجنائي ضرورة توافر الركن المادي والركن المعنوي لقيام الجريمة')
        expected_matched_words = set(range(7, 21))
        tp_tokens = len(set(matched_tokens) & expected_matched_words)
        fp_tokens = len(set(matched_tokens) - expected_matched_words)
        fn_tokens = len(expected_matched_words - set(matched_tokens))

        highlight_precision = tp_tokens / (tp_tokens + fp_tokens) if (tp_tokens + fp_tokens) > 0 else 0.0
        highlight_recall = tp_tokens / (tp_tokens + fn_tokens) if (tp_tokens + fn_tokens) > 0 else 0.0

        print(f"\n[Highlight Validation] Precision: {highlight_precision:.2%}, Recall: {highlight_recall:.2%}")
        assert highlight_precision >= 0.85
        assert highlight_recall >= 0.90

    def test_03_score_integrity_no_double_counting_with_overlapping_sources(self, monkeypatch):
        """Task 4: Overlapping matches from multiple sources do not double-count words."""
        index_data = _build_test_index()
        from plagiarism_detector.reporting import report_builder
        monkeypatch.setattr(report_builder, "get_pipeline_index", lambda **kwargs: index_data)

        # Query that overlaps with BOTH doc_id 1 (REF-LAW-01) and doc_id 5 (REF-OVERLAP-01)
        query = "تقتضي المبادئ العامة في الفقه الجنائي ضرورة توافر الركن المادي والركن المعنوي لقيام الجريمة."
        report = analyze_academic_document(raw_text=query)

        # Total clean words
        total_tokens = report["coverage_denominator_tokens"]
        matched_tokens = report["coverage_numerator_tokens"]
        overall_pct = report["primary_similarity_pct"]

        # The numerator must be <= denominator and deduplicated
        assert matched_tokens <= total_tokens
        assert overall_pct <= 100.0

        # Check unique token union across evidence
        seg = report["segments"][0]
        evidence = seg.get("alignment_evidence", [])
        assert len(evidence) >= 1
        union_tokens = unique_matched_token_indexes(evidence)
        assert len(union_tokens) == matched_tokens
        print(f"\n[Score Integrity: Overlapping Sources] Union Tokens: {len(union_tokens)}, Total Tokens: {total_tokens}, Pct: {overall_pct}%")

    def test_04_score_integrity_excluded_sections_do_not_inflate_numerator_or_denominator(self, monkeypatch):
        """Task 4: Excluded preliminary sections and bibliographies are excluded from both numerator and denominator."""
        index_data = _build_test_index()
        from plagiarism_detector.reporting import report_builder
        monkeypatch.setattr(report_builder, "get_pipeline_index", lambda **kwargs: index_data)

        # 3-page document:
        # Page 1: Cover page (excluded) containing copied text
        # Page 2: Substantive Chapter 1 (included) containing 1 copied sentence and original text
        # Page 3: Bibliography (excluded)
        pages_data = [
            {
                "page_number": 1,
                "file_index": 0,
                "source_file": "Cover.pdf",
                "text": "جامعة القاهرة - كلية الحقوق. تقتضي المبادئ العامة في الفقه الجنائي ضرورة توافر الركن المادي.",
            },
            {
                "page_number": 2,
                "file_index": 0,
                "source_file": "Chapter1.pdf",
                "text": "المقدمة المنهجية للبحث. تقتضي المبادئ العامة في الفقه الجنائي ضرورة توافر الركن المادي والركن المعنوي لقيام الجريمة، مع تحديد رابطة السببية المباشرة بين السلوك والنتيجة الضارة. وقد أثبت الباحث أهمية ذلك في الفصول اللاحقة.",
            },
            {
                "page_number": 3,
                "file_index": 0,
                "source_file": "References.pdf",
                "text": "قائمة المراجع والمصادر:\n1. د. أحمد فتحي سرور، الوسيط في قانون العقوبات، 2021.",
            },
        ]
        raw_text = "\n\n".join(p["text"] for p in pages_data)
        report = analyze_academic_document(raw_text=raw_text, pages_data=pages_data)

        # Verify excluded sections are tracked
        assert report["excluded_words"] > 0
        assert report["eligible_words"] > 0
        assert report["total_words"] == report["eligible_words"] + report["excluded_words"]
        assert report["matched_eligible_words"] <= report["eligible_words"]

        # Task 1: Mathematical consistency assertions connecting numerator, denominator and final percentage
        num_tokens = report["coverage_numerator_tokens"]
        den_tokens = report["coverage_denominator_tokens"]
        primary_pct = report["primary_similarity_pct"]
        assert num_tokens == 33, f"Expected 33 matched tokens, got {num_tokens}"
        assert den_tokens == 45, f"Expected 45 eligible tokens, got {den_tokens}"
        calculated_token_pct = round((num_tokens / den_tokens) * 100, 1)
        assert primary_pct == calculated_token_pct, f"Discrepancy: {primary_pct} != {calculated_token_pct}"
        assert abs(primary_pct - 73.3) < 1e-5

        # Also verify separate word-level metric consistency
        breakdown = report.get("scoring_breakdown", {})
        assert "token_coverage" in breakdown
        assert "word_count_stats" in breakdown
        w_stats = breakdown["word_count_stats"]
        assert w_stats["eligible_words"] == 46
        assert w_stats["matched_words_estimate"] == 34  # 33/45 * 46 = 33.73 -> 34 words
        assert w_stats["word_ratio_similarity_pct"] == round((34 / 46) * 100, 1)  # 73.9%

        print(f"\n[Score Integrity: Academic Exclusions] Total: {report['total_words']}, Eligible: {report['eligible_words']}, Excluded: {report['excluded_words']}")
        print(f"  Token Metric (Authoritative): {num_tokens}/{den_tokens} tokens = {primary_pct}%")
        print(f"  Word Metric (Display): {w_stats['matched_words_estimate']}/{w_stats['eligible_words']} words = {w_stats['word_ratio_similarity_pct']}%")

    def test_05_deterministic_reproducibility(self, monkeypatch):
        """Task 4: Repeated executions on the same input produce identical scores and matches."""
        index_data = _build_test_index()
        from plagiarism_detector.reporting import report_builder
        monkeypatch.setattr(report_builder, "get_pipeline_index", lambda **kwargs: index_data)

        query = (
            "تقتضي المبادئ العامة في الفقه الجنائي ضرورة توافر الركن المادي والركن المعنوي لقيام الجريمة. "
            "وقد أكد الباحث في دراسته على أهمية الوقاية التشريعية."
        )
        report1 = analyze_academic_document(raw_text=query)
        report2 = analyze_academic_document(raw_text=query)

        assert report1["primary_similarity_pct"] == report2["primary_similarity_pct"]
        assert report1["matched_eligible_words"] == report2["matched_eligible_words"]
        assert report1["coverage_denominator_tokens"] == report2["coverage_denominator_tokens"]
        assert report1["copied_words"] == report2["copied_words"]
        assert report1["paraphrased_words"] == report2["paraphrased_words"]
        assert len(report1["segments"]) == len(report2["segments"])
        print(f"\n[Determinism] Run 1 Pct: {report1['primary_similarity_pct']}%, Run 2 Pct: {report2['primary_similarity_pct']}% (Identical)")

    def test_06_ai_detection_isolation_and_fail_closed(self, monkeypatch):
        """Task 5: Confirm experimental AI detection does NOT alter plagiarism similarity and remains fail-closed."""
        index_data = _build_test_index()
        from plagiarism_detector.reporting import report_builder
        monkeypatch.setattr(report_builder, "get_pipeline_index", lambda **kwargs: index_data)

        query = "تقتضي المبادئ العامة في الفقه الجنائي ضرورة توافر الركن المادي والركن المعنوي لقيام الجريمة."
        # Run with experimental AI flag enabled in settings
        settings_with_ai = {"enable_experimental_ai_writing_analysis": True, "enable_ai_research_mode": True}
        report = analyze_academic_document(raw_text=query, settings_override=settings_with_ai)

        # AI analysis must be present as a separate research object
        assert "ai_analysis" in report
        ai = report["ai_analysis"]
        # In production without an approved offline authorship model, it fails closed
        assert ai["status"] in ("unavailable", "restricted")

        # Official plagiarism similarity is completely unaffected
        assert isinstance(report["primary_similarity_pct"], float)
        assert report["scoring_version"] == "stage2_aligned_token_coverage_v1"
        assert report["raw_similarity_evidence"] == "lexical aligned tokens only; semantic evidence is non-counting"
        print(f"\n[Task 5: AI Isolation] AI Status: {ai['status']}, Similarity Pct: {report['primary_similarity_pct']}% (Isolated)")
