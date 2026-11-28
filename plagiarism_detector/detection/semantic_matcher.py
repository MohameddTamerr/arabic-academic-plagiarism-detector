# -*- coding: utf-8 -*-
"""
المرحلة C: محرك التشابه الدلالي المحلي فائق الخفة (Stage C - Lightweight Offline Semantic Matcher):
- اختياري بالكامل (قابل للتفعيل أو التعطيل عبر الإعدادات ENABLE_SEMANTIC_MODEL).
- يعمل 100% أوفلاين على المعالج (CPU-Only) عبر FastEmbed / ONNX Runtime بدون استهلاك للإنترنت.
- يُخزِّن التضمينات (Embeddings Cache) محلياً لتفادي إعادة الحساب.
- يُوسم دائمًا بـ "تشابه دلالي / احتمال إعادة صياغة" ولا يُعتبر وحده سرقة مؤكدة.
"""

import os
import logging
from typing import Optional
import numpy as np

import config
from plagiarism_detector.scan_timing import timed

logger = logging.getLogger(__name__)

_EMBEDDER = None
_IS_AVAILABLE = False
_EMBEDDING_CACHE: dict[str, np.ndarray] = {}


def _required_model_files() -> list:
    """Return the exact bundled assets required for air-gapped inference."""
    snapshot_dir = config.SEMANTIC_MODEL_PATH / 'snapshots'
    model_root = snapshot_dir / config.SEMANTIC_MODEL_REVISION
    return [
        model_root / config.SEMANTIC_MODEL_FILE,
        model_root / 'config.json',
        model_root / 'tokenizer.json',
        model_root / 'tokenizer_config.json',
        model_root / 'special_tokens_map.json',
        model_root / 'sentencepiece.bpe.model',
    ]


def check_semantic_model_availability() -> dict:
    """
    التحقق من توفر حزم ونماذج التضمين الدلالي أوفلاين على القرص المحلي حصراً.
    يمنع منعاً باتاً تنزيل أي نموذج تلقائياً من الإنترنت أثناء التشغيل.
    """
    try:
        import fastembed
    except ImportError:
        return {
            'available': False,
            'reason': 'مكتبة fastembed غير مثبتة في البيئة الحالية (ثبت requirements-semantic.txt عند الرغبة).'
        }

    model_path = config.SEMANTIC_MODEL_PATH
    missing_files = [path for path in _required_model_files() if not path.is_file()]
    if missing_files:
        return {
            'available': False,
            'reason': (
                f"ملفات النموذج الدلالي المحلي غير مكتملة: {model_path}. "
                "المنظومة تعمل 100% أوفلاين ولن تقوم بتحميل أي ملفات من الإنترنت تلقائياً. "
                "يرجى وضع ملفات نموذج FastEmbed/ONNX يدوياً في هذا المسار لتفعيل الكشف الدلالي."
            ),
            'missing_files': [str(path) for path in missing_files],
        }

    return {
        'available': True,
        'reason': f"النموذج الدلالي المحلي مثبت ومتاح في المسار: {model_path}",
        'identifier': config.SEMANTIC_MODEL_IDENTIFIER,
        'version': config.SEMANTIC_MODEL_VERSION,
        'backend': 'FastEmbed / ONNX Runtime CPU INT8',
        'offline': True,
    }


