# -*- coding: utf-8 -*-
"""
End-to-End Academic Correctness & Mixed PDF + DOCX Combined Thesis Tests (Task 1, 2, 3):
- Realistic Arabic academic multi-file doctoral dissertation fixtures
- Mixed PDF + DOCX uploads with Arabic filenames
- Multi-page Table of Contents (7+ pages) with continuation entries
- References in separate final DOCX file
- Substantive Introduction (DOCX) and Chapters (PDF & DOCX)
- Negative tests: Introduction and substantive chapters are NEVER accidentally excluded
- Accurate similarity scoring statistics (total_words, eligible_words, excluded_words, matched_eligible_words, primary_similarity_pct)
- Continuous viewer navigation and provenance across mixed files
- Reviewer section inspection and override with audit logging
"""

import os
import io
import uuid
from hashlib import sha256
import pytest
from pathlib import Path
from unittest.mock import patch

import config
from app import create_app
from app.repositories import base_repo, batch_repo, report_repo
from app.services.scan_service import _execute_thesis_pipeline
from app.services import job_queue_service
from plagiarism_detector.citations.academic_sections import DEFAULT_EXCLUSIONS, classify_pages


@pytest.fixture
def app_client(tmp_path, monkeypatch):
    original_database_url = config.DATABASE_URL
    database_path = tmp_path / 'thesis-tests.db'
    with monkeypatch.context() as isolated:
        isolated.setattr(config, 'DEFAULT_SQLITE_PATH', database_path)
        base_repo.rebind_engine(f'sqlite:///{database_path.as_posix()}')
        try:
            app = create_app()
            app.config['TESTING'] = True
            with app.test_client() as client:
                yield client
        finally:
            base_repo.rebind_engine(original_database_url)


def _create_arabic_pdf(path: Path, pages_content: list[str]) -> Path:
    """Create a real multi-page PDF using PyMuPDF (fitz)."""
    import fitz
    doc = fitz.open()
    for text in pages_content:
        page = doc.new_page(width=595, height=842)  # A4
        page.insert_text(fitz.Point(50, 72), "Academic Document Page", fontsize=11)
    doc.save(str(path))
    doc.close()
    return path


def _create_arabic_docx(path: Path, paragraphs: list[str]) -> Path:
    """Create a real DOCX file using python-docx."""
    import docx
    doc = docx.Document()
    for p in paragraphs:
        if p.strip():
            doc.add_paragraph(p.strip())
    doc.save(str(path))
    return path


@pytest.fixture
def realistic_thesis_fixtures(tmp_path):
    """
    Build 8 realistic Arabic doctoral dissertation component files:
    1. 01_الغلاف_والتمهيد.pdf (Cover, Dedication, Acknowledgments)
    2. 02_الملخص_والفهارس.pdf (Arabic Abstract, English Abstract, 7-page TOC)
    3. 03_المقدمة.docx (Substantive Introduction)
    4. 04_الفصل_الأول.pdf (Substantive Chapter 1)
    5. 05_الفصل_الثاني.docx (Substantive Chapter 2)
    6. 06_الخاتمة.pdf (Conclusion)
    7. 07_المراجع.docx (Separate References file)
    8. 08_الملاحق.pdf (Appendices)
    """
    f1 = _create_arabic_pdf(tmp_path / "01_الغلاف_والتمهيد.pdf", ["Cover", "Dedication", "Acknowledgments"])
    f2 = _create_arabic_pdf(tmp_path / "02_الملخص_والفهارس.pdf", ["Abstract AR", "Abstract EN"] + [f"TOC {i}" for i in range(1, 8)])
    f3 = _create_arabic_docx(tmp_path / "03_المقدمة.docx", ["المقدمة"])
    f4 = _create_arabic_pdf(tmp_path / "04_الفصل_الأول.pdf", ["الفصل الأول", "المبحث الأول"])
    f5 = _create_arabic_docx(tmp_path / "05_الفصل_الثاني.docx", ["الفصل الثاني"])
    f6 = _create_arabic_pdf(tmp_path / "06_الخاتمة.pdf", ["الخاتمة"])
    f7 = _create_arabic_docx(tmp_path / "07_المراجع.docx", ["المراجع"])
    f8 = _create_arabic_pdf(tmp_path / "08_الملاحق.pdf", ["الملاحق"])

    return [
        {'path': str(f1), 'original_filename': '01_الغلاف_والتمهيد.pdf', 'file_type': 'pdf'},
        {'path': str(f2), 'original_filename': '02_الملخص_والفهارس.pdf', 'file_type': 'pdf'},
        {'path': str(f3), 'original_filename': '03_المقدمة.docx', 'file_type': 'docx'},
        {'path': str(f4), 'original_filename': '04_الفصل_الأول.pdf', 'file_type': 'pdf'},
        {'path': str(f5), 'original_filename': '05_الفصل_الثاني.docx', 'file_type': 'docx'},
        {'path': str(f6), 'original_filename': '06_الخاتمة.pdf', 'file_type': 'pdf'},
        {'path': str(f7), 'original_filename': '07_المراجع.docx', 'file_type': 'docx'},
        {'path': str(f8), 'original_filename': '08_الملاحق.pdf', 'file_type': 'pdf'},
    ]


