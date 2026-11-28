# -*- coding: utf-8 -*-
"""
المرحلة B: محرك كشف إعادة الصياغة اللفظية (Stage B - TF-IDF & Cosine Similarity Matcher):
- يستخدم أوزان TF-IDF مع الكلمات الثنائية (Word 1-2 N-Grams).
- يقيس تشابه جيب التمام (Cosine Similarity) بين متجهات الجمل.
- يُطبَّق فقط على قائمة المرشحين المسترجعة (Candidate Segments) لضمان السرعة الفائقة على المعالج.
"""

from collections import Counter
from typing import Optional
import numpy as np
from plagiarism_detector.scan_timing import timed
from sklearn.feature_extraction.text import CountVectorizer, TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity
from sklearn.preprocessing import normalize


class _TfidfUpperBound:
    """Sparse bounds for the legacy TF-IDF fit over one query and fixed candidates."""

    def __init__(self, texts, *, sublinear=False, **analyzer_options):
        vectorizer = CountVectorizer(dtype=np.float64, **analyzer_options)
        counts = vectorizer.fit_transform(texts)
        document_frequency = np.bincount(counts.indices, minlength=counts.shape[1])
        # In the legacy fit the query increases the document count. It also
        # increases each overlapping term's document frequency by one.
        self.idf = np.log((len(texts) + 2) / (document_frequency + 2)) + 1
        self.unseen_idf = np.log((len(texts) + 2) / 2) + 1
        self.vocabulary = vectorizer.vocabulary_
        self.analyze = vectorizer.build_analyzer()
        self.sublinear = sublinear
        if sublinear:
            np.log(counts.data, out=counts.data)
            counts.data += 1
        counts.data *= self.idf[counts.indices]
        # Using the lower IDF for non-overlapping terms can only shrink the
        # candidate norm. Overlapping weights and the query norm are exact.
        self.candidates = normalize(counts, copy=False).tocsc()

    def score_bounds(self, query):
        columns, values, all_weights = [], [], []
        for term, frequency in Counter(self.analyze(query)).items():
            column = self.vocabulary.get(term)
            tf = 1 + np.log(frequency) if self.sublinear else frequency
            weight = tf * (self.idf[column] if column is not None else self.unseen_idf)
            all_weights.append(weight)
            if column is not None:
                columns.append(column)
                values.append(weight)
        if not columns:
            return np.zeros(self.candidates.shape[0])
        return (self.candidates[:, columns] @ values) / np.linalg.norm(all_weights)


class LocalTfidfBounds:
    def __init__(self, texts):
        self.word = _TfidfUpperBound(texts, ngram_range=(1, 2), sublinear=True)
        self.character = _TfidfUpperBound(texts, analyzer='char_wb', ngram_range=(3, 4))

    def may_match(self, query, threshold):
        word = self.word.score_bounds(query)
        character = self.character.score_bounds(query)
        bound = float(np.max(np.maximum(word, 0.7 * word + 0.3 * character)))
        # Delegate possible matches and threshold-edge cases to the original
        # scorer so exact scores and its tie ordering remain authoritative.
        return not np.isfinite(bound) or bound >= threshold - 1e-9


@timed('lexical_tfidf')
def match_lexical_paraphrase(
    query_norm_text: str,
    candidate_indices: list[int],
    corpus_norm_texts: list[str],
    threshold: float = 0.60,
    vectorizer: Optional[TfidfVectorizer] = None,
    corpus_tfidf_matrix = None,
    *,
    local_tfidf_bounds=None,
) -> Optional[tuple[int, float, str]]:
    """
    فحص إعادة الصياغة اللفظية باستخدام متجهات TF-IDF.
    يرجع: (أفضل مؤشر مرشح، درجة التشابه من 0 إلى 1، نوع التطابق).
    """
    if not candidate_indices or not query_norm_text.strip():
        return None

    # إذا كان لدينا مصفوفة TF-IDF مدربة مسبقاً
    if vectorizer is not None and corpus_tfidf_matrix is not None:
        try:
            q_vec = vectorizer.transform([query_norm_text])
            # استخراج متجهات المرشحين فقط
            cand_matrix = corpus_tfidf_matrix[candidate_indices]
            sims = cosine_similarity(q_vec, cand_matrix).flatten()

            best_local_idx = int(np.argmax(sims))
            best_score = float(sims[best_local_idx])

            if best_score >= threshold:
                best_global_idx = candidate_indices[best_local_idx]
                return best_global_idx, best_score, 'POSSIBLE PARAPHRASE'
        except Exception:
            pass

    if local_tfidf_bounds is not None and threshold > 0:
        try:
            if not local_tfidf_bounds().may_match(query_norm_text, threshold):
                return None
        except (ValueError, ArithmeticError, MemoryError):
            pass  # The legacy local fit remains available.

    # في حال عدم توفر مصفوفة جاهزة، نقوم بحساب TF-IDF محلي على المرشحين فقط
    cand_texts = [corpus_norm_texts[idx] for idx in candidate_indices]
    all_texts = [query_norm_text] + cand_texts

    try:
        local_vec = TfidfVectorizer(ngram_range=(1, 2), sublinear_tf=True, min_df=1)
        matrix = local_vec.fit_transform(all_texts)
        q_vec = matrix[0:1]
        cands_matrix = matrix[1:]
        word_sims = cosine_similarity(q_vec, cands_matrix).flatten()

        # إضافة متجهات الحروف المورفولوجية char_wb للتعامل مع سوابق ولواحق الكلمات العربية
        try:
            char_vec = TfidfVectorizer(analyzer='char_wb', ngram_range=(3, 4), min_df=1)
            c_matrix = char_vec.fit_transform(all_texts)
            char_sims = cosine_similarity(c_matrix[0:1], c_matrix[1:]).flatten()
            sims = np.maximum(word_sims, 0.7 * word_sims + 0.3 * char_sims)
        except Exception:
            sims = word_sims

        best_local_idx = int(np.argmax(sims))
        best_score = float(sims[best_local_idx])

        if best_score >= threshold:
            best_global_idx = candidate_indices[best_local_idx]
            return best_global_idx, best_score, 'POSSIBLE PARAPHRASE'
    except Exception:
        pass

    return None
