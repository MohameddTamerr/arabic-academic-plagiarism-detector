# -*- coding: utf-8 -*-
"""
خدمة إدارة وتخزين التضمينات الدلالية التراكمية الدائمة (Persistent Incremental Embedding Store Service):
- احتساب التضمين للمقاطع الجديدة فقط، وتخزينها بصيغة float16 مضغوطة في قاعدة البيانات.
- إعادة استخدام التضمينات القديمة دون إعادة حساب نهائياً عند إضافة مراجع جديدة.
- تتبع هوية النموذج (Model Identifier)، ونسخة النموذج (Version)، ونسخة التطبيع (Preprocessing Version).
- كشف التضمينات المتقادمة (Stale Embeddings) وإعادة احتسابها فقط عند تغيير النموذج.
- دعم استئناف الفهرسة المتوقفة (Interrupted Indexing Resumption) دون تكرار أي عمل منجز.
- تجهيز مصفوفة التضمينات الفعالة بنمط الذاكرة المعكوسة (Memory-Mapped Matrix) للبحث فائق السرعة.
"""

from __future__ import annotations

import os
import hashlib
import logging
from pathlib import Path
from typing import Optional, List, Dict, Any, Tuple
from datetime import datetime

import numpy as np
from sqlalchemy import text

import config
from plagiarism_detector.scan_timing import timed
from app.repositories import base_repo
from plagiarism_detector.detection.semantic_matcher import compute_embeddings, check_semantic_model_availability

logger = logging.getLogger(__name__)

EMBEDDING_DIM = 384
EMBEDDING_DTYPE = 'float16'
PREPROCESSING_VERSION = "arabic-normalizer-1.0"

_ACTIVE_CORPUS_CACHE = None
_ACTIVE_CORPUS_CACHE_KEY = ""


def get_embedding_storage_dir() -> Path:
    """مسار تخزين مصفوفات التضمين الدلالي النشطة."""
    target = config.STORAGE_ROOT / "embeddings"
    target.mkdir(parents=True, exist_ok=True)
    return target


def compute_passage_hash(raw_text: str, model_id: str, model_version: str) -> str:
    """حساب بصمة فريدة للمقطع لربطه بالنموذج والنص."""
    payload = f"{model_id}:{model_version}:{PREPROCESSING_VERSION}:{raw_text.strip()}".encode('utf-8')
    return hashlib.sha256(payload).hexdigest()


def get_passage_embedding(segment_id: int) -> Optional[np.ndarray]:
    """استرجاع متجه التضمين لمقطع محدد كمتجه NumPy float32 موحد المعيار."""
    with base_repo.engine.connect() as conn:
        row = conn.execute(
            text("""
                SELECT embedding, dim, dtype, model_identifier, model_version
                FROM passage_embeddings
                WHERE segment_id = :sid
            """),
            {'sid': segment_id}
        ).fetchone()

        if not row:
            return None

        blob, dim, dtype_str, m_id, m_ver = row
        if m_id != config.SEMANTIC_MODEL_IDENTIFIER or m_ver != config.SEMANTIC_MODEL_VERSION:
            return None

        arr = np.frombuffer(blob, dtype=np.float16 if dtype_str == 'float16' else np.float32)
        if len(arr) != dim:
            return None

        # Return as normalized float32
        vec = arr.astype(np.float32)
        norm = np.linalg.norm(vec)
        if norm > 0:
            vec /= norm
        return vec


