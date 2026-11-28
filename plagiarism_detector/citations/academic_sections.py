"""Conservative, content- and structure-based academic section classification.

Identifies structural sections across multi-page and multi-file dissertations
without relying on arbitrary page counters or component file indices.
"""
from collections import Counter
import re

from plagiarism_detector.citations.bibliography_detector import is_bibliography_header
from plagiarism_detector.preprocessing.normalizer import normalize_aggressive

DEFAULT_EXCLUSIONS = {
    'cover': True,
    'dedication': True,
    'acknowledgements': True,
    'contents': True,
    'figures': True,
    'tables': True,
    'references': True,
    'abstract': False,       # Configurable policy: default included
    'appendices': False,     # Configurable policy: default included
    'introduction': False,   # Academic core: MUST remain included
}

_HEADINGS = {
    'dedication': (
        'إهداء', 'الإهداء', 'اهداء', 'الاهداء', 'إهداء إلى', 'Dedication'
    ),
    'acknowledgements': (
        'شكر وتقدير', 'الشكر والتقدير', 'شكر وعرفان', 'الشكر والعرفان',
        'كلمة شكر', 'شكر وامتنان', 'Acknowledgments', 'Acknowledgements',
        'Acknowledgment', 'Acknowledgement'
    ),
    'abstract': (
        'ملخص البحث', 'ملخص الرسالة', 'ملخص الأطروحة', 'ملخص الاطروحة',
        'ملخص الدراسة', 'ملخص الدراسه', 'الملخص', 'المستخلص', 'مستخلص البحث',
        'مستخلص الرسالة', 'ملخص تنفيذي', 'المستخلص العربي', 'المستخلص الإنجليزي',
        'المستخلص الانجليزي', 'Abstract', 'Executive Summary'
    ),
    'contents': (
        'فهرس المحتويات', 'قائمة المحتويات', 'المحتويات', 'الفهرس العام',
        'فهرس الموضوعات', 'قائمة الموضوعات', 'دليل المحتويات',
        'Table of contents', 'Table of Contents', 'Contents'
    ),
    'figures': (
        'قائمة الأشكال', 'فهرس الأشكال', 'قائمة الاشكال', 'فهرس الاشكال',
        'قائمة الرسوم', 'فهرس الرسوم', 'قائمة الصور', 'فهرس الصور',
        'قائمة المخططات', 'List of figures', 'List of Figures', 'Figures'
    ),
    'tables': (
        'قائمة الجداول', 'فهرس الجداول', 'List of tables', 'List of Tables', 'Tables'
    ),
    'appendices': (
        'الملاحق', 'ملحق', 'الملاحق البحثية', 'ملحق رقم', 'ملحقات البحث',
        'Appendices', 'Appendix', 'Annex'
    ),
    'introduction': (
        'المقدمة', 'مقدمة', 'مقدمة البحث', 'مقدمة الرسالة', 'المقدمة العامة',
        'Introduction', 'General Introduction'
    ),
    'references': (
        'المراجع', 'قائمة المراجع', 'المصادر والمراجع', 'المراجع والمصادر',
        'قائمة المصادر والمراجع', 'مراجع البحث', 'مصادر ومراجع البحث',
        'المراجع العربية والأجنبية', 'المصادر المعتمدة', 'References',
        'Bibliography', 'Works Cited', 'Literature Cited'
    ),
}

_HEADINGS = {
    key: {normalize_aggressive(value) for value in values}
    for key, values in _HEADINGS.items()
}

_TOC_CONTINUATION_PREFIXES = {
    normalize_aggressive(p) for p in (
        'تابع فهرس المحتويات', 'تابع المحتويات', 'المحتويات تابع',
        'فهرس المحتويات تابع', 'تابع قائمة المحتويات', 'تابع الفهرس',
        'Contents Continued', 'Table of Contents Continued'
    )
}

_BODY_CHAPTER = re.compile(
    r'^(?:الفصل\s+(?:الأول|الاول|الثاني|الثالث|الرابع|الخامس|السادس|السابع|الثامن|التاسع|العاشر|\d+)|'
    r'الباب\s+(?:الأول|الاول|الثاني|الثالث|الرابع|الخامس|\d+)|'
    r'المبحث\s+(?:الأول|الاول|الثاني|الثالث|الرابع|الخامس|\d+)|'
    r'الخاتمة|خاتمة|الخاتمه|النتائج|نتائج البحث|التوصيات|الاستنتاجات|'
    r'Chapter\s+\d+|Conclusion|Conclusions|Results|Discussion)(?:\s|$|:)',
    re.IGNORECASE
)