def get_embedder():
    """
    تهيئة نموذج FastEmbed أوفلاين فقط إذا كانت ملفاته مثبتة محلياً على القرص.
    لا يقوم بالاتصال بالإنترنت أو Hugging Face إطلاقاً.
    """
    global _EMBEDDER, _IS_AVAILABLE
    if _EMBEDDER is not None:
        return _EMBEDDER

    # فحص صارم: إذا لم تكن ملفات النموذج موجودة على القرص، لا تحاول التحميل من الإنترنت
    model_path = config.SEMANTIC_MODEL_PATH
    if not check_semantic_model_availability().get('available'):
        logger.info(f"النموذج الدلالي غير مثبت محلياً في {model_path} - العمل مستمر بنمط TF-IDF + Jaccard دون إنترنت.")
        _IS_AVAILABLE = False
        return None

    try:
        os.environ.setdefault('HF_HUB_OFFLINE', '1')
        os.environ.setdefault('TRANSFORMERS_OFFLINE', '1')
        from fastembed import TextEmbedding
        from fastembed.common.model_description import ModelSource, PoolingType

        # Register the bundled generic INT8 E5 build explicitly.  FastEmbed's
        # built-in catalogue does not currently include multilingual-e5-small.
        try:
            TextEmbedding.add_custom_model(
                model=config.SEMANTIC_MODEL_NAME,
                pooling=PoolingType.MEAN,
                normalization=True,
                sources=ModelSource(hf=config.SEMANTIC_MODEL_IDENTIFIER),
                dim=384,
                model_file=config.SEMANTIC_MODEL_FILE,
                description='Offline generic INT8 multilingual E5 small',
                license='mit',
                size_in_gb=0.14,
            )
        except ValueError as exc:
            if 'already registered' not in str(exc).lower():
                raise

        _EMBEDDER = TextEmbedding(
            model_name=config.SEMANTIC_MODEL_NAME,
            cache_dir=str(config.MODELS_DIR),
            local_files_only=True,
            threads=max(1, min(4, os.cpu_count() or 1)),
        )
        _IS_AVAILABLE = True
        return _EMBEDDER
    except Exception as e:
        logger.warning(f"تعذر تحميل النموذج الدلالي من المسار المحلي {model_path}: {e}")
        _IS_AVAILABLE = False
        return None


def compute_embeddings(texts: list[str], role: str = 'query', batch_size: int = 32) -> Optional[np.ndarray]:
    """Compute normalized E5 embeddings with the required query/passage prefix and in-scan caching."""
    global _EMBEDDING_CACHE
    embedder = get_embedder()
    if embedder is None or not texts:
        return None
    try:
        if role not in {'query', 'passage'}:
            raise ValueError("role must be either 'query' or 'passage'")
        prefix = (
            config.SEMANTIC_QUERY_PREFIX
            if role == 'query'
            else config.SEMANTIC_PASSAGE_PREFIX
        )

        results: list[Optional[np.ndarray]] = [None] * len(texts)
        missing_indices: list[int] = []
        missing_prepared: list[str] = []

        for idx, text in enumerate(texts):
            clean_t = str(text or '').strip()
            cache_key = f"{role}:{clean_t}"
            cached_vec = _EMBEDDING_CACHE.get(cache_key)
            if cached_vec is not None:
                results[idx] = cached_vec
            else:
                missing_indices.append(idx)
                prepared = clean_t if clean_t.startswith(prefix) else f'{prefix}{clean_t}'
                missing_prepared.append(prepared)

        if missing_prepared:
            # FastEmbed returns an iterator of normalized NumPy vectors.
            computed_iter = embedder.embed(missing_prepared, batch_size=batch_size)
            for m_pos, vec in enumerate(computed_iter):
                orig_idx = missing_indices[m_pos]
                vec_arr = np.asarray(vec, dtype=np.float32)
                norm = np.linalg.norm(vec_arr)
                if norm > 0:
                    vec_arr /= norm
                results[orig_idx] = vec_arr
                clean_t = str(texts[orig_idx] or '').strip()
                _EMBEDDING_CACHE[f"{role}:{clean_t}"] = vec_arr

        return np.array(results, dtype=np.float32)
    except Exception as e:
        logger.warning(f"فشل حساب التضمين الدلالي: {e}")
        return None


