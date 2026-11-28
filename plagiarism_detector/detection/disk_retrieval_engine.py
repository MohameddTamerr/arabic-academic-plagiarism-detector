# -*- coding: utf-8 -*-
"""
محرك الاسترجاع القرصي الدائم للمجموعات المليونية (Scalable Disk-Backed Retrieval Engine):
- استرجاع معجمي سريع جداً مدعوم بـ SQLite FTS5 BM25 على القرص الصلب مباشرة دون استهلاك RAM.
- استرجاع دلالي عالي الدقة يعتمد على مصفوفة التضمينات الفعالة المحسوبة مسبقاً (E5 Embeddings).
- دمج هجين متوازن عبر خوارزمية (Reciprocal Rank Fusion - RRF) لضمان عدم تفويت أي استلال حرفي أو صياغة دلالية.
- متوافق 100% مع خوارزميات المطابقة الحالية وحساب النسب المئوية في المرحلة A و B و C.
"""

from __future__ import annotations

import re
import math
import logging
from typing import Optional, List, Dict, Any, Tuple, Set

import numpy as np
from sqlalchemy import text

import config
from app.repositories import base_repo
from app.services import embedding_store_service
from plagiarism_detector.scan_timing import timed
from plagiarism_detector.preprocessing.normalizer import normalize_light, normalize_aggressive, get_shingles
from plagiarism_detector.detection.hybrid_retrieval import reciprocal_rank_fusion

logger = logging.getLogger(__name__)

# الكلمات الشائعة التي لا تفيد كمرشح أولي في FTS5
ARABIC_COMMON_STOPWORDS = {
    'في', 'من', 'إلى', 'على', 'عن', 'مع', 'هذا', 'هذه', 'ذلك', 'تلك', 'التي', 'الذي', 'الذين',
    'اللاتي', 'كان', 'كانت', 'يكون', 'أن', 'إن', 'ما', 'لا', 'لم', 'لن', 'ثم', 'أو', 'أم', 'بل',
    'حيث', 'وقد', 'فقد', 'كما', 'بين', 'كل', 'بعض', 'غير', 'نحو', 'خلال', 'ضد', 'حول', 'لدى',
    'عند', 'منذ', 'حتى', 'إذا', 'لو', 'لعل', 'لكن', 'بينما', 'حين', 'هو', 'هي', 'هما', 'هم', 'هن',
    'أنا', 'نحن', 'أنت', 'أنتم', 'تم', 'تمت', 'يتم'
}


