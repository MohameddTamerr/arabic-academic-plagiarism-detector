# -*- coding: utf-8 -*-
"""
اختبارات محرك الكشف متعدد المراحل ومنع التكرار (Detection & Pipeline Tests).
"""

from plagiarism_detector.detection.shingle_matcher import (
    jaccard_similarity, match_exact_or_near_copy
)
from plagiarism_detector.detection.tfidf_matcher import LocalTfidfBounds, match_lexical_paraphrase
from plagiarism_detector.preprocessing.normalizer import (
    normalize_aggressive, normalize_light, get_shingles
)
from plagiarism_detector.reporting.page_allowance import compute_source_allowance
from app.repositories import document_repo
from app.services.paper_service import import_reference_paper


def test_sequence_bound_preserves_the_threshold_and_first_tie():
    from difflib import SequenceMatcher

    query = 'aaaa bbbb cccc dddd'
    near = 'aaaa bbbb cccc ddde'
    texts = ['xxxx yyyy zzzz wwww', near, near]
    expected = SequenceMatcher(None, query, near).ratio()

    # The first candidate can only match the spaces. The other two have
    # identical scores, exactly on the configured threshold.
    result = match_exact_or_near_copy(
        set(), query, [0, 2, 1], [set(), set(), set()], texts,
        threshold=expected, min_sequence_ratio=expected,
    )
    assert result == (2, expected, 'NEAR COPY')


def test_local_tfidf_bound_preserves_legacy_matches_and_misses(monkeypatch):
    from plagiarism_detector.detection import tfidf_matcher

    texts = [
        'المناهج البحثية الجديدة تدعم إدارة الأزمات',
        'المناهج البحثية الحديثة تضع معايير واضحة',
        'إدارة المخاطر المالية تدعم التخطيط المستقبلي',
    ] * 100
    candidates = list(range(len(texts)))
    related = 'المناهج البحثية الجديدة تدعم إدارة الأزمات'
    unmatched = 'تحليل البنية التحتية لخطوط نقل الطاقة الكهربائية'
    match = match_lexical_paraphrase(related, candidates, texts)
    assert match is not None
    assert match_lexical_paraphrase(unmatched, candidates, texts) is None

    bounds = LocalTfidfBounds(texts)
    assert match_lexical_paraphrase(related, candidates, texts, local_tfidf_bounds=lambda: bounds) == match

    refits = []
    original = tfidf_matcher.TfidfVectorizer

    def track_refit(*args, **kwargs):
        refits.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(tfidf_matcher, 'TfidfVectorizer', track_refit)
    result = match_lexical_paraphrase(unmatched, candidates, texts, local_tfidf_bounds=lambda: bounds)
    assert result is None
    assert refits == []


def test_jaccard_similarity_exact():
    """حساب تشابه جاكارد لمجموعتين متطابقتين تماماً."""
    s1 = {('الامن', 'القومي'), ('القومي', 'العربي')}
    s2 = {('الامن', 'القومي'), ('القومي', 'العربي')}
    assert jaccard_similarity(s1, s2) == 1.0


def test_jaccard_similarity_different():
    """تشابه جاكارد لمجموعتين مختلفتين تماماً."""
    s1 = {('الفلسفة', 'الحديثة')}
    s2 = {('الكيمياء', 'العضوية')}
    assert jaccard_similarity(s1, s2) == 0.0


def test_match_exact_copy():
    """كشف النسخ الحرفي المباشر عبر Shingles."""
    src = "التخطيط الاستراتيجي الامني يمثل ركيزة اساسية لحماية المنشات الحيوية في الدولة"
    query = "التخطيط الاستراتيجي الامني يمثل ركيزة اساسية لحماية المنشات الحيوية في الدولة الحديثة"

    src_norm = normalize_aggressive(src)
    q_norm = normalize_aggressive(query)

    src_shingles = [get_shingles(src_norm, size=4)]
    q_shingles = get_shingles(q_norm, size=4)

    res = match_exact_or_near_copy(
        query_shingles=q_shingles,
        query_norm_text=q_norm,
        candidate_indices=[0],
        corpus_shingles=src_shingles,
        corpus_norm_texts=[src_norm],
        threshold=0.35
    )
    assert res is not None
    best_idx, score, m_type = res
    assert best_idx == 0
    assert score >= 0.50
    assert "COPY" in m_type


def test_match_paraphrase():
    """كشف إعادة الصياغة اللفظية التي تحتفظ بالكلمات المفتاحية."""
    src = "الذكاء الاصطناعي يحدث ثورة تكنولوجية شاملة في علوم الحاسب والرعاية الصحية"
    query = "يؤدي استخدام الذكاء الاصطناعي الى احداث تطور تكنولوجي كبير في مجالات الرعاية الصحية وعلوم الحاسب"

    src_norm = normalize_light(src)
    q_norm = normalize_light(query)

    res = match_lexical_paraphrase(
        query_norm_text=q_norm,
        candidate_indices=[0],
        corpus_norm_texts=[src_norm],
        threshold=0.25
    )
    assert res is not None
    best_idx, score, m_type = res
    assert best_idx == 0
    assert score >= 0.25
    assert m_type == 'POSSIBLE PARAPHRASE'


def test_page_allowance_alert():
    """التحقق من تنبيه تجاوز الحد الأقصى للصفحات المسموحة (5 صفحات)."""
    # 1500 كلمة = 6 صفحات بمعدل 250 كلمة/صفحة
    allowance = compute_source_allowance(
        source_id=1,
        source_title="الاستراتيجية الأمنية",
        source_author="د. تامر",
        matched_words=1500,
        matched_pages_set={12, 14, 25},
        words_per_page=250,
        max_allowed_pages=5.0
    )
    assert allowance['is_limit_exceeded'] is True
    assert allowance['estimated_pages'] == 6.0
    assert allowance['matched_source_pages'] == [12, 14, 25]
    assert "تجاوز الحد المسموح" in allowance['alert_message']


def test_duplicate_file_prevention():
    """منع استيراد نفس البحث مرتين بالاعتماد على الـ SHA-256 Hash."""
    import uuid
    uid = uuid.uuid4().hex[:6]
    title = f"بحث تجريبي لفحص التكرار {uid}"
    text = f"هذا نص مخصص لاختبار منع تكرار استيراد نفس المستند المرجعي مرتين في قاعدة الأبحاث رقم {uid}."

    # إضافة أولى
    res1 = import_reference_paper(title=title, author="مؤلف تجريبي", raw_text=text)
    assert res1['success'] is True

    # محاولة إضافة ثانية بنفس العنوان
    res2 = import_reference_paper(title=title, author="مؤلف تجريبي", raw_text=text)
    assert res2['success'] is False
    assert res2['is_duplicate'] is True
