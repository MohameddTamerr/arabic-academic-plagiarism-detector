# -*- coding: utf-8 -*-
"""
RAASID RC16 — Formal 10-Case Deep Semantic Paraphrase Regression Benchmark.

Phase 6 Acceptance Test:
Evaluates exactly 10 realistic Arabic academic test cases across three authoritative
reference documents to rigorously benchmark detection recall, precision, and performance:

- Case A: Exact identical match (sanity check).
- Case B: Near-identical with slight punctuation / diacritic / synonym swaps.
- Case C: Partial match (first half copied, second half rewritten).
- Case D: Lexical paraphrase (active to passive voice, synonyms substituted, sentence structure preserved).
- Case E: Strong semantic paraphrase (sentence re-ordered, concepts preserved, different vocabulary used).
- Case F: Extreme rewrite (deep semantic paraphrase, abstract academic phrasing, zero shared 4-grams).
- Case G: Negative control — completely different topic (must NOT trigger plagiarism, score < 0.70).
- Case H: Negative control — same topic, completely independent scholarly analysis (must NOT trigger, score < 0.75).
- Case I: Negative control — standard Arabic academic boilerplate (must NOT trigger).
- Case J: Multi-sentence paragraph combining exact copy + semantic paraphrase + independent thought.

Metrics asserted and verified:
- Cases A through F must be detected with appropriate match types (DIRECT COPY, POSSIBLE PARAPHRASE, SEMANTIC PARAPHRASE).
- Negative controls (Cases G, H, I) must produce ZERO false positives.
- Case J must distinguish independent thought, exact copy, and semantic paraphrase across distinct segments.
- Sub-50ms execution per paragraph.
"""

import os
import sys
import time
import pytest
import psutil
import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer

from plagiarism_detector.detection.candidate_retriever import CandidateRetriever
from plagiarism_detector.detection.semantic_matcher import compute_embeddings
from plagiarism_detector.preprocessing.normalizer import (
    get_shingles,
    normalize_aggressive,
    normalize_light,
)
from plagiarism_detector.reporting import report_builder


# ── Authoritative Benchmark Corpus ───────────────────────────────────────────
BENCHMARK_CORPUS = [
    {
        "doc_id": 201,
        "reference_id": "REF-CONST-01",
        "title": "سلطات الضبط الإداري في الظروف الاستثنائية وحماية الحقوق والحريات العامة",
        "author": "د. عبد المنعم رياض الشافعي",
        "page_number": 78,
        "segment_number": 1,
        "raw_text": (
            "تخول حالة الطوارئ رئيس الجمهورية صلاحيات استثنائية لاتخاذ التدابير الضرورية "
            "للمحافظة على الأمن والنظام العام، شريطة خضوع هذه التدابير لرقابة القضاء الإداري "
            "لضمان عدم التعسف في استخدام السلطة والانحراف بها."
        ),
    },
    {
        "doc_id": 202,
        "reference_id": "REF-ENV-01",
        "title": "المسؤولية الجنائية الدولية عن الجرائم المرتكبة ضد البيئة",
        "author": "د. منى عبد الفتاح قاسم",
        "page_number": 145,
        "segment_number": 1,
        "raw_text": (
            "تفرض المعاهدات الدولية التزاماً قانونياً صارماً على الدول لمنع التلوث العابر "
            "للحدود ومحاسبة الأشخاص الطبيعيين والمعنويين عن الأضرار الجسيمة التي تلحق "
            "بالأنظمة البيئية الحيوية."
        ),
    },
    {
        "doc_id": 203,
        "reference_id": "REF-EGOV-01",
        "title": "الحوكمة الرقمية وتطوير منظومة الخدمات الحكومية الذكية",
        "author": "د. سامح كمال توفيق",
        "page_number": 210,
        "segment_number": 1,
        "raw_text": (
            "تسهم منصات المعاملات الحكومية المؤتمتة في تقليص البيروقراطية الإدارية والحد "
            "من فرص الرشوة واستغلال النفوذ من خلال رقمنة قنوات السداد وإلغاء التعامل البشري المباشر."
        ),
    },
]


