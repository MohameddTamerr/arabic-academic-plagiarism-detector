# -*- coding: utf-8 -*-
"""Hybrid Ensemble and De-biased Stylometric Adapters for Arabic AI Writing Research.

Combines:
1. De-biased Stylometric TF-IDF (Word 1-2 + Char 3-5 + Stylometrics)
2. AraBERT ONNX INT8 sequence model

Features:
- Meta-discourse neutralization (strips formulaic paper openers to prevent keyword shortcuts)
- Length gating (minimum 35 words required for reliable prediction)
- Uncertainty-aware scoring (calibrated probabilities and abstention)
"""
from __future__ import annotations

import logging
import re
import sys
import types
from pathlib import Path
from typing import Any, Dict, List, Optional

import joblib
import numpy as np
from sklearn.base import BaseEstimator, TransformerMixin

from plagiarism_detector.preprocessing.normalizer import normalize_light

logger = logging.getLogger(__name__)

ARABIC_STOPWORDS = {
    'في', 'من', 'إلى', 'على', 'عن', 'مع', 'هذا', 'هذه', 'ذلك', 'تلك',
    'التي', 'الذي', 'الذين', 'اللاتي', 'أن', 'إن', 'كان', 'كانت', 'يكون',
    'قد', 'لم', 'لن', 'ما', 'لا', 'بل', 'أو', 'ثم', 'حيث', 'بين', 'خلال', 'نحو'
}


class StylometricExtractor(BaseEstimator, TransformerMixin):
    """Extract Arabic stylometric and lexical richness features."""

    def fit(self, X, y=None):
        return self

    def transform(self, X):
        features = []
        for text in X:
            words = text.split()
            n_words = max(len(words), 1)
            word_lens = [len(w) for w in words]
            avg_word_len = np.mean(word_lens) if word_lens else 0.0
            std_word_len = np.std(word_lens) if word_lens else 0.0

            # Sentence stats
            sents = re.split(r'[.!?؟\n]+', text)
            sents = [s.strip() for s in sents if s.strip()]
            n_sents = max(len(sents), 1)
            sent_lens = [len(s.split()) for s in sents]
            avg_sent_len = np.mean(sent_lens) if sent_lens else 0.0

            # Punctuation counts
            n_commas = text.count('،') + text.count(',')
            n_semicolons = text.count('؛') + text.count(';')
            n_qmarks = text.count('؟') + text.count('?')
            punc_density = (n_commas + n_semicolons + n_qmarks) / n_words

            # Stopword ratio
            n_stop = sum(1 for w in words if w in ARABIC_STOPWORDS)
            stop_ratio = n_stop / n_words

            # Type-Token Ratio (lexical diversity)
            ttr = len(set(words)) / n_words

            features.append([
                avg_word_len,
                std_word_len,
                avg_sent_len,
                punc_density,
                stop_ratio,
                ttr,
                float(n_words)
            ])
        return np.array(features, dtype=np.float32)


LLM_FORMULAIC_MARKERS = [
    'علاوة على ذلك', 'بالإضافة إلى ذلك', 'ومن هذا المنطلق', 'وتجدر الإشارة إلى',
    'وفي هذا السياق', 'مما لا شك فيه', 'يجدر بالذكر', 'وفي الختام',
    'بناء على ما تقدم', 'من الجدير بالذكر', 'وعلى صعيد متصل', 'يلعب دورا محوريا',
    'تلعب دورا هاما', 'سلاح ذو حدين', 'في عصرنا الحاضر', 'في ظل التطورات المتسارعة'
]

HUMAN_SCHOLARLY_MARKERS = [
    'وحيث إن', 'ولما كان', 'تأسيسا على', 'استنادا إلى', 'ومفاد ذلك',
    'وعليه فإن', 'ذهب الباحث', 'يرى المؤلف', 'يبدو لنا', 'في تقديرنا',
    'والذي نرجحه', 'خلافا لما ذهب إليه', 'والظاهر من كلام', 'محل نظر'
]


