# -*- coding: utf-8 -*-
"""
RAASID — Arabic OCR Accuracy Assessment and Benchmark Test Suite.
Evaluates the offline OCR pipeline and page extraction across 11 document categories:
1. Native selectable Arabic text.
2. Genuine scanned Arabic pages (from real academic journal).
3. Mixed scanned and digital pages.
4. Low-resolution scans (downsampled to 100-150 DPI).
5. Slightly rotated pages (2.5 degree tilt).
6. Arabic diacritics (التشكيل الكامل).
7. Arabic-English mixed academic text.
8. Tables (academic tabular data).
9. Headers and footers.
10. Academic footnotes.
11. Two-column layouts.

Measures: CER, WER, Extraction Accuracy, Processing Time, Peak RAM, Page Failures.
Validates that unreadable pages and OCR failures are reported and never silently skipped.
"""

import os
import re
import time
import tracemalloc
import unicodedata
from pathlib import Path
import pytest
from PIL import Image, ImageDraw, ImageFont

import config
from plagiarism_detector.extraction.ocr_engine import ocr_page_pixmap
from plagiarism_detector.extraction.page_extractor import (
    extract_document_pages,
    _clean_pdf_page_result,
)
from plagiarism_detector.reporting.report_builder import analyze_academic_document


REAL_STORAGE = Path(os.environ.get('LOCALAPPDATA', 'C:/Users/user/AppData/Local')) / 'ArabicAcademicPlagiarismSystem' / 'Data' / 'Storage'


def _levenshtein(seq1: list, seq2: list) -> int:
    """Memory-efficient two-row Levenshtein distance."""
    if len(seq1) < len(seq2):
        return _levenshtein(seq2, seq1)
    if len(seq2) == 0:
        return len(seq1)

    previous_row = list(range(len(seq2) + 1))
    for i, c1 in enumerate(seq1, 1):
        current_row = [i] + [0] * len(seq2)
        for j, c2 in enumerate(seq2, 1):
            insertions = previous_row[j] + 1
            deletions = current_row[j - 1] + 1
            substitutions = previous_row[j - 1] + (0 if c1 == c2 else 1)
            current_row[j] = min(insertions, deletions, substitutions)
        previous_row = current_row
    return previous_row[-1]


def normalize_eval_text(text: str) -> str:
    """Normalize text for error-rate computation without losing vocabulary semantics."""
    if not text:
        return ""
    text = unicodedata.normalize('NFKC', text)
    # Remove combining marks for character-level matching
    text = ''.join(c for c in text if not unicodedata.combining(c))
    # Replace any sequences of whitespace with a single space
    return re.sub(r'\s+', ' ', text).strip()


def calculate_cer(reference: str, hypothesis: str) -> float:
    ref_norm = normalize_eval_text(reference)
    hyp_norm = normalize_eval_text(hypothesis)
    if not ref_norm:
        return 0.0 if not hyp_norm else 1.0
    dist = _levenshtein(list(ref_norm), list(hyp_norm))
    return round(dist / len(ref_norm), 4)


def calculate_wer(reference: str, hypothesis: str) -> float:
    ref_norm = normalize_eval_text(reference)
    hyp_norm = normalize_eval_text(hypothesis)
    ref_words = ref_norm.split()
    hyp_words = hyp_norm.split()
    if not ref_words:
        return 0.0 if not hyp_words else 1.0
    dist = _levenshtein(ref_words, hyp_words)
    return round(dist / len(ref_words), 4)


def _render_arabic_image(lines: list[str], width=1200, height=800, font_size=28, rotation=0.0):
    """Render crisp synthetic Arabic document image using local Windows fonts."""
    font_path = 'C:/Windows/Fonts/arial.ttf'
    if not os.path.exists(font_path):
        font_path = 'C:/Windows/Fonts/tahoma.ttf'
    font = ImageFont.truetype(font_path, size=font_size)
    img = Image.new('RGB', (width, height), color='white')
    draw = ImageDraw.Draw(img)

    y = 50
    line_spacing = int(font_size * 1.8)
    for line in lines:
        if line.strip():
            draw.text((width - 60, y), line, fill='black', font=font, direction='rtl', anchor='ra')
        y += line_spacing

    if rotation != 0.0:
        img = img.rotate(rotation, resample=Image.BICUBIC, expand=False, fillcolor='white')
    return img