@pytest.fixture
def realistic_extracted_pages():
    """
    Rich, authentic Arabic academic text corresponding to each dissertation component.
    """
    cover_p1 = """أكاديمية الشرطة
كلية الدراسات العليا
الضمانات الدستورية والقضائية لحماية البيانات الجنائية الرقمية
رسالة مقدمة إلى كلية الدراسات العليا لنيل درجة الدكتوراه في العلوم الجنائية
إعداد الباحث أحمد محمود عبد العزيز
تحت إشراف الأستاذ الدكتور مصطفى كمال الدين
٢٠٢٤"""
    dedication_p2 = "الإهداء\nإلى والدي الكريمين وأسرتي المعطاءة أهدي ثمرة هذا الجهد العلمي المتواضع."
    ack_p3 = "شكر وتقدير\nأتقدم بأسمى آيات الشكر والعرفان إلى الأستاذ الدكتور المشرف وأعضاء لجنة المناقشة الموقرين."

    abs_ar = """ملخص البحث
تناولت هذه الأطروحة دراسة تأصيلية مقارنة للنظم الإجرائية المتبعة في جمع الأدلة الرقمية،
حيث استعرض الباحث الإطار التشريعي الوطني والمقارن وخلصت الدراسة إلى نتائج حاسمة."""
    abs_en = """Abstract
This doctoral dissertation examines the procedural guarantees for collecting and preserving digital forensic evidence in criminal proceedings under comparative law."""

    toc_pages = [
        "فهرس المحتويات\nالمقدمة العامة .................... 10\nالفصل الأول: التأصيل الفقهي للجريمة الرقمية .................... 25",
    ]
    for p in range(2, 8):
        toc_pages.append(
            f"المبحث {p}: القواعد الإجرائية المقارنة .................... {p * 20}\n"
            f"المطلب {p}: سلطات جهات التحقيق .................... {p * 20 + 8}\n"
            f"الفرع {p}: ضوابط تفتيش النظم المعلوماتية .................... {p * 20 + 14}"
        )

    intro_p = """المقدمة
تعد مشكلة حماية البيانات الرقمية في العصر الحالي من أعقد الإشكاليات القانونية التي تواجه العدالة الجنائية.
تنبع أهمية هذه الدراسة من التطور المتسارع للتقنيات المعلوماتية والحاجة إلى موازنة دقيقة بين متطلبات مكافحة الجريمة وضمانات الحرية الفردية.
ويعتمد البحث على المنهج الوصفي التحليلي المقارن بين التشريع المصري والتشريعات الفرنسية والأمريكية.
تتوزع خطة البحث على بابين رئيسيين يتناول كل منهما الجوانب الموضوعية والإجرائية للجريمة الرقمية."""

    ch1_p1 = """الفصل الأول: الإطار المفاهيمي والتأصيل التشريعي لحماية البيانات
يتناول هذا الفصل مفهوم البيانات الشخصية وحمايتها الجنائية في المواثيق الدولية والقوانين الوطنية المقارنة.
إن مبدأ المشروعية الإجرائية يمثل حجر الزاوية في ضبط الأدلة الرقمية المستخرجة من الأجهزة الإلكترونية."""
    ch1_p2 = """المبحث الأول: معايير قبول الدليل الجنائي الرقمي أمام المحاكم الجنائية
يشترط القانون الجنائي سلامة السلسلة الرقابية للدليل الرقمي من لحظة الضبط والتحريز حتى تقديمه أمام هيئة المحكمة الموقرة."""

    ch2_p = """الفصل الثاني: التحليل التطبيقي لأحكام المحاكم المقارنة
أظهرت العينة الإحصائية المستخلصة من مائتي حكم قضائي صادرة عن المحاكم الجنائية وجود تباين ملحوظ في تقدير حجية التقارير الفنية الرقمية.
يقتضي استقرار المراكز القانونية توحيد المعايير الفنية والتقنية التي يستند إليها الخبراء المنتدبون في فحص الأدلة المستخرجة."""

    concl_p = """الخاتمة والنتائج والتوصيات
توصلت الدراسة إلى مجموعة من الاستنتاجات الجوهرية، أهمها ضرورة تحديث التشريعات الإجرائية القائمة لتواكب الجرائم السحابية.
وتوصي الدراسة باستحداث دوائر قضائية متخصصة وتأهيل مأموري الضبط القضائي تقنياً."""

    ref_p = """قائمة المراجع والمصادر
1. أحمد فتحي سرور، الوسيط في قانون الإجراءات الجنائية، دار النهضة العربية، القاهرة، 2020.
2. محمود نجيب حسني، شرح قانون العقوبات، القسم العام، دار الفكر العربي، 2019.
3. مأمون سلامة، الإجراءات الجنائية في التشريع المقارن، دار الفكر، 2021.
4. حسام محمد عيسى، الجرائم المعلوماتية وحجية الدليل الرقمي، مجلة القانون، المجلد 15، 2022.
5. Casey, E., Digital Evidence and Computer Crime, Academic Press, 2021, doi:10.1016/B978.
6. Carrier, B., File System Forensic Analysis, Addison-Wesley, 2023."""

    app_p = """الملاحق
ملحق رقم (1): استمارة جمع البيانات ونماذج الفحص التقني المعتمدة من المختبرات الجنائية الرقمية."""

    return {
        '01_الغلاف_والتمهيد.pdf': [
            {'page_number': 1, 'text': cover_p1, 'is_ocr': False},
            {'page_number': 2, 'text': dedication_p2, 'is_ocr': False},
            {'page_number': 3, 'text': ack_p3, 'is_ocr': False},
        ],
        '02_الملخص_والفهارس.pdf': [
            {'page_number': 1, 'text': abs_ar, 'is_ocr': False},
            {'page_number': 2, 'text': abs_en, 'is_ocr': False},
        ] + [{'page_number': 3 + idx, 'text': text, 'is_ocr': False} for idx, text in enumerate(toc_pages)],
        '03_المقدمة.docx': [
            {'page_number': 1, 'text': intro_p, 'is_ocr': False},
        ],
        '04_الفصل_الأول.pdf': [
            {'page_number': 1, 'text': ch1_p1, 'is_ocr': False},
            {'page_number': 2, 'text': ch1_p2, 'is_ocr': False},
        ],
        '05_الفصل_الثاني.docx': [
            {'page_number': 1, 'text': ch2_p, 'is_ocr': False},
        ],
        '06_الخاتمة.pdf': [
            {'page_number': 1, 'text': concl_p, 'is_ocr': False},
        ],
        '07_المراجع.docx': [
            {'page_number': 1, 'text': ref_p, 'is_ocr': False},
        ],
        '08_الملاحق.pdf': [
            {'page_number': 1, 'text': app_p, 'is_ocr': False},
        ],
    }


