# -*- coding: utf-8 -*-
"""Unit tests for academic paragraph reconstruction, line merging, and artifact filtering."""

import pytest
from plagiarism_detector.ai_detection.paragraphs import (
    reconstruct_academic_paragraphs,
    is_academic_heading,
    is_page_number_or_artifact,
)

def test_is_page_number_or_artifact():
    assert is_page_number_or_artifact("12")[0] is True
    assert is_page_number_or_artifact("(5)")[0] is True
    assert is_page_number_or_artifact("- 42 -")[0] is True
    assert is_page_number_or_artifact("— ORED")[0] is True
    assert is_page_number_or_artifact("@@@@")[0] is True
    assert is_page_number_or_artifact("< <")[0] is True
    assert is_page_number_or_artifact("")[0] is True
    assert is_page_number_or_artifact("هذا نص طبيعي ليس رقماً")[0] is False

def test_is_academic_heading():
    assert is_academic_heading("الفصل الأول: الإطار المفاهيمي للدراسة") is True
    assert is_academic_heading("المبحث الثاني:") is True
    assert is_academic_heading("المقدمة:") is True
    assert is_academic_heading("خطة البحث:") is True
    assert is_academic_heading("جدول 1: توزيع عينة الدراسة") is True
    # Long academic body text starting with words should not be flagged as heading
    assert is_academic_heading("إن هذا الفصل يهدف إلى دراسة وتحليل الآثار المترتبة على السياسات النقدية والمالية في الاقتصاد العربي المعاصر.") is False

def test_reconstruct_broken_lines_within_same_page():
    raw_spans = [
        {
            'text': 'تعتبر المسؤولية المدنية من أهم النظم القانونية التي تحمي حقوق الأفراد',
            'page_index': 0, 'page_number': 1, 'start_offset': 0, 'end_offset': 67,
            'document_start_offset': 0, 'document_end_offset': 67
        },
        {
            'text': 'في المجتمع المعاصر وتهدف إلى جبر الضرر الناتج عن الفعل الضار.',
            'page_index': 0, 'page_number': 1, 'start_offset': 68, 'end_offset': 127,
            'document_start_offset': 68, 'document_end_offset': 127
        }
    ]
    reconstructed = reconstruct_academic_paragraphs(raw_spans, min_words=15)
    # Since the first line does not end with terminal punctuation, they should be merged!
    assert len(reconstructed) == 1
    p = reconstructed[0]
    assert p['category'] == 'BODY_PARAGRAPH'
    assert p['is_eligible'] is True
    assert 'المجتمع المعاصر' in p['text']
    assert p['word_count'] >= 15
    assert p['end_offset'] == 127
    assert p['document_end_offset'] == 127

def test_no_merge_across_different_pages():
    raw_spans = [
        {
            'text': 'هذا نص ينتهي في أسفل الصفحة الأولى بدون نقطة',
            'page_index': 0, 'page_number': 1, 'start_offset': 0, 'end_offset': 45,
            'document_start_offset': 0, 'document_end_offset': 45
        },
        {
            'text': 'وهذا نص يبدأ في أعلى الصفحة الثانية المستقلة.',
            'page_index': 1, 'page_number': 2, 'start_offset': 0, 'end_offset': 45,
            'document_start_offset': 47, 'document_end_offset': 92
        }
    ]
    reconstructed = reconstruct_academic_paragraphs(raw_spans, min_words=5)
    # Must NOT merge across different page indices!
    assert len(reconstructed) == 2
    assert reconstructed[0]['page_number'] == 1
    assert reconstructed[1]['page_number'] == 2

def test_heading_and_page_number_segregation():
    raw_spans = [
        {
            'text': 'الفصل الأول: مدخل تمهيدي',
            'page_index': 0, 'page_number': 1, 'start_offset': 0, 'end_offset': 24,
            'document_start_offset': 0, 'document_end_offset': 24
        },
        {
            'text': '25',
            'page_index': 0, 'page_number': 1, 'start_offset': 25, 'end_offset': 27,
            'document_start_offset': 25, 'document_end_offset': 27
        },
        {
            'text': 'شهدت الساحة الاقتصادية تحولات جذرية في العقود الأخيرة فرضت على المشرع إعادة النظر في القواعد الحاكمة للمسؤولية العقدية.',
            'page_index': 0, 'page_number': 1, 'start_offset': 28, 'end_offset': 148,
            'document_start_offset': 28, 'document_end_offset': 148
        }
    ]
    reconstructed = reconstruct_academic_paragraphs(raw_spans, min_words=10)
    assert len(reconstructed) == 3
    assert reconstructed[0]['category'] == 'HEADING'
    assert reconstructed[0]['is_eligible'] is False
    assert reconstructed[1]['category'] == 'PAGE_NUMBER'
    assert reconstructed[1]['is_eligible'] is False
    assert reconstructed[2]['category'] == 'BODY_PARAGRAPH'
    assert reconstructed[2]['is_eligible'] is True

def test_short_body_paragraph_marked_insufficient_length():
    raw_spans = [
        {
            'text': 'نص قصير جداً.',
            'page_index': 0, 'page_number': 1, 'start_offset': 0, 'end_offset': 13,
            'document_start_offset': 0, 'document_end_offset': 13
        }
    ]
    reconstructed = reconstruct_academic_paragraphs(raw_spans, min_words=15)
    assert len(reconstructed) == 1
    assert reconstructed[0]['category'] == 'BODY_PARAGRAPH'
    assert reconstructed[0]['is_eligible'] is False
    assert reconstructed[0]['exclusion_reason'] == 'insufficient_length'