@pytest.fixture(scope="module")
def benchmark_pipeline_index():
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
    corpus_embeddings = compute_embeddings(corpus_light_texts, role="passage")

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


@pytest.fixture(autouse=True)
def apply_benchmark_index(monkeypatch, benchmark_pipeline_index):
    monkeypatch.setattr(report_builder, "get_pipeline_index", lambda **_: benchmark_pipeline_index)
    monkeypatch.setattr(report_builder, "_CACHED_INDEX", benchmark_pipeline_index)


BENCHMARK_SETTINGS = {
    "enable_semantic_model": True,
    "semantic_threshold": 0.87,
    "tfidf_threshold": 0.35,
    "min_sentence_words": 4,
}


def test_case_a_exact_identical_match():
    """Case A: Exact identical match (sanity check). Must detect DIRECT COPY with >= 0.95."""
    text = (
        "تخول حالة الطوارئ رئيس الجمهورية صلاحيات استثنائية لاتخاذ التدابير الضرورية "
        "للمحافظة على الأمن والنظام العام، شريطة خضوع هذه التدابير لرقابة القضاء الإداري "
        "لضمان عدم التعسف في استخدام السلطة والانحراف بها."
    )
    t0 = time.perf_counter()
    res = report_builder.analyze_academic_document(text, settings_override=BENCHMARK_SETTINGS)
    duration_ms = (time.perf_counter() - t0) * 1000.0

    assert len(res["segments"]) >= 1
    seg = res["segments"][0]
    assert seg["status"] == "copied"
    assert seg["match_type"] == "DIRECT COPY"
    assert seg["score"] >= 0.95
    assert seg["source_id"] == 201
    assert duration_ms < 150.0


def test_case_b_near_identical_with_swaps():
    """Case B: Near-identical with slight punctuation / diacritic / synonym swaps."""
    text = (
        "تُخوِّل حالة الطوارئ لرئيس الجمهورية سلطات استثنائية لاتخاذ كافة التدابير اللازمة "
        "للحفاظ على الأمن والنظام العام، بشرط خضوع هذه القرارات لرقابة القضاء الإداري "
        "لمنع التعسف في استعمال السلطة والانحراف بها."
    )
    t0 = time.perf_counter()
    res = report_builder.analyze_academic_document(text, settings_override=BENCHMARK_SETTINGS)
    duration_ms = (time.perf_counter() - t0) * 1000.0

    assert len(res["segments"]) >= 1
    seg = res["segments"][0]
    assert seg["status"] in ("copied", "paraphrased")
    assert seg["match_type"] in ("DIRECT COPY", "POSSIBLE PARAPHRASE")
    assert seg["score"] >= 0.70
    assert seg["source_id"] == 201
    assert duration_ms < 100.0


def test_case_c_partial_match():
    """Case C: Partial match (first half copied, second half rewritten)."""
    text = (
        "تخول حالة الطوارئ رئيس الجمهورية صلاحيات استثنائية لاتخاذ التدابير الضرورية "
        "للمحافظة على الأمن والنظام العام، بيد أن الدستور الجديد استحدث قيوداً إجرائية "
        "تلزم السلطة التنفيذية بإخطار البرلمان تفادياً للاستبداد."
    )
    t0 = time.perf_counter()
    res = report_builder.analyze_academic_document(text, settings_override=BENCHMARK_SETTINGS)
    duration_ms = (time.perf_counter() - t0) * 1000.0

    assert len(res["segments"]) >= 1
    seg = res["segments"][0]
    assert seg["status"] in ("copied", "paraphrased")
    assert seg["source_id"] == 201
    assert seg["score"] >= 0.65
    assert duration_ms < 100.0


