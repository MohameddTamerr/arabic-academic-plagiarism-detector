from plagiarism_detector.citations.academic_sections import DEFAULT_EXCLUSIONS, classify_pages

COVER = """أكاديمية الشرطة
كلية الدراسات العليا
الحماية الجنائية للبيانات الشخصية
رسالة مقدمة إلى كلية الدراسات العليا بأكاديمية الشرطة
لنيل درجة الدكتوراه
إعداد الباحث أحمد محمود
إشراف الأستاذ الدكتور محمد حسن
٢٠٢٤"""
BODY = """المقدمة
تدرس هذه المقدمة أثر تنظيم أكاديمية الشرطة في إجراءات البحث الجنائي وتعرض معايير المقارنة القانونية بين الأحكام القضائية وتناقش حدود الاستدلال بالتقارير الإدارية وطرق تقييم الأدلة الميدانية بالتفصيل.
تتضمن الدراسة كذلك مقارنة موضوعية ومفصلة بين طريقتين للقياس استنادا إلى عينة من أحكام القضاء الجنائي المنشورة."""


def test_ordered_academic_sections_preserve_substantive_introduction():
    texts = [COVER, 'الإهداء\nإلى أسرتي الكريمة', 'الشكر والتقدير\nأتقدم بالشكر إلى أسرتي',
             'فهرس المحتويات\nالمقدمة ........ 6\nالفصل الأول 24\nالخاتمة والتوصيات 70', BODY,
             'المراجع\nعلي محمود، دراسات قانونية، دار الفكر، 2022.',
             'الفصل الثاني\n' + BODY]
    sections = classify_pages([{'page_number': i, 'text': text, 'is_ocr': i == 1}
                               for i, text in enumerate(texts, 1)], DEFAULT_EXCLUSIONS)
    assert {number for (_, number), section in sections.items() if section['excluded']} == {1, 2, 3, 4, 6}
    assert sections[None, 5]['section'] == 'introduction'
    assert (None, 7) not in sections


def test_uncertain_cover_and_disabled_override_keep_text_eligible():
    sections = classify_pages([{'page_number': 1, 'text': COVER + '\n' + BODY}], DEFAULT_EXCLUSIONS)
    assert sections[None, 1]['needs_confirmation']
    assert not sections[None, 1]['excluded']
    sections = classify_pages([{'page_number': 1, 'text': COVER}], {**DEFAULT_EXCLUSIONS, 'cover': False})
    assert not sections[None, 1]['excluded']
    assert not sections[None, 1]['needs_confirmation']


def test_academic_body_without_cover_and_multiple_part_page_numbers():
    assert not any(s['excluded'] for s in
                   classify_pages([{'page_number': 1, 'text': BODY}], DEFAULT_EXCLUSIONS).values())
    sections = classify_pages([{'page_number': 1, 'file_index': 0, 'text': BODY},
                               {'page_number': 1, 'file_index': 1, 'text': COVER}], DEFAULT_EXCLUSIONS)
    assert not sections[0, 1]['excluded']
    assert sections[1, 1]['excluded']


def test_multi_page_toc_extending_beyond_five_pages():
    pages = []
    # 8 pages of Table of Contents
    pages.append({
        'page_number': 1,
        'text': 'فهرس المحتويات\nالمقدمة .................... 5\nالفصل الأول: المفاهيم الأساسية .................... 15\nالمبحث الأول: مفهوم التحليل الجنائي .................... 22'
    })
    for p in range(2, 9):
        pages.append({
            'page_number': p,
            'text': f'المطلب {p}: الإجراءات التنظيمية المقارنة .................... {p * 15}\nالمطلب الفرعي {p}: معايير التقييم القضائي .................... {p * 15 + 8}'
        })
    # Page 9: Introduction
    pages.append({'page_number': 9, 'text': BODY})
    # Page 10: Chapter 1
    pages.append({'page_number': 10, 'text': 'الفصل الأول\n' + BODY})

    sections = classify_pages(pages, DEFAULT_EXCLUSIONS)

    # All 8 TOC pages must be classified as contents and excluded
    for p in range(1, 9):
        assert sections[None, p]['section'] == 'contents', f'Page {p} should be contents'
        assert sections[None, p]['excluded'] is True, f'Page {p} TOC should be excluded'

    # Introduction is preserved and not excluded
    assert sections[None, 9]['section'] == 'introduction'
    assert sections[None, 9]['excluded'] is False

    # Chapter 1 is NOT excluded
    assert (None, 10) not in sections or not sections[None, 10]['excluded']


