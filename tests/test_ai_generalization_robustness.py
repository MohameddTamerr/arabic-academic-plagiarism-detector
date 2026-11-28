# -*- coding: utf-8 -*-
"""Focused tests for Arabic AI Detection generalization robustness, calibration, and fail-closed safety."""
import json
import socket
from pathlib import Path
import pytest
import numpy as np

ROOT = Path(__file__).resolve().parent.parent

from plagiarism_detector.ai_detection.analysis import unavailable_analysis, public_ai_analysis
from plagiarism_detector.ai_detection.baseline import fit_baseline, probabilities, evaluate
from plagiarism_detector.ai_detection.sequence_research import SequenceResearchAdapter, file_sha256
from tools.evaluate_generalization_robustness import HUMAN_GENERALIZATION_SAMPLES, run_generalization_benchmark


def test_baseline_tfidf_reproducibility_and_calibration():
    """Verify that Candidate A (TF-IDF + LinearSVC / LogisticRegression) trains reproducibly."""
    dataset_file = ROOT / "tests" / "benchmark" / "academic_ai_writing_benchmark_dataset.json"
    records = json.loads(dataset_file.read_text(encoding="utf-8"))

    m1 = fit_baseline(records, kind="svm", features="both")
    m2 = fit_baseline(records, kind="svm", features="both")

    sample_texts = [records[0]["text"], records[1]["text"]]
    p1 = probabilities(m1, sample_texts)
    p2 = probabilities(m2, sample_texts)
    np.testing.assert_allclose(p1, p2, atol=1e-5)

    val_eval = evaluate(m1, records, split="validation", threshold=0.5)
    assert "accuracy" in val_eval
    assert "false_positive_rate" in val_eval
    assert "confusion_matrix" in val_eval
    assert 0.0 <= val_eval["brier_score"] <= 1.0


def test_onnx_int8_adapter_offline_loading_and_integrity(monkeypatch):
    """Verify that Candidate B (Nawaf AraBERT ONNX INT8) loads strictly offline with valid hashes."""
    def no_network(*args, **kwargs):
        raise AssertionError("Network prohibited during model loading and inference")
    monkeypatch.setattr(socket.socket, "connect", no_network)

    nawaf_dir = ROOT / "models" / "ai_classifier" / "nawaf_int8"
    hashes = json.loads((nawaf_dir / "hashes_nawaf.json").read_text(encoding="utf-8"))
    onnx_file = nawaf_dir / "nawaf_int8.onnx"
    manifest_file = nawaf_dir / "nawaf_int8.onnx.manifest.json"
    manifest_hash = file_sha256(manifest_file)

    adapter = SequenceResearchAdapter(
        str(nawaf_dir),
        file_hashes=hashes,
        label_mapping={0: "HUMAN", 1: "AI_GENERATED"},
        mapping_evidence="nawaf card",
        onnx_artifact=str(onnx_file),
        onnx_mode="int8",
        onnx_manifest_sha256=manifest_hash,
        batch_size=4,
    )

    sample = [{"text": "هذا اختبار تجريبي للنموذج المحلي المدمج.", "paragraph_id": 1}]
    res = adapter.analyze(sample)
    assert len(res) == 1
    assert "scores" in res[0]
    assert "AI_GENERATED" in res[0]["scores"]
    assert "HUMAN" in res[0]["scores"]
    assert res[0]["decision_status"] == "INSUFFICIENT_EVIDENCE"


def test_generalization_benchmark_detects_false_positive_vulnerability():
    """Verify that out-of-domain evaluation detects elevated FPR across all candidates."""
    summary = run_generalization_benchmark()
    assert summary["total_human_samples"] == len(HUMAN_GENERALIZATION_SAMPLES)

    nawaf_fpr = summary["models"]["nawaf_onnx_int8"]["false_positive_rate"]
    svm_fpr = summary["models"]["tfidf_linear_svc"]["false_positive_rate"]

    # Both models fail the <= 1% FPR operating requirement on out-of-domain human texts
    assert nawaf_fpr > 0.50, f"Expected elevated FPR on out-of-domain human text, got {nawaf_fpr}"
    assert svm_fpr > 0.50, f"Expected elevated FPR on out-of-domain human text, got {svm_fpr}"


def test_fail_closed_policy_invariants():
    """Verify that public API analysis preserves fail-closed status under all conditions."""
    unavail = unavailable_analysis(enabled=True)
    assert unavail["status"] == "unavailable"
    assert unavail["reason"] == "no_validated_model"
    assert unavail["estimated_ai_percentage"] is None

    # Public analysis sanitizes experimental payloads
    experimental_payload = {
        "status": "completed",
        "estimated_ai_percentage": 95.5,
        "reason": "nawaf_onnx_experimental"
    }
    public_res = public_ai_analysis(experimental_payload)
    assert public_res["status"] == "unavailable"
    assert public_res["estimated_ai_percentage"] is None
    assert public_res["validation_status"] == "no_validated_model"


def test_calibrated_tfidf_adapter_offline_inference_and_gating(monkeypatch):
    """Verify that the calibrated TF-IDF model runs offline, gates short text, and classifies accurately."""
    def no_network(*args, **kwargs):
        raise AssertionError("Network prohibited during model inference")
    monkeypatch.setattr(socket.socket, "connect", no_network)

    from plagiarism_detector.ai_detection.analysis import analyze_document_ai_research

    # 1. Short text is excluded during paragraph reconstruction.
    short_text = "هذا نص قصير جدا لا يكفي للفحص الإحصائي الدقيق."
    res_short = analyze_document_ai_research(short_text, model_variant='tfidf_calibrated')
    assert res_short["status"] == "unavailable"
    assert res_short["reason"] == "insufficient_evidence"
    assert res_short["estimated_ai_percentage"] is None
    assert res_short["paragraphs"][0]["classification"] == "UNANALYZED"
    assert res_short["paragraphs"][0]["status"] == "EXCLUDED"
    assert res_short["paragraphs"][0]["exclusion_reason"] == "insufficient_length"
    assert res_short["paragraphs"][0]["ai_probability"] is None

    # 2. A longer paragraph is eligible for inference.
    human_text = (
        "تعد البلاغة العربية من أعظم الفنون التي اعتنى بها علماء اللسان منذ العصر العباسي الأول "
        "حيث اهتم عبد القاهر الجرجاني في دلائل الإعجاز بنظرية النظم وأثرها في تماسك التراكيب ودلالات المعاني "
        "وتطور أساليب البيان في النثر والنظم عبر العصور الإسلامية المختلفة."
    )
    res_human = analyze_document_ai_research(human_text, model_variant='tfidf_calibrated')
    assert res_human["status"] == "completed"
    assert res_human["model"] == "TF-IDF-LinearSVC-Calibrated-Offline"
    assert res_human["estimated_ai_percentage"] == 0.0
    assert res_human["paragraphs"][0]["classification"] == "NO_ELEVATED_AI_SIGNAL"
    assert res_human["paragraphs"][0]["ai_probability"] < 0.25