_INSTITUTION = re.compile(
    r'(?:اكاديميه|كليه|جامعه|معهد|وزاره|هيئه|عماده|قسم|university|academy|faculty|college|institute|department)',
    re.IGNORECASE
)
_DEGREE = re.compile(
    r'(?:رساله|اطروحه|بحث)\s+(?:مقدم|تكميلي)|(?:درجه|لنيل|للحصول على)\s+(?:الماجستير|الدكتوراه|البكالوريوس)|'
    r'thesis submitted|dissertation submitted|degree of doctor|degree of master',
    re.IGNORECASE
)
_IDENTITY = re.compile(
    r'^(?:اعداد|اشراف|تحت اشراف|الباحث|الباحثه|الطالب|الطالبه|لجنه الحكم|المشرف|المشرف الرئيسي|'
    r'supervised by|prepared by|submitted by)(?:\s|$|:)',
    re.IGNORECASE
)
_PROSE = re.compile(
    r'^(?:تهدف|تناولت|تتناول|تبحث|توضح|توصلت|تشير|اظهرت|يستهدف|يهدف|يسعى|تسعى)\s+(?:هذه\s+)?(?:الدراسه|النتايج|الرساله|الابحاث|المقاله|الورقه)'
)
_YEAR = re.compile(r'(?:19|20)\d{2}')
_LIST_ENTRY = re.compile(r'(?:\.{2,}\s*\d+|\S\s+\d{1,4})\s*$')
_REFERENCE = re.compile(r'(?:19|20)\d{2}|\bdoi\b|دار النشر|دار الفكر|المجلد|مجله|جامعه|طبعة|ص\s*\d+|pp?\.\s*\d+', re.I)