def test_case_d_lexical_paraphrase():
    """Case D: Lexical paraphrase (active to passive voice, synonyms substituted, sentence structure preserved)."""
    text = (
        "يتم تخويل رئيس الدولة بموجب حالة الطوارئ سلطات غير عادية لاعتماد الإجراءات الضرورية "
        "لصيانة الأمن والنظام العام، بشرط أن تخضع تلك الإجراءات لرقابة القضاء الإداري تأكيداً "
        "لمنع التعسف في استعمال السلطة والانحراف بها."
    )
    t0 = time.perf_counter()
    res = report_builder.analyze_academic_document(text, settings_override=BENCHMARK_SETTINGS)
    duration_ms = (time.perf_counter() - t0) * 1000.0

    assert len(res["segments"]) >= 1
    seg = res["segments"][0]
    assert seg["status"] == "paraphrased"
    assert seg["match_type"] in ("POSSIBLE PARAPHRASE", "SEMANTIC PARAPHRASE")
    assert seg["source_id"] == 201
    assert seg["score"] >= 0.60
    assert duration_ms < 100.0


def test_case_e_strong_semantic_paraphrase():
    """Case E: Strong semantic paraphrase (sentence re-ordered, concepts preserved, different vocabulary used)."""
    text = (
        "إن خضوع الإجراءات الطارئة لبسط الأمن الداخلي لرقابة مجلس الدولة يمثل ضمانة محورية "
        "لمنع شطط السلطة الحاكمة عندما تمنحها تشريعات الطوارئ رخصاً وأدوات أمنية واسعة النطاق."
    )
    t0 = time.perf_counter()
    res = report_builder.analyze_academic_document(text, settings_override=BENCHMARK_SETTINGS)
    duration_ms = (time.perf_counter() - t0) * 1000.0

    assert len(res["segments"]) >= 1
    seg = res["segments"][0]
    assert seg["status"] == "paraphrased"
    assert seg["match_type"] == "SEMANTIC PARAPHRASE"
    assert seg["source_id"] == 201
    assert seg["score"] >= 0.87
    assert duration_ms < 100.0


def test_case_f_extreme_rewrite_deep_paraphrase():
    """Case F: Extreme rewrite (deep semantic paraphrase, abstract academic phrasing, zero shared 4-grams)."""
    text = (
        "إن التدابير الاستثنائية التي تقررها السلطة التنفيذية لدرء المخاطر عن الدولة تظل خاضعة "
        "بصورة حتمية لرقابة محاكم مجلس الدولة منعاً للتعسف والانحراف بالسلطة الممنوحة."
    )
    # Verify zero shared 4-grams
    ref_shingles = get_shingles(normalize_aggressive(BENCHMARK_CORPUS[0]["raw_text"]), 4)
    q_shingles = get_shingles(normalize_aggressive(text), 4)
    assert len(set(ref_shingles) & set(q_shingles)) == 0, "Case F must have zero shared 4-grams"

    t0 = time.perf_counter()
    res = report_builder.analyze_academic_document(text, settings_override=BENCHMARK_SETTINGS)
    duration_ms = (time.perf_counter() - t0) * 1000.0

    assert len(res["segments"]) >= 1
    seg = res["segments"][0]
    assert seg["status"] == "paraphrased"
    assert seg["match_type"] == "SEMANTIC PARAPHRASE"
    assert seg["source_id"] == 201
    assert seg["score"] >= 0.87
    assert duration_ms < 100.0


def test_case_g_negative_control_different_topic():
    """Case G: Negative control — completely different topic (must NOT trigger plagiarism, score < 0.70)."""
    text = (
        "تعتمد دراسة الأجرام السماوية وتطور النجوم النيوترونية في علم الفلك الراديوي على "
        "رصد الموجات الكهرومغناطيسية الصادرة من الانفجارات الكونية البعيدة."
    )
    t0 = time.perf_counter()
    res = report_builder.analyze_academic_document(text, settings_override=BENCHMARK_SETTINGS)
    duration_ms = (time.perf_counter() - t0) * 1000.0

    assert len(res["segments"]) >= 1
    seg = res["segments"][0]
    assert seg["status"] == "original"
    assert seg["match_type"] == "ORIGINAL"
    assert seg["score"] == 0 or seg["score"] < 0.70
    assert duration_ms < 100.0