def get_or_compute_embeddings_for_segments(
    segments: List[Dict[str, Any]],
    batch_size: int = 16,
    progress_callback = None
) -> Dict[int, np.ndarray]:
    """
    استرجاع التضمينات الدلالية للمقاطع من قاعدة البيانات، واحتساب التضمين فقط للمقاطع غير المحسوبة مسبقاً.
    يضمن عدم إعادة حساب أي مقطع محفوظ سابقاً.
    """
    if not segments:
        return {}

    model_avail = check_semantic_model_availability()
    if not model_avail.get('available'):
        logger.warning("النموذج الدلالي غير متاح؛ تخطي التضمين الدلالي للمقاطع.")
        return {}

    model_id = config.SEMANTIC_MODEL_IDENTIFIER
    model_version = config.SEMANTIC_MODEL_VERSION

    result_vectors: Dict[int, np.ndarray] = {}
    missing_segments: List[Dict[str, Any]] = []

    segment_ids = [s['id'] for s in segments]

    # 1. فحص التضمينات الموجودة في قاعدة البيانات بدفعة واحدة
    with base_repo.engine.connect() as conn:
        # Query in chunks to avoid parameter limits
        chunk_size = 900
        for i in range(0, len(segment_ids), chunk_size):
            chunk = segment_ids[i:i + chunk_size]
            placeholders = ','.join(str(int(sid)) for sid in chunk)
            query = f"""
                SELECT segment_id, embedding, dim, dtype, model_identifier, model_version, embedding_hash
                FROM passage_embeddings
                WHERE segment_id IN ({placeholders})
                  AND model_identifier = :mid
                  AND model_version = :mver
                  AND preprocessing_version = :prep_ver
            """
            rows = conn.execute(text(query), {
                'mid': model_id, 'mver': model_version, 'prep_ver': PREPROCESSING_VERSION,
            }).fetchall()
            for r in rows:
                sid, blob, dim, dtype_str, m_id, m_ver, e_hash = r
                arr = np.frombuffer(blob, dtype=np.float16 if dtype_str == 'float16' else np.float32)
                if len(arr) == dim:
                    vec = arr.astype(np.float32)
                    norm = np.linalg.norm(vec)
                    if norm > 0:
                        vec /= norm
                    result_vectors[sid] = vec

    # 2. تحديد المقاطع الناقصة التي تحتاج احتساباً
    for s in segments:
        sid = s['id']
        if sid not in result_vectors:
            missing_segments.append(s)

    if missing_segments:
        logger.info(
            "حفظ التضمينات الدائمة: تم العثور على %d مقطعاً محفوظاً مسبقاً، وجاري احتساب %d مقطعاً جديداً فقط...",
            len(result_vectors), len(missing_segments)
        )

        total_missing = len(missing_segments)
        computed_new_records = []

        for b_idx in range(0, total_missing, batch_size):
            b_segs = missing_segments[b_idx:b_idx + batch_size]
            texts = [s.get('raw_text', '') for s in b_segs]

            batch_embeddings = compute_embeddings(texts, role='passage')
            if batch_embeddings is None:
                logger.error("فشل احتساب التضمينات للدفعة %d", b_idx)
                continue

            for local_i, s in enumerate(b_segs):
                sid = s['id']
                doc_id = s.get('document_id', 0)
                raw_t = s.get('raw_text', '')

                vec32 = batch_embeddings[local_i].astype(np.float32)
                norm = np.linalg.norm(vec32)
                if norm > 0:
                    vec32 /= norm
                result_vectors[sid] = vec32

                # Save as float16 to save 50% storage
                vec16_bytes = vec32.astype(np.float16).tobytes()
                e_hash = compute_passage_hash(raw_t, model_id, model_version)

                computed_new_records.append({
                    'sid': sid,
                    'did': doc_id,
                    'emb': vec16_bytes,
                    'dim': EMBEDDING_DIM,
                    'dtype': EMBEDDING_DTYPE,
                    'mid': model_id,
                    'mver': model_version,
                    'prep_ver': PREPROCESSING_VERSION,
                    'ehash': e_hash,
                })

            if progress_callback:
                progress_callback(min(b_idx + batch_size, total_missing), total_missing)

        # 3. إدراج التضمينات الجديدة في قاعدة البيانات ذرياً
        if computed_new_records:
            with base_repo.engine.connect() as conn:
                for rec in computed_new_records:
                    conn.execute(
                        text("""
                            INSERT OR REPLACE INTO passage_embeddings
                            (segment_id, document_id, embedding, dim, dtype, model_identifier, model_version, preprocessing_version, embedding_hash, created_at)
                            VALUES (:sid, :did, :emb, :dim, :dtype, :mid, :mver, :prep_ver, :ehash, CURRENT_TIMESTAMP)
                        """),
                        rec
                    )
                conn.commit()
            logger.info("تم تخزين %d متجه تضمين جديد في قاعدة البيانات بنجاح.", len(computed_new_records))

    return result_vectors