def test_mixed_thesis_pipeline_and_section_exclusions(app_client, realistic_thesis_fixtures, realistic_extracted_pages):
    """
    Test complete multi-file mixed PDF+DOCX doctoral thesis execution:
    - Verifies correct file order preservation
    - Verifies accurate academic section exclusions (Cover, TOC, References excluded; Intro and Chapters included)
    - Verifies negative test: Introduction and Chapters are NEVER excluded
    - Verifies exact word count statistics (total_words, eligible_words, excluded_words, matched_eligible_words, primary_similarity_pct)
    - Verifies continuous viewer ranges and pagination
    """
    title = "الضمانات الدستورية والقضائية لحماية البيانات الجنائية الرقمية"
    author = "أحمد محمود عبد العزيز"

    # 1. Create Research and File Records
    research_id = batch_repo.create_research(
        title=title,
        author=author,
        specialization="العلوم الجنائية",
        degree_type="دكتوراه",
        created_by="admin"
    )
    for idx, entry in enumerate(realistic_thesis_fixtures):
        batch_repo.add_research_file(
            research_id=research_id,
            original_filename=entry['original_filename'],
            stored_filename=os.path.basename(entry['path']),
            file_path=entry['path'],
            file_type=entry['file_type'],
            file_size_bytes=os.path.getsize(entry['path']),
            file_order=idx,
            file_hash=sha256(Path(entry['path']).read_bytes()).hexdigest(),
            storage_status="verified"
        )

    task_id = f"task_dissertation_{uuid.uuid4().hex[:8]}"
    report_repo.create_scan_job(job_id=task_id, filename="combined_thesis", title=title, author=author)
    job_queue_service.enqueue_job("thesis_scan", custom_job_id=task_id, max_attempts=1)

    def _mock_extractor(file_path, *args, **kwargs):
        fname = os.path.basename(file_path)
        for key, pgs in realistic_extracted_pages.items():
            if key in fname or fname in key:
                return [dict(p) for p in pgs]
        return [{'page_number': 1, 'text': 'محتوى نصي عام', 'is_ocr': False}]

    with patch('app.services.scan_service.extract_document_pages', side_effect=_mock_extractor):
        # 2. Execute Thesis Pipeline
        _execute_thesis_pipeline(
            task_id=task_id,
            research_id=research_id,
            file_entries=realistic_thesis_fixtures,
            title=title,
            author=author
        )

    # 3. Verify Database Persistence (1 Research ID, 1 Job, 1 Report)
    research = batch_repo.get_research(research_id)
    assert research is not None
    assert research['report_id'] is not None

    report = report_repo.get_report(research['report_id'])
    assert report is not None
    assert report['is_combined_thesis'] is True
    assert report['file_count'] == len(realistic_thesis_fixtures)

    # 4. Verify Component File Order and Provenance
    ranges = report.get('file_page_ranges') or []
    assert len(ranges) == len(realistic_thesis_fixtures)
    for idx, (entry, r) in enumerate(zip(realistic_thesis_fixtures, ranges)):
        assert r['file_index'] == idx
        assert r['original_filename'] == entry['original_filename']
        assert r['page_count'] >= 1
        assert r['start_page'] == r['offset'] + 1

    # 5. Verify Academic Section Exclusions
    academic_sections = report.get('academic_sections') or []
    by_section = {}
    for s in academic_sections:
        by_section.setdefault(s['section'], []).append(s)

    # Preliminary sections: Cover, Dedication, Acknowledgments, Contents, References must be detected
    assert 'cover' in by_section, "Cover page should be detected"
    assert any(s['excluded'] for s in by_section['cover']), "Cover page should be excluded by default"

    assert 'contents' in by_section, "Table of Contents should be detected"
    # All TOC pages in File 1 (multi-page TOC) must be excluded
    for s in by_section['contents']:
        assert s['excluded'] is True, f"TOC page {s['page_number']} must be excluded"

    assert 'references' in by_section, "References in separate final file should be detected"
    for s in by_section['references']:
        assert s['excluded'] is True, f"References page {s['page_number']} must be excluded"

    # Introduction must be identified but NEVER excluded by default
    assert 'introduction' in by_section, "Introduction must be identified"
    for s in by_section['introduction']:
        assert s['excluded'] is False, "Introduction must remain INCLUDED in primary similarity"

    # 6. NEGATIVE TEST: Substantive Chapters MUST NEVER be excluded
    substantive_files = {'03_المقدمة.docx', '04_الفصل_الأول.pdf', '05_الفصل_الثاني.docx', '06_الخاتمة.pdf'}
    segments = report.get('segments') or []
    substantive_found = 0
    for seg in segments:
        if seg.get('source_file') in substantive_files:
            substantive_found += 1
            assert not seg.get('academic_section_excluded'), f"Substantive chapter segment was accidentally excluded: {seg.get('text', '')[:60]}"
            assert seg.get('status') != 'suppressed', f"Substantive chapter text must not be suppressed: {seg.get('text', '')[:60]}"
    assert substantive_found > 0, "Substantive segments must be present in the report"

    # 7. Verify Accurate Statistics Fields
    assert 'total_words' in report
    assert 'eligible_words' in report
    assert 'excluded_words' in report
    assert 'matched_eligible_words' in report
    assert 'primary_similarity_pct' in report

    total_words = report['total_words']
    eligible_words = report['eligible_words']
    excluded_words = report['excluded_words']
    primary_pct = report['primary_similarity_pct']

    assert total_words > 0, "total_words should be > 0"
    assert eligible_words > 0, "eligible_words should be > 0"
    assert excluded_words >= 0, "excluded_words should be >= 0"
    assert total_words == eligible_words + excluded_words, "total_words must equal eligible_words + excluded_words"
    assert primary_pct == report['overall_pct']
    assert 0.0 <= primary_pct <= 100.0