def fast_batch_vector_search(
    query_embeddings: np.ndarray,
    corpus_embeddings: np.ndarray,
    top_k: int = 50,
    candidate_indices: Optional[list[int]] = None,
) -> tuple[np.ndarray, np.ndarray]:
    """
    High-Performance Batched Cosine Vector Search:
    - Calculates dot product matrix S = Q @ C.T in a single BLAS GEMM call.
    - Extracts top-k candidates for ALL queries simultaneously using np.argpartition.
    - Preserves exact cosine similarity scores.
    """
    Q = np.asarray(query_embeddings, dtype=np.float32)
    if Q.ndim == 1:
        Q = Q.reshape(1, -1)

    num_queries = Q.shape[0]
    if num_queries == 0 or corpus_embeddings is None:
        return np.zeros((num_queries, 0), dtype=np.intp), np.zeros((num_queries, 0), dtype=np.float32)

    if candidate_indices is not None:
        cand_idx_arr = np.asarray(candidate_indices, dtype=np.intp)
        C = np.asarray(corpus_embeddings)[cand_idx_arr]
    else:
        cand_idx_arr = None
        C = np.asarray(corpus_embeddings, dtype=np.float32)

    num_corpus = C.shape[0]
    if num_corpus == 0:
        return np.zeros((num_queries, 0), dtype=np.intp), np.zeros((num_queries, 0), dtype=np.float32)

    effective_k = min(top_k, num_corpus)

    # Unit normalization check (fast dot-product for pre-normalized vectors)
    q_norms = np.linalg.norm(Q, axis=1, keepdims=True)
    c_norms = np.linalg.norm(C, axis=1, keepdims=True)
    q_is_norm = np.all(np.abs(q_norms - 1.0) < 1e-3)
    c_is_norm = np.all(np.abs(c_norms - 1.0) < 1e-3)

    if q_is_norm and c_is_norm:
        S = Q @ C.T
    else:
        q_clean = Q / np.maximum(q_norms, 1e-10)
        c_clean = C / np.maximum(c_norms, 1e-10)
        S = q_clean @ c_clean.T

    if effective_k < num_corpus:
        partition_idx = np.argpartition(-S, effective_k - 1, axis=1)[:, :effective_k]
        top_scores = np.take_along_axis(S, partition_idx, axis=1)
        sorted_order = np.argsort(-top_scores, axis=1)
        local_top_indices = np.take_along_axis(partition_idx, sorted_order, axis=1)
        top_scores = np.take_along_axis(top_scores, sorted_order, axis=1)
    else:
        sorted_order = np.argsort(-S, axis=1)
        local_top_indices = sorted_order
        top_scores = np.take_along_axis(S, sorted_order, axis=1)

    if cand_idx_arr is not None:
        global_top_indices = cand_idx_arr[local_top_indices]
    else:
        global_top_indices = local_top_indices

    return global_top_indices, top_scores


@timed('semantic_candidate_ranking', count='candidates')
def rank_semantic_candidates(
    query_embedding: Optional[np.ndarray],
    corpus_embeddings: Optional[np.ndarray],
    candidate_indices: Optional[list[int]] = None,
    top_k: int = 50,
) -> list[tuple[int, float]]:
    """Rank semantic candidates with high-performance vector search."""
    if query_embedding is None or corpus_embeddings is None or top_k <= 0:
        return []
    try:
        top_idx, top_sc = fast_batch_vector_search(
            query_embeddings=query_embedding,
            corpus_embeddings=corpus_embeddings,
            top_k=top_k,
            candidate_indices=candidate_indices,
        )
        if len(top_idx) == 0:
            return []
        return [(int(idx), float(score)) for idx, score in zip(top_idx[0], top_sc[0])]
    except Exception as exc:
        logger.debug("تعذر ترتيب المرشحين الدلاليين: %s", exc)
        return []

