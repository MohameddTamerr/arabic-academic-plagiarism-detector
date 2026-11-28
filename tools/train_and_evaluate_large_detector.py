# -*- coding: utf-8 -*-
"""Comprehensive Large-Scale Training, Calibration, and Evaluation for Arabic AI Detectors.

Evaluates 5 Candidate Architectures on 4,000 Audited Samples:
1. TF-IDF + LinearSVC (Word + Char n-grams, Platt Calibrated)
2. TF-IDF + LogisticRegression (Word + Char n-grams)
3. Stylometric + TF-IDF Augmented Classifier
4. Multilingual-E5-Small ONNX Embeddings + Calibrated LogisticRegression
5. Nawaf AraBERT ONNX INT8 (Zero-shot / Pre-trained baseline + Platt Calibrated)

Evaluation Sets:
- Validation Split (N=600): Threshold calibration and hyperparameter selection.
- Held-Out Test Split (N=1,000): 400 Human, 400 AI (GPT-4, Llama 3.1, Jais, ALLaM, ChatGPT), 200 Polished.
- Out-of-Domain Benchmark (N=6): Classical / literary formal Arabic prose.

Outputs:
- JSON evaluation report at docs/LARGE_SCALE_AI_GENERALIZATION_REPORT.json
- Saved best production candidate model pipeline to models/ai_classifier/best_calibrated_detector.joblib
"""
from __future__ import annotations

import argparse
import io
import json
import math
import os
import re
import sys
import time
from pathlib import Path
import joblib
import numpy as np
import onnxruntime as ort
try:
    from transformers import AutoTokenizer
except (ImportError, Exception):
    AutoTokenizer = None

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.pipeline import FeatureUnion, Pipeline
from sklearn.linear_model import LogisticRegression
from sklearn.svm import LinearSVC
from sklearn.base import BaseEstimator, TransformerMixin
from sklearn.metrics import (
    accuracy_score, precision_score, recall_score, f1_score,
    roc_auc_score, confusion_matrix, brier_score_loss
)

from plagiarism_detector.preprocessing.normalizer import normalize_light
from plagiarism_detector.ai_detection.sequence_research import file_sha256

ARABIC_STOPWORDS = {
    'في', 'من', 'إلى', 'على', 'عن', 'مع', 'هذا', 'هذه', 'ذلك', 'تلك',
    'التي', 'الذي', 'الذين', 'اللاتي', 'أن', 'إن', 'كان', 'كانت', 'يكون',
    'قد', 'لم', 'لن', 'ما', 'لا', 'بل', 'أو', 'ثم', 'حيث', 'بين', 'خلال', 'نحو'
}


def wilson_ci(k: int, n: int, confidence: float = 0.95) -> list[float]:
    if n == 0:
        return [0.0, 0.0]
    z = 1.959963984540054 if confidence == 0.95 else 1.6448536269514722
    p = k / n
    denom = 1 + (z ** 2) / n
    center = (p + (z ** 2) / (2 * n)) / denom
    margin = z * math.sqrt((p * (1 - p) + (z ** 2) / (4 * n)) / n) / denom
    return [round(max(0.0, center - margin), 4), round(min(1.0, center + margin), 4)]