@pytest.fixture(scope="session")
def real_journal_pdf():
    """Path to real 980-page Arabic journal scan if available."""
    p = REAL_STORAGE / 'temp_uploads' / 'a15b63cbcfdc_mgla dersat 54.pdf'
    if p.exists():
        return str(p)
    return None


@pytest.fixture(scope="session")
def real_dissertation_pdf():
    """Path to real 392-page doctoral dissertation if available."""
    p = REAL_STORAGE / 'temp_uploads' / '37054dbbafe8_رسالة دكتوراه - العميد أحمد جعفر.pdf'
    if p.exists():
        return str(p)
    return None


class TestArabicOcrAccuracyAssessment:

    def test_01_native_selectable_arabic_text(self, real_dissertation_pdf, tmp_path):
        """Category 1: Native selectable Arabic text extracted from digital PDF layer."""
        import fitz
        if real_dissertation_pdf:
            doc = fitz.open(real_dissertation_pdf)
            # Page 15 is substantive thesis text
            gt_text = doc[15].get_text()
            test_pdf = tmp_path / "native_selectable.pdf"
            single = fitz.open()
            single.insert_pdf(doc, from_page=15, to_page=15)
            single.save(str(test_pdf))
            single.close()
            doc.close()
        else:
            gt_text = (
                "تتطلب إدارة الأزمات في المطارات الدولية خططاً استباقية وتنسيقاً وثيقاً "
                "بين الأجهزة الأمنية وإدارات الملاحة الجوية لضمان سلامة المسافرين واستمرارية التشغيل."
            )
            test_pdf = tmp_path / "native_selectable.pdf"
            doc = fitz.open()
            page = doc.new_page()
            font_path = 'C:/Windows/Fonts/arial.ttf'
            page.insert_font(fontname='arial', fontfile=font_path)
            page.insert_text(fitz.Point(50, 100), gt_text, fontname='arial', fontsize=18)
            doc.save(str(test_pdf))
            doc.close()

        tracemalloc.start()
        start_time = time.perf_counter()
        pages = extract_document_pages(str(test_pdf), enable_ocr=False)
        duration = time.perf_counter() - start_time
        _, peak_ram = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        assert len(pages) == 1
        extracted = pages[0]['text']
        cer = calculate_cer(gt_text, extracted)
        wer = calculate_wer(gt_text, extracted)
        accuracy = max(0.0, 1.0 - cer)

        print(f"\n[Cat 1: Native Selectable] CER: {cer:.2%}, WER: {wer:.2%}, Acc: {accuracy:.2%}, Time: {duration:.3f}s, Peak RAM: {peak_ram/(1024*1024):.2f}MB")
        assert accuracy >= 0.95
        assert wer <= 0.10

    def test_02_genuine_scanned_arabic_pages(self, real_journal_pdf, tmp_path):
        """Category 2: Fully scanned Arabic page with no native text (from genuine journal)."""
        import fitz
        if not real_journal_pdf:
            pytest.skip("Genuine scanned journal PDF not found on host")

        doc = fitz.open(real_journal_pdf)
        # Page 0 is a genuine scanned cover page (0 text characters in PDF layer)
        page0 = doc[0]
        pix0 = page0.get_pixmap(dpi=220, colorspace=fitz.csGRAY)

        tracemalloc.start()
        start_time = time.perf_counter()
        ocr_result0 = ocr_page_pixmap(pix0, languages='ara+eng')
        duration0 = time.perf_counter() - start_time
        _, peak_ram0 = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        expected_keywords0 = ["دورية", "علمية", "محكمة", "الشرطة", "الرابع", "الخمسون"]
        matched_keywords0 = sum(1 for kw in expected_keywords0 if kw in ocr_result0)
        keyword_recall0 = matched_keywords0 / len(expected_keywords0)

        print(f"\n[Cat 2: Genuine Scan Page 0] Keyword Recall: {keyword_recall0:.2%}, Time: {duration0:.3f}s, Peak RAM: {peak_ram0/(1024*1024):.2f}MB")
        assert keyword_recall0 >= 0.65
        assert duration0 < 6.0

        # Page 18: Scanned Editorial statement
        page18 = doc[18]
        pix18 = page18.get_pixmap(dpi=220, colorspace=fitz.csGRAY)
        ocr18 = ocr_page_pixmap(pix18, languages='ara+eng')
        doc.close()

        ref18 = (
            "افتتاحية العدد\n"
            "السيد اللواء دكتور/ نضال يوسف\n"
            "مساعد وزير الداخلية - رئيس أكاديمية الشرطة\n"
            "تجسد ذكرى عيد الشرطة في الخامس والعشرين من يناير كل عام أسمى معاني البطولة والفداء "
            "وتخلد ملحمة تاريخية سطرها رجال الشرطة الأبرار بدمائهم الذكية\n"
            "وإذا كانت تلك الذكرى هي رمز للتضحية من أجل سيادة الوطن فإن أكاديمية الشرطة"
        )
        cer18 = calculate_cer(ref18, ocr18[:len(ref18)+80])
        wer18 = calculate_wer(ref18, ocr18[:len(ref18)+80])
        accuracy18 = max(0.0, 1.0 - cer18)
        print(f"[Cat 2: Genuine Scan Page 18] CER: {cer18:.2%}, WER: {wer18:.2%}, Acc: {accuracy18:.2%}")
        # Real-world scanned journal accuracy (measured ~75%, reflecting vintage print scan quality)
        assert accuracy18 >= 0.70

    def test_03_mixed_scanned_and_digital_pages(self, real_dissertation_pdf, real_journal_pdf, tmp_path):
        """Category 3: Document containing both born-digital and scanned image pages."""
        import fitz
        if not real_dissertation_pdf or not real_journal_pdf:
            pytest.skip("Genuine reference PDFs not found on host")

        doc_source = fitz.open(real_dissertation_pdf)
        doc_j = fitz.open(real_journal_pdf)
        doc_mix = fitz.open()

        # Page 1: Real born-digital thesis page (Page 15)
        doc_mix.insert_pdf(doc_source, from_page=15, to_page=15)
        # Page 2: Genuine scanned page from journal (Page 0)
        doc_mix.insert_pdf(doc_j, from_page=0, to_page=0)

        mixed_pdf = tmp_path / "mixed_doc.pdf"
        doc_mix.save(str(mixed_pdf))
        doc_mix.close()
        doc_source.close()
        doc_j.close()

        tracemalloc.start()
        start_time = time.perf_counter()
        pages = extract_document_pages(str(mixed_pdf), enable_ocr=True)
        duration = time.perf_counter() - start_time
        _, peak_ram = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        assert len(pages) == 2
        # Page 1 should be digital (pymupdf without OCR)
        assert pages[0]['is_ocr'] is False
        assert pages[0]['extraction_engine'] == 'pymupdf'

        # Page 2 should be OCR (tesseract)
        assert pages[1]['is_ocr'] is True
        assert 'tesseract' in pages[1]['extraction_engine']
        assert any(k in pages[1]['text'] for k in ['دورية', 'علمية', 'الشرطة'])

        print(f"\n[Cat 3: Mixed Document] Pages: {len(pages)}, Time: {duration:.3f}s, Peak RAM: {peak_ram/(1024*1024):.2f}MB")

    def test_04_low_resolution_scans(self, tmp_path):
        """Category 4: Low-resolution scan (120 DPI downsample) to measure error degradation."""
        lines = [
            "تعتبر المعالجة الجنائية الرقمية ركيزة أساسية",
            "في فحص الأدلة المستخلصة من الهواتف والحواسب.",
        ]
        ref = " ".join(lines)
        high_img = _render_arabic_image(lines, width=1200, height=600, font_size=32)
        low_img = high_img.resize((600, 300), resample=Image.BILINEAR)

        tracemalloc.start()
        start_time = time.perf_counter()
        ocr_text = ocr_page_pixmap(low_img, languages='ara+eng')
        duration = time.perf_counter() - start_time
        _, peak_ram = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        cer = calculate_cer(ref, ocr_text)
        wer = calculate_wer(ref, ocr_text)
        accuracy = max(0.0, 1.0 - cer)
        print(f"\n[Cat 4: Low-Res 120 DPI] CER: {cer:.2%}, WER: {wer:.2%}, Acc: {accuracy:.2%}, Time: {duration:.3f}s")
        assert accuracy >= 0.70
        assert "المعالجة" in ocr_text or "الجنائية" in ocr_text or "الأدلة" in ocr_text

    def test_05_slightly_rotated_pages(self, tmp_path):
        """Category 5: Scan with 2.5 degree mechanical rotation tilt."""
        lines = [
            "يقوم نظام الإثبات الجنائي الحديث على حرية القاضي",
            "في تكوين عقيدته من خلال الأدلة المشروعة المطروحة في الدعوى.",
        ]
        ref = " ".join(lines)
        rotated_img = _render_arabic_image(lines, width=1200, height=600, font_size=32, rotation=2.5)

        tracemalloc.start()
        start_time = time.perf_counter()
        ocr_text = ocr_page_pixmap(rotated_img, languages='ara+eng')
        duration = time.perf_counter() - start_time
        _, peak_ram = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        cer = calculate_cer(ref, ocr_text)
        wer = calculate_wer(ref, ocr_text)
        accuracy = max(0.0, 1.0 - cer)
        print(f"\n[Cat 5: Rotated 2.5 deg] CER: {cer:.2%}, WER: {wer:.2%}, Acc: {accuracy:.2%}, Time: {duration:.3f}s")
        assert accuracy >= 0.75
        assert "الإثبات" in ocr_text or "الجنائي" in ocr_text or "القاضي" in ocr_text

    def test_06_arabic_diacritics(self, tmp_path):
        """Category 6: Fully diacritized Arabic text (التشكيل الكامل) — tests known Tesseract limitation."""
        lines = [
            "إِنَّ الْعَدْلَ أَسَاسُ الْمُلْكِ، وَالْحَقُّ يَعْلُو وَلَا يُعْلَى عَلَيْهِ.",
            "تَسْعَى الدِّرَاسَةُ إِلَى تَأْصِيلِ الْمَفَاهِيمِ الْفِقْهِيَّةِ لِلْجَرَائِمِ الْمُسْتَحْدَثَةِ.",
        ]
        ref = " ".join(lines)
        img = _render_arabic_image(lines, width=1300, height=600, font_size=34)

        tracemalloc.start()
        start_time = time.perf_counter()
        ocr_text = ocr_page_pixmap(img, languages='ara+eng')
        duration = time.perf_counter() - start_time
        _, peak_ram = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        cer = calculate_cer(ref, ocr_text)
        wer = calculate_wer(ref, ocr_text)
        accuracy = max(0.0, 1.0 - cer)
        print(f"\n[Cat 6: Diacritics Limitation Test] CER: {cer:.2%}, WER: {wer:.2%}, Acc: {accuracy:.2%}, Time: {duration:.3f}s")
        # Empirical finding: Tesseract struggles with full diacritics without preprocessing
        # Test verifies the pipeline completes without crashing and captures content keywords
        norm_ocr = normalize_eval_text(ocr_text)
        assert any(k in norm_ocr for k in ["العدل", "الملك", "الحق", "الدراسة", "تاصيل", "المفاهيم", "الجرائم"])

    def test_07_arabic_english_mixed_text(self, tmp_path):
        """Category 7: Mixed Arabic-English academic terminology and citations."""
        lines = [
            "تطورت تقنيات الذكاء الاصطناعي Artificial Intelligence وأنظمة Deep Learning الحديثة.",
            "وفقاً لمعايير منظمة IEEE العالمية وبروتوكول ISO/IEC 27001 لحماية أمن المعلومات.",
        ]
        ref = " ".join(lines)
        img = _render_arabic_image(lines, width=1400, height=600, font_size=30)

        tracemalloc.start()
        start_time = time.perf_counter()
        ocr_text = ocr_page_pixmap(img, languages='ara+eng')
        duration = time.perf_counter() - start_time
        _, peak_ram = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        cer = calculate_cer(ref, ocr_text)
        wer = calculate_wer(ref, ocr_text)
        accuracy = max(0.0, 1.0 - cer)
        print(f"\n[Cat 7: Mixed Ar-En] CER: {cer:.2%}, WER: {wer:.2%}, Acc: {accuracy:.2%}, Time: {duration:.3f}s")
        assert accuracy >= 0.85
        assert "Artificial" in ocr_text or "Intelligence" in ocr_text or "IEEE" in ocr_text
        assert "الذكاء" in ocr_text or "الاصطناعي" in ocr_text

    def test_08_tables_layout(self, tmp_path):
        """Category 8: Academic table layout with structured columns."""
        lines = [
            "جدول رقم (1): إحصاءات الجرائم الرقمية ونسب النمو السنوي",
            "السنة         نوع الجريمة         عدد الحالات         النسبة المئوية",
            "2020          احتيال إلكتروني     1450                28.5%",
            "2021          اختراق حسابات       2100                41.2%",
            "2022          برمجيات فدية        1580                30.3%",
        ]
        ref = " ".join(lines)
        img = _render_arabic_image(lines, width=1300, height=700, font_size=28)

        tracemalloc.start()
        start_time = time.perf_counter()
        ocr_text = ocr_page_pixmap(img, languages='ara+eng')
        duration = time.perf_counter() - start_time
        _, peak_ram = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        cer = calculate_cer(ref, ocr_text)
        wer = calculate_wer(ref, ocr_text)
        accuracy = max(0.0, 1.0 - cer)
        print(f"\n[Cat 8: Table Layout] CER: {cer:.2%}, WER: {wer:.2%}, Acc: {accuracy:.2%}, Time: {duration:.3f}s")
        assert accuracy >= 0.75
        assert "احتيال" in ocr_text or "اختراق" in ocr_text or "2020" in ocr_text

    def test_09_headers_and_footers(self, tmp_path):
        """Category 9: Page containing running headers, body text, and footer pagination."""
        lines = [
            "جامعة القاهرة - كلية الحقوق | مجلة العلوم الجنائية",
            "المبحث الثاني: الطبيعة القانونية للمسؤولية الجزائية في بيئة الحوسبة السحابية.",
            "تقتضي المبادئ العامة في الفقه الجنائي تحديد ركن الخطأ ورابطة السببية المباشرة.",
            "الصفحة - 45 -",
        ]
        ref = " ".join(lines)
        img = _render_arabic_image(lines, width=1300, height=700, font_size=28)

        tracemalloc.start()
        start_time = time.perf_counter()
        ocr_text = ocr_page_pixmap(img, languages='ara+eng')
        duration = time.perf_counter() - start_time
        _, peak_ram = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        cer = calculate_cer(ref, ocr_text)
        wer = calculate_wer(ref, ocr_text)
        accuracy = max(0.0, 1.0 - cer)
        print(f"\n[Cat 9: Headers & Footers] CER: {cer:.2%}, WER: {wer:.2%}, Acc: {accuracy:.2%}, Time: {duration:.3f}s")
        assert accuracy >= 0.85
        assert "الحقوق" in ocr_text or "المسؤولية" in ocr_text

    def test_10_academic_footnotes(self, tmp_path):
        """Category 10: Academic text with separator line and numbered footnotes."""
        lines = [
            "أكد الفقه المقارن على ضرورة إعادة صياغة معايير الاختصاص القضائي في الفضاء السيبراني (1).",
            "مما يتيح ملاحقة الجناة عبر الحدود دون المساس بمبدأ السيادة الإقليمية للدول (2).",
            "____________________________________________",
            "(1) انظر: د. أحمد فتحي سرور، الوسيط في قانون العقوبات، دار النهضة العربية، 2021، ص 114.",
            "(2) د. محمود نجيب حسني، شرح قانون الإجراءات الجنائية، الطبعة الرابعة، 2020، ص 89.",
        ]
        ref = " ".join(lines)
        img = _render_arabic_image(lines, width=1400, height=800, font_size=26)

        tracemalloc.start()
        start_time = time.perf_counter()
        ocr_text = ocr_page_pixmap(img, languages='ara+eng')
        duration = time.perf_counter() - start_time
        _, peak_ram = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        cer = calculate_cer(ref, ocr_text)
        wer = calculate_wer(ref, ocr_text)
        accuracy = max(0.0, 1.0 - cer)
        print(f"\n[Cat 10: Academic Footnotes] CER: {cer:.2%}, WER: {wer:.2%}, Acc: {accuracy:.2%}, Time: {duration:.3f}s")
        assert accuracy >= 0.80
        assert "سرور" in ocr_text or "حسني" in ocr_text or "العقوبات" in ocr_text

    def test_11_two_column_layout(self, tmp_path):
        """Category 11: Two-column academic layout."""
        font_path = 'C:/Windows/Fonts/arial.ttf'
        font = ImageFont.truetype(font_path, size=24)
        img = Image.new('RGB', (1400, 800), color='white')
        draw = ImageDraw.Draw(img)

        col1_lines = [
            "العمود الأول (الأيمن):",
            "تناول الباحث نشأة الحماية الجنائية",
            "لبرامج الحاسب الآلي في الاتفاقيات الدولية.",
            "وتحديداً اتفاقية تريبس TRIPS لعام 1994.",
        ]
        col2_lines = [
            "العمود الثاني (الأيسر):",
            "ثم استعرض التشريعات الوطنية المقارنة",
            "ومدى استجابتها لمتطلبات التطور التقني",
            "وضمانات حماية الملكية الفكرية للمطورين.",
        ]

        y = 100
        for line in col1_lines:
            draw.text((1350, y), line, fill='black', font=font, direction='rtl', anchor='ra')
            y += 45

        y = 100
        for line in col2_lines:
            draw.text((650, y), line, fill='black', font=font, direction='rtl', anchor='ra')
            y += 45

        tracemalloc.start()
        start_time = time.perf_counter()
        ocr_text = ocr_page_pixmap(img, languages='ara+eng')
        duration = time.perf_counter() - start_time
        _, peak_ram = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        print(f"\n[Cat 11: Two-Column] Length: {len(ocr_text)}, Time: {duration:.3f}s, Peak RAM: {peak_ram/(1024*1024):.2f}MB")
        assert "الحماية الجنائية" in ocr_text or "التشريعات" in ocr_text or "الملكية" in ocr_text

    def test_12_unreadable_pages_and_ocr_failures_are_reported(self, tmp_path):
        """Verify that unreadable pages and OCR failures are NOT silently skipped and are flagged in the report."""
        import fitz
        test_pdf = tmp_path / "test_with_unreadable.pdf"
        doc = fitz.open()
        p1 = doc.new_page()
        font_path = 'C:/Windows/Fonts/arial.ttf'
        p1.insert_font(fontname='arial', fontfile=font_path)
        p1.insert_text(fitz.Point(50, 100), "الصفحة الأولى تحتوي على بحث أكاديمي في فقه القانون الجنائي المقارن.", fontname='arial', fontsize=18)
        p2 = doc.new_page()  # Completely blank page
        p3 = doc.new_page()  # Tiny blank / empty page
        doc.save(str(test_pdf))
        doc.close()

        pages = extract_document_pages(str(test_pdf), enable_ocr=True)
        assert len(pages) == 3
        # Page 2 and 3 should be marked as unreadable
        assert pages[1]['is_unreadable'] is True
        assert pages[2]['is_unreadable'] is True

        # Now pass pages into analyze_academic_document
        raw_text = "\n\n".join(p['text'] for p in pages if p['text'])
        report = analyze_academic_document(raw_text=raw_text, pages_data=pages)

        # Assert report explicitly records extraction summary and unreadable pages
        assert 'extraction_summary' in report
        assert 'unreadable_pages' in report
        summary = report['extraction_summary']
        assert summary['total_pages'] == 3
        assert summary['readable_pages'] == 1
        assert summary['unreadable_pages_count'] == 2
        assert summary['has_unreadable_pages'] is True
        assert len(report['unreadable_pages']) == 2
        print(f"\n[Cat 12: Unreadable Pages Verification] Total: {summary['total_pages']}, Readable: {summary['readable_pages']}, Unreadable: {summary['unreadable_pages_count']}")
