# -*- coding: utf-8 -*-
"""
محرك بناء التقرير الأكاديمي الشامل (Academic Report Builder & Detection Pipeline):
- يربط كافة مراحل الفحص: كشف التحايل، استخراج الاقتباسات، استبعاد المراجع، والمطابقة متعددة المراحل.
- يحفظ أرقام الصفحات المصدرية الحقيقية (Page Attribution) لكل جملة متطابقة.
- يقدم نسبة الاستلال الإجمالية (Total Similarity) ونسبة الاستلال المسببة للقلق (Problematic Similarity).
- يحسب الصفحات التقديرية (Estimated Pages) وتنبيه تجاوز الحد الأقصى للمصدر الواحد.
"""

import logging
import hashlib
import os
import time
from collections import defaultdict
from functools import cache
from typing import Optional
from pathlib import Path

from sklearn.feature_extraction.text import TfidfVectorizer

import config
from app.repositories import document_repo, report_repo
from plagiarism_detector.preprocessing.normalizer import (
    normalize_light, normalize_aggressive, split_sentences, get_shingles
)
from plagiarism_detector.preprocessing.cheating_detector import (
    detect_cheating_manipulation, clean_cheating_text
)
from plagiarism_detector.preprocessing.segmenter import segment_pages, DocumentSegment
from plagiarism_detector.citations.citation_detector import detect_citation
from plagiarism_detector.citations.bibliography_detector import filter_bibliography_sections
from plagiarism_detector.citations.academic_sections import DEFAULT_EXCLUSIONS, classify_pages
from plagiarism_detector.citations.citation_intelligence import (
    extract_citations, link_citations, parse_bibliography_segments,
)
from plagiarism_detector.filters.common_phrases import (
    filter_common_spans,
)
from plagiarism_detector.detection.candidate_retriever import CandidateRetriever
from plagiarism_detector.detection.persistent_retrieval import (
    load_or_reconcile_index, map_persistent_candidates,
)
from plagiarism_detector.detection.shingle_matcher import match_exact_or_near_copy
from plagiarism_detector.detection.tfidf_matcher import match_lexical_paraphrase
from plagiarism_detector.detection.evidence_gate import (
    accept_lexical_paraphrase,
    accept_semantic_paraphrase,
)
from plagiarism_detector.detection.span_aligner import (
    alignment_evidence, tokenize_original, unique_matched_token_indexes,
)
from plagiarism_detector.detection.review_history_matcher import (
    build_review_history_index,
    match_review_history_segment,
)
from plagiarism_detector.detection.semantic_matcher import (
    batch_match_semantic_similarity,
    check_semantic_model_availability,
    compute_embeddings,
    fast_batch_vector_search,
    match_semantic_similarity,
    rank_semantic_candidates,
)
from plagiarism_detector.detection.hybrid_retrieval import (
    build_semantic_evidence, reciprocal_rank_fusion,
)
from plagiarism_detector.ai_detection.analysis import unavailable_analysis
from plagiarism_detector.ai_detection.analysis import public_ai_analysis
from plagiarism_detector.reporting.page_allowance import compute_source_allowance
from app import versioning
from plagiarism_detector.scan_timing import stage, timed

logger = logging.getLogger(__name__)

# كاش الفهرس في الذاكرة لتسريع الفحوصات المتتالية
_CACHED_INDEX = None
_CACHED_REVIEW_HISTORY_INDEX = None
_CACHED_REVIEW_HISTORY_FINGERPRINT = ''


def _get_review_history_index(settings: dict, progress_callback=None) -> dict:
    """Build once per review-history state so scans do not re-embed old reports."""
    global _CACHED_REVIEW_HISTORY_INDEX, _CACHED_REVIEW_HISTORY_FINGERPRINT
    raw_segments = report_repo.get_review_history_segments(
        ('preliminary_accepted', 'rejected')
    )
    identity = '|'.join(
        f"{item.get('report_id')}:{item.get('review_status')}:{item.get('segment_number')}:{item.get('raw_text')}"
        for item in raw_segments
    )
    fingerprint = hashlib.sha256((
        identity
        + f"|shingle={settings.get('shingle_size', 4)}"
        + f"|semantic={bool(settings.get('enable_semantic_model', False))}"
        + f"|model={config.SEMANTIC_MODEL_IDENTIFIER}:{config.SEMANTIC_MODEL_VERSION}:{config.SEMANTIC_PASSAGE_PREFIX}"
    ).encode('utf-8')).hexdigest()
    cache_hit = _CACHED_REVIEW_HISTORY_INDEX is not None and fingerprint == _CACHED_REVIEW_HISTORY_FINGERPRINT
    with stage('review_history_index', announce=True, segments=len(raw_segments), hit=cache_hit):
        if not cache_hit:
            _CACHED_REVIEW_HISTORY_INDEX = build_review_history_index(raw_segments, settings, progress_callback)
            _CACHED_REVIEW_HISTORY_FINGERPRINT = fingerprint
    return _CACHED_REVIEW_HISTORY_INDEX



import pickle

def _get_pipeline_cache_path(corpus_version: str, corpus_fingerprint: str, shingle_size: int) -> Path:
    cache_dir = Path(config.STORAGE_ROOT) / 'cache'
    cache_dir.mkdir(parents=True, exist_ok=True)
    safe_fp = (corpus_fingerprint or 'default')[:12]
    safe_ver = (corpus_version or '1')
    return cache_dir / f"pipeline_index_v{safe_ver}_{safe_fp}_s{shingle_size}.pkl"


def _save_pipeline_index_to_disk(index_data: dict, corpus_version: str, corpus_fingerprint: str, shingle_size: int):
    cache_path = _get_pipeline_cache_path(corpus_version, corpus_fingerprint, shingle_size)
    tmp_path = cache_path.with_suffix('.tmp')
    picklable_dict = {
        'shingle_size': shingle_size,
        'retriever': index_data['retriever'],
        'segment_id_to_position': index_data.get('segment_id_to_position', {}),
        'corpus_shingles': index_data['corpus_shingles'],
        'corpus_light_texts': index_data['corpus_light_texts'],
        'corpus_aggr_texts': index_data['corpus_aggr_texts'],
        'corpus_metadata': index_data['corpus_metadata'],
        'vectorizer': index_data['vectorizer'],
        'tfidf_matrix': index_data['tfidf_matrix'],
        'corpus_embeddings': index_data.get('corpus_embeddings'),
        'total_segments': index_data['total_segments'],
        'index_corpus_version': corpus_version,
        'index_fingerprint': corpus_fingerprint,
        'built_at': index_data['built_at']
    }
    with open(tmp_path, 'wb') as f:
        pickle.dump(picklable_dict, f, protocol=pickle.HIGHEST_PROTOCOL)
    tmp_path.replace(cache_path)
    logger.info(f"تم حفظ كاش الفهرس المترجم على القرص: {cache_path.name}")


@timed('reference_index_disk_load', announce=True)
def _load_pipeline_index_from_disk(corpus_version: str, corpus_fingerprint: str, shingle_size: int) -> Optional[dict]:
    cache_path = _get_pipeline_cache_path(corpus_version, corpus_fingerprint, shingle_size)
    if not cache_path.exists():
        return None
    try:
        t0 = time.perf_counter()
        with open(cache_path, 'rb') as f:
            data = pickle.load(f)
        if data.get('index_corpus_version') != corpus_version or data.get('index_fingerprint') != corpus_fingerprint:
            return None

        data['persistent_retrieval'] = None
        data['persistent_retrieval_status'] = data.get('persistent_retrieval_status') or {'enabled': False, 'reason': 'disabled'}
        data['disk_engine'] = None
        try:
            from plagiarism_detector.detection.disk_retrieval_engine import get_disk_retrieval_engine
            data['disk_engine'] = get_disk_retrieval_engine()
        except Exception:
            pass
        logger.info(f"تم تحميل الفهرس المترجم من القرص في {time.perf_counter() - t0:.3f} ثانية ({data['total_segments']} مقطع).")
        return data
    except Exception as e:
        logger.warning(f"تعذر قراءة كاش الفهرس من القرص، سيتم البناء: {e}")
        return None