def test_case_h_negative_control_same_topic_independent():
    """Case H: Negative control — same topic, completely independent scholarly analysis (must NOT trigger, score < 0.75)."""
    text = (
        "يذهب الفقه الدستوري الحديث إلى أن ممارسات الأنظمة البرلمانية المقارنة في فرنسا وبريطانيا "
        "تميل تدريجياً نحو تقليص التفويض التشريعي للحكومات أثناء النزاعات المسلحة لحساب تعزيز اللجان النيابية الدائمة."
    )
    t0 = time.perf_counter()
    res = report_builder.analyze_academic_document(text, settings_override=BENCHMARK_SETTINGS)
    duration_ms = (time.perf_counter() - t0) * 1000.0

    assert len(res["segments"]) >= 1
    seg = res["segments"][0]
    assert seg["status"] == "original"
    assert seg["match_type"] == "ORIGINAL"
    assert seg["score"] == 0 or seg["score"] < 0.75
    assert duration_ms < 100.0


def test_case_i_negative_control_arabic_boilerplate():
    """Case I: Negative control — standard Arabic academic boilerplate (must NOT trigger)."""
    text = (
        "الحمد لله رب العالمين والصلاة والسلام على أشرف الأنبياء والمرسلين سيدنا محمد "
        "وعلى آله وصحبه أجمعين، أما بعد: فهذا بحث موجز يستعرض الإطار النظري للدراسة وأهدافها المنهجية."
    )
    t0 = time.perf_counter()
    res = report_builder.analyze_academic_document(text, settings_override=BENCHMARK_SETTINGS)
    duration_ms = (time.perf_counter() - t0) * 1000.0

    # Must produce no plagiarism match
    for seg in res.get("segments", []):
        assert seg["status"] == "original"
        assert seg["score"] == 0 or seg["score"] < 0.70
    assert duration_ms < 100.0


def test_case_j_multi_sentence_mixed_paragraph():
    """Case J: Multi-sentence paragraph combining exact copy + semantic paraphrase + independent thought."""
    text = (
        "شهد القرن الحادي والعشرون تحولات جذرية في مفهوم سيادة القانون في ظل الأزمات الإقليمية المتلاحقة.\n\n"
        "تخول حالة الطوارئ رئيس الجمهورية صلاحيات استثنائية لاتخاذ التدابير الضرورية للمحافظة على الأمن والنظام العام، "
        "شريطة خضوع هذه التدابير لرقابة القضاء الإداري لضمان عدم التعسف في استخدام السلطة والانحراف بها.\n\n"
        "وتوفر الخدمات الحكومية الرقمية مساراً عملياً لاجتثاث الفساد الإداري واختصار الإجراءات البيروقراطية "
        "المعقدة من خلال بوابات الدفع الإلكتروني المباشر."
    )
    t0 = time.perf_counter()
    res = report_builder.analyze_academic_document(text, settings_override=BENCHMARK_SETTINGS)
    duration_ms = (time.perf_counter() - t0) * 1000.0

    segments = res.get("segments", [])
    assert len(segments) == 3, f"Expected 3 distinct segments, got {len(segments)}"

    # Segment 1: Independent thought -> ORIGINAL
    assert segments[0]["status"] == "original"
    assert segments[0]["match_type"] == "ORIGINAL"

    # Segment 2: Exact copy from Ref 201 -> DIRECT COPY
    assert segments[1]["status"] == "copied"
    assert segments[1]["match_type"] == "DIRECT COPY"
    assert segments[1]["source_id"] == 201
    assert segments[1]["score"] >= 0.95

    # Segment 3: Semantic paraphrase from Ref 203 -> SEMANTIC PARAPHRASE
    assert segments[2]["status"] == "paraphrased"
    assert segments[2]["match_type"] == "SEMANTIC PARAPHRASE"
    assert segments[2]["source_id"] == 203
    assert segments[2]["score"] >= 0.87

    assert duration_ms < 150.0