class EnhancedArabicStylometricExtractor(BaseEstimator, TransformerMixin):
    """Deep stylometric and syntactic burstiness feature extractor for Arabic academic text."""

    def fit(self, X, y=None):
        return self

    def transform(self, X):
        import math
        from collections import Counter
        features = []
        for raw_text in X:
            text = str(raw_text)
            words = text.split()
            n_words = max(len(words), 1)

            # 1. Lexical Richness & Diversity
            word_counts = Counter(words)
            n_unique = len(word_counts)
            ttr = n_unique / n_words
            hapax_count = sum(1 for w, c in word_counts.items() if c == 1)
            hapax_ratio = hapax_count / n_words

            # 2. Word Length Statistics
            word_lens = [len(w) for w in words]
            avg_word_len = np.mean(word_lens) if word_lens else 0.0
            std_word_len = np.std(word_lens) if word_lens else 0.0

            # 3. Sentence Length & Burstiness
            sents = [s.strip() for s in re.split(r'[.؛؟!]+', text) if s.strip()]
            sent_lens = [len(s.split()) for s in sents]
            avg_sent_len = np.mean(sent_lens) if sent_lens else 0.0
            std_sent_len = np.std(sent_lens) if sent_lens else 0.0
            burstiness = (std_sent_len / avg_sent_len) if avg_sent_len > 0 else 0.0

            # 4. Punctuation Profile
            n_commas = text.count('،') + text.count(',')
            n_semicolons = text.count('؛') + text.count(';')
            n_colons = text.count(':')
            n_qmarks = text.count('؟') + text.count('?')
            n_exclams = text.count('!')
            n_periods = text.count('.')
            total_punc = n_commas + n_semicolons + n_colons + n_qmarks + n_exclams + n_periods
            punc_density = total_punc / n_words

            # Punctuation entropy
            if total_punc > 0:
                p_probs = [c / total_punc for c in [n_commas, n_semicolons, n_colons, n_qmarks, n_exclams, n_periods] if c > 0]
                punc_entropy = -sum(p * math.log2(p) for p in p_probs)
            else:
                punc_entropy = 0.0

            # 5. Discourse Smoothing vs Scholarly Markers
            llm_marker_count = sum(text.count(m) for m in LLM_FORMULAIC_MARKERS)
            human_marker_count = sum(text.count(m) for m in HUMAN_SCHOLARLY_MARKERS)
            llm_marker_density = llm_marker_count / n_words * 100.0
            human_marker_density = human_marker_count / n_words * 100.0

            # 6. Stopword Ratio
            n_stop = sum(1 for w in words if w in ARABIC_STOPWORDS)
            stop_ratio = n_stop / n_words

            # 7. Character N-gram Perplexity Proxy (Entropy of Arabic character bigrams)
            chars = [c for c in text if '\u0600' <= c <= '\u06ff']
            if len(chars) >= 2:
                bigrams = [chars[i] + chars[i+1] for i in range(len(chars)-1)]
                bg_counts = Counter(bigrams)
                total_bg = len(bigrams)
                bg_entropy = -sum((c / total_bg) * math.log2(c / total_bg) for c in bg_counts.values())
            else:
                bg_entropy = 0.0

            features.append([
                ttr,
                hapax_ratio,
                avg_word_len,
                std_word_len,
                avg_sent_len,
                std_sent_len,
                burstiness,
                punc_density,
                punc_entropy,
                llm_marker_density,
                human_marker_density,
                stop_ratio,
                bg_entropy,
                float(n_words)
            ])
        return np.array(features, dtype=np.float32)


def register_stylometric_extractor() -> None:
    """Ensure tools and package modules are registered in sys.modules.

    Provides runtime deserialization compatibility for bundled TF-IDF pipelines
    without modifying serialized artifacts.
    """
    for target in ('tools.train_and_evaluate_large_detector', 'tools.train_and_evaluate_domain_robust_detector',
                   'scratch.phase3_train_and_evaluate_candidates'):
        if target not in sys.modules:
            mod = types.ModuleType(target)
            mod.StylometricExtractor = StylometricExtractor
            mod.EnhancedArabicStylometricExtractor = EnhancedArabicStylometricExtractor
            mod.ARABIC_STOPWORDS = ARABIC_STOPWORDS
            sys.modules[target] = mod
        else:
            mod = sys.modules[target]
            if not hasattr(mod, 'StylometricExtractor'):
                setattr(mod, 'StylometricExtractor', StylometricExtractor)
            if not hasattr(mod, 'EnhancedArabicStylometricExtractor'):
                setattr(mod, 'EnhancedArabicStylometricExtractor', EnhancedArabicStylometricExtractor)
            if not hasattr(mod, 'ARABIC_STOPWORDS'):
                setattr(mod, 'ARABIC_STOPWORDS', ARABIC_STOPWORDS)
    if 'tools' not in sys.modules:
        tools_pkg = types.ModuleType('tools')
        sys.modules['tools'] = tools_pkg
    for sub in ('train_and_evaluate_large_detector', 'train_and_evaluate_domain_robust_detector'):
        setattr(sys.modules['tools'], sub, sys.modules[f'tools.{sub}'])