def build_pipeline_index(job_id: Optional[str] = None) -> dict:
    """
    بناء فهرس الاسترجاع السريع للمقاطع المرجعية من قاعدة البيانات ومزامنة حالته المؤسسية.
    الحالات: current, stale, building, failed
    """
    global _CACHED_INDEX
    from datetime import datetime
    from app.models.schema import IndexStateRecord
    from app.repositories.base_repo import get_session
    from app.services import audit_service, job_queue_service

    if job_id and job_queue_service.is_cancellation_requested(job_id):
        job_queue_service.finalize_cancellation(job_id)
        return _CACHED_INDEX or {}

    logger.info("جاري استخراج المقاطع وبناء فهرس الفحص الأكاديمي...")

    # 1. تسجيل حالة البدء في البناء (building)
    corpus_version = ''
    corpus_fingerprint = ''
    try:
        from app.services import corpus_governance_service
        c_info = corpus_governance_service.get_current_corpus_info()
        corpus_version = c_info.get('corpus_version', '')
        corpus_fingerprint = c_info.get('fingerprint', '')
    except Exception:
        pass

    with get_session() as session:
        idx_rec = session.query(IndexStateRecord).order_by(IndexStateRecord.id.desc()).first()
        if not idx_rec:
            idx_rec = IndexStateRecord(
                index_corpus_version=corpus_version,
                index_fingerprint=corpus_fingerprint,
                state='building',
                updated_at=datetime.utcnow()
            )
            session.add(idx_rec)
        else:
            idx_rec.state = 'building'
            idx_rec.index_corpus_version = corpus_version
            idx_rec.index_fingerprint = corpus_fingerprint
            idx_rec.updated_at = datetime.utcnow()
        session.commit()

    if job_id:
        job_queue_service.update_job_progress(job_id, 25, "جاري استخراج المقاطع المرجعية...")

    try:
        raw_segments = document_repo.get_all_segments_for_index()

        if job_id and job_queue_service.is_cancellation_requested(job_id):
            job_queue_service.finalize_cancellation(job_id)
            return _CACHED_INDEX or {}

        retriever = CandidateRetriever()
        corpus_shingles = []
        corpus_light_texts = []
        corpus_aggr_texts = []
        corpus_metadata = []

        shingle_size = config.DEFAULT_SETTINGS['shingle_size']

        for idx, seg in enumerate(raw_segments):
            raw_text = seg['raw_text']
            n_light = seg.get('normalized_text') or normalize_light(raw_text)
            n_aggr = normalize_aggressive(raw_text)

            words_light = n_light.split()
            shingles = get_shingles(n_aggr, size=shingle_size)

            retriever.add_segment(idx, words_light, shingles, norm_light=n_light)

            corpus_shingles.append(shingles)
            corpus_light_texts.append(n_light)
            corpus_aggr_texts.append(n_aggr)
            corpus_metadata.append({
                'doc_id': seg['doc_id'],
                'reference_id': seg.get('reference_id', ''),
                'segment_number': seg.get('segment_number'),
                'title': seg['title'],
                'author': seg.get('author', ''),
                'page_number': seg.get('page_number'),  # رقم الصفحة المصدرية الحقيقي
                'raw_text': raw_text
            })

        # Candidate-only bridge: all later matcher, Stage 2 alignment and report
        # code still receives current scan-local corpus positions.
        persistent_retrieval = None
        persistent_retrieval_status = {'enabled': False, 'reason': 'disabled'}
        segment_id_to_position = {int(seg['seg_id']): pos for pos, seg in enumerate(raw_segments)}
        if config.DEFAULT_SETTINGS.get('enable_persistent_retrieval', False):
            try:
                persistent_retrieval, persistent_retrieval_status = load_or_reconcile_index(
                    raw_segments, corpus_version, corpus_fingerprint,
                    bm25_k1=float(config.DEFAULT_SETTINGS.get('bm25_k1', 1.2)),
                    bm25_b=float(config.DEFAULT_SETTINGS.get('bm25_b', 0.75)),
                )
                persistent_retrieval_status['enabled'] = True
            except Exception as exc:
                logger.warning("تعذر تهيئة فهرس الاسترجاع الدائم؛ سيستخدم الفهرس المؤقت: %s", exc)
                persistent_retrieval_status = {'enabled': False, 'reason': str(exc)[:200]}

        if job_id:
            job_queue_service.update_job_progress(job_id, 75, "جاري تهيئة مصفوفة TF-IDF والفهارس المعجمية...")

        # بناء مصفوفة TF-IDF مسبقة للمقاطع إن وجدت نصوص
        vectorizer = None
        tfidf_matrix = None
        if corpus_light_texts:
            try:
                vectorizer = TfidfVectorizer(ngram_range=(1, 2), sublinear_tf=True, min_df=1)
                tfidf_matrix = vectorizer.fit_transform(corpus_light_texts)
            except Exception as e:
                logger.debug(f"تخطي بناء مصفوفة TF-IDF الشاملة: {e}")

        corpus_embeddings = None
        try:
            from app.services.settings_service import get_current_settings
            from app.services import embedding_store_service
            semantic_enabled = bool(get_current_settings().get('enable_semantic_model', False))
            if semantic_enabled and check_semantic_model_availability().get('available'):
                if job_id:
                    job_queue_service.update_job_progress(job_id, 85, "جاري استرجاع وتحديث الفهرس الدلالي التراكمي...")
                matrix, meta_list, seg_id_map = embedding_store_service.get_active_corpus_embeddings()
                if matrix.shape[0] == len(raw_segments):
                    corpus_embeddings = matrix
                else:
                    # Missing segments in database: compute only the missing ones and persist
                    missing_segments = [
                        {'id': s['seg_id'], 'document_id': s['doc_id'], 'raw_text': s['raw_text']}
                        for s in raw_segments
                    ]
                    embedding_store_service.get_or_compute_embeddings_for_segments(missing_segments)
                    matrix, meta_list, seg_id_map = embedding_store_service.get_active_corpus_embeddings(force_refresh=True)
                    corpus_embeddings = matrix
        except Exception as e:
            logger.warning(f"تعذر بناء الفهرس الدلالي التراكمي؛ سيستمر الفحص المعجمي: {e}")

        disk_engine = None
        try:
            from plagiarism_detector.detection.disk_retrieval_engine import get_disk_retrieval_engine
            disk_engine = get_disk_retrieval_engine()
        except Exception as exc:
            logger.debug("Disk engine load notice: %s", exc)

        index_data = {
            'shingle_size': shingle_size,
            'retriever': retriever,
            'persistent_retrieval': persistent_retrieval,
            'persistent_retrieval_status': persistent_retrieval_status,
            'disk_engine': disk_engine,
            'segment_id_to_position': segment_id_to_position,
            'corpus_shingles': corpus_shingles,
            'corpus_light_texts': corpus_light_texts,
            'corpus_aggr_texts': corpus_aggr_texts,
            'corpus_metadata': corpus_metadata,
            'vectorizer': vectorizer,
            'tfidf_matrix': tfidf_matrix,
            'corpus_embeddings': corpus_embeddings,
            'total_segments': len(raw_segments),
            'index_corpus_version': corpus_version,
            'index_fingerprint': corpus_fingerprint,
            'built_at': datetime.utcnow()
        }

        if job_id and job_queue_service.is_cancellation_requested(job_id):
            job_queue_service.finalize_cancellation(job_id)
            return _CACHED_INDEX or {}

        # 2. تسجيل نجاح البناء (current) وترقية الفهرس ذرياً
        with get_session() as session:
            idx_rec = session.query(IndexStateRecord).order_by(IndexStateRecord.id.desc()).first()
            if idx_rec:
                idx_rec.state = 'current'
                idx_rec.index_corpus_version = corpus_version
                idx_rec.index_fingerprint = corpus_fingerprint
                idx_rec.built_at = datetime.utcnow()
                idx_rec.total_segments = len(raw_segments)
                idx_rec.error_message = ''
                idx_rec.updated_at = datetime.utcnow()
            session.commit()

        _CACHED_INDEX = index_data
        try:
            _save_pipeline_index_to_disk(index_data, corpus_version, corpus_fingerprint, shingle_size)
        except Exception as _ce:
            logger.warning(f"تعذر حفظ كاش الفهرس على القرص: {_ce}")
        logger.info(f"تم بناء وتحديث الفهرس بنجاح: {len(raw_segments)} مقطع مرجعي (الإصدار: {corpus_version}).")

        if job_id:
            job_queue_service.complete_job(job_id, result={"total_segments": len(raw_segments), "corpus_version": corpus_version})

        try:
            audit_service.record_event(
                action="reference.index_rebuilt",
                category="reference",
                object_type="index_state",
                object_id=corpus_version or "latest",
                success=True,
                metadata={"total_segments": len(raw_segments), "fingerprint": corpus_fingerprint}
            )
        except Exception:
            pass

        return index_data

    except Exception as e:
        logger.error(f"فشل بناء فهرس الاسترجاع: {e}", exc_info=True)
        if job_id:
            from app.errors.error_codes import ErrorCode
            job_queue_service.fail_job(job_id, error_code=ErrorCode.CORPUS_INDEX_BUILD_FAILED, error_message=str(e))

        with get_session() as session:
            idx_rec = session.query(IndexStateRecord).order_by(IndexStateRecord.id.desc()).first()
            if idx_rec:
                idx_rec.state = 'failed'
                idx_rec.error_message = str(e)[:500]
                idx_rec.updated_at = datetime.utcnow()
            session.commit()
        raise e