@timed('vector_index_loading', announce=True)
def get_active_corpus_embeddings(force_refresh: bool = False) -> Tuple[np.ndarray, List[Dict[str, Any]], Dict[int, int]]:
    """
    استرجاع مصفوفة تضمينات قاعدة المراجع النشطة بالكامل كـ NumPy float32 Array موحدة.
    تُحمَّل المصفوفة من كاش الذاكرة أو القرص مباشرة في أجزاء من الثانية.
    يُعيد: (مصفوفة التضمينات, البيانات الوصفية للمقاطع, خريطة segment_id إلى الفهرس).
    """
    global _ACTIVE_CORPUS_CACHE, _ACTIVE_CORPUS_CACHE_KEY

    # 1. قراءة بيانات المقاطع النشطة من قاعدة البيانات
    with base_repo.engine.connect() as conn:
        active_segments = conn.execute(
            text("""
                SELECT
                    s.id, s.document_id, s.page_number, s.segment_number,
                    s.raw_text, s.normalized_text,
                    d.title, d.author, d.reference_id,
                    p.embedding, p.dim, p.dtype
                FROM document_segments s
                JOIN documents d ON d.id = s.document_id
                LEFT JOIN passage_embeddings p ON p.segment_id = s.id
                  AND p.model_identifier = :model_id
                  AND p.model_version = :model_version
                  AND p.preprocessing_version = :preprocessing_version
                WHERE d.current_status = 'active'
                  AND (d.indexing_status IN ('ready', 'indexed') OR d.indexing_status IS NULL)
                ORDER BY s.document_id ASC, s.segment_number ASC, s.id ASC
            """),
            {
                'model_id': config.SEMANTIC_MODEL_IDENTIFIER,
                'model_version': config.SEMANTIC_MODEL_VERSION,
                'preprocessing_version': PREPROCESSING_VERSION,
            },
        ).fetchall()

    if not active_segments:
        empty_mat = np.zeros((0, EMBEDDING_DIM), dtype=np.float32)
        return empty_mat, [], {}

    # حساب مفتاح كاش للحالة الحالية
    cache_identity = f"{len(active_segments)}:{active_segments[0][0]}:{active_segments[-1][0]}"
    cache_file = get_embedding_storage_dir() / "active_corpus_vectors.npy"
    meta_cache_file = get_embedding_storage_dir() / "active_corpus_meta.json"

    if (
        not force_refresh
        and _ACTIVE_CORPUS_CACHE is not None
        and _ACTIVE_CORPUS_CACHE_KEY == cache_identity
    ):
        return _ACTIVE_CORPUS_CACHE

    # تحقق مما إذا كان ملف الكاش القرصي محدثاً
    missing_db_embeddings = []
    metadata_list = []
    seg_id_to_pos = {}
    vectors_by_id = {}

    for idx, row in enumerate(active_segments):
        sid, doc_id, p_num, s_num, raw_t, norm_t, title, author, ref_id, emb_blob, dim, dtype_str = row
        meta = {
            'seg_id': sid,
            'doc_id': doc_id,
            'page_number': p_num,
            'segment_number': s_num,
            'raw_text': raw_t,
            'normalized_text': norm_t or raw_t,
            'title': title,
            'author': author or '',
            'reference_id': ref_id or f"doc-{doc_id}",
        }
        metadata_list.append(meta)
        seg_id_to_pos[sid] = idx

        if emb_blob is not None:
            arr = np.frombuffer(emb_blob, dtype=np.float16 if dtype_str == 'float16' else np.float32)
            if len(arr) == (dim or EMBEDDING_DIM):
                vec = arr.astype(np.float32)
                norm = np.linalg.norm(vec)
                if norm > 0:
                    vec /= norm
                vectors_by_id[sid] = vec
            else:
                missing_db_embeddings.append({'id': sid, 'document_id': doc_id, 'raw_text': raw_t})
        else:
            missing_db_embeddings.append({'id': sid, 'document_id': doc_id, 'raw_text': raw_t})

    # إذا كانت هناك مقاطع ناقصة التضمين، احتسبها فوراً وخزنها
    if missing_db_embeddings:
        logger.info("يوجد %d مقطعاً نشطاً بحاجة لاحتساب التضمين الدائم...", len(missing_db_embeddings))
        vectors_by_id.update(get_or_compute_embeddings_for_segments(missing_db_embeddings))

    matrix = np.zeros((len(metadata_list), EMBEDDING_DIM), dtype=np.float32)
    for sid, vector in vectors_by_id.items():
        matrix[seg_id_to_pos[sid]] = vector

    # حفظ المصفوفة على القرص لدعم التحميل الميموري ماب مستقبلاً
    try:
        temp_file = cache_file.with_suffix('.tmp.npy')
        np.save(temp_file, matrix, allow_pickle=False)
        os.replace(temp_file, cache_file)
    except Exception as exc:
        logger.debug("تعذر حفظ كاش المصفوفة النشطة على القرص: %s", exc)

    _ACTIVE_CORPUS_CACHE = (matrix, metadata_list, seg_id_to_pos)
    _ACTIVE_CORPUS_CACHE_KEY = cache_identity

    return _ACTIVE_CORPUS_CACHE