class DiskRetrievalEngine:
    """محرك الاسترجاع القرصي الهجين المعتمد على SQLite FTS5 والتضمينات المتجهة."""

    def __init__(self):
        self._meta_cache: Dict[int, Dict[str, Any]] = {}

    def _prepare_fts5_query(self, query_text: str) -> str:
        """تحضير استعلام FTS5 آمن ومنقى من الرموز الخاصة."""
        # تنقية النص واستخراج الكلمات بطول 3 أحرف فأكثر
        norm = normalize_light(query_text)
        words = re.findall(r'[\u0600-\u06FFa-zA-Z0-9]+', norm)
        substantive = [w for w in words if len(w) >= 3 and w not in ARABIC_COMMON_STOPWORDS]

        if not substantive:
            substantive = [w for w in words if len(w) >= 2]

        if not substantive:
            return ""

        # اختيار أفضل الكلمات تمييزاً (حتى 15 كلمة) وصياغتها بنمط OR مع البادئة
        clean_terms = [re.sub(r'[^\w]', '', w) for w in substantive[:15] if re.sub(r'[^\w]', '', w)]
        if not clean_terms:
            return ""

        # استخدام نمط البحث التناوبي مع المطابقة البادئية للكلمات الطويلة
        match_parts = []
        for term in clean_terms:
            if len(term) >= 4:
                match_parts.append(f'"{term}"*')
            else:
                match_parts.append(f'"{term}"')

        return " OR ".join(match_parts)

    @timed('sqlite_fts5', count='candidates')
    def search_lexical_candidates(
        self,
        query_text: str,
        top_k: int = 50,
        allowed_doc_ids: Optional[Set[int]] = None,
        excluded_doc_ids: Optional[Set[int]] = None,
    ) -> List[Tuple[int, float]]:
        """
        استرجاع المرشحين المعجميين من جدول SQLite FTS5 مباشرة من القرص.
        يُعيد: قائمة من (segment_id, score).
        """
        fts_query = self._prepare_fts5_query(query_text)
        if not fts_query:
            return []

        try:
            with base_repo.engine.connect() as conn:
                # استعلام FTS5 مع تصنيف BM25
                query = """
                    SELECT segment_id, document_id, bm25(document_segments_fts) as rank
                    FROM document_segments_fts
                    WHERE document_segments_fts MATCH :query
                    ORDER BY rank ASC
                    LIMIT :fetch_limit
                """
                fetch_limit = max(top_k * 3, 100)
                rows = conn.execute(text(query), {'query': fts_query, 'fetch_limit': fetch_limit}).fetchall()

                results: List[Tuple[int, float]] = []
                for row in rows:
                    sid, doc_id, rank_score = row
                    sid = int(sid)
                    doc_id = int(doc_id)

                    if allowed_doc_ids is not None and doc_id not in allowed_doc_ids:
                        continue
                    if excluded_doc_ids is not None and doc_id in excluded_doc_ids:
                        continue

                    # في FTS5: قيمة bm25 الأقل تعني تطابقاً أقوى (قيم سالبة عادة)
                    score = float(-rank_score) if rank_score else 0.0
                    results.append((sid, score))
                    if len(results) >= top_k:
                        break

                return results
        except Exception as exc:
            logger.debug("تنبيه استعلام FTS5: %s", exc)
            return []

    @timed('disk_semantic_search', count='candidates')
    def search_semantic_candidates(
        self,
        query_embedding: np.ndarray,
        top_k: int = 50,
        allowed_doc_ids: Optional[Set[int]] = None,
        excluded_doc_ids: Optional[Set[int]] = None,
        *,
        corpus_provider=None,
    ) -> List[Tuple[int, float]]:
        """
        استرجاع المرشحين الدلاليين بالضرب النقطي السريع لمصفوفة التضمينات الفعالة.
        يُعيد: قائمة من (segment_id, cosine_score).
        """
        if query_embedding is None or top_k <= 0:
            return []

        try:
            load_corpus = corpus_provider or embedding_store_service.get_active_corpus_embeddings
            matrix, metadata, _ = load_corpus()
            if matrix.shape[0] == 0:
                return []

            q_vec = np.asarray(query_embedding, dtype=np.float32)
            if q_vec.ndim == 2:
                q_vec = q_vec.squeeze(0)

            # ضرب المصفوفات المتوازي فائق السرعة
            scores = matrix @ q_vec

            # تصفية المستندات المسموحة والمستبعدة وترتيب النتائج
            ranked_indices = np.argsort(-scores)

            results: List[Tuple[int, float]] = []
            for local_idx in ranked_indices:
                meta = metadata[local_idx]
                doc_id = meta['doc_id']
                sid = meta['seg_id']

                if allowed_doc_ids is not None and doc_id not in allowed_doc_ids:
                    continue
                if excluded_doc_ids is not None and doc_id in excluded_doc_ids:
                    continue

                score = float(scores[local_idx])
                results.append((sid, score))
                if len(results) >= top_k:
                    break

            return results
        except Exception as exc:
            logger.debug("تنبيه استرجاع التضمين الدلالي: %s", exc)
            return []

    def search_candidates_hybrid(
        self,
        query_text: str,
        query_embedding: Optional[np.ndarray] = None,
        top_k: int = 50,
        allowed_doc_ids: Optional[Set[int]] = None,
        excluded_doc_ids: Optional[Set[int]] = None,
        *,
        corpus_provider=None,
    ) -> List[int]:
        """
        الاسترجاع الهجين المتوازن الذي يدمج القناتين المعجمية والدلالية بـ RRF:
        - يضمن التقاط النسخ الحرفي وشبه الحرفي عبر FTS5.
        - يضمن التقاط إعادة الصياغة المعنوية عبر تضمينات E5 حتى لو اختلفت المفردات تماماً.
        - يُعيد قائمة بمعرفات المقاطع المرشحة مرتبة حسب الأولوية.
        """
        lexical_results = self.search_lexical_candidates(
            query_text=query_text,
            top_k=top_k,
            allowed_doc_ids=allowed_doc_ids,
            excluded_doc_ids=excluded_doc_ids
        )
        lexical_sids = [sid for sid, _ in lexical_results]

        # إذا توفر متجه التضمين الدلالي، قم بالدمج الهجين
        if query_embedding is not None:
            semantic_results = self.search_semantic_candidates(
                query_embedding=query_embedding,
                top_k=top_k,
                allowed_doc_ids=allowed_doc_ids,
                excluded_doc_ids=excluded_doc_ids,
                corpus_provider=corpus_provider,
            )
            semantic_sids = [sid for sid, _ in semantic_results]

            # دمج القناتين عبر خوارزمية Reciprocal Rank Fusion
            if lexical_sids and semantic_sids:
                fused = reciprocal_rank_fusion(
                    {'lexical': lexical_sids, 'semantic': semantic_sids},
                    top_k=top_k,
                    rrf_k=60
                )
                return fused
            elif semantic_sids:
                return semantic_sids[:top_k]

        return lexical_sids[:top_k]

    def get_segments_metadata_batch(self, segment_ids: List[int]) -> List[Dict[str, Any]]:
        """
        جلب البيانات الوصفية للمقاطع المرشحة بدفعة واحدة من قاعدة البيانات.
        """
        if not segment_ids:
            return []

        # جلب البيانات من الكاش المحلي أو قاعدة البيانات
        missing_ids = [sid for sid in segment_ids if sid not in self._meta_cache]
        if missing_ids:
            with base_repo.engine.connect() as conn:
                chunk_size = 900
                for i in range(0, len(missing_ids), chunk_size):
                    chunk = missing_ids[i:i + chunk_size]
                    p_holders = ','.join(str(int(sid)) for sid in chunk)
                    query = f"""
                        SELECT
                            s.id, s.document_id, s.page_number, s.segment_number,
                            s.raw_text, s.normalized_text,
                            d.title, d.author, d.reference_id
                        FROM document_segments s
                        JOIN documents d ON d.id = s.document_id
                        WHERE s.id IN ({p_holders})
                    """
                    rows = conn.execute(text(query)).fetchall()
                    for r in rows:
                        sid, doc_id, p_num, s_num, raw_t, norm_t, title, author, ref_id = r
                        self._meta_cache[sid] = {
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

        # ترتيب النتائج بنفس ترتيب segment_ids المدخلة
        ordered = []
        for sid in segment_ids:
            if sid in self._meta_cache:
                ordered.append(self._meta_cache[sid])
        return ordered


# Singleton instance
_GLOBAL_DISK_ENGINE = None


def get_disk_retrieval_engine() -> DiskRetrievalEngine:
    """استرجاع الكائن الموحد لمحرك الاسترجاع القرصي."""
    global _GLOBAL_DISK_ENGINE
    if _GLOBAL_DISK_ENGINE is None:
        _GLOBAL_DISK_ENGINE = DiskRetrievalEngine()
    return _GLOBAL_DISK_ENGINE