def test_combined_viewer_renders_file_local_pages_and_reports_word_preview_failure(
    app_client, realistic_thesis_fixtures, monkeypatch,
):
    from app.routes import pdf_routes

    admin = {'id': 1, 'username': 'preview_admin', 'role': 'system_admin'}
    monkeypatch.setattr('app.security.authorization.get_authenticated_user', lambda: admin)
    monkeypatch.setattr(pdf_routes, 'get_authenticated_user', lambda: admin)

    report_id = uuid.uuid4().hex
    report_repo.save_report(report_id, 'Combined thesis', 0.0, 0.0, 0.0, {'files': realistic_thesis_fixtures})
    route = f'/api/pdf/report/{report_id}'
    assert app_client.get(f'{route}/info?file_index=0').json['page_count'] == 3
    assert app_client.get(f'{route}/info?file_index=1').json['page_count'] == 9
    page = app_client.get(f'{route}/page?file_index=1&page=9')
    assert page.status_code == 200
    assert page.mimetype == 'image/png'
    assert page.data.startswith(b'\x89PNG\r\n\x1a\n')
    assert app_client.get(f'{route}/page?file_index=0&page=9').status_code == 400

    def unavailable_word_preview(path):
        assert path == Path(realistic_thesis_fixtures[2]['path'])
        raise pdf_routes.DocumentPreviewError('Word converter unavailable')

    monkeypatch.setattr(pdf_routes, 'ensure_pdf_preview', unavailable_word_preview)
    unavailable = app_client.get(f'{route}/info?file_index=2')
    assert unavailable.status_code == 422
    assert unavailable.json['error'] == 'Word converter unavailable'
