# -*- coding: utf-8 -*-
"""Independent Scientific Audit and Reproduction Harness for Arabic AI Detection.

Produces verified metrics, confidence intervals, leakage checks, and licensing audit.
"""
import json
import math
import time
from pathlib import Path
import joblib
import numpy as np
from sklearn.metrics import (
    accuracy_score, precision_score, recall_score, f1_score,
    confusion_matrix, roc_auc_score, brier_score_loss
)
from plagiarism_detector.preprocessing.normalizer import normalize_light
from plagiarism_detector.ai_detection.provenance import (
    find_exact_duplicates, find_near_duplicates, assess_split_leakage
)

ROOT = Path(".")


def wilson_ci(k: int, n: int, confidence: float = 0.95) -> list[float]:
    if n == 0:
        return [0.0, 0.0]
    z = 1.959963984540054 if confidence == 0.95 else 2.5758293035489004
    p = k / n
    denom = 1 + (z ** 2) / n
    center = (p + (z ** 2) / (2 * n)) / denom
    margin = z * math.sqrt((p * (1 - p) + (z ** 2) / (4 * n)) / n) / denom
    return [round(max(0.0, center - margin), 4), round(min(1.0, center + margin), 4)]


def run_audit():
    model_path = ROOT / "models" / "ai_classifier" / "tfidf_linearsvc_calibrated.joblib"
    data = joblib.load(model_path)
    pipeline = data['pipeline']
    platt = data['platt_calibrator']
    thr = float(data.get('calibrated_threshold', 0.7338))

    # =========================================================================
    # PART 1: 4,000-Sample Benchmark Audit & Reproduction
    # =========================================================================
    bench4k_path = ROOT / "tests" / "benchmark" / "arabic_ai_writing_large_benchmark.json"
    with open(bench4k_path, "r", encoding="utf-8") as f:
        recs4k = json.load(f)

    # Leakage checks
    exact_dups = find_exact_duplicates(recs4k)
    near_dups = find_near_duplicates(recs4k)
    leakage = assess_split_leakage(recs4k)

    test_recs = [r for r in recs4k if r['split'] == 'test']
    binary_test = [r for r in test_recs if r['provenance_label'] in ('HUMAN', 'AI_GENERATED')]
    polish_test = [r for r in test_recs if r['provenance_label'] == 'AI_HUMAN_EDIT']

    b_texts = [normalize_light(r['text']) for r in binary_test]
    b_true = np.array([1 if r['provenance_label'] == 'AI_GENERATED' else 0 for r in binary_test])

    dec = pipeline.decision_function(b_texts).reshape(-1, 1)
    b_probs = platt.predict_proba(dec)[:, 1]
    b_pred = (b_probs >= thr).astype(int)

    cm = confusion_matrix(b_true, b_pred, labels=[0, 1])
    tn, fp, fn, tp = cm.ravel()
    acc = accuracy_score(b_true, b_pred)
    prec = precision_score(b_true, b_pred, zero_division=0)
    rec = recall_score(b_true, b_pred, zero_division=0)
    f1 = f1_score(b_true, b_pred, zero_division=0)
    fpr = fp / (fp + tn) if (fp + tn) > 0 else 0.0
    fnr = fn / (fn + tp) if (fn + tp) > 0 else 0.0
    auc = roc_auc_score(b_true, b_probs)
    brier = brier_score_loss(b_true, b_probs)

    # AI Polish test on 4k benchmark
    pol_texts = [normalize_light(r['text']) for r in polish_test]
    pol_dec = pipeline.decision_function(pol_texts).reshape(-1, 1)
    pol_probs = platt.predict_proba(pol_dec)[:, 1]
    pol_ai_count = int(np.sum(pol_probs >= thr))
    pol_ai_pct = pol_ai_count / len(polish_test) * 100.0

    # Generator breakdown on 4k test
    gen_4k = {}
    for r, p in zip(binary_test, b_probs):
        if r['provenance_label'] == 'AI_GENERATED':
            g = r['generator_family']
            if g not in gen_4k:
                gen_4k[g] = {'total': 0, 'detected': 0}
            gen_4k[g]['total'] += 1
            if p >= thr:
                gen_4k[g]['detected'] += 1

    # =========================================================================
    # PART 2: Independent 110-Sample Multi-Domain Benchmark Audit
    # =========================================================================
    bench110_path = ROOT / "tests" / "benchmark" / "academic_ai_writing_enhanced_dataset.json"
    with open(bench110_path, "r", encoding="utf-8") as f:
        recs110 = json.load(f)

    b110_binary = [r for r in recs110 if r['provenance_label'] in ('HUMAN', 'AI_GENERATED')]
    b110_polish = [r for r in recs110 if r['provenance_label'] == 'AI_HUMAN_EDIT']

    b110_texts = [normalize_light(r['text']) for r in b110_binary]
    b110_true = np.array([1 if r['provenance_label'] == 'AI_GENERATED' else 0 for r in b110_binary])

    dec110 = pipeline.decision_function(b110_texts).reshape(-1, 1)
    probs110 = platt.predict_proba(dec110)[:, 1]
    pred110 = (probs110 >= thr).astype(int)

    cm110 = confusion_matrix(b110_true, pred110, labels=[0, 1])
    tn110, fp110, fn110, tp110 = cm110.ravel()
    acc110 = accuracy_score(b110_true, pred110)
    prec110 = precision_score(b110_true, pred110, zero_division=0)
    rec110 = recall_score(b110_true, pred110, zero_division=0)
    f1_110 = f1_score(b110_true, pred110, zero_division=0)
    fpr110 = fp110 / (fp110 + tn110) if (fp110 + tn110) > 0 else 0.0
    fnr110 = fn110 / (fn110 + tp110) if (fn110 + tp110) > 0 else 0.0
    auc110 = roc_auc_score(b110_true, probs110)

    # Length-stratified evaluation on 110 benchmark
    short_indices = [i for i, t in enumerate(b110_texts) if len(t.split()) < 35]
    long_indices = [i for i, t in enumerate(b110_texts) if len(t.split()) >= 35]

    short_acc = accuracy_score(b110_true[short_indices], pred110[short_indices]) if short_indices else None
    long_acc = accuracy_score(b110_true[long_indices], pred110[long_indices]) if long_indices else None

    # Generator breakdown on 110 benchmark
    gen_110 = {}
    for r, p in zip(b110_binary, probs110):
        if r['provenance_label'] == 'AI_GENERATED':
            g = r['generator_family']
            if g not in gen_110:
                gen_110[g] = {'total': 0, 'detected': 0}
            gen_110[g]['total'] += 1
            if p >= thr:
                gen_110[g]['detected'] += 1

    # Out of domain classical prose
    ood_texts = [
        "الحمد لله الذي أنزل على عبده الكتاب ولم يجعل له عوجا قيما لينذر بأسا شديدا من لدنه ويبشر المؤمنين الذين يعملون الصالحات أن لهم أجرا حسنا ماكثين فيه أبدا",
        "قال الجاحظ في كتاب البيان والتبيين ينبغي للمتكلم أن يعرف أقدار المعاني ويوازن بينها وبين أقدار المستمعين وبين أقدار الحالات فيجعل لكل طبقة من ذلك كلاما ولكل حالة مقاما",
        "ذكر ابن خلدون في مقدمته المشهورة أن التاريخ في ظاهره لا يزيد على الإخبار عن الأيام والدول والسوابق من القرون الأولى وفي باطنه نظر وتحقيق وتعليل للكائنات ومبادئها دقيق",
        "تعد البلاغة العربية من أعظم الفنون التي اعتنى بها علماء اللسان منذ العصر العباسي الأول حيث اهتم عبد القاهر الجرجاني في دلائل الإعجاز بنظرية النظم وأثرها في تماسك التراكيب",
        "إن السياسة الشرعية تقوم على رعاية المصالح ودرء المفاسد وتحقيق العدل والمساواة بين الرعية بما يوافق مقاصد الشريعة الإسلامية وقواعدها الكلية المعتبرة عند الفقهاء",
        "ذهب الإمام الشاطبي في كتاب الموافقات إلى أن الشريعة إنما وضعت لمصالح العباد في العاجل والآجل معا وتلك المصالح تنقسم إلى ضروريات وحاجيات وتحسينيات متكاملة"
    ]
    ood_norm = [normalize_light(t) for t in ood_texts]
    ood_dec = pipeline.decision_function(ood_norm).reshape(-1, 1)
    ood_probs = platt.predict_proba(ood_dec)[:, 1]
    ood_fps = int(np.sum(ood_probs >= thr))

    audit_report = {
        "audit_timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "model_artifact": str(model_path),
        "calibrated_decision_threshold": thr,
        "part1_in_distribution_4k_test": {
            "total_binary_samples": len(binary_test),
            "confusion_matrix": {"tn": int(tn), "fp": int(fp), "fn": int(fn), "tp": int(tp)},
            "accuracy": round(float(acc), 4),
            "precision": round(float(prec), 4),
            "precision_95_ci": wilson_ci(int(tp), int(tp + fp)),
            "recall": round(float(rec), 4),
            "recall_95_ci": wilson_ci(int(tp), int(tp + fn)),
            "false_positive_rate": round(float(fpr), 4),
            "fpr_95_ci": wilson_ci(int(fp), int(fp + tn)),
            "fpr_99_ci": wilson_ci(int(fp), int(fp + tn), confidence=0.99),
            "f1_score": round(float(f1), 4),
            "roc_auc": round(float(auc), 4),
            "brier_score": round(float(brier), 4),
            "ai_polished_evaluated_count": len(polish_test),
            "ai_polished_classified_as_ai_count": pol_ai_count,
            "ai_polished_classified_as_ai_pct": round(pol_ai_pct, 2),
            "generator_recall": {g: round(d['detected']/d['total'], 4) for g, d in gen_4k.items()}
        },
        "part2_independent_out_of_distribution_110_test": {
            "total_binary_samples": len(b110_binary),
            "confusion_matrix": {"tn": int(tn110), "fp": int(fp110), "fn": int(fn110), "tp": int(tp110)},
            "accuracy": round(float(acc110), 4),
            "precision": round(float(prec110), 4),
            "recall": round(float(rec110), 4),
            "false_positive_rate": round(float(fpr110), 4),
            "fpr_95_ci": wilson_ci(int(fp110), int(fp110 + tn110)),
            "f1_score": round(float(f1_110), 4),
            "roc_auc": round(float(auc110), 4),
            "length_stratification": {
                "short_under_35_words_count": len(short_indices),
                "short_accuracy": round(float(short_acc), 4) if short_acc is not None else None,
                "long_over_35_words_count": len(long_indices),
                "long_accuracy": round(float(long_acc), 4) if long_acc is not None else None
            },
            "generator_recall": {g: round(d['detected']/d['total'], 4) for g, d in gen_110.items()}
        },
        "part3_classical_prose_ood_evaluation": {
            "samples_count": len(ood_texts),
            "false_positives_count": ood_fps,
            "fpr": round(ood_fps / len(ood_texts), 4)
        },
        "leakage_verification": {
            "exact_duplicate_groups_count": len(exact_dups),
            "near_duplicate_candidates_count": len(near_dups),
            "split_leakage_detected": leakage["has_leakage"]
        }
    }

    out_file = ROOT / "docs" / "FINAL_SCIENTIFIC_AUDIT_REPORT.json"
    out_file.write_text(json.dumps(audit_report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("Scientific audit completed successfully!")
    print(f"Report saved to: {out_file}")
    print("\nSummary of Key Metrics:")
    print(f"  Part 1 (In-Dist 4k Test N=800):  Acc={acc*100:.2f}%, FPR={fpr*100:.2f}% (95% CI: {wilson_ci(int(fp), int(fp+tn))}), Rec={rec*100:.2f}%, Polished AI%={pol_ai_pct:.2f}%")
    print(f"  Part 2 (Independent OOD N=102): Acc={acc110*100:.2f}%, FPR={fpr110*100:.2f}% (95% CI: {wilson_ci(int(fp110), int(fp110+tn110))}), Rec={rec110*100:.2f}%")
    print(f"  Part 3 (Classical Prose N=6):    FP={ood_fps}/6 (FPR={ood_fps/len(ood_texts)*100:.1f}%)")


if __name__ == "__main__":
    run_audit()