def test_references_in_separate_final_file_multi_page():
    pages = [
        {'page_number': 1, 'file_index': 0, 'source_file': 'Chapter1.pdf', 'text': 'الفصل الأول\n' + BODY},
        {'page_number': 2, 'file_index': 0, 'source_file': 'Chapter1.pdf', 'text': BODY},
        {'page_number': 1, 'file_index': 1, 'source_file': 'References.docx',
         'text': 'قائمة المراجع والمصادر\n1. أحمد زكي، القانون الجنائي، دار الفكر، القاهرة، 2020.\n2. محمد علي، أصول المحاكمات، دار الشروق، 2019.'},
        {'page_number': 2, 'file_index': 1, 'source_file': 'References.docx',
         'text': '3. حسن محمود، الأدلة الرقمية، مجلة الحقوق، المجلد 12، 2021.\n4. Smith, J., Forensic Data Analysis, Oxford Press, 2022, doi:10.1000/182.'},
        {'page_number': 3, 'file_index': 1, 'source_file': 'References.docx',
         'text': '5. عبد الله سعيد، التشريعات المقارنة، دار النهضة العربية، 2023.\n6. Miller, R., Legal Metrics, Cambridge Univ., 2024.'},
    ]

    sections = classify_pages(pages, DEFAULT_EXCLUSIONS)

    # Chapter pages in file 0 must NOT be excluded
    assert (0, 1) not in sections or not sections[0, 1]['excluded']
    assert (0, 2) not in sections or not sections[0, 2]['excluded']

    # All reference pages in file 1 must be classified as references and excluded
    for p in (1, 2, 3):
        assert sections[1, p]['section'] == 'references', f'File 1 Page {p} should be references'
        assert sections[1, p]['excluded'] is True, f'File 1 Page {p} should be excluded'


def test_configurable_abstract_and_appendices_policy():
    abstract_text = """ملخص البحث
تناولت هذه الأطروحة دراسة الآليات القانونية والتقنية لكشف الاستلال العلمي في الرسائل الجامعية،
حيث استعرض الباحث المناهج المقارنة وخلصت الدراسة إلى جملة من التوصيات العملية."""
    appendix_text = """الملاحق
ملحق رقم (1): استمارة تقييم البحوث الأكاديمية ونماذج الفحص الميداني المعتمدة."""

    pages = [
        {'page_number': 1, 'text': abstract_text},
        {'page_number': 2, 'text': appendix_text},
    ]

    # Default policy: abstract and appendices are INCLUDED (excluded: False)
    default_res = classify_pages(pages, DEFAULT_EXCLUSIONS)
    assert default_res[None, 1]['section'] == 'abstract'
    assert default_res[None, 1]['excluded'] is False
    assert default_res[None, 2]['section'] == 'appendices'
    assert default_res[None, 2]['excluded'] is False

    # Reviewer/Configured policy: both set to True (excluded)
    custom_policy = {**DEFAULT_EXCLUSIONS, 'abstract': True, 'appendices': True}
    custom_res = classify_pages(pages, custom_policy)
    assert custom_res[None, 1]['section'] == 'abstract'
    assert custom_res[None, 1]['excluded'] is True
    assert custom_res[None, 2]['section'] == 'appendices'
    assert custom_res[None, 2]['excluded'] is True


def test_negative_chapter_at_file_start_never_excluded():
    pages = [
        {'page_number': 1, 'file_index': 0, 'source_file': 'Cover.pdf', 'text': COVER},
        {'page_number': 1, 'file_index': 1, 'source_file': 'Chapter-2.pdf',
         'text': 'الفصل الثاني: الدراسات السابقة والمقارنة التشريعية\n' + BODY},
        {'page_number': 2, 'file_index': 1, 'source_file': 'Chapter-2.pdf', 'text': BODY},
    ]

    sections = classify_pages(pages, DEFAULT_EXCLUSIONS)

    # Cover in file 0 is excluded
    assert sections[0, 1]['section'] == 'cover'
    assert sections[0, 1]['excluded'] is True

    # Page 1 of Chapter-2.pdf starts with substantive chapter header - MUST NOT BE EXCLUDED
    assert (1, 1) not in sections or not sections[1, 1]['excluded']
    assert (1, 2) not in sections or not sections[1, 2]['excluded']