@timed('semantic_search_batch', count='segments')
def batch_match_semantic_similarity(
    query_embeddings: np.ndarray,
    candidate_indices: list[int],
    corpus_embeddings: Optional[np.ndarray],
    threshold: float = 0.70,
) -> list[Optional[tuple[int, float, str]]]:
    """
    Match a batch of query embeddings with the same exact cosine rule used by
    ``match_semantic_similarity``.

    The corpus slice and its norms are prepared once for the whole batch, then
    NumPy performs one matrix multiplication.  This preserves the selected
    candidate and threshold semantics while avoiding a full corpus scan for
    every individual document segment.
    """
    threshold = max(float(threshold), float(config.SEMANTIC_MODEL_MIN_SCORE))
    queries = np.asarray(query_embeddings)
    if queries.ndim == 1:
        queries = queries.reshape(1, -1)

    query_count = int(queries.shape[0]) if queries.ndim == 2 else 0
    if query_count == 0:
        return []
    if corpus_embeddings is None or not candidate_indices:
        return [None] * query_count

    try:
        candidate_array = np.asarray(candidate_indices, dtype=np.intp)
        candidate_vectors = np.asarray(corpus_embeddings)[candidate_array]
        if candidate_vectors.ndim != 2 or queries.shape[1] != candidate_vectors.shape[1]:
            return [None] * query_count

        dot_products = np.matmul(queries, candidate_vectors.T)
        query_norms = np.linalg.norm(queries, axis=1)
        candidate_norms = np.linalg.norm(candidate_vectors, axis=1)
        denominators = query_norms[:, None] * candidate_norms[None, :]
        denominators[denominators == 0] = 1e-10
        similarities = dot_products / denominators

        best_local_indices = np.argmax(similarities, axis=1)
        best_scores = similarities[np.arange(query_count), best_local_indices]
        results: list[Optional[tuple[int, float, str]]] = []
        for query_idx, (local_idx, score) in enumerate(zip(best_local_indices, best_scores)):
            numeric_score = float(score)
            # BLAS may differ from one-vector np.dot by a few last decimal
            # places. Re-run only threshold-borderline rows through the
            # established scalar path so classification cannot flip there.
            if abs(numeric_score - threshold) <= 1e-6:
                results.append(match_semantic_similarity(
                    query_text='',
                    candidate_indices=candidate_indices,
                    corpus_texts=[],
                    corpus_embeddings=corpus_embeddings,
                    threshold=threshold,
                    query_embedding=queries[query_idx],
                ))
                continue
            if numeric_score >= threshold:
                results.append((
                    int(candidate_array[int(local_idx)]),
                    numeric_score,
                    'SEMANTIC SIMILARITY / POSSIBLE PARAPHRASE',
                ))
            else:
                results.append(None)
        return results
    except Exception as e:
        logger.debug(f"خطأ في المقارنة الدلالية المجمعة: {e}")
        return [None] * query_count


@timed('semantic_search')
def match_semantic_similarity(
    query_text: str,
    candidate_indices: list[int],
    corpus_texts: list[str],
    corpus_embeddings: Optional[np.ndarray],
    threshold: float = 0.70,
    query_embedding: Optional[np.ndarray] = None,
) -> Optional[tuple[int, float, str]]:
    """
    مقارنة دلالية بين جملة البحث والمرشحين.
    ترجع: (أفضل مؤشر مرشح، درجة التشابه من 0 إلى 1، وسم نوع التطابق).
    """
    threshold = max(float(threshold), float(config.SEMANTIC_MODEL_MIN_SCORE))
    if corpus_embeddings is None or not candidate_indices:
        return None

    if query_embedding is None:
        q_embed = compute_embeddings([query_text])
        if q_embed is None:
            return None
        query_embedding = q_embed[0]

    try:
        q_vec = query_embedding
        cand_vectors = corpus_embeddings[candidate_indices]

        # Cosine similarity للمتجهات الطبيعية
        dot_products = np.dot(cand_vectors, q_vec)
        norms = np.linalg.norm(cand_vectors, axis=1) * np.linalg.norm(q_vec)
        norms[norms == 0] = 1e-10
        sims = dot_products / norms

        best_cand_idx = int(np.argmax(sims))
        best_score = float(sims[best_cand_idx])

        if best_score >= threshold:
            global_idx = candidate_indices[best_cand_idx]
            return global_idx, best_score, 'SEMANTIC SIMILARITY / POSSIBLE PARAPHRASE'
    except Exception as e:
        logger.debug(f"خطأ في المقارنة الدلالية: {e}")

    return None