def classify_pages(pages, policy=None):
    """
    Return section candidates with evidence and scoring decisions based on
    document structure and content.
    """
    if policy is None:
        policy = DEFAULT_EXCLUSIONS
    else:
        policy = {**DEFAULT_EXCLUSIONS, **policy}

    positions = Counter()
    body_started_global = False
    active_contents = False
    active_figures = False
    active_tables = False
    active_references = False
    result = {}

    for page in pages or ():
        file_index = page.get('file_index')
        positions[file_index] += 1
        pos_in_file = positions[file_index]
        number = page.get('page_number')
        if not number:
            continue

        text = str(page.get('text') or '')
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        if not lines:
            continue

        norm = [normalize_aggressive(line) for line in lines]
        first = norm[0]
        counts = [len(line.split()) for line in norm]
        long_lines = sum(count >= 24 for count in counts)
        source_file = str(page.get('source_file') or '').lower()
        is_ref_file = any(kw in source_file for kw in ('reference', 'bibliography', 'مراجع', 'مصادر'))

        # Check explicit section heading
        section = next((key for key, headings in _HEADINGS.items() if first in headings), None)
        certain = False
        signals = []

        # 1. Section heading matches
        if section:
            signals.append('section_heading')
            if section in ('contents', 'figures', 'tables'):
                active_contents = (section == 'contents')
                active_figures = (section == 'figures')
                active_tables = (section == 'tables')
                active_references = False
                numbered = [bool(_LIST_ENTRY.search(line)) for line in lines[1:]]
                entries = sum(numbered)
                body_in_list = any(
                    not entry and (_BODY_CHAPTER.match(line) or _PROSE.match(line) or count >= 24)
                    for line, count, entry in zip(norm[1:], counts[1:], numbered)
                )
                certain = entries >= 2 and not body_in_list
                if entries >= 2:
                    signals.append('numbered_entries')
            elif section in ('dedication', 'acknowledgements'):
                active_contents = False
                active_figures = False
                active_tables = False
                active_references = False
                strong_body = any(_BODY_CHAPTER.match(line) or line in _HEADINGS['introduction'] for line in norm[1:]) or long_lines >= 2
                certain = len(lines) >= 1 and not strong_body
            elif section == 'abstract':
                active_contents = False
                active_figures = False
                active_tables = False
                active_references = False
                strong_body = any(_BODY_CHAPTER.match(line) or line in _HEADINGS['introduction'] for line in norm[1:])
                certain = not strong_body
            elif section == 'introduction':
                active_contents = False
                active_figures = False
                active_tables = False
                active_references = False
                body_started_global = True
                certain = not any(_BODY_CHAPTER.match(line) for line in norm[1:])
            elif section == 'references':
                active_contents = False
                active_figures = False
                active_tables = False
                active_references = True
                hits = sum(bool(_REFERENCE.search(line)) for line in norm[1:])
                certain = (hits >= 1 or len(lines) <= 20) and not any(_BODY_CHAPTER.match(line) for line in norm[1:])
                if hits >= 1:
                    signals.append('citation_patterns')
            elif section == 'appendices':
                active_contents = False
                active_figures = False
                active_tables = False
                active_references = False
                strong_body = any(_BODY_CHAPTER.match(line) for line in norm[1:])
                certain = not strong_body and len(lines) >= 1

        # 2. Table of Contents / Figures / Tables Continuation
        elif active_contents or first in _TOC_CONTINUATION_PREFIXES:
            numbered = [bool(_LIST_ENTRY.search(line)) for line in lines]
            entries = sum(numbered)
            body_in_list = any(
                not entry and (_BODY_CHAPTER.match(line) or _PROSE.match(line) or count >= 26)
                for line, count, entry in zip(norm, counts, numbered)
            )
            is_toc_cont = (first in _TOC_CONTINUATION_PREFIXES) or (entries >= 2 and not body_in_list and not _BODY_CHAPTER.match(first))
            if is_toc_cont:
                section = 'contents'
                certain = True
                signals = ['contents_continuation', 'numbered_entries']
            else:
                active_contents = False

        elif active_figures or active_tables:
            list_kind = 'figures' if active_figures else 'tables'
            numbered = [bool(_LIST_ENTRY.search(line)) for line in lines]
            entries = sum(numbered)
            if entries >= 2 and not any(_BODY_CHAPTER.match(line) for line in norm):
                section = list_kind
                certain = True
                signals = [f'{list_kind}_continuation', 'numbered_entries']
            else:
                active_figures = False
                active_tables = False

        # 3. Bibliography Header or Continuation
        elif is_bibliography_header(lines[0]) or active_references or is_ref_file:
            header = is_bibliography_header(lines[0])
            entries = norm[1:] if header else norm
            hits = sum(bool(_REFERENCE.search(line)) for line in entries)
            has_body_chapter = any(_BODY_CHAPTER.match(line) for line in entries)

            if not has_body_chapter and (hits >= 1 or header or (is_ref_file and len(lines) >= 1)):
                section = 'references'
                active_references = True
                active_contents = False
                signals = ['reference_heading' if header else ('reference_file' if is_ref_file else 'reference_continuation')]
                certain = hits >= 1 or header or is_ref_file
                if hits >= 1:
                    signals.append('citation_patterns')
            else:
                active_references = False

        # 4. Cover Page Detection (Structural and Content-Based)
        elif (not body_started_global or pos_in_file <= 3 or 'cover' in source_file or 'غلاف' in source_file) and pos_in_file <= 6:
            institution = any(_INSTITUTION.search(line) for line in norm[:6])
            degree = any(_DEGREE.search(line) for line in norm)
            identity = sum(bool(_IDENTITY.match(line)) for line in norm)
            layout = 3 <= len(lines) <= 26 and max(counts) <= 24 and sum(counts) <= 160
            has_year = bool(_YEAR.search(text))

            signals = [key for key, value in (
                ('institution_heading', institution),
                ('degree_statement', degree),
                ('researcher_or_supervisor', identity),
                ('short_lines', layout),
                ('year', has_year),
            ) if value]

            if institution and (degree or identity):
                section = 'cover'
                strong_body = any(_BODY_CHAPTER.match(line) or line in _HEADINGS['introduction'] for line in norm[1:]) or long_lines >= 2
                prose = any(
                    _PROSE.match(line) or (count >= 18 and not (_DEGREE.search(line) or _IDENTITY.match(line)))
                    for line, count in zip(norm, counts)
                )
                certain = layout and not strong_body and not prose and ((degree and identity >= 1) or identity >= 2)

        # 5. Check if Substantive Body Starts
        if _BODY_CHAPTER.match(first) or any(_BODY_CHAPTER.match(line) for line in norm[:2]):
            body_started_global = True
            active_contents = False
            active_figures = False
            active_tables = False
            # Substantive chapters are NEVER excluded
            if section in ('cover', 'dedication', 'acknowledgements', 'contents', 'figures', 'tables'):
                section = None

        if section:
            result[file_index, number] = {
                'file_index': file_index,
                'page_number': number,
                'section': section,
                'excluded': bool(certain and policy.get(section, False)),
                'needs_confirmation': not certain,
                'signals': signals,
            }

    return result