def trigger_async_index_rebuild(target_corpus_version: Optional[str] = None, requested_by: str = 'system') -> str:
    """
    جدولة إعادة بناء الفهرس في الخلفية مع منع التكرار لنفس إصدار قاعدة المراجع.
    """
    from app.services import job_queue_service
    from app.services.job_queue_service import JobType
    from concurrent.futures import ThreadPoolExecutor

    job_id, err = job_queue_service.enqueue_job(
        job_type=JobType.REFERENCE_INDEX_REBUILD,
        target_corpus_version=target_corpus_version,
        requested_by=requested_by,
        payload={'target_corpus_version': target_corpus_version}
    )

    if job_id:
        def _run():
            try:
                build_pipeline_index(job_id=job_id)
            except Exception as e:
                logger.error(f"خطأ أثناء تشغيل بناء الفهرس غير المتزامن {job_id}: {e}")

        ThreadPoolExecutor(max_workers=1).submit(_run)

    return job_id or ''


@timed('reference_index_initialization', announce=True)
def get_pipeline_index(auto_rebuild_if_stale: bool = True, shingle_size: Optional[int] = None) -> dict:
    """استرجاع الفهرس المخزن في الذاكرة أو القرص مع التحقق من عدم تقادمه (Staleness Protection)."""
    global _CACHED_INDEX
    from app.models.schema import IndexStateRecord
    from app.repositories.base_repo import get_session

    target_shingle = shingle_size or config.DEFAULT_SETTINGS['shingle_size']
    is_stale = False

    if _CACHED_INDEX is None:
        # Check if precomputed disk cache exists
        try:
            with get_session() as session:
                idx_rec = session.query(IndexStateRecord).order_by(IndexStateRecord.id.desc()).first()
                if idx_rec and idx_rec.state == 'current':
                    loaded = _load_pipeline_index_from_disk(
                        idx_rec.index_corpus_version or '',
                        idx_rec.index_fingerprint or '',
                        target_shingle
                    )
                    if loaded:
                        _CACHED_INDEX = loaded
                        is_stale = False
                    else:
                        is_stale = True
                else:
                    is_stale = True
        except Exception:
            is_stale = True
    else:
        try:
            with get_session() as session:
                idx_rec = session.query(IndexStateRecord).order_by(IndexStateRecord.id.desc()).first()
                if idx_rec and idx_rec.state in ('stale', 'failed'):
                    is_stale = True
        except Exception:
            pass

    if is_stale:
        if auto_rebuild_if_stale:
            _CACHED_INDEX = build_pipeline_index()
        else:
            raise RuntimeError("فهرس الاسترجاع غير متطابق مع قاعدة المراجع الحالية (CORPUS_INDEX_STALE)")

    index = _CACHED_INDEX
    if shingle_size is None or index.get('shingle_size') == shingle_size:
        return index

    # A scan-local view prevents different concurrent scan settings from
    # modifying the shared corpus cache or another scan's retriever.
    retriever = CandidateRetriever()
    shingles = []
    for idx, (light, aggressive) in enumerate(zip(
        index['corpus_light_texts'], index['corpus_aggr_texts']
    )):
        value = get_shingles(aggressive, size=shingle_size)
        shingles.append(value)
        retriever.add_segment(idx, light.split(), value, norm_light=light)
    return dict(index, retriever=retriever, corpus_shingles=shingles,
                shingle_size=shingle_size)


def invalidate_pipeline_index(mark_stale_in_db: bool = True):
    """إلغاء الفهرس المؤقت وكاش القرص وإعلانه كـ stale في قاعدة البيانات."""
    global _CACHED_INDEX
    _CACHED_INDEX = None
    try:
        from app.services import embedding_store_service
        embedding_store_service.invalidate_active_corpus_cache()
    except Exception:
        pass
    try:
        cache_dir = Path(config.STORAGE_ROOT) / 'cache'
        if cache_dir.exists():
            for p in cache_dir.glob('pipeline_index_*.pkl*'):
                try:
                    p.unlink(missing_ok=True)
                except Exception:
                    pass
    except Exception:
        pass
    if mark_stale_in_db:
        from datetime import datetime
        from app.models.schema import IndexStateRecord
        from app.repositories.base_repo import get_session
        try:
            with get_session() as session:
                idx_rec = session.query(IndexStateRecord).order_by(IndexStateRecord.id.desc()).first()
                if idx_rec:
                    idx_rec.state = 'stale'
                    idx_rec.updated_at = datetime.utcnow()
                    session.commit()
        except Exception:
            pass


