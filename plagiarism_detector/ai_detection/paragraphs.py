"""Original extracted-text spans for offline AI research."""

from itertools import chain
import re


_LINE_END = r'(?:\r\n|\r(?!\n)|(?<!\r)\n)'
_PARAGRAPH_BREAK = re.compile(rf'{_LINE_END}(?:[^\S\r\n]*{_LINE_END})+')
# Bound the untruncated tokenizer pass before the model's token limit is applied.
MAX_PARAGRAPH_CHARACTERS = 32_768


def iter_paragraphs(raw_text, pages=None):
    """Yield blank-line-delimited spans without changing their Unicode text.

    Document offsets refer to nonempty extracted page texts joined with two
    LF characters, or to raw_text when pages are absent. Page numbers may be
    repeated across files. page_index identifies the supplied page record.
    """
    paragraph_id = 0
    document_offset = 0
    for page_index, page in enumerate(pages or [{'text': raw_text}]):
        text = page['text']
        if not text:
            continue
        start = 0
        spans = ((match.start(), match.end()) for match in _PARAGRAPH_BREAK.finditer(text))
        for end, next_start in chain(spans, [(len(text), len(text))]):
            original = text[start:end]
            if original.strip():
                paragraph_id += 1
                yield {
                    'paragraph_id': paragraph_id,
                    'page_index': page_index,
                    'page_number': page.get('page_number'),
                    'file_index': page.get('file_index'),
                    'source_file': page.get('source_file'),
                    'is_ocr': page.get('is_ocr'),
                    'text': original,
                    'start_offset': start,
                    'end_offset': end,
                    'document_start_offset': document_offset + start,
                    'document_end_offset': document_offset + end,
                }
            start = next_start
        document_offset += len(text) + 2


def paragraph_evidence(paragraph):
    """Whitelist source metadata so reference labels cannot enter predictions."""
    return {key: paragraph.get(key) for key in (
        'paragraph_id', 'page_index', 'page_number', 'file_index', 'source_file',
        'is_ocr', 'text', 'start_offset', 'end_offset', 'document_start_offset',
        'document_end_offset', 'category', 'is_eligible', 'exclusion_reason',
    )}


_TERMINAL_PUNCTUATION = ('.', '!', '?', '؛', ':')
_HEADING_STARTERS = (
    'الفصل', 'المبحث', 'المطلب', 'الباب', 'المقدمة', 'الخاتمة',
    'تمهيد', 'منهج', 'صعوبات', 'خطة', 'جدول', 'شكل', 'صورة', 'ملحق'
)


def is_page_number_or_artifact(txt: str) -> tuple[bool, str]:
    """Detect solitary page numbers, footnote markers, and OCR artifacts."""
    t = txt.strip()
    if not t:
        return True, 'empty'
    if t.isdigit():
        return True, 'page_number'
    if re.match(r'^[\(\[\-]\s*\d+\s*[\)\]\-]$', t):
        return True, 'page_number'
    if t in ('— ORED', '—ORED', 'ORED', 'J', 'G', '<', '< <', '@@@@', 'U', 'B'):
        return True, 'extraction_artifact'
    if len(t) <= 2 and not t.isalnum():
        return True, 'extraction_artifact'
    return False, ''


def is_academic_heading(txt: str) -> bool:
    """Detect academic section headings, table headers, and structural titles."""
    t = txt.strip()
    words = t.split()
    if len(words) <= 8:
        if any(t.startswith(h) for h in _HEADING_STARTERS):
            return True
        if t.endswith(':'):
            return True
    return False


def reconstruct_academic_paragraphs(paragraphs, min_words: int = 15):
    """
    Reconstruct genuine academic paragraphs from raw PDF text spans.

    1. Distinguishes genuine academic paragraphs, section headings, page numbers,
       and OCR extraction artifacts.
    2. Merges broken lines within the same page when previous text does not close
       with terminal punctuation (., !, ?, ؛, :).
    3. Strictly preserves exact page numbers, document offsets, and Unicode text.
    4. Tags eligibility for AI detection without classifying excluded text as human.
    """
    raw_spans = list(paragraphs)
    if not raw_spans:
        return []

    reconstructed = []
    current = None

    for span in raw_spans:
        txt = span.get('text', '').strip()
        p_idx = span.get('page_index')

        # 1. Check for page numbers and extraction artifacts
        is_art, art_reason = is_page_number_or_artifact(txt)
        if is_art:
            if current:
                reconstructed.append(current)
                current = None
            cat = 'PAGE_NUMBER' if art_reason == 'page_number' else 'EXTRACTION_ARTIFACT'
            reconstructed.append({
                **span,
                'category': cat,
                'is_eligible': False,
                'exclusion_reason': art_reason or 'artifact',
                'word_count': len(txt.split()),
            })
            continue

        # 2. Check for structural headings
        if is_academic_heading(txt):
            if current:
                reconstructed.append(current)
                current = None
            reconstructed.append({
                **span,
                'category': 'HEADING',
                'is_eligible': False,
                'exclusion_reason': 'heading',
                'word_count': len(txt.split()),
            })
            continue

        # 3. Check for line continuation within the same page
        if current and current.get('page_index') == p_idx:
            prev_txt = current.get('text', '').rstrip()
            if not prev_txt.endswith(_TERMINAL_PUNCTUATION):
                # Continuous line continuation of current paragraph
                merged_text = current['text'] + "\n" + span['text']
                current['text'] = merged_text
                current['end_offset'] = span.get('end_offset', current['end_offset'])
                current['document_end_offset'] = span.get('document_end_offset', current['document_end_offset'])
                current['word_count'] = len(merged_text.split())
                continue
            else:
                reconstructed.append(current)
                current = None

        if current:
            reconstructed.append(current)

        current = {
            **span,
            'category': 'BODY_PARAGRAPH',
            'is_eligible': True,
            'exclusion_reason': None,
            'word_count': len(txt.split()),
        }

    if current:
        reconstructed.append(current)

    # 4. Assess eligibility and re-index paragraph IDs
    final_paragraphs = []
    for idx, p in enumerate(reconstructed, start=1):
        p['paragraph_id'] = idx
        wc = p.get('word_count', len(p.get('text', '').split()))
        p['word_count'] = wc
        if p.get('category') == 'BODY_PARAGRAPH':
            if wc < min_words:
                p['is_eligible'] = False
                p['exclusion_reason'] = 'insufficient_length'
            else:
                p['is_eligible'] = True
                p['exclusion_reason'] = None
        else:
            p['is_eligible'] = False
        final_paragraphs.append(p)

    return final_paragraphs
