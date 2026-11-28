# -*- coding: utf-8 -*-
"""Match submitted passages against preliminary/rejected report history."""

from functools import cache
import hashlib
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import BadZipFile

import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from plagiarism_detector.scan_timing import stage
import config

from plagiarism_detector.detection.evidence_gate import (
    accept_exact_or_near_copy,
    accept_lexical_paraphrase,
    accept_semantic_paraphrase,
)
from plagiarism_detector.detection.semantic_matcher import compute_embeddings, match_semantic_similarity
from plagiarism_detector.detection.shingle_matcher import match_exact_or_near_copy
from plagiarism_detector.detection.tfidf_matcher import LocalTfidfBounds, match_lexical_paraphrase
from plagiarism_detector.preprocessing.normalizer import (
    get_shingles,
    normalize_aggressive,
    normalize_light,
)


def _review_history_embeddings(texts: list[str], progress_callback=None) -> np.ndarray | None:
    """Checkpoint inference by batch and reuse the last complete model-specific matrix."""
    if not texts:
        return None
    digest = hashlib.sha256()
    for value in ('review-history-v2', config.SEMANTIC_MODEL_IDENTIFIER,
                  config.SEMANTIC_MODEL_VERSION, config.SEMANTIC_PASSAGE_PREFIX, *texts):
        encoded = value.encode('utf-8')
        digest.update(len(encoded).to_bytes(8, 'big'))
        digest.update(encoded)
    key = digest.hexdigest()
    cache_path = Path(config.SEMANTIC_CACHE_DIR) / 'review_history' / 'vectors.npz'
    supported_dtypes = (np.dtype('float32'), np.dtype('float64'))
    try:
        with np.load(cache_path, allow_pickle=False) as saved:
            if saved['key'].item() == key:
                matrix = saved['vectors']
                if (matrix.shape == (len(texts), 384) and matrix.dtype in supported_dtypes
                        and np.isfinite(matrix).all()):
                    return matrix
    except (OSError, EOFError, ValueError, KeyError, BadZipFile):
        pass

    total = len(texts)
    if progress_callback:
        progress_callback(0, total)
    matrix = None
    for start in range(0, total, 128):
        end = min(start + 128, total)
        with stage('review_history_embedding_batch', announce=True, segments=end - start, offset=start):
            vectors = compute_embeddings(texts[start:end], role='passage')
        if (vectors is None or vectors.shape != (end - start, 384)
                or vectors.dtype not in supported_dtypes or not np.isfinite(vectors).all()):
            return None
        if matrix is None:
            matrix = np.empty((total, 384), dtype=vectors.dtype)
        matrix[start:end] = vectors
        if progress_callback:
            progress_callback(end, total)

    temporary = None
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=cache_path.parent, suffix='.npz', delete=False) as out:
            temporary = Path(out.name)
            np.savez(out, key=key, vectors=matrix)
        temporary.replace(cache_path)
    except OSError:
        pass
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
    return matrix


def build_review_history_index(raw_segments: list[dict], settings: dict, progress_callback=None) -> dict:
    metadata = []
    light_texts = []
    aggressive_texts = []
    shingles = []
    shingle_size = int(settings.get('shingle_size', 4))

    for segment in raw_segments:
        raw_text = str(segment.get('raw_text') or '').strip()
        if not raw_text:
            continue
        light = segment.get('normalized_text') or normalize_light(raw_text)
        aggressive = normalize_aggressive(raw_text)
        if len(aggressive.split()) < shingle_size:
            continue
        metadata.append(dict(segment))
        light_texts.append(light)
        aggressive_texts.append(aggressive)
        shingles.append(get_shingles(aggressive, size=shingle_size))

    vectorizer = None
    tfidf_matrix = None
    if light_texts:
        vectorizer = TfidfVectorizer(ngram_range=(1, 2), sublinear_tf=True, min_df=1)
        tfidf_matrix = vectorizer.fit_transform(light_texts)

    embeddings = None
    if light_texts and settings.get('enable_semantic_model', False):
        embeddings = _review_history_embeddings(light_texts, progress_callback)

    @cache
    def candidates_for(statuses):
        return [position for position, item in enumerate(metadata) if item.get('review_status') in statuses]

    @cache
    def local_tfidf_bounds(statuses):
        return LocalTfidfBounds([light_texts[position] for position in candidates_for(statuses)])

    return {
        'metadata': metadata,
        'light_texts': light_texts,
        'aggressive_texts': aggressive_texts,
        'shingles': shingles,
        'vectorizer': vectorizer,
        'tfidf_matrix': tfidf_matrix,
        'embeddings': embeddings,
        'candidates_for': candidates_for,
        'local_tfidf_bounds': local_tfidf_bounds,
    }


def match_review_history_segment(
    query_text: str,
    index: dict,
    settings: dict,
    allowed_statuses: set[str],
    query_embedding=None,
):
    """Return the strongest accepted match within the requested review states."""
    metadata = index.get('metadata')
    if not metadata:
        return None
    statuses = frozenset(allowed_statuses)
    candidates_for = index.get('candidates_for')
    candidates = candidates_for(statuses) if candidates_for else [
        position for position, item in enumerate(metadata) if item.get('review_status') in statuses
    ]
    if not candidates:
        return None

    query_light = normalize_light(query_text)
    query_aggressive = normalize_aggressive(query_text)
    shingle_size = int(settings.get('shingle_size', 4))
    if len(query_aggressive.split()) < shingle_size:
        return None

    query_shingles = get_shingles(query_aggressive, size=shingle_size)

    with stage('review_history_lexical', candidates=len(candidates)):
        exact = match_exact_or_near_copy(
            query_shingles=query_shingles,
            query_norm_text=query_aggressive,
            candidate_indices=candidates,
            corpus_shingles=index['shingles'],
            corpus_norm_texts=index['aggressive_texts'],
            threshold=settings['jaccard_threshold'],
        )
    if exact:
        candidate_index, score, match_type = exact
        candidate = metadata[candidate_index]
        if accept_exact_or_near_copy(query_text, candidate['raw_text']):
            return candidate, score, match_type

    bounds = index.get('local_tfidf_bounds')
    with stage('review_history_tfidf', candidates=len(candidates)):
        lexical = match_lexical_paraphrase(
            query_norm_text=query_light,
            candidate_indices=candidates,
            corpus_norm_texts=index['light_texts'],
            threshold=settings['tfidf_threshold'],
            vectorizer=index.get('vectorizer'),
            corpus_tfidf_matrix=index.get('tfidf_matrix'),
            local_tfidf_bounds=(lambda: bounds(statuses)) if bounds and len(candidates) >= 256 else None,
        )
    if lexical:
        candidate_index, score, match_type = lexical
        candidate = metadata[candidate_index]
        if accept_lexical_paraphrase(query_text, candidate['raw_text']):
            return candidate, score, match_type

    embeddings = index.get('embeddings')
    if settings.get('enable_semantic_model', False) and embeddings is not None and query_embedding is not None:
        semantic = match_semantic_similarity(
            query_text=query_text,
            candidate_indices=candidates,
            corpus_texts=index['light_texts'],
            corpus_embeddings=embeddings,
            threshold=settings['semantic_threshold'],
            query_embedding=query_embedding,
        )
        if semantic:
            candidate_index, score, _ = semantic
            candidate = metadata[candidate_index]
            if accept_semantic_paraphrase(
                query_text,
                candidate['raw_text'],
                score,
                settings['semantic_threshold'],
            ):
                return candidate, score, 'SEMANTIC PARAPHRASE'

    return None