@timed('report_pipeline', announce=True)
def analyze_academic_document(
    raw_text: str,
    pages_data: Optional[list[dict]] = None,
    settings_override: Optional[dict] = None,
    exact_reference_match: Optional[dict] = None,
    excluded_doc_ids: Optional[set[int]] = None,
    event_callback=None,
) -> dict:
    """
    إجراء الفحص الأكاديمي الشامل للنص أو الصفحات المستخرجة.
    """
    def emit(stage, completed=None, total=None, **extra):
        if event_callback is not None:
            event_callback(dict(type='progress', stage=stage, completed=completed,
                                total=total, percentage=(round(100 * completed / total, 2)
                                if total else None), **extra))

    emit('arabic_normalization')
    settings = dict(config.DEFAULT_SETTINGS)
    if settings_override:
        settings.update(settings_override)

    policy = {**DEFAULT_EXCLUSIONS, **(settings.get('academic_exclusions') or {})}
    with stage('academic_section_classification', pages=len(pages_data or [])):
        sections = classify_pages(pages_data, policy)
    decision = settings.get('academic_section_decision')
    if decision:
        key = decision['file_index'], decision['page_number']
        if not any((page.get('file_index'), page.get('page_number')) == key for page in pages_data or []):
            raise ValueError('Reviewed page was not found in the original document')
        section = dict(sections.get(key) or {
            'section': decision['section'], 'page_number': key[1], 'file_index': key[0],
        })
        section.update(excluded=decision['excluded'], needs_confirmation=False,
                       signals=[*section.get('signals', []), 'reviewer_decision'],
                       reviewed_from_report=decision['report_id'])
        sections[key] = section

    # 1. كشف التلاعب وتنقية النص
    with stage('document_text_normalization', characters=len(raw_text)):
        cheating_res = detect_cheating_manipulation(raw_text)
        cleaned_text = clean_cheating_text(raw_text)

    # حصر وتتبع الصفحات غير المقروءة أو المتعثرة في OCR
    unreadable_pages = []
    ocr_failures = []
    if pages_data:
        for page in pages_data:
            p_num = page.get('page_number')
            text = (page.get('text') or '').strip()
            is_unreadable = bool(page.get('is_unreadable') or not text)
            ocr_failed = bool(page.get('ocr_failed'))
            ocr_attempted = bool(page.get('ocr_attempted'))
            reason = page.get('unreadable_reason') or ('ocr_failed' if ocr_failed else ('blank_page' if not text else 'unreadable'))
            if is_unreadable or ocr_failed or (ocr_attempted and not text):
                entry = {
                    'page_number': p_num,
                    'local_page_number': page.get('local_page_number', p_num),
                    'file_index': page.get('file_index'),
                    'source_file': page.get('source_file', ''),
                    'reason': reason,
                    'ocr_attempted': ocr_attempted,
                    'ocr_failed': ocr_failed,
                    'ocr_error': page.get('ocr_error'),
                }
                unreadable_pages.append(entry)
                if ocr_failed or (ocr_attempted and not text):
                    ocr_failures.append(entry)

    emit('document_segmentation')
    # 3. تقطيع النص لفقرات مع الحفاظ على الصفحات
    with stage('paragraph_segmentation', pages=len(pages_data or [])) as timing:
        if pages_data:
            segments_list = segment_pages(pages_data, min_words=settings['min_sentence_words'])
        else:
            # إذا ورد نص خالص بدون صفحات
            sents = split_sentences(cleaned_text, min_words=settings['min_sentence_words'])
            segments_list = [
                DocumentSegment(
                    segment_number=i + 1,
                    page_number=None,
                    raw_text=s,
                    normalized_light=normalize_light(s),
                    normalized_aggressive=normalize_aggressive(s),
                    word_count=len(s.split())
                )
                for i, s in enumerate(sents)
            ]
        timing['segments'] = len(segments_list)

    emit('reference_retrieval', int(len(segments_list) * 0.1), len(segments_list), stage_label='استرجاع المراجع: فحص وتحميل فهرس المقاطع المرجعية')
    index_data = get_pipeline_index(shingle_size=settings['shingle_size'])
    retriever: CandidateRetriever = index_data['retriever']
    persistent_retrieval = index_data.get('persistent_retrieval')
    disk_engine = index_data.get('disk_engine')
    # Pin the disk fallback's vector snapshot to this scan. Its loader reads
    # the full corpus even when the process-wide matrix cache is already warm.
    if disk_engine is not None:
        from app.services.embedding_store_service import get_active_corpus_embeddings
        disk_corpus = cache(get_active_corpus_embeddings)
    segment_id_to_position = index_data.get('segment_id_to_position', {})
    corpus_shingles = index_data['corpus_shingles']
    corpus_light_texts = index_data['corpus_light_texts']
    corpus_aggr_texts = index_data['corpus_aggr_texts']
    corpus_metadata = index_data['corpus_metadata']
    vectorizer = index_data['vectorizer']
    tfidf_matrix = index_data['tfidf_matrix']
    corpus_embeddings = index_data.get('corpus_embeddings')

    emit('review_history_index')
    review_history_index = _get_review_history_index(
        settings,
        lambda completed, total: emit('review_history_embeddings', completed, total),
    )
    emit('reference_retrieval', int(len(segments_list) * 0.3), len(segments_list), stage_label='استرجاع المراجع: تم تجهيز الفهرس المعجمي بنجاح')

    semantic_query_embeddings = None
    if settings.get('enable_semantic_model', False) and (
        corpus_embeddings is not None or review_history_index.get('embeddings') is not None
    ):
        query_texts = [seg.raw_text for seg in segments_list]
        total_q = len(query_texts)
        chunk_size = 32
        all_embeds = []
        for c_start in range(0, total_q, chunk_size):
            c_end = min(c_start + chunk_size, total_q)
            c_chunk = query_texts[c_start:c_end]
            with stage('query_embeddings', announce=True, segments=len(c_chunk), offset=c_start):
                c_em = compute_embeddings(c_chunk, role='query')
            all_embeds.append(c_em)
            prog_count = int(len(segments_list) * (0.30 + 0.65 * (c_end / total_q)))
            emit('reference_retrieval', prog_count, len(segments_list),
                 stage_label=f'استرجاع المراجع: تجهيز المتجهات الدلالية ({c_end} من {total_q})')
        import numpy as np
        semantic_query_embeddings = np.vstack(all_embeds) if all_embeds else None

    emit('reference_retrieval', len(segments_list), len(segments_list), stage_label='اكتمل استرجاع المرشحين بنجاح')

    # Precompute high-speed batched vector search for all segments at once
    semantic_candidates = []
    semantic_batch_size = 64
    semantic_batch_cache: dict[int, list] = {}
    batch_semantic_top_indices = None
    batch_semantic_top_scores = None
    if semantic_query_embeddings is not None and corpus_embeddings is not None:
        semantic_candidates = [
            idx for idx, meta in enumerate(corpus_metadata)
            if not excluded_doc_ids or meta['doc_id'] not in excluded_doc_ids
        ]
        if semantic_candidates:
            with stage('batch_semantic_vector_search', announce=True, segments=len(segments_list)):
                batch_semantic_top_indices, batch_semantic_top_scores = fast_batch_vector_search(
                    semantic_query_embeddings,
                    corpus_embeddings,
                    top_k=int(settings.get('max_candidate_retrieval', 50)),
                    candidate_indices=semantic_candidates,
                )

    total_words = 0
    copied_words = 0
    para_words = 0
    cited_words = 0
    problematic_words = 0

    # تتبع الكلمات والصفحات لكل مصدر
    words_by_source: dict[int, int] = defaultdict(int)
    pages_by_source: dict[int, set[Optional[int]]] = defaultdict(set)
    source_info: dict[int, dict] = {}

    processed_segments = []

    # These settings also belong to the report snapshot when extraction yields
    # no analysable segments.  Initialise them before the loop so an empty or
    # image-only document produces a valid zero-evidence report instead of an
    # UnboundLocalError while building the response.
    citation_mode = settings.get('citation_filter_mode', 'refined')
    common_mode = settings.get('common_text_filter_mode', 'span_level')
    retrieval_mode = settings.get('candidate_retrieval_mode', 'dual_channel')

    emit('plagiarism_matching', 0, len(segments_list))
    allowed_doc_ids = (
        {meta['doc_id'] for meta in corpus_metadata if meta['doc_id'] not in excluded_doc_ids}
        if excluded_doc_ids else None
    )
    for segment_index, seg in enumerate(segments_list):
        w_count = seg.word_count
        total_words += w_count

        seg_dict = {
            'text': seg.raw_text,
            'page_number': seg.page_number,
            'source_file': seg.source_file,
            'file_index': seg.file_index,
            'status': 'original',
            'match_type': 'ORIGINAL',
            'score': 0,
            'pct': 0,
            'source_id': None,
            'source_title': '',
            'source_author': '',
            'source_page': None,
            'source_page_display': 'غير متاح',
            'matched_text': '',
            'is_cited': False,
            'citation_detail': '',
            'citation_occurrences': [],
            'citation_links': [],
            'citation_adjustment': {
                'applied': False,
                'excluded_token_indexes': [],
                'reason': 'No automatic exclusion: reviewer approval and source verification are required.',
            },
            'evaluated_word_count': w_count,
            # Stage 2: lexical evidence uses original-text offsets.  Historical
            # reports have no field and retain legacy rendering/scoring.
            'alignment_evidence': [],
            'alignment_coordinate_status': 'not_evaluated',
            # Review-only semantic retrieval provenance. It deliberately has
            # neither lexical offsets nor any coverage/scoring effect.
            'semantic_candidate_evidence': [],
            'evaluated_token_count': len(tokenize_original(seg.raw_text)),
            'matched_token_count': 0,
        }
        alignment_candidate_indices: list[int] = []
        lexical_match_found = False

        section = (
            sections.get((seg.file_index, seg.page_number))
            or sections.get((None, seg.page_number))
            or (sections.get((0, seg.page_number)) if seg.file_index in (0, None) else None)
        )
        if section and section['excluded']:
            seg_dict.update(
                status='bibliography' if section['section'] == 'references' else 'suppressed',
                is_bibliography=section['section'] == 'references',
                academic_section_excluded=True,
                exclusion_reason=section['section'],
                evaluated_word_count=0,
                evaluated_token_count=0,
            )
            processed_segments.append(seg_dict)
            emit('plagiarism_matching', segment_index + 1, len(segments_list))
            continue

        substantive_text, has_common, extracted_spans = filter_common_spans(
            seg.raw_text,
            min_substantive_words=settings.get('min_sentence_words', 4),
            mode=common_mode,
            preserve_institutional_names=True,
        )

        if has_common and not substantive_text.strip():
            seg_dict['status'] = 'suppressed'
            seg_dict['match_type'] = 'COMMON TEXT'
            seg_dict['is_common_phrase'] = True
            seg_dict['common_spans'] = extracted_spans
            seg_dict['evaluated_word_count'] = 0
            processed_segments.append(seg_dict)
            emit('plagiarism_matching', segment_index + 1, len(segments_list))
            continue

        if has_common and substantive_text.strip():
            seg_dict['has_common_preamble'] = True
            seg_dict['common_spans'] = extracted_spans
            seg_dict['evaluated_word_count'] = len(substantive_text.split())
            seg_dict['member_texts'] = [substantive_text]
            eval_aggr = normalize_aggressive(substantive_text)
            eval_light = normalize_light(substantive_text)
        else:
            eval_aggr = seg.normalized_aggressive
            eval_light = seg.normalized_light

        # فحص وجود استشهاد أو علامات تنصيص (EXP-04)
        citation_check = detect_citation(seg.raw_text, mode=citation_mode)
        if settings.get('enable_citation_intelligence', True):
            seg_dict['citation_occurrences'] = extract_citations(seg.raw_text)
        if citation_check.is_cited:
            seg_dict['is_cited'] = True
            seg_dict['citation_detail'] = citation_check.citation_detail

        # ── المرحلة A: كشف النسخ الحرفي عبر Shingles + Jaccard ───
        q_shingles = get_shingles(eval_aggr, size=settings['shingle_size'])
        shingle_candidates = retriever.retrieve_candidates_for_shingles(q_shingles)
        if excluded_doc_ids:
            shingle_candidates = [idx for idx in shingle_candidates
                                  if corpus_metadata[idx]['doc_id'] not in excluded_doc_ids]

        match_found = False

        if shingle_candidates:
            res_a = match_exact_or_near_copy(
                query_shingles=q_shingles,
                query_norm_text=eval_aggr,
                candidate_indices=shingle_candidates,
                corpus_shingles=corpus_shingles,
                corpus_norm_texts=corpus_aggr_texts,
                threshold=settings['jaccard_threshold']
            )
            if res_a:
                cand_idx, score, m_type = res_a
                meta = corpus_metadata[cand_idx]
                doc_id = meta['doc_id']
                p_score = min(round(score * 100), 100)

                seg_dict['source_id'] = doc_id
                seg_dict['source_reference_id'] = meta.get('reference_id', '')
                seg_dict['source_segment_number'] = meta.get('segment_number')
                seg_dict['source_title'] = meta['title']
                seg_dict['source_author'] = meta['author']
                seg_dict['source_page'] = meta['page_number']
                seg_dict['source_page_display'] = f"ص. {meta['page_number']}" if meta['page_number'] else "غير متاح"
                seg_dict['matched_text'] = meta['raw_text']
                seg_dict['score'] = score
                seg_dict['pct'] = p_score

                if seg_dict['is_cited']:
                    seg_dict['status'] = 'cited'
                    seg_dict['match_type'] = 'CITED MATCH'
                    cited_words += w_count
                else:
                    seg_dict['status'] = 'copied'
                    seg_dict['match_type'] = 'DIRECT COPY'
                    copied_words += w_count
                    problematic_words += w_count

                words_by_source[doc_id] += w_count
                pages_by_source[doc_id].add(meta['page_number'])
                source_info[doc_id] = {'title': meta['title'], 'author': meta['author']}
                match_found = True
                lexical_match_found = True
                alignment_candidate_indices = [cand_idx] + [
                    candidate for candidate in sorted(shingle_candidates)
                    if candidate != cand_idx
                ][:4]

        # ── المرحلة B: كشف إعادة الصياغة عبر TF-IDF و الاسترجاع المطور (EXP-01) ──
        if not match_found:
            token_candidates = []
            if (
                settings.get('enable_persistent_retrieval', False)
                and settings.get('persistent_retrieval_mode') == 'bm25'
                and persistent_retrieval is not None
            ):
                try:
                    token_candidates = map_persistent_candidates(
                        persistent_retrieval, eval_light, segment_id_to_position,
                        top_k=settings['max_candidate_retrieval'],
                        allowed_doc_ids=allowed_doc_ids,
                    )
                except Exception as exc:
                    logger.warning("تعذر بحث BM25 الدائم؛ سيستخدم الاسترجاع المتوافق: %s", exc)
            if not token_candidates and disk_engine is not None and not corpus_metadata:
                try:
                    q_vector = (
                        semantic_query_embeddings[segment_index]
                        if semantic_query_embeddings is not None and segment_index < len(semantic_query_embeddings)
                        else None
                    )
                    hybrid_sids = disk_engine.search_candidates_hybrid(
                        query_text=eval_light,
                        query_embedding=q_vector,
                        top_k=settings['max_candidate_retrieval'],
                        excluded_doc_ids=excluded_doc_ids,
                        corpus_provider=disk_corpus,
                    )
                    token_candidates = [
                        segment_id_to_position[sid]
                        for sid in hybrid_sids
                        if sid in segment_id_to_position
                    ]
                except Exception as exc:
                    logger.debug("Disk engine search notice: %s", exc)
            if not token_candidates and retriever is not None:
                token_candidates = retriever.retrieve_candidates(
                    eval_light,
                    top_k=settings['max_candidate_retrieval'],
                    mode=retrieval_mode
                )

            # High-Speed Hybrid Retrieval (Dual-Path Strategy):
            # Path A: Fast Lexical Retrieval (token_candidates from inverted index)
            # Path B: Fast Pre-computed Semantic Vector Retrieval
            if batch_semantic_top_indices is not None and segment_index < len(batch_semantic_top_indices):
                sem_cands = batch_semantic_top_indices[segment_index].tolist()
                combined_cands = list(dict.fromkeys(token_candidates + sem_cands))[:60]
            else:
                combined_cands = token_candidates

            if excluded_doc_ids:
                token_candidates = [
                    cand_idx for cand_idx in combined_cands
                    if cand_idx < len(corpus_metadata) and corpus_metadata[cand_idx]['doc_id'] not in excluded_doc_ids
                ]
            else:
                token_candidates = [cand_idx for cand_idx in combined_cands if cand_idx < len(corpus_metadata)]
            if token_candidates:
                res_b = match_lexical_paraphrase(
                    query_norm_text=eval_light,
                    candidate_indices=token_candidates,
                    corpus_norm_texts=corpus_light_texts,
                    threshold=settings['tfidf_threshold'],
                    vectorizer=vectorizer,
                    corpus_tfidf_matrix=tfidf_matrix
                )
                if res_b:
                    cand_idx, score, m_type = res_b
                    meta = corpus_metadata[cand_idx]
                    if not accept_lexical_paraphrase(
                        substantive_text or seg.raw_text,
                        meta['raw_text'],
                    ):
                        res_b = None

                if res_b:
                    cand_idx, score, m_type = res_b
                    meta = corpus_metadata[cand_idx]
                    doc_id = meta['doc_id']
                    p_score = min(round(score * 100), 100)

                    seg_dict['source_id'] = doc_id
                    seg_dict['source_reference_id'] = meta.get('reference_id', '')
                    seg_dict['source_segment_number'] = meta.get('segment_number')
                    seg_dict['source_title'] = meta['title']
                    seg_dict['source_author'] = meta['author']
                    seg_dict['source_page'] = meta['page_number']
                    seg_dict['source_page_display'] = f"ص. {meta['page_number']}" if meta['page_number'] else "غير متاح"
                    seg_dict['matched_text'] = meta['raw_text']
                    seg_dict['score'] = score
                    seg_dict['pct'] = p_score

                    if seg_dict['is_cited']:
                        seg_dict['status'] = 'cited'
                        seg_dict['match_type'] = 'CITED PARAPHRASE'
                        cited_words += w_count
                    else:
                        seg_dict['status'] = 'paraphrased'
                        seg_dict['match_type'] = 'POSSIBLE PARAPHRASE'
                        para_words += w_count
                        problematic_words += w_count

                    words_by_source[doc_id] += w_count
                    pages_by_source[doc_id].add(meta['page_number'])
                    source_info[doc_id] = {'title': meta['title'], 'author': meta['author']}
                    match_found = True
                    lexical_match_found = True
                    alignment_candidate_indices = [cand_idx] + [
                        candidate for candidate in token_candidates
                        if candidate != cand_idx
                    ][:4]

        # ── المرحلة C: التشابه الدلالي (اختياري) ───────────────────
        if (
            not match_found
            and settings.get('enable_semantic_model', False)
            and semantic_query_embeddings is not None
            and corpus_embeddings is not None
        ):
            threshold = max(float(settings['semantic_threshold']), float(config.SEMANTIC_MODEL_MIN_SCORE))
            res_c = None
            if batch_semantic_top_indices is not None and segment_index < len(batch_semantic_top_indices):
                sem_indices = batch_semantic_top_indices[segment_index]
                sem_scores = batch_semantic_top_scores[segment_index]
                semantic_ranked = [
                    (int(sem_indices[k]), float(sem_scores[k]))
                    for k in range(len(sem_indices))
                ]
                seg_dict['semantic_candidate_evidence'] = build_semantic_evidence(
                    semantic_ranked, corpus_metadata,
                    limit=int(settings.get('semantic_evidence_limit', 5)),
                )
                for cand_idx, score in semantic_ranked[:10]:
                    if score < threshold:
                        break
                    meta = corpus_metadata[cand_idx]
                    if accept_semantic_paraphrase(
                        substantive_text or seg.raw_text,
                        meta['raw_text'],
                        score,
                        settings['semantic_threshold'],
                    ):
                        res_c = (cand_idx, score, 'SEMANTIC SIMILARITY / POSSIBLE PARAPHRASE')
                        break
            else:
                stage_c_candidates = semantic_candidates
                hybrid_enabled = bool(settings.get('enable_hybrid_semantic_retrieval', False))
                if hybrid_enabled:
                    # E5 ranks the complete allowed corpus rather than only BM25
                    # output, so lexical misses remain recoverable candidates.
                    semantic_ranked = rank_semantic_candidates(
                        semantic_query_embeddings[segment_index], corpus_embeddings,
                        candidate_indices=semantic_candidates,
                        top_k=int(settings.get('hybrid_semantic_top_k', 50)),
                    )
                    stage_c_candidates = reciprocal_rank_fusion(
                        {'bm25': token_candidates, 'e5': [item[0] for item in semantic_ranked]},
                        top_k=int(settings.get('hybrid_semantic_top_k', 50)),
                        rrf_k=int(settings.get('hybrid_rrf_k', 60)),
                    ) or semantic_candidates
                    seg_dict['semantic_candidate_evidence'] = build_semantic_evidence(
                        semantic_ranked, corpus_metadata,
                        limit=int(settings.get('semantic_evidence_limit', 5)),
                    )
                    # Candidate sets differ per segment; use the established scalar
                    # comparison rather than a batch cache keyed only by batch start.
                    res_c = match_semantic_similarity(
                        query_text=seg.raw_text,
                        candidate_indices=stage_c_candidates,
                        corpus_texts=corpus_light_texts,
                        corpus_embeddings=corpus_embeddings,
                        threshold=settings['semantic_threshold'],
                        query_embedding=semantic_query_embeddings[segment_index],
                    )
                else:
                    batch_start = (segment_index // semantic_batch_size) * semantic_batch_size
                    if batch_start not in semantic_batch_cache:
                        batch_end = min(batch_start + semantic_batch_size, len(segments_list))
                        semantic_batch_cache[batch_start] = batch_match_semantic_similarity(
                            query_embeddings=semantic_query_embeddings[batch_start:batch_end],
                            candidate_indices=semantic_candidates,
                            corpus_embeddings=corpus_embeddings,
                            threshold=settings['semantic_threshold'],
                        )
                    batch_offset = segment_index - batch_start
                    batch_results = semantic_batch_cache[batch_start]
                    if batch_offset < len(batch_results):
                        res_c = batch_results[batch_offset]
                    else:
                        # Preserve the stable scalar path if a malformed batch ever
                        # returns fewer entries than requested.
                        res_c = match_semantic_similarity(
                            query_text=seg.raw_text,
                            candidate_indices=semantic_candidates,
                            corpus_texts=corpus_light_texts,
                            corpus_embeddings=corpus_embeddings,
                            threshold=settings['semantic_threshold'],
                            query_embedding=semantic_query_embeddings[segment_index],
                        )
                if res_c:
                    cand_idx, score, _match_type = res_c
                    meta = corpus_metadata[cand_idx]
                    if not accept_semantic_paraphrase(
                        substantive_text or seg.raw_text,
                        meta['raw_text'],
                        score,
                        settings['semantic_threshold'],
                    ):
                        res_c = None

            if res_c:
                cand_idx, score, _match_type = res_c
                meta = corpus_metadata[cand_idx]
                doc_id = meta['doc_id']
                match_found = True
                seg_dict.update({
                    'source_id': doc_id,
                    'source_reference_id': meta.get('reference_id', ''),
                    'source_segment_number': meta.get('segment_number'),
                    'source_title': meta['title'],
                    'source_author': meta['author'],
                    'source_page': meta['page_number'],
                    'source_page_display': f"ص. {meta['page_number']}" if meta['page_number'] else "غير متاح",
                    'matched_text': meta['raw_text'],
                    'score': score,
                    'pct': min(round(score * 100), 100),
                    'status': 'cited' if seg_dict['is_cited'] else 'paraphrased',
                    'match_type': 'CITED SEMANTIC MATCH' if seg_dict['is_cited'] else 'SEMANTIC PARAPHRASE',
                })
                words_by_source[doc_id] += w_count
                pages_by_source[doc_id].add(meta['page_number'])
                source_info[doc_id] = {'title': meta['title'], 'author': meta['author']}

        # Stage 2 lexical evidence is independent from the winner selection:
        # retain credible alternative source spans, but count submitted tokens
        # only once in the later union.  Semantic matches deliberately create no
        # lexical spans and cannot contribute to official coverage.
        if lexical_match_found:
            for candidate in alignment_candidate_indices:
                meta = corpus_metadata[candidate]
                evidence = alignment_evidence(
                    seg.raw_text, meta['raw_text'], meta['doc_id'], min_tokens=2
                )
                if not evidence:
                    continue
                evidence.update({
                    'source_id': meta['doc_id'],
                    'source_reference_id': meta.get('reference_id', ''),
                    'source_title': meta['title'],
                    'source_author': meta.get('author', ''),
                    'source_page': meta.get('page_number'),
                    'source_segment_number': meta.get('segment_number'),
                })
                seg_dict['alignment_evidence'].append(evidence)
            matched_indexes = unique_matched_token_indexes(seg_dict['alignment_evidence'])
            seg_dict['matched_token_indexes'] = sorted(matched_indexes)
            seg_dict['matched_token_count'] = len(matched_indexes)
            seg_dict['alignment_coordinate_status'] = (
                'original_text_offsets' if matched_indexes else 'no_nontrivial_lexical_span'
            )
        elif seg_dict.get('match_type') in ('SEMANTIC PARAPHRASE', 'CITED SEMANTIC MATCH'):
            seg_dict['alignment_coordinate_status'] = 'semantic_no_lexical_coordinates'

        # ── سجل القبول المبدئي: يدخل في النسبة الأكاديمية الأساسية ──
        history_query_embedding = (
            semantic_query_embeddings[segment_index]
            if semantic_query_embeddings is not None else None
        )
        preliminary_match = match_review_history_segment(
            substantive_text or seg.raw_text,
            review_history_index,
            settings,
            {'preliminary_accepted'},
            history_query_embedding,
        )
        if preliminary_match and float(preliminary_match[1]) > float(seg_dict.get('score') or 0):
            meta, score, history_match_type = preliminary_match
            source_key = f"review:{meta['report_id']}"
            is_direct = history_match_type in ('DIRECT COPY', 'NEAR COPY')
            seg_dict.update({
                'source_id': None,
                'source_key': source_key,
                'source_report_id': meta['report_id'],
                'source_review_status': 'preliminary_accepted',
                'source_reference_id': '',
                'source_segment_number': meta.get('segment_number'),
                'source_title': meta['title'],
                'source_author': meta.get('author', ''),
                'source_page': meta.get('page_number'),
                'source_page_display': f"ص. {meta['page_number']}" if meta.get('page_number') else 'غير متاح',
                'matched_text': meta['raw_text'],
                'score': score,
                'pct': min(round(score * 100), 100),
                'status': 'cited' if seg_dict['is_cited'] else ('copied' if is_direct else 'paraphrased'),
                'match_type': (
                    'CITED MATCH' if seg_dict['is_cited'] else
                    ('DIRECT COPY' if is_direct else history_match_type)
                ),
            })
            source_info[source_key] = {
                'title': meta['title'],
                'author': meta.get('author', ''),
            }
            if history_match_type != 'SEMANTIC PARAPHRASE':
                evidence = alignment_evidence(seg.raw_text, meta.get('raw_text', ''), source_key, min_tokens=2)
                if evidence:
                    evidence.update({
                        'source_id': source_key, 'source_report_id': meta['report_id'],
                        'source_review_status': 'preliminary_accepted',
                        'source_title': meta['title'], 'source_author': meta.get('author', ''),
                        'source_page': meta.get('page_number'),
                        'source_segment_number': meta.get('segment_number'),
                    })
                    seg_dict['alignment_evidence'].append(evidence)
                    seg_dict['matched_token_indexes'] = sorted(unique_matched_token_indexes(seg_dict['alignment_evidence']))
                    seg_dict['matched_token_count'] = len(seg_dict['matched_token_indexes'])
                    seg_dict['alignment_coordinate_status'] = 'original_text_offsets'
                elif not seg_dict.get('matched_token_indexes'):
                    seg_dict['alignment_coordinate_status'] = 'no_nontrivial_lexical_span'
            elif not seg_dict.get('matched_token_indexes'):
                seg_dict['alignment_coordinate_status'] = 'semantic_no_lexical_coordinates'

        # ── سجل المرفوضات: تنبيه إعادة تقديم مستقل لا يرفع النسبة الرسمية ──
        rejected_match = match_review_history_segment(
            substantive_text or seg.raw_text,
            review_history_index,
            settings,
            {'rejected'},
            history_query_embedding,
        )
        if rejected_match:
            meta, score, history_match_type = rejected_match
            rejected_evidence = (alignment_evidence(seg.raw_text, meta.get('raw_text', ''),
                f"review:{meta['report_id']}", min_tokens=2)
                if history_match_type != 'SEMANTIC PARAPHRASE' else None)
            seg_dict['rejected_history_match'] = {
                'report_id': meta['report_id'],
                'research_id': meta.get('research_id'),
                'title': meta['title'],
                'author': meta.get('author', ''),
                'page_number': meta.get('page_number'),
                'segment_number': meta.get('segment_number'),
                'matched_text': meta['raw_text'],
                'score': score,
                'pct': min(round(score * 100), 100),
                'match_type': history_match_type,
                'alignment_evidence': rejected_evidence,
                'matched_token_indexes': rejected_evidence['matched_suspicious_token_indexes'] if rejected_evidence else [],
                'alignment_coordinate_status': ('original_text_offsets' if rejected_evidence else
                    'semantic_no_lexical_coordinates' if history_match_type == 'SEMANTIC PARAPHRASE' else
                    'no_nontrivial_lexical_span'),
            }

        processed_segments.append(seg_dict)
        emit('plagiarism_matching', segment_index + 1, len(segments_list))

    emit('paragraph_validation', 0, len(processed_segments))
    # 4. فحص واستبعاد أقسام المراجع الببليوغرافية
    if not pages_data and policy['references']:
        processed_segments, bib_count = filter_bibliography_sections(processed_segments)
    else:
        bib_count = sum(bool(seg.get('is_bibliography')) for seg in processed_segments)

    # Stage 5: bibliography linkage is report enrichment, not a scoring gate.
    bibliography_entries = parse_bibliography_segments(processed_segments) if settings.get('enable_citation_intelligence', True) else []
    for seg in processed_segments:
        if seg.get('is_bibliography'):
            continue
        occurrences = seg.get('citation_occurrences', [])
        if occurrences:
            seg['citation_links'] = link_citations(occurrences, bibliography_entries)
            linked = [link for link in seg['citation_links'] if link['status'] == 'LINKED']
            seg['citation_linkage_status'] = (
                'LINKED' if len(linked) == len(seg['citation_links']) else
                'AMBIGUOUS' if any(link['status'] == 'AMBIGUOUS' for link in seg['citation_links']) else
                'UNRESOLVED'
            )
            # Bibliography linkage says nothing by itself about the local matched
            # source. Keep that uncertainty visible to the reviewer.
            seg['source_verification_status'] = 'NOT_VERIFIED'
        else:
            seg['citation_linkage_status'] = 'NO_CITATION'
            seg['source_verification_status'] = 'NOT_APPLICABLE'

    # Bibliography suppression and citation enrichment can change classification.
    # Publish only here, never from the matching loop.
    for paragraph_id, segment in enumerate(processed_segments, 1):
        if event_callback is not None:
            event_callback({
                'type': 'paragraph_result', 'paragraph_id': paragraph_id,
                'similarity_score': segment['score'], 'status': 'completed',
                'classification': segment['status'],
                'is_bibliography': bool(segment.get('is_bibliography')),
                'page_number': segment.get('page_number'),
                'file_index': segment.get('file_index'),
            })
    emit('results_aggregation', len(processed_segments), len(processed_segments))
    # 5. حساب الإجماليات بدقة رياضية بعد استبعاد المراجع الببليوغرافية
    copied_words = 0
    para_words = 0
    cited_words = 0
    problematic_words = 0
    rejected_history_words = 0
    clean_total_words = 0
    clean_total_tokens = 0
    rejected_history_sources: dict[str, dict] = {}

    # إعادة بناء إحصائيات المصادر بعد استبعاد Bibliography لضمان توافق نسب المصادر مع overall_pct
    words_by_source_clean: dict[int, int] = defaultdict(int)
    pages_by_source_clean: dict[int, set] = defaultdict(set)

    for seg in processed_segments:
        w_cnt = int(seg.get('evaluated_word_count', len(seg['text'].split())) or 0)
        token_count = int(seg.get('evaluated_token_count', len(tokenize_original(seg.get('text', '')))) or 0)

        if seg.get('is_bibliography') or seg.get('status') == 'suppressed':
            # استبعاد المراجع والنصوص التمهيدية غير الموضوعية من البسط
            # والمقام معاً حتى لا ترفع النسبة أو تخفضها بصورة مصطنعة.
            continue

        clean_total_words += w_cnt
        clean_total_tokens += token_count
        # Stage 2 official numerator is the union of aligned submitted tokens
        # for this segment.  Semantic-only evidence remains visible but is zero.
        matched_tokens = len(set(seg.get('matched_token_indexes') or []))
        seg['matched_token_count'] = matched_tokens

        if seg['status'] == 'copied':
            copied_words += matched_tokens
            problematic_words += matched_tokens
        elif seg['status'] == 'paraphrased':
            para_words += matched_tokens
            problematic_words += matched_tokens
        elif seg['status'] == 'cited':
            cited_words += matched_tokens

        rejected_match = seg.get('rejected_history_match')
        if rejected_match:
            rejected_tokens = len(set(rejected_match.get('matched_token_indexes') or []))
            rejected_history_words += rejected_tokens
            existing_rejected = rejected_history_sources.get(rejected_match['report_id'])
            if not existing_rejected:
                rejected_history_sources[rejected_match['report_id']] = {
                    'report_id': rejected_match['report_id'],
                    'title': rejected_match.get('title', ''),
                    'author': rejected_match.get('author', ''),
                    'page_number': rejected_match.get('page_number'),
                    'matched_text': rejected_match.get('matched_text', ''),
                    'max_pct': rejected_match.get('pct', 0),
                    'matched_words': rejected_tokens,
                    'matched_segments_count': 1,
                }
            else:
                existing_rejected['matched_words'] += rejected_tokens
                existing_rejected['matched_segments_count'] += 1
                if rejected_match.get('pct', 0) >= existing_rejected.get('max_pct', 0):
                    existing_rejected['max_pct'] = rejected_match.get('pct', 0)
                    existing_rejected['page_number'] = rejected_match.get('page_number')
                    existing_rejected['matched_text'] = rejected_match.get('matched_text', '')

        # إعادة تجميع كلمات المصادر من النص القابل للتحليل فقط
        source_key = seg.get('source_key') or seg.get('source_id')
        if source_key is not None and seg['status'] in ('copied', 'paraphrased', 'cited'):
            # Attribute official coverage to the selected source. Alternatives
            # remain in alignment_evidence for reviewer inspection and do not
            # inflate the document numerator.
            primary_evidence = [e for e in seg.get('alignment_evidence', []) if e.get('source_id') == source_key]
            source_tokens = (len(unique_matched_token_indexes(primary_evidence)) if primary_evidence
                             else 0 if str(source_key).startswith('review:') else matched_tokens)
            words_by_source_clean[source_key] += source_tokens
            pages_by_source_clean[source_key].add(seg.get('source_page'))

    # Denominator: every non-suppressed, non-bibliography submitted token once.
    # The legacy `total_words` field is retained for display/backward payload
    # compatibility, while percentages use this documented Stage 2 denominator.
    total_safe_words = max(clean_total_tokens, 1)
    matched_total_words = copied_words + para_words + cited_words
    for r_source in rejected_history_sources.values():
        r_source['pct'] = min(round((r_source.get('matched_words', 0) / total_safe_words) * 100, 1), 100.0)

    # ضمان النسب الرياضية الدقيقة: 0 <= % <= 100 و problematic <= overall
    overall_pct = min(round((matched_total_words / total_safe_words) * 100, 1), 100.0)
    problematic_pct = min(round((problematic_words / total_safe_words) * 100, 1), overall_pct)
    copied_pct = min(round((copied_words / total_safe_words) * 100, 1), 100.0)
    paraphrase_pct = min(round((para_words / total_safe_words) * 100, 1), 100.0)
    cited_pct = min(round((cited_words / total_safe_words) * 100, 1), 100.0)
    rejected_history_pct = min(round((rejected_history_words / total_safe_words) * 100, 1), 100.0)

    # 6. تفاصيل المصادر ومنطق الصفحات المسموحة (Phase 8)
    sources_list = []
    exceeded_sources = []
    for s_id, s_words in words_by_source_clean.items():
        s_title = source_info[s_id]['title']
        s_author = source_info[s_id]['author']
        s_pages_set = pages_by_source_clean[s_id]

        allowance = compute_source_allowance(
            source_id=s_id,
            source_title=s_title,
            source_author=s_author,
            matched_words=s_words,
            matched_pages_set=s_pages_set,
            words_per_page=settings['words_per_page'],
            max_allowed_pages=settings['max_allowed_pages_per_source']
        )
        allowance['pct'] = round((s_words / total_safe_words) * 100, 1)
        sources_list.append(allowance)

        if allowance['is_limit_exceeded']:
            exceeded_sources.append(allowance)

    sources_list.sort(key=lambda x: x['matched_words'], reverse=True)

    page_limit_alert = {
        'has_limit_exceeded': len(exceeded_sources) > 0,
        'max_allowed_pages': settings['max_allowed_pages_per_source'],
        'exceeded_sources': exceeded_sources,
        'details': [s['alert_message'] for s in exceeded_sources]
    }

    emit('ai_detection')
    try:
        # No independently validated authorship model is approved. Production
        # analysis stays fail closed even for admins and legacy research flags.
        # Explicit release research diagnostics remain separate from reports.
        ai_analysis = unavailable_analysis(
            settings.get('enable_experimental_ai_writing_analysis', False)
            or settings.get('enable_ai_research_mode', False))
    except Exception as exc:
        logger.error('AI analysis failed; retaining the similarity result: %s', exc, exc_info=True)
        ai_analysis = public_ai_analysis({'reason': 'analysis_error'})

    word_level_matched = int(round((matched_total_words / max(clean_total_tokens, 1)) * clean_total_words)) if clean_total_tokens else 0
    word_ratio_pct = min(round((word_level_matched / max(clean_total_words, 1)) * 100, 1), 100.0) if clean_total_words else 0.0

    emit('final_report_generation')
    with stage('report_assembly', segments=len(processed_segments)):
        return {
            'plagiarism_analysis': {'status': 'completed'},
            'overall_pct': overall_pct,               # النسبة الكلية للاستلال
            'problematic_pct': problematic_pct,       # نسبة الاستلال المشبوهة (غير الموثقة)
            'copied_pct': copied_pct,                 # نسبة النسخ الحرفي
            'paraphrase_pct': paraphrase_pct,         # نسبة إعادة الصياغة
            'cited_pct': cited_pct,                   # نسبة الاقتباس الموثق السليم
            'rejected_history_pct': rejected_history_pct,
            'rejected_history_words': rejected_history_words,
            'rejected_history_matches_count': sum(
                1 for segment in processed_segments if segment.get('rejected_history_match')
            ),
            'rejected_history_sources': sorted(
                rejected_history_sources.values(),
                key=lambda item: item.get('max_pct', 0),
                reverse=True,
            ),
            'total_words': total_words,
            'eligible_words': clean_total_words,
            'excluded_words': max(0, total_words - clean_total_words),
            'matched_eligible_words': matched_total_words,
            'primary_similarity_pct': overall_pct,
            'scoring_version': 'stage2_aligned_token_coverage_v1',
            'coverage_denominator_tokens': clean_total_tokens,
            'coverage_numerator_tokens': matched_total_words,
            'eligible_tokens': clean_total_tokens,
            'matched_eligible_tokens': matched_total_words,
            'token_similarity_pct': overall_pct,
            'word_level_matched_words': word_level_matched,
            'word_ratio_similarity_pct': word_ratio_pct,
            'scoring_breakdown': {
                'metric_primary': 'stage2_aligned_token_coverage',
                'token_coverage': {
                    'numerator_tokens': matched_total_words,
                    'denominator_tokens': clean_total_tokens,
                    'similarity_pct': overall_pct,
                    'formula': 'round((numerator_tokens / denominator_tokens) * 100, 1)'
                },
                'word_count_stats': {
                    'total_words': total_words,
                    'eligible_words': clean_total_words,
                    'excluded_words': max(0, total_words - clean_total_words),
                    'matched_words_estimate': word_level_matched,
                    'word_ratio_similarity_pct': word_ratio_pct
                }
            },
            # Raw Stage 2 coverage remains authoritative. Citation syntax and a
            # bibliography link do not remove a token without explicit review.
            'raw_lexical_similarity_pct': overall_pct,
            'citation_adjusted_similarity_pct': overall_pct,
            'citation_adjustment_applied_tokens': 0,
            'bibliography_entries': bibliography_entries,
            'raw_similarity_evidence': 'lexical aligned tokens only; semantic evidence is non-counting',
            'copied_words': copied_words,
            'paraphrased_words': para_words,
            'cited_words': cited_words,
            'problematic_words': problematic_words,
            'segments': processed_segments,
            'sources': sources_list,
            'cheating': cheating_res,
            'ai_analysis': ai_analysis,
            'page_limit_alert': page_limit_alert,
            'extraction_summary': {
                'total_pages': len(pages_data) if pages_data else 1,
                'readable_pages': (len(pages_data) - len(unreadable_pages)) if pages_data else 1,
                'unreadable_pages_count': len(unreadable_pages),
                'ocr_failures_count': len(ocr_failures),
                'unreadable_pages': unreadable_pages,
                'ocr_failures': ocr_failures,
                'has_unreadable_pages': bool(unreadable_pages),
                'has_ocr_failures': bool(ocr_failures),
                'report_integrity_status': 'requires_review' if (unreadable_pages or ocr_failures) else 'verified',
                'quality_warning': (
                    f"تنبيه تدقيق أكاديمي: التقرير غير مكتمل ويتطلب مراجعة بشرية لوجود صفحات تعذر استخراج نصوصها بالكامل أو تعثر التعرف الضوئي عليها (الصفحات: {', '.join(str(f.get('local_page_number') or f.get('page_number')) for f in (ocr_failures or unreadable_pages))}). لا تُعد هذه الصفحات نصاً أصلياً حتى يتم فحصها يدوياً."
                    if (unreadable_pages or ocr_failures) else None
                ),
            },
            'report_integrity_status': 'requires_review' if (unreadable_pages or ocr_failures) else 'verified',
            'quality_warning': (
                f"تنبيه تدقيق أكاديمي: التقرير غير مكتمل ويتطلب مراجعة بشرية لوجود صفحات تعذر استخراج نصوصها بالكامل أو تعثر التعرف الضوئي عليها (الصفحات: {', '.join(str(f.get('local_page_number') or f.get('page_number')) for f in (ocr_failures or unreadable_pages))}). لا تُعد هذه الصفحات نصاً أصلياً حتى يتم فحصها يدوياً."
                if (unreadable_pages or ocr_failures) else None
            ),
            'unreadable_pages': unreadable_pages,
            'ocr_failures': ocr_failures,
            'ocr_alert': {
                'has_alert': bool(ocr_failures or [p for p in unreadable_pages if p.get('reason') != 'blank_page']),
                'ocr_failures_count': len(ocr_failures),
                'unreadable_pages_count': len(unreadable_pages),
                'failed_pages': [f.get('local_page_number') or f.get('page_number') for f in (ocr_failures or unreadable_pages)],
            },
            'bibliography_segments_count': bib_count,
            'academic_sections': list(sections.values()),
            'academic_exclusions': policy,
            'application_version': versioning.APPLICATION_VERSION,
            'engine_version': versioning.ENGINE_VERSION,
            'detector_version': versioning.DETECTOR_VERSION,
            'citation_engine_version': versioning.CITATION_ENGINE_VERSION,
            'common_text_version': versioning.COMMON_TEXT_HANDLING_VERSION,
            'normalization_version': versioning.NORMALIZATION_VERSION,
            'candidate_retrieval_mode': retrieval_mode,
            'common_text_filter_mode': common_mode,
            'citation_filter_mode': citation_mode,
            'settings_snapshot': dict(settings)
            , 'exact_file_match': {
                'detected': bool(exact_reference_match),
                'method': 'sha256' if exact_reference_match else None
            }
        }