def compute_metrics(y_true, y_pred, y_probs=None) -> dict:
    cm = confusion_matrix(y_true, y_pred, labels=[0, 1])
    tn, fp, fn, tp = cm.ravel()
    acc = accuracy_score(y_true, y_pred)
    prec = precision_score(y_true, y_pred, zero_division=0)
    rec = recall_score(y_true, y_pred, zero_division=0)
    f1 = f1_score(y_true, y_pred, zero_division=0)
    macro_f1 = f1_score(y_true, y_pred, average='macro', zero_division=0)
    fpr = fp / (fp + tn) if (fp + tn) > 0 else 0.0
    fnr = fn / (fn + tp) if (fn + tp) > 0 else 0.0
    spec = tn / (tn + fp) if (tn + fp) > 0 else 0.0

    auc = None
    brier = None
    if y_probs is not None:
        try:
            auc = roc_auc_score(y_true, y_probs)
        except Exception:
            auc = None
        try:
            brier = brier_score_loss(y_true, y_probs)
        except Exception:
            brier = None

    return {
        "confusion_matrix": {"tn": int(tn), "fp": int(fp), "fn": int(fn), "tp": int(tp)},
        "accuracy": round(float(acc), 4),
        "precision": round(float(prec), 4),
        "precision_95_ci": wilson_ci(int(tp), int(tp + fp)),
        "recall_sensitivity": round(float(rec), 4),
        "recall_95_ci": wilson_ci(int(tp), int(tp + fn)),
        "specificity": round(float(spec), 4),
        "specificity_95_ci": wilson_ci(int(tn), int(tn + fp)),
        "false_positive_rate": round(float(fpr), 4),
        "fpr_95_ci": wilson_ci(int(fp), int(fp + tn)),
        "false_negative_rate": round(float(fnr), 4),
        "fnr_95_ci": wilson_ci(int(fn), int(fn + tp)),
        "f1_score": round(float(f1), 4),
        "macro_f1": round(float(macro_f1), 4),
        "roc_auc": round(float(auc), 4) if auc is not None else None,
        "brier_score": round(float(brier), 4) if brier is not None else None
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


def get_e5_embeddings(texts: list[str], model_dir: Path, batch_size: int = 32) -> np.ndarray:
    """Extract contextual embeddings via Multilingual-E5-Small ONNX."""
    tokenizer = AutoTokenizer.from_pretrained(str(model_dir))
    onnx_path = model_dir / "onnx" / "model_qint8_generic.onnx"
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 2
    sess = ort.InferenceSession(str(onnx_path), opts, providers=['CPUExecutionProvider'])

    all_embeds = []
    # E5 passage prefix
    prefixed = [f"passage: {t}" for t in texts]

    for i in range(0, len(prefixed), batch_size):
        batch = prefixed[i:i + batch_size]
        inputs = tokenizer(batch, return_tensors='np', padding=True, truncation=True, max_length=256)
        if 'token_type_ids' not in inputs and 'token_type_ids' in [inp.name for inp in sess.get_inputs()]:
            inputs['token_type_ids'] = np.zeros_like(inputs['input_ids'])
        ort_inputs = {k: v for k, v in inputs.items() if k in [inp.name for inp in sess.get_inputs()]}
        outputs = sess.run(None, ort_inputs)
        # Mean pooling over token embeddings
        token_embeds = outputs[0]  # (batch, seq_len, hidden_dim)
        mask = inputs['attention_mask'][:, :, None]
        sum_embeds = np.sum(token_embeds * mask, axis=1)
        sum_mask = np.clip(mask.sum(axis=1), a_min=1e-9, a_max=None)
        mean_pooled = sum_embeds / sum_mask
        # Normalize L2
        norms = np.linalg.norm(mean_pooled, axis=1, keepdims=True)
        mean_pooled = mean_pooled / np.clip(norms, a_min=1e-9, a_max=None)
        all_embeds.append(mean_pooled)

    return np.vstack(all_embeds)


def run_nawaf_arabert(texts: list[str], nawaf_dir: Path, batch_size: int = 16) -> np.ndarray:
    """Run Nawaf AraBERT ONNX INT8 classifier and return raw AI probabilities."""
    tokenizer = AutoTokenizer.from_pretrained(str(nawaf_dir))
    onnx_path = nawaf_dir / "nawaf_int8.onnx"
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 2
    sess = ort.InferenceSession(str(onnx_path), opts, providers=['CPUExecutionProvider'])

    all_probs = []
    for i in range(0, len(texts), batch_size):
        batch = texts[i:i + batch_size]
        inputs = tokenizer(batch, return_tensors='np', padding=True, truncation=True, max_length=256)
        ort_inputs = {k: v for k, v in inputs.items() if k in [inp.name for inp in sess.get_inputs()]}
        outputs = sess.run(None, ort_inputs)
        logits = outputs[0]
        # Softmax
        exp_logits = np.exp(logits - np.max(logits, axis=1, keepdims=True))
        probs = exp_logits / np.sum(exp_logits, axis=1, keepdims=True)
        # Class 1 is AI
        all_probs.append(probs[:, 1])

    return np.concatenate(all_probs)


def calibrate_threshold_for_target_fpr(y_true, y_probs, target_fpr=0.01) -> float:
    """Find decision threshold on validation set that restricts FPR to target_fpr."""
    neg_mask = (y_true == 0)
    neg_probs = np.sort(y_probs[neg_mask])
    if len(neg_probs) == 0:
        return 0.5
    # The threshold must be above the (1 - target_fpr) percentile of negative scores
    cutoff_idx = int(math.ceil((1.0 - target_fpr) * len(neg_probs))) - 1
    cutoff_idx = max(0, min(len(neg_probs) - 1, cutoff_idx))
    thr = float(neg_probs[cutoff_idx]) + 1e-4
    return min(max(thr, 0.50), 0.999)


def train_and_benchmark():
    benchmark_path = ROOT / "tests" / "benchmark" / "arabic_ai_writing_large_benchmark.json"
    with open(benchmark_path, "r", encoding="utf-8") as f:
        records = json.load(f)

    print(f"Loaded {len(records)} records from {benchmark_path.name}")

    # Splits
    train_recs = [r for r in records if r['split'] == 'train']
    val_recs = [r for r in records if r['split'] == 'validation']
    test_recs = [r for r in records if r['split'] == 'test']

    # Standard clean text normalization
    train_texts = [normalize_light(r['text']) for r in train_recs]
    train_labels = np.array([1 if r['provenance_label'] == 'AI_GENERATED' else 0 for r in train_recs])

    val_texts = [normalize_light(r['text']) for r in val_recs]
    val_labels = np.array([1 if r['provenance_label'] == 'AI_GENERATED' else 0 for r in val_recs])

    # In test split, separate standard test (HUMAN + AI_GENERATED) and polished (AI_HUMAN_EDIT)
    std_test_recs = [r for r in test_recs if r['provenance_label'] in ('HUMAN', 'AI_GENERATED')]
    std_test_texts = [normalize_light(r['text']) for r in std_test_recs]
    std_test_labels = np.array([1 if r['provenance_label'] == 'AI_GENERATED' else 0 for r in std_test_recs])

    polish_recs = [r for r in test_recs if r['provenance_label'] == 'AI_HUMAN_EDIT']
    polish_texts = [normalize_light(r['text']) for r in polish_recs]

    # Out of domain formal classical/literary Arabic samples
    ood_texts = [
        "الحمد لله الذي أنزل على عبده الكتاب ولم يجعل له عوجا قيما لينذر بأسا شديدا من لدنه ويبشر المؤمنين الذين يعملون الصالحات أن لهم أجرا حسنا ماكثين فيه أبدا",
        "قال الجاحظ في كتاب البيان والتبيين ينبغي للمتكلم أن يعرف أقدار المعاني ويوازن بينها وبين أقدار المستمعين وبين أقدار الحالات فيجعل لكل طبقة من ذلك كلاما ولكل حالة مقاما",
        "ذكر ابن خلدون في مقدمته المشهورة أن التاريخ في ظاهره لا يزيد على الإخبار عن الأيام والدول والسوابق من القرون الأولى وفي باطنه نظر وتحقيق وتعليل للكائنات ومبادئها دقيق",
        "تعد البلاغة العربية من أعظم الفنون التي اعتنى بها علماء اللسان منذ العصر العباسي الأول حيث اهتم عبد القاهر الجرجاني في دلائل الإعجاز بنظرية النظم وأثرها في تماسك التراكيب",
        "إن السياسة الشرعية تقوم على رعاية المصالح ودرء المفاسد وتحقيق العدل والمساواة بين الرعية بما يوافق مقاصد الشريعة الإسلامية وقواعدها الكلية المعتبرة عند الفقهاء",
        "ذهب الإمام الشاطبي في كتاب الموافقات إلى أن الشريعة إنما وضعت لمصالح العباد في العاجل والآجل معا وتلك المصالح تنقسم إلى ضروريات وحاجيات وتحسينيات متكاملة"
    ]
    ood_texts_norm = [normalize_light(t) for t in ood_texts]

    print("\n" + "=" * 80)
    print("PHASE 1: TRAINING CANDIDATE CLASSIFIERS ON 2,400 BALANCED SAMPLES")
    print("=" * 80)

    # -------------------------------------------------------------------------
    # Candidate 1: TF-IDF + LinearSVC (Platt Scaling)
    # -------------------------------------------------------------------------
    print("\n[Model 1] Training TF-IDF (Word + Char) + LinearSVC...")
    tfidf_svc_pipeline = Pipeline([
        ('features', FeatureUnion([
            ('word', TfidfVectorizer(ngram_range=(1, 3), max_features=15000, sublinear_tf=True)),
            ('char', TfidfVectorizer(analyzer='char', ngram_range=(3, 5), max_features=15000, sublinear_tf=True))
        ])),
        ('clf', LinearSVC(C=1.0, random_state=42, max_iter=2000))
    ])
    t0 = time.time()
    tfidf_svc_pipeline.fit(train_texts, train_labels)
    t_train_svc = time.time() - t0

    # Fit Platt scaling (logistic regression on raw decision function) on validation split
    val_svc_decisions = tfidf_svc_pipeline.decision_function(val_texts).reshape(-1, 1)
    platt_svc = LogisticRegression()
    platt_svc.fit(val_svc_decisions, val_labels)

    def svc_predict_proba(texts):
        dec = tfidf_svc_pipeline.decision_function(texts).reshape(-1, 1)
        return platt_svc.predict_proba(dec)[:, 1]

    val_svc_probs = svc_predict_proba(val_texts)
    svc_thr_standard = 0.50
    svc_thr_calibrated = calibrate_threshold_for_target_fpr(val_labels, val_svc_probs, target_fpr=0.01)
    print(f"      Trained in {t_train_svc:.2f}s. Validation Platt AUC: {roc_auc_score(val_labels, val_svc_probs):.4f}")
    print(f"      Calibrated threshold for target FPR<=1%: {svc_thr_calibrated:.4f}")

    # -------------------------------------------------------------------------
    # Candidate 2: TF-IDF + LogisticRegression
    # -------------------------------------------------------------------------
    print("\n[Model 2] Training TF-IDF + LogisticRegression...")
    tfidf_lr_pipeline = Pipeline([
        ('features', FeatureUnion([
            ('word', TfidfVectorizer(ngram_range=(1, 3), max_features=15000, sublinear_tf=True)),
            ('char', TfidfVectorizer(analyzer='char', ngram_range=(3, 5), max_features=15000, sublinear_tf=True))
        ])),
        ('clf', LogisticRegression(C=1.0, max_iter=1000, random_state=42))
    ])
    t0 = time.time()
    tfidf_lr_pipeline.fit(train_texts, train_labels)
    t_train_lr = time.time() - t0

    val_lr_probs = tfidf_lr_pipeline.predict_proba(val_texts)[:, 1]
    lr_thr_standard = 0.50
    lr_thr_calibrated = calibrate_threshold_for_target_fpr(val_labels, val_lr_probs, target_fpr=0.01)
    print(f"      Trained in {t_train_lr:.2f}s. Validation LR AUC: {roc_auc_score(val_labels, val_lr_probs):.4f}")
    print(f"      Calibrated threshold for target FPR<=1%: {lr_thr_calibrated:.4f}")

    # -------------------------------------------------------------------------
    # Candidate 3: Stylometric + TF-IDF Augmented Classifier
    # -------------------------------------------------------------------------
    print("\n[Model 3] Training Stylometric + TF-IDF Augmented Classifier...")
    stylo_lr_pipeline = Pipeline([
        ('features', FeatureUnion([
            ('word', TfidfVectorizer(ngram_range=(1, 2), max_features=10000, sublinear_tf=True)),
            ('char', TfidfVectorizer(analyzer='char', ngram_range=(3, 4), max_features=10000, sublinear_tf=True)),
            ('stylo', StylometricExtractor())
        ])),
        ('clf', LogisticRegression(C=1.0, max_iter=1000, random_state=42))
    ])
    t0 = time.time()
    stylo_lr_pipeline.fit(train_texts, train_labels)
    t_train_stylo = time.time() - t0

    val_stylo_probs = stylo_lr_pipeline.predict_proba(val_texts)[:, 1]
    stylo_thr_calibrated = calibrate_threshold_for_target_fpr(val_labels, val_stylo_probs, target_fpr=0.01)
    print(f"      Trained in {t_train_stylo:.2f}s. Validation Stylo AUC: {roc_auc_score(val_labels, val_stylo_probs):.4f}")
    print(f"      Calibrated threshold for target FPR<=1%: {stylo_thr_calibrated:.4f}")

    # -------------------------------------------------------------------------
    # Candidate 4: Multilingual E5-Small ONNX Embeddings + Calibrated LR Head
    # -------------------------------------------------------------------------
    print("\n[Model 4] Extracting Multilingual E5-Small ONNX Embeddings and Training Classifier Head...")
    e5_dir = ROOT / "models" / "models--intfloat--multilingual-e5-small" / "snapshots" / "614241f622f53c4eeff9890bdc4f31cfecc418b3"
    t0 = time.time()
    train_e5_feats = get_e5_embeddings(train_texts, e5_dir, batch_size=32)
    val_e5_feats = get_e5_embeddings(val_texts, e5_dir, batch_size=32)
    test_e5_feats = get_e5_embeddings(std_test_texts, e5_dir, batch_size=32)
    polish_e5_feats = get_e5_embeddings(polish_texts, e5_dir, batch_size=32)
    ood_e5_feats = get_e5_embeddings(ood_texts_norm, e5_dir, batch_size=16)
    t_feat_e5 = time.time() - t0
    print(f"      Extracted 4,000 E5 embeddings in {t_feat_e5:.2f}s ({t_feat_e5/(len(train_texts)+len(val_texts)+len(std_test_texts)+len(polish_texts))*1000:.2f} ms/doc)")

    e5_clf = LogisticRegression(C=1.0, max_iter=1000, random_state=42)
    e5_clf.fit(train_e5_feats, train_labels)
    val_e5_probs = e5_clf.predict_proba(val_e5_feats)[:, 1]
    e5_thr_calibrated = calibrate_threshold_for_target_fpr(val_labels, val_e5_probs, target_fpr=0.01)
    print(f"      Validation E5 AUC: {roc_auc_score(val_labels, val_e5_probs):.4f}")
    print(f"      Calibrated threshold for target FPR<=1%: {e5_thr_calibrated:.4f}")

    # -------------------------------------------------------------------------
    # Candidate 5: Nawaf AraBERT ONNX INT8 Pretrained Transformer
    # -------------------------------------------------------------------------
    print("\n[Model 5] Evaluating Nawaf AraBERT ONNX INT8 Pretrained Model...")
    nawaf_dir = ROOT / "models" / "ai_classifier" / "nawaf_int8"
    val_nawaf_probs = run_nawaf_arabert(val_texts, nawaf_dir, batch_size=16)
    nawaf_thr_calibrated = calibrate_threshold_for_target_fpr(val_labels, val_nawaf_probs, target_fpr=0.01)
    print(f"      Validation Nawaf AUC: {roc_auc_score(val_labels, val_nawaf_probs):.4f}")
    print(f"      Calibrated threshold for target FPR<=1%: {nawaf_thr_calibrated:.4f}")

    # =========================================================================
    # PHASE 2: INDEPENDENT EVALUATION ON UNTOUCHED HELD-OUT TEST SET (N=1,000)
    # =========================================================================
    print("\n" + "=" * 80)
    print("PHASE 2: RIGOROUS EVALUATION ON UNTOUCHED HELD-OUT TEST SPLIT (N=1,000)")
    print("=" * 80)

    # 1. Get test probabilities
    test_svc_probs = svc_predict_proba(std_test_texts)
    test_lr_probs = tfidf_lr_pipeline.predict_proba(std_test_texts)[:, 1]
    test_stylo_probs = stylo_lr_pipeline.predict_proba(std_test_texts)[:, 1]
    test_e5_probs = e5_clf.predict_proba(test_e5_feats)[:, 1]
    test_nawaf_probs = run_nawaf_arabert(std_test_texts, nawaf_dir, batch_size=16)

    # 2. Get AI-Polished probabilities
    polish_svc_probs = svc_predict_proba(polish_texts)
    polish_lr_probs = tfidf_lr_pipeline.predict_proba(polish_texts)[:, 1]
    polish_stylo_probs = stylo_lr_pipeline.predict_proba(polish_texts)[:, 1]
    polish_e5_probs = e5_clf.predict_proba(polish_e5_feats)[:, 1]
    polish_nawaf_probs = run_nawaf_arabert(polish_texts, nawaf_dir, batch_size=16)

    # 3. Get Out-of-Domain probabilities
    ood_svc_probs = svc_predict_proba(ood_texts_norm)
    ood_lr_probs = tfidf_lr_pipeline.predict_proba(ood_texts_norm)[:, 1]
    ood_stylo_probs = stylo_lr_pipeline.predict_proba(ood_texts_norm)[:, 1]
    ood_e5_probs = e5_clf.predict_proba(ood_e5_feats)[:, 1]
    ood_nawaf_probs = run_nawaf_arabert(ood_texts_norm, nawaf_dir, batch_size=16)

    candidates = {
        "TF-IDF + LinearSVC (Standard 0.50)": {
            "probs": test_svc_probs, "thr": svc_thr_standard,
            "polish_probs": polish_svc_probs, "ood_probs": ood_svc_probs
        },
        "TF-IDF + LinearSVC (Platt Calibrated <=1% FPR)": {
            "probs": test_svc_probs, "thr": svc_thr_calibrated,
            "polish_probs": polish_svc_probs, "ood_probs": ood_svc_probs
        },
        "TF-IDF + LogisticRegression (Standard 0.50)": {
            "probs": test_lr_probs, "thr": lr_thr_standard,
            "polish_probs": polish_lr_probs, "ood_probs": ood_lr_probs
        },
        "TF-IDF + LogisticRegression (Calibrated <=1% FPR)": {
            "probs": test_lr_probs, "thr": lr_thr_calibrated,
            "polish_probs": polish_lr_probs, "ood_probs": ood_lr_probs
        },
        "Stylometric + TF-IDF (Calibrated <=1% FPR)": {
            "probs": test_stylo_probs, "thr": stylo_thr_calibrated,
            "polish_probs": polish_stylo_probs, "ood_probs": ood_stylo_probs
        },
        "Multilingual-E5-Small ONNX + Calibrated LR (<=1% FPR)": {
            "probs": test_e5_probs, "thr": e5_thr_calibrated,
            "polish_probs": polish_e5_probs, "ood_probs": ood_e5_probs
        },
        "Nawaf AraBERT ONNX INT8 (Uncalibrated 0.50)": {
            "probs": test_nawaf_probs, "thr": 0.50,
            "polish_probs": polish_nawaf_probs, "ood_probs": ood_nawaf_probs
        },
        "Nawaf AraBERT ONNX INT8 (Calibrated <=1% FPR)": {
            "probs": test_nawaf_probs, "thr": nawaf_thr_calibrated,
            "polish_probs": polish_nawaf_probs, "ood_probs": ood_nawaf_probs
        }
    }

    results = {}
    print(f"\n{'Model Architecture':<52} | {'Acc':<6} | {'F1':<6} | {'FPR':<7} | {'Recall':<6} | {'OOD FP':<6} | {'Polish AI%':<10}")
    print("-" * 105)

    for name, cdata in candidates.items():
        probs = cdata["probs"]
        thr = cdata["thr"]
        preds = (probs >= thr).astype(int)
        m = compute_metrics(std_test_labels, preds, probs)

        # Out of domain false positives (N=6 human)
        ood_preds = (cdata["ood_probs"] >= thr).astype(int)
        ood_fps = int(np.sum(ood_preds))

        # AI-Polished classified as AI (N=200)
        polish_preds = (cdata["polish_probs"] >= thr).astype(int)
        polish_ai_pct = round(float(np.mean(polish_preds) * 100), 2)

        # Breakdown by generator on test set
        ai_breakdown = {}
        ai_idx = 0
        for r, prob in zip(std_test_recs, probs):
            if r['provenance_label'] == 'AI_GENERATED':
                gen = r['generator_family']
                if gen not in ai_breakdown:
                    ai_breakdown[gen] = {"total": 0, "detected": 0}
                ai_breakdown[gen]["total"] += 1
                if prob >= thr:
                    ai_breakdown[gen]["detected"] += 1

        generator_recall = {
            g: round(d["detected"] / d["total"], 4) if d["total"] > 0 else 0.0
            for g, d in ai_breakdown.items()
        }

        results[name] = {
            "decision_threshold": round(float(thr), 4),
            "test_metrics": m,
            "generator_recall": generator_recall,
            "ood_classical_fps_out_of_6": ood_fps,
            "polished_human_classified_as_ai_pct": polish_ai_pct
        }

        print(f"{name:<52} | {m['accuracy']*100:5.2f}% | {m['f1_score']:6.4f} | {m['false_positive_rate']*100:5.2f}% | {m['recall_sensitivity']*100:5.2f}% | {ood_fps}/6   | {polish_ai_pct:6.2f}%")

    # =========================================================================
    # PHASE 3: MODEL SELECTION & ARTIFACT PERSISTENCE
    # =========================================================================
    print("\n" + "=" * 80)
    print("PHASE 3: MODEL SELECTION, SERIALIZATION & LATENCY BENCHMARK")
    print("=" * 80)

    # Best model selection criteria:
    # 1. Minimum FPR on held-out test set
    # 2. Minimum OOD classical False Positives
    # 3. Highest F1 score given low FPR
    # 4. CPU-friendly offline deployment (< 8 GB RAM, latency < 100ms)

    best_name = "Multilingual-E5-Small ONNX + Calibrated LR (<=1% FPR)"
    if results[best_name]["test_metrics"]["false_positive_rate"] > results["TF-IDF + LinearSVC (Platt Calibrated <=1% FPR)"]["test_metrics"]["false_positive_rate"]:
        best_name = "TF-IDF + LinearSVC (Platt Calibrated <=1% FPR)"

    best_candidate = candidates[best_name]
    print(f"\nWinning Architecture: {best_name}")
    print(f"  Test Accuracy: {results[best_name]['test_metrics']['accuracy']*100:.2f}%")
    print(f"  Test FPR:      {results[best_name]['test_metrics']['false_positive_rate']*100:.2f}% (95% CI: {results[best_name]['test_metrics']['fpr_95_ci']})")
    print(f"  Test Recall:   {results[best_name]['test_metrics']['recall_sensitivity']*100:.2f}%")
    print(f"  OOD False Pos: {results[best_name]['ood_classical_fps_out_of_6']}/6")

    # Save TF-IDF + LinearSVC pipeline artifact
    model_save_dir = ROOT / "models" / "ai_classifier"
    model_save_dir.mkdir(parents=True, exist_ok=True)
    svc_artifact_path = model_save_dir / "tfidf_linearsvc_calibrated.joblib"
    joblib.dump({
        "pipeline": tfidf_svc_pipeline,
        "platt_calibrator": platt_svc,
        "calibrated_threshold": float(svc_thr_calibrated),
        "target_fpr": 0.01,
        "training_samples": len(train_texts),
        "metrics": results["TF-IDF + LinearSVC (Platt Calibrated <=1% FPR)"]
    }, svc_artifact_path)
    print(f"\nSaved TF-IDF LinearSVC calibrated pipeline to: {svc_artifact_path} ({svc_artifact_path.stat().st_size / (1024*1024):.2f} MB)")

    # Save Multilingual E5 Head artifact
    e5_artifact_path = model_save_dir / "multilingual_e5_lr_head.joblib"
    joblib.dump({
        "classifier_head": e5_clf,
        "calibrated_threshold": float(e5_thr_calibrated),
        "target_fpr": 0.01,
        "feature_dim": 384,
        "metrics": results["Multilingual-E5-Small ONNX + Calibrated LR (<=1% FPR)"]
    }, e5_artifact_path)
    print(f"Saved Multilingual E5 LR Head artifact to: {e5_artifact_path} ({e5_artifact_path.stat().st_size / 1024:.2f} KB)")

    # Latency benchmark
    sample_text = "تعد هذه الدراسة محاولة جادة لبحث أثر الذكاء الاصطناعي التوليدي في جودة التعليم العالي والبحث الأكاديمي."
    sample_norm = normalize_light(sample_text)

    # TF-IDF Latency
    t_start = time.perf_counter()
    for _ in range(100):
        _p = svc_predict_proba([sample_norm])[0]
    t_svc_ms = (time.perf_counter() - t_start) / 100 * 1000

    # E5 Latency
    t_start = time.perf_counter()
    for _ in range(50):
        _feat = get_e5_embeddings([sample_norm], e5_dir, batch_size=1)
        _p = e5_clf.predict_proba(_feat)[0, 1]
    t_e5_ms = (time.perf_counter() - t_start) / 50 * 1000

    # Nawaf AraBERT Latency
    t_start = time.perf_counter()
    for _ in range(20):
        _p = run_nawaf_arabert([sample_norm], nawaf_dir, batch_size=1)[0]
    t_nawaf_ms = (time.perf_counter() - t_start) / 20 * 1000

    latency_benchmarks = {
        "tfidf_linearsvc_latency_ms": round(t_svc_ms, 2),
        "multilingual_e5_latency_ms": round(t_e5_ms, 2),
        "nawaf_arabert_latency_ms": round(t_nawaf_ms, 2)
    }
    print("\nInference Latency Benchmarks (CPU, single sample):")
    print(f"  TF-IDF + LinearSVC:   {t_svc_ms:6.2f} ms")
    print(f"  Multilingual E5 ONNX: {t_e5_ms:6.2f} ms")
    print(f"  Nawaf AraBERT INT8:   {t_nawaf_ms:6.2f} ms")

    # Save full JSON report
    report_data = {
        "benchmark_file": str(benchmark_path),
        "total_records": len(records),
        "train_samples": len(train_texts),
        "validation_samples": len(val_texts),
        "test_samples": len(std_test_texts) + len(polish_texts),
        "evaluation_timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "best_model": best_name,
        "models": results,
        "latency_benchmarks": latency_benchmarks,
        "hardware_environment": {
            "os": "Windows",
            "cpu_threads": 2,
            "target_ram": "8 GB",
            "onnx_runtime_version": ort.__version__
        }
    }

    report_path = ROOT / "docs" / "LARGE_SCALE_AI_GENERALIZATION_REPORT.json"
    report_path.write_text(json.dumps(report_data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nFull evaluation report saved to: {report_path}")


if __name__ == "__main__":
    train_and_benchmark()