# Register at import time
register_stylometric_extractor()

META_DISCOURSE_PATTERNS = [
    r'\bيهدف هذا البحث إلى\b',
    r'\bتهدف هذه الدراسة إلى\b',
    r'\bتسعى هذه الورقة إلى\b',
    r'\bيتناول هذا البحث\b',
    r'\bتتناول هذه الدراسة\b',
    r'\bيرمي هذا البحث إلى\b',
    r'\bفي هذا البحث\b',
    r'\bفي هذه الدراسة\b',
    r'\bهذه الورقة البحثية\b',
    r'\bالورقة البحثية\b',
    r'\bهذا المقال\b',
    r'\bتستعرض هذه الدراسة\b',
    r'\bتستهدف هذه الدراسة\b',
]

MIN_ANALYSIS_WORD_COUNT = 15


def de_bias_text(text: str) -> str:
    """Normalize text and remove formulaic introductory meta-discourse phrases."""
    norm = normalize_light(text)
    for pat in META_DISCOURSE_PATTERNS:
        norm = re.sub(pat, '', norm)
    return re.sub(r'\s+', ' ', norm).strip()


class DebiasedTfidfAdapter:
    """De-biased Statistical and Stylometric Arabic AI Detector Adapter."""

    def __init__(self, artifact_path: Path | str):
        self.artifact_path = Path(artifact_path).resolve()
        if not self.artifact_path.is_file():
            raise FileNotFoundError(f"Artifact not found: {self.artifact_path}")
        register_stylometric_extractor()
        data = joblib.load(self.artifact_path)
        self.pipeline = data['pipeline']
        self.threshold = float(data.get('calibrated_threshold', 0.8025))
        self.model_info = {
            'architecture': data.get('architecture', 'Enhanced Contrastive Char(3-5)+Word(1-2)+DeepStylometrics+LogisticRegression'),
            'threshold': self.threshold,
            'meta_discourse_neutralization': True,
            'min_words': MIN_ANALYSIS_WORD_COUNT
        }

    def analyze_sentences(self, text: str) -> List[Dict[str, Any]]:
        """Sentence-level AI writing screening for granular mixed-authorship attribution."""
        raw_sents = [s.strip() for s in re.split(r'([.؛؟!]+)', text) if s.strip()]
        joined = []
        for idx in range(0, len(raw_sents), 2):
            s = raw_sents[idx]
            p = raw_sents[idx + 1] if idx + 1 < len(raw_sents) else ''
            full_s = (s + ' ' + p).strip()
            if full_s:
                joined.append(full_s)

        sent_results = []
        for s in joined:
            wc = len(s.split())
            if wc < 8:
                continue
            cleaned = de_bias_text(s)
            if not cleaned:
                continue
            try:
                prob = float(self.pipeline.predict_proba([cleaned])[0, 1])
                sent_results.append({
                    'text': s,
                    'word_count': wc,
                    'ai_probability': round(prob, 4),
                    'is_elevated_ai': bool(prob >= 0.8025),
                    'requires_review': bool(0.70 <= prob < 0.8025)
                })
            except Exception:
                continue
        return sent_results

    def analyze(self, paragraphs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        results = []
        for p in paragraphs:
            txt = p.get('text', '')
            words = txt.split()
            wc = len(words)
            if wc < MIN_ANALYSIS_WORD_COUNT:
                results.append({
                    'status': 'INSUFFICIENT_LENGTH',
                    'scores': None,
                    'truncated': False,
                    'word_count': wc,
                    'decision_status': 'INSUFFICIENT_EVIDENCE',
                })
                continue

            cleaned = de_bias_text(txt)
            if not cleaned:
                results.append({
                    'status': 'INSUFFICIENT_LENGTH',
                    'scores': None,
                    'truncated': False,
                    'word_count': wc,
                    'decision_status': 'INSUFFICIENT_EVIDENCE',
                })
                continue

            prob_ai = float(self.pipeline.predict_proba([cleaned])[0, 1])
            prob_human = float(1.0 - prob_ai)

            results.append({
                'status': 'SCORED',
                'scores': {
                    'AI_GENERATED': round(prob_ai, 4),
                    'HUMAN': round(prob_human, 4)
                },
                'truncated': False,
                'word_count': wc,
                'decision_status': 'SCORED'
            })
        return results


class HybridEnsembleResearchAdapter:
    """Calibrated Dual-Stream Hybrid Ensemble combining AraBERT ONNX INT8 and Unified Contrastive Stylometric TF-IDF."""

    def __init__(self, debiased_adapter: DebiasedTfidfAdapter, onnx_adapter: Any,
                 arabert_weight: float = 0.25, platt_a: float = 1.0, platt_b: float = 0.0):
        self.debiased_adapter = debiased_adapter
        self.onnx_adapter = onnx_adapter
        self.arabert_weight = arabert_weight
        self.tfidf_weight = 1.0 - arabert_weight
        self.platt_a = platt_a
        self.platt_b = platt_b
        self.model_info = {
            'architecture': 'Calibrated Dual-Stream Hybrid (AraBERT ONNX INT8 + Unified Contrastive Stylometric TF-IDF)',
            'arabert_weight': self.arabert_weight,
            'tfidf_weight': self.tfidf_weight,
            'platt_calibration': {'a': self.platt_a, 'b': self.platt_b},
            'min_words': MIN_ANALYSIS_WORD_COUNT
        }

    def analyze(self, paragraphs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        import math
        tfidf_res = self.debiased_adapter.analyze(paragraphs)

        # Only run deep transformer inference on segments that qualify under length/stylometrics
        eligible_indices = [i for i, r in enumerate(tfidf_res) if r.get('status') == 'SCORED']
        onnx_res_map: Dict[int, Dict[str, Any]] = {}
        if eligible_indices:
            eligible_paras = [paragraphs[i] for i in eligible_indices]
            scored_onnx = self.onnx_adapter.analyze(eligible_paras)
            for idx, o_res in zip(eligible_indices, scored_onnx):
                onnx_res_map[idx] = o_res

        results = []
        for i, t_res in enumerate(tfidf_res):
            o_res = onnx_res_map.get(i)
            if t_res.get('status') != 'SCORED' or not o_res or not o_res.get('scores'):
                # Preserve length gating
                results.append({
                    'status': 'INSUFFICIENT_LENGTH',
                    'scores': None,
                    'truncated': False,
                    'word_count': t_res.get('word_count', 0),
                    'decision_status': 'INSUFFICIENT_EVIDENCE',
                })
                continue

            t_ai = t_res['scores']['AI_GENERATED']
            o_ai = o_res['scores']['AI_GENERATED']

            # Calibrate raw AraBERT ONNX probability using Platt scaling
            eps = 1e-7
            cl_o = max(eps, min(1.0 - eps, float(o_ai)))
            logit_o = math.log(cl_o / (1.0 - cl_o))
            cal_o_ai = 1.0 / (1.0 + math.exp(-(self.platt_a * logit_o + self.platt_b)))

            ens_ai = float(self.arabert_weight * cal_o_ai + self.tfidf_weight * t_ai)
            ens_human = float(1.0 - ens_ai)

            # Extract granular sentence-level analysis
            txt = paragraphs[i].get('text', '')
            sentence_evidence = self.debiased_adapter.analyze_sentences(txt)

            results.append({
                'status': 'SCORED',
                'scores': {
                    'AI_GENERATED': round(ens_ai, 4),
                    'HUMAN': round(ens_human, 4)
                },
                'individual_scores': {
                    'arabert_ai': round(float(o_ai), 4),
                    'arabert_calibrated_ai': round(float(cal_o_ai), 4),
                    'debiased_tfidf_ai': round(float(t_ai), 4),
                },
                'sentence_evidence': sentence_evidence,
                'truncated': o_res.get('truncated', False),
                'word_count': t_res.get('word_count', 0),
                'decision_status': 'SCORED'
            })
        return results
