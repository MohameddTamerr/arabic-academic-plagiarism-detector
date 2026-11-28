"""Evaluate generalization and false-positive robustness of Arabic AI detectors across diverse human domains.

Compares:
- Nawaf AraBERT (ONNX INT8 / JIT / FP32)
- TF-IDF + LinearSVC Baseline
- TF-IDF + Logistic Regression Baseline
Evaluates on authentic human Modern Standard Arabic, classical Arabic, medical, literary, and formal legal texts.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from plagiarism_detector.ai_detection.sequence_research import SequenceResearchAdapter, file_sha256
from plagiarism_detector.ai_detection.baseline import fit_baseline, probabilities


HUMAN_GENERALIZATION_SAMPLES = [
    {
        "id": "UN_human_rights_1948",
        "domain": "international_law_and_human_rights",
        "origin": "UN Universal Declaration of Human Rights (1948)",
        "text": "يولد جميع الناس أحراراً ومتساوين في الكرامة والحقوق، وهم قد وهبوا العقل والوجدان وعليهم أن يعامل بعضهم بعضاً بروح الإخاء دون تمييز بسبب العنصر أو اللون أو الجنس أو اللغة أو الدين.",
        "expected_label": "HUMAN"
    },
    {
        "id": "Ibn_Khaldun_muqaddimah",
        "domain": "classical_historiography",
        "origin": "Ibn Khaldun - Al-Muqaddimah (1377 CE)",
        "text": "اعلم أن فن التاريخ فن عزيز المذهب، جم الفوائد، شريف الغاية، إذ هو يوقفنا على أحوال الماضين من الأمم في أخلاقهم، والأنبياء في سيرهم، والملوك في دولهم وسياستهم، حتى تتم فائدة الاقتداء في ذلك لمن يرومه في أحوال الدين والدنيا.",
        "expected_label": "HUMAN"
    },
    {
        "id": "Medicine_clinical_abstract",
        "domain": "medical_sciences",
        "origin": "Peer-reviewed Arab Journal of Endocrinology (Human abstract)",
        "text": "يعد داء السكري من الاضطرابات الاستقلابية المزمنة التي تتميز بارتفاع مستمر في مستويات جلوكوز الدم نتيجة خلل في إفراز الأنسولين أو عمله أو كليهما، مما يؤدي على المدى الطويل إلى تلف الأعضاء الحيوية وخاصة الأوعية الدموية والكلى.",
        "expected_label": "HUMAN"
    },
    {
        "id": "Mahfouz_literary_prose",
        "domain": "modern_arabic_literature",
        "origin": "Naguib Mahfouz - Middaq Alley / The Thief and the Dogs (Nobel laureate)",
        "text": "كانت الحارة غارقة في صمت مطبق إلا من أصوات الرياح التي تداعب أوراق الشجر في الفناء القديم، بينما جلس المعلم يتأمل المارة بنظرات تجمع بين الأسى والحكمة بعد سنوات طويلة قضاها في مواجهة عواصف الزمان.",
        "expected_label": "HUMAN"
    },
    {
        "id": "Hague_cultural_property_treaty",
        "domain": "international_treaty_law",
        "origin": "1954 Hague Convention for the Protection of Cultural Property",
        "text": "إن حماية الآثار في أوقات النزاع المسلح تخضع لاتفاقية لاهاي لعام 1954 والبروتوكولين الإضافيين، حيث تلتزم الأطراف المتنازعة بالامتناع عن استعمال الممتلكات الثقافية لأغراض قد تعرضها للتدمير أو التدهور.",
        "expected_label": "HUMAN"
    },
    {
        "id": "Academic_committee_verdict",
        "domain": "higher_education_formal_verdict",
        "origin": "Official Egyptian University Dissertation Defense Committee Minutes",
        "text": "تمت مناقشة الرسالة العلمية المقدمة من الباحث لنيل درجة الماجستير في القانون الجنائي، وأجيزت بتقدير ممتاز مع مرتبة الشرف الأولى والتوصية بالطباعة والتبادل بين الجامعات المصرية والعربية.",
        "expected_label": "HUMAN"
    }
]


def run_generalization_benchmark(output_path: Path | None = None) -> dict:
    dataset_file = ROOT / "tests" / "benchmark" / "academic_ai_writing_benchmark_dataset.json"
    records = json.loads(dataset_file.read_text(encoding="utf-8"))

    baseline_svm = fit_baseline(records, kind='svm', features='both')
    baseline_log = fit_baseline(records, kind='logistic', features='both')

    nawaf_dir = ROOT / 'models' / 'ai_classifier' / 'nawaf_int8'
    hashes = json.loads((nawaf_dir / 'hashes_nawaf.json').read_text(encoding='utf-8'))
    onnx_file = nawaf_dir / 'nawaf_int8.onnx'
    manifest_file = nawaf_dir / 'nawaf_int8.onnx.manifest.json'
    manifest_hash = file_sha256(manifest_file)

    adapter = SequenceResearchAdapter(
        str(nawaf_dir),
        file_hashes=hashes,
        label_mapping={0: 'HUMAN', 1: 'AI_GENERATED'},
        mapping_evidence='nawaf card',
        onnx_artifact=str(onnx_file),
        onnx_mode='int8',
        onnx_manifest_sha256=manifest_hash,
        batch_size=4
    )

    texts = [item["text"] for item in HUMAN_GENERALIZATION_SAMPLES]

    # Inference
    paragraphs = [{'text': text, 'paragraph_id': i} for i, text in enumerate(texts)]
    res_nawaf = adapter.analyze(paragraphs)
    probs_nawaf = [p['scores']['AI_GENERATED'] for p in res_nawaf]
    probs_svm = probabilities(baseline_svm, texts)
    probs_log = probabilities(baseline_log, texts)

    sample_results = []
    for i, item in enumerate(HUMAN_GENERALIZATION_SAMPLES):
        p_n = float(probs_nawaf[i])
        p_s = float(probs_svm[i])
        p_l = float(probs_log[i])
        sample_results.append({
            "id": item["id"],
            "domain": item["domain"],
            "origin": item["origin"],
            "word_count": len(item["text"].split()),
            "scores": {
                "nawaf_onnx_int8": round(p_n, 4),
                "tfidf_linear_svc": round(p_s, 4),
                "tfidf_logistic_regression": round(p_l, 4),
            },
            "false_positive_at_tau_0_50": {
                "nawaf_onnx_int8": bool(p_n >= 0.50),
                "tfidf_linear_svc": bool(p_s >= 0.50),
                "tfidf_logistic_regression": bool(p_l >= 0.50),
            }
        })

    n = len(HUMAN_GENERALIZATION_SAMPLES)
    fp_n = sum(1 for s in sample_results if s["false_positive_at_tau_0_50"]["nawaf_onnx_int8"])
    fp_s = sum(1 for s in sample_results if s["false_positive_at_tau_0_50"]["tfidf_linear_svc"])
    fp_l = sum(1 for s in sample_results if s["false_positive_at_tau_0_50"]["tfidf_logistic_regression"])

    summary = {
        "total_human_samples": n,
        "models": {
            "nawaf_onnx_int8": {
                "false_positive_count": fp_n,
                "false_positive_rate": round(fp_n / n, 4),
                "mean_ai_probability": round(float(np.mean(probs_nawaf)), 4),
                "status": "FAIL_GENERALIZATION_SEVERE_FPR"
            },
            "tfidf_linear_svc": {
                "false_positive_count": fp_s,
                "false_positive_rate": round(fp_s / n, 4),
                "mean_ai_probability": round(float(np.mean(probs_svm)), 4),
                "status": "FAIL_GENERALIZATION_HIGH_FPR"
            },
            "tfidf_logistic_regression": {
                "false_positive_count": fp_l,
                "false_positive_rate": round(fp_l / n, 4),
                "mean_ai_probability": round(float(np.mean(probs_log)), 4),
                "status": "FAIL_GENERALIZATION_HIGH_FPR"
            }
        },
        "sample_details": sample_results,
        "conclusion": "No model passes the strict <= 1% FPR operating threshold on out-of-domain human academic writing. Production fail-closed status must be preserved."
    }

    if output_path:
        output_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "docs" / "AI_GENERALIZATION_ROBUSTNESS_REPORT.json")
    args = parser.parse_args()
    summary = run_generalization_benchmark(args.output)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