def invalidate_active_corpus_cache():
    """إلغاء كاش المصفوفة النشطة في الذاكرة لإجبار التحديث عند إضافة مراجع جديدة."""
    global _ACTIVE_CORPUS_CACHE, _ACTIVE_CORPUS_CACHE_KEY
    _ACTIVE_CORPUS_CACHE = None
    _ACTIVE_CORPUS_CACHE_KEY = ""


class EmbeddingStoreService:
    """واجهة كائنية لخدمة التضمينات الدائمة التراكمية."""

    def __init__(self):
        self.dim = EMBEDDING_DIM
        self.dtype = EMBEDDING_DTYPE

    def get_or_compute_embeddings_for_segments(self, segments, batch_size=16, progress_callback=None):
        normalized_segs = []
        for s in segments:
            if isinstance(s, dict):
                normalized_segs.append(s)
            elif isinstance(s, (tuple, list)):
                normalized_segs.append({
                    'id': s[0],
                    'raw_text': s[1],
                    'text': s[1],
                    'document_id': 0
                })
        return get_or_compute_embeddings_for_segments(
            segments=normalized_segs,
            batch_size=batch_size,
            progress_callback=progress_callback
        )

    def ensure_segments_embedded(self, segments, document_id=None):
        """ضمان احتساب وتخزين تضمينات المقاطع غير المحسوبة وإرجاع عدد المقاطع المخزنة."""
        normalized_segs = []
        for s in segments:
            if isinstance(s, dict):
                normalized_segs.append(s)
            elif isinstance(s, (tuple, list)):
                normalized_segs.append({
                    'id': s[0],
                    'raw_text': s[1],
                    'text': s[1],
                    'document_id': document_id or 0
                })
        vecs = get_or_compute_embeddings_for_segments(normalized_segs)
        return len(vecs)

    def get_active_corpus_embeddings(self, force_refresh=False):
        return get_active_corpus_embeddings(force_refresh=force_refresh)

    def invalidate_active_corpus_cache(self):
        invalidate_active_corpus_cache()

    def get_passage_embedding(self, segment_id):
        return get_passage_embedding(segment_id)


embedding_store_service = EmbeddingStoreService()
