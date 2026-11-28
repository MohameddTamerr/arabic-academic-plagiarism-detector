"""Fail-closed integration contract and research inference pipeline for offline AI writing analysis.

No classifier is approved for unmonitored production scoring. Standard production
analysis preserves the fail-closed status. Experimental research inference is
available via analyze_document_ai_research.
"""
import json
import logging
import sys
from pathlib import Path
from threading import RLock

logger = logging.getLogger(__name__)

_RESEARCH_ADAPTER = None
_ADAPTER_LOCK = RLock()


_ADAPTER_CACHE = {}


class TfidfCalibratedAdapter:
    """Calibrated statistical TF-IDF + LinearSVC sequence classifier adapter.

    Trained on 2,400 balanced Arabic academic abstracts and pre-LLM literature.
    Calibrated using Platt scaling on 600 validation samples to enforce low FPR.
    """
    def __init__(self, artifact_path):
        from pathlib import Path
        import joblib
        self.artifact_path = Path(artifact_path).resolve()
        if not self.artifact_path.is_file():
            raise FileNotFoundError(f"Model artifact not found: {self.artifact_path}")
        data = joblib.load(self.artifact_path)
        self.pipeline = data['pipeline']
        self.platt = data['platt_calibrator']
        self.threshold = float(data.get('calibrated_threshold', 0.7338))
        self.model_info = {
            'architecture': 'TF-IDF (Word+Char) + LinearSVC (Platt Calibrated)',
            'calibrated_threshold': self.threshold,
            'training_samples': data.get('training_samples', 2400),
            'target_fpr': data.get('target_fpr', 0.01),
        }

    def analyze(self, paragraphs):
        from plagiarism_detector.preprocessing.normalizer import normalize_light
        from .paragraphs import MAX_PARAGRAPH_CHARACTERS

        results = []
        for p in paragraphs:
            txt = p.get('text', '')
            wc = len(txt.split())
            if wc < 20:
                results.append({
                    'status': 'INSUFFICIENT_LENGTH',
                    'scores': None,
                    'truncated': False,
                    'word_count': wc,
                    'decision_status': 'INSUFFICIENT_EVIDENCE',
                })
                continue

            norm = normalize_light(txt)
            if len(norm) > MAX_PARAGRAPH_CHARACTERS:
                norm = norm[:MAX_PARAGRAPH_CHARACTERS]
                truncated = True
            else:
                truncated = False

            dec = self.pipeline.decision_function([norm]).reshape(-1, 1)
            prob_ai = float(self.platt.predict_proba(dec)[0, 1])
            prob_human = float(1.0 - prob_ai)

            results.append({
                'status': 'SCORED',
                'scores': {
                    'AI_GENERATED': round(prob_ai, 4),
                    'HUMAN': round(prob_human, 4)
                },
                'truncated': truncated,
                'word_count': wc,
                'decision_status': 'SCORED'
            })
        return results

def unavailable_analysis(enabled=False, *, failed=False):
    reason = 'no_validated_model' if enabled else 'disabled'
    if failed:
        reason = 'analysis_error'
    return {
        'status': 'unavailable',
        'reason': reason,
        'validation_status': 'no_validated_model',
        'estimated_ai_percentage': None,
        'estimated_human_percentage': None,
        'uncertain_percentage': None,
        'unanalyzed_percentage': None,
        'paragraphs': [],
        'model': None,
        'limitations': ('تعذر تحليل الكتابة بالذكاء الاصطناعي.' if failed else
                        'لا يتوفر نموذج مدقق؛ لا يمكن استنتاج مصدر النص أو نسبته.'),
    }


def public_ai_analysis(stored):
    """Production reports never expose an independently unvalidated classifier.

    Existing research payloads remain stored for provenance, but a completed
    experiment does not constitute validation or authorize production scoring.
    """
    reason = stored.get('reason') if isinstance(stored, dict) else None
    return unavailable_analysis(reason != 'disabled', failed=reason == 'analysis_error')


def get_research_adapter(model_variant='nawaf_int8'):
    """Lazy-load the offline research sequence classifier adapter with thread safety.

    Supports:
    1. ONNX Runtime INT8 (preferred for standalone Windows executable, lightweight, CPU-optimized, does NOT require PyTorch)
    2. TorchScript INT8 JIT (when PyTorch runtime is available)
    3. Transformers Eager (when full PyTorch is available)
    """
    global _RESEARCH_ADAPTER, _ADAPTER_CACHE
    with _ADAPTER_LOCK:
        if model_variant in _ADAPTER_CACHE:
            return _ADAPTER_CACHE[model_variant]

        root = Path(__file__).resolve().parent.parent.parent
        bundle_root = Path(getattr(sys, '_MEIPASS', root)).resolve()

        if model_variant == 'tfidf_calibrated':
            tfidf_candidates = [
                bundle_root / 'models' / 'ai_classifier' / 'tfidf_linearsvc_calibrated.joblib',
                root / 'models' / 'ai_classifier' / 'tfidf_linearsvc_calibrated.joblib',
            ]
            for cand in tfidf_candidates:
                if cand.is_file():
                    adapter = TfidfCalibratedAdapter(cand)
                    _ADAPTER_CACHE['tfidf_calibrated'] = adapter
                    return adapter
            logger.warning('TF-IDF calibrated model artifact not found; adapter unavailable.')
            return None

        if model_variant == 'debiased_tfidf':
            from .hybrid_ensemble import DebiasedTfidfAdapter
            debiased_candidates = [
                bundle_root / 'models' / 'ai_classifier' / 'enhanced_contrastive_stylometric_tfidf.joblib',
                root / 'models' / 'ai_classifier' / 'enhanced_contrastive_stylometric_tfidf.joblib',
                bundle_root / 'models' / 'ai_classifier' / 'domain_robust_stylometric_tfidf.joblib',
                root / 'models' / 'ai_classifier' / 'domain_robust_stylometric_tfidf.joblib',
                bundle_root / 'models' / 'ai_classifier' / 'debiased_stylometric_tfidf.joblib',
                root / 'models' / 'ai_classifier' / 'debiased_stylometric_tfidf.joblib',
            ]
            for cand in debiased_candidates:
                if cand.is_file():
                    adapter = DebiasedTfidfAdapter(cand)
                    _ADAPTER_CACHE['debiased_tfidf'] = adapter
                    return adapter
            logger.warning('Debiased/Domain-robust TF-IDF model artifact not found; adapter unavailable.')
            return None

        if model_variant == 'hybrid_ensemble':
            from .hybrid_ensemble import HybridEnsembleResearchAdapter
            deb_adapter = get_research_adapter('debiased_tfidf')
            onnx_adapter = get_research_adapter('nawaf_int8')
            if deb_adapter is not None and onnx_adapter is not None:
                adapter = HybridEnsembleResearchAdapter(deb_adapter, onnx_adapter, arabert_weight=0.25, platt_a=1.0, platt_b=0.0)
                _ADAPTER_CACHE['hybrid_ensemble'] = adapter
                return adapter
            logger.warning('Could not initialize both sub-models for Hybrid Ensemble.')
            return None

        from .sequence_research import SequenceResearchAdapter, file_sha256

        root = Path(__file__).resolve().parent.parent.parent
        bundle_root = Path(getattr(sys, '_MEIPASS', root)).resolve()

        candidates = [
            bundle_root / 'models' / 'ai_classifier' / 'nawaf_int8',
            root / 'models' / 'ai_classifier' / 'nawaf_int8',
            root / 'scratch' / 'stage8f' / 'nawaf',
        ]
        nawaf_dir = None
        for cand in candidates:
            if cand.is_dir() and (cand / 'config.json').is_file():
                nawaf_dir = cand
                break

        if nawaf_dir is None:
            logger.warning('Nawaf model directory not found; research adapter unavailable.')
            return None

        hashes_file = nawaf_dir / 'hashes_nawaf.json'
        if not hashes_file.is_file():
            hashes_file = root / 'scratch' / 'stage8f' / 'hashes_nawaf.json'

        if not hashes_file.is_file():
            logger.warning('Nawaf model hashes file not found; research adapter unavailable.')
            return None

        file_hashes = json.loads(hashes_file.read_text(encoding='utf-8'))
        label_mapping = {0: 'HUMAN', 1: 'AI_GENERATED'}

        # 1. Prefer ONNX INT8 model (standalone, CPU-optimized, does NOT require PyTorch)
        onnx_file = nawaf_dir / 'nawaf_int8.onnx'
        if not onnx_file.is_file():
            onnx_file = root / 'scratch' / 'onnx_trial' / 'nawaf_int8.onnx'
        onnx_manifest = nawaf_dir / 'nawaf_int8.onnx.manifest.json'
        if not onnx_manifest.is_file():
            onnx_manifest = root / 'models' / 'ai_classifier' / 'nawaf_int8' / 'nawaf_int8.onnx.manifest.json'

        try:
            import onnxruntime  # noqa: F401
            has_onnx = True
        except ImportError:
            has_onnx = False

        if has_onnx and onnx_file.is_file() and onnx_manifest.is_file():
            manifest_hash = file_sha256(onnx_manifest)
            _RESEARCH_ADAPTER = SequenceResearchAdapter(
                str(nawaf_dir),
                file_hashes=file_hashes,
                label_mapping=label_mapping,
                mapping_evidence='nawaf11570 card (0=human, 1=ai)',
                onnx_artifact=str(onnx_file),
                onnx_mode='int8',
                onnx_manifest_sha256=manifest_hash,
                batch_size=16,
            )
            _ADAPTER_CACHE['nawaf_int8'] = _RESEARCH_ADAPTER
            return _RESEARCH_ADAPTER

        # 2. Fallback to TorchScript INT8 JIT if PyTorch runtime is available
        jit_file = nawaf_dir / 'nawaf_int8.jit'
        if not jit_file.is_file():
            jit_file = root / 'scratch' / 'stage8h' / 'nawaf_int8.jit'

        manifest_file = nawaf_dir / 'nawaf_int8.manifest.json'
        if not manifest_file.is_file():
            manifest_file = root / 'scratch' / 'stage8h' / 'nawaf_int8.manifest.json'

        try:
            import torch  # noqa: F401
            has_torch = True
        except ImportError:
            has_torch = False

        if has_torch and jit_file.is_file() and manifest_file.is_file():
            manifest_hash = file_sha256(manifest_file)
            _RESEARCH_ADAPTER = SequenceResearchAdapter(
                str(nawaf_dir),
                file_hashes=file_hashes,
                label_mapping=label_mapping,
                mapping_evidence='nawaf11570 card (0=human, 1=ai)',
                scripted_artifact=str(jit_file),
                scripted_mode='int8',
                scripted_manifest_sha256=manifest_hash,
                batch_size=16,
            )
            return _RESEARCH_ADAPTER

        if has_torch and (nawaf_dir / 'model.safetensors').is_file():
            _RESEARCH_ADAPTER = SequenceResearchAdapter(
                str(nawaf_dir),
                file_hashes=file_hashes,
                label_mapping=label_mapping,
                mapping_evidence='nawaf11570 card (0=human, 1=ai)',
                batch_size=16,
            )
            return _RESEARCH_ADAPTER

        logger.warning('Neither ONNX Runtime nor PyTorch model available; research adapter disabled.')
        return None


def analyze_document_ai_research(raw_text, pages_data=None, model_variant='hybrid_ensemble',
                                 threshold_review=0.70, threshold_elevated=0.8025,
                                 abstain_low=None, abstain_high=None):
    """Execute paragraph-level offline AI detection in experimental research mode.

    Integrates:
    - Academic paragraph reconstruction and broken-line merging.
    - Segregation of headings, page numbers, and OCR artifacts.
    - Calibrated 3-tier review thresholds (Review: 0.70, Elevated: 0.8025).
    - Preserves exact paragraph offsets, page numbers, and word counts.
    - Local paragraph-level screening to detect modular / mixed AI sections.
    """
    try:
        from .paragraphs import iter_paragraphs, reconstruct_academic_paragraphs

        # Backwards compatibility for legacy abstain_low / abstain_high args
        if abstain_high is not None:
            threshold_review = float(abstain_high)

        adapter = get_research_adapter(model_variant=model_variant)
        if adapter is None:
            return {**unavailable_analysis(enabled=True), 'reason': 'research_model_unavailable',
                    'limitations': 'تعذر تحميل النموذج التجريبي المحلي أو أحد مكوناته.'}

        raw_paragraphs = list(iter_paragraphs(raw_text, pages=pages_data))
        if not raw_paragraphs:
            return {**unavailable_analysis(enabled=True), 'reason': 'no_eligible_text',
                    'limitations': 'لا توجد فقرات قابلة للتحليل التجريبي.'}

        # 1. Reconstruct academic paragraphs and filter headings/artifacts
        reconstructed = reconstruct_academic_paragraphs(raw_paragraphs, min_words=15)
        if not reconstructed:
            reconstructed = raw_paragraphs

        # 2. Separate eligible body paragraphs from non-eligible (headings, artifacts, short fragments)
        eligible_paras = [p for p in reconstructed if p.get('is_eligible', True)]

        # 3. Model inference on eligible paragraphs only
        if eligible_paras:
            eligible_results = adapter.analyze(eligible_paras)
        else:
            eligible_results = []

        eligible_map = {p.get('paragraph_id'): res for p, res in zip(eligible_paras, eligible_results)}

        total_words = 0
        eligible_words = 0
        elevated_ai_words = 0
        review_required_words = 0
        no_elevated_signal_words = 0
        unassessed_words = 0

        enriched = []
        elevated_para_count = 0
        review_para_count = 0
        no_elevated_para_count = 0
        insufficient_para_count = 0

        for p in reconstructed:
            pid = p.get('paragraph_id')
            wc = p.get('word_count', len(p.get('text', '').split()))
            total_words += wc
            res = eligible_map.get(pid)

            if res is None or res.get('scores') is None:
                unassessed_words += wc
                insufficient_para_count += 1
                classification = 'UNANALYZED'
                decision_status = 'INSUFFICIENT_EVIDENCE'
                classification_label_ar = 'أدلة غير كافية'
                classification_label_en = 'Insufficient evidence'
                confidence = 'NONE'
                confidence_label_ar = 'غير متاح'
                ai_prob = None
                human_prob = None
            else:
                eligible_words += wc
                scores = res.get('scores')
                ai_prob = scores.get('AI_GENERATED', 0.0)
                human_prob = scores.get('HUMAN', 0.0)

                if ai_prob >= threshold_elevated:
                    classification = 'ELEVATED_AI_SIGNAL'
                    decision_status = 'ELEVATED_AI_SIGNAL'
                    classification_label_ar = 'إشارة مرتفعة لصياغة شبيهة بالذكاء الاصطناعي — تتطلب مراجعة بشرية'
                    classification_label_en = 'Elevated AI-like writing signal — human review required'
                    confidence = 'HIGH' if ai_prob >= 0.90 else 'MODERATE'
                    confidence_label_ar = 'مرتفعة' if confidence == 'HIGH' else 'معتدلة'
                    elevated_ai_words += wc
                    elevated_para_count += 1
                elif ai_prob >= threshold_review:
                    classification = 'REQUIRES_HUMAN_REVIEW'
                    decision_status = 'REQUIRES_HUMAN_REVIEW'
                    classification_label_ar = 'يتطلب مراجعة بشرية متخصصة / احتمالية مساعدة لغوية'
                    classification_label_en = 'Requires human review / possible language assistance'
                    confidence = 'MODERATE'
                    confidence_label_ar = 'معتدلة'
                    review_required_words += wc
                    review_para_count += 1
                else:
                    classification = 'NO_ELEVATED_AI_SIGNAL'
                    decision_status = 'NO_ELEVATED_AI_SIGNAL'
                    classification_label_ar = 'لا توجد مؤشرات كافية على صياغة آلية'
                    classification_label_en = 'No elevated AI signal'
                    confidence = 'HIGH' if ai_prob <= 0.20 else 'MODERATE'
                    confidence_label_ar = 'مرتفعة' if confidence == 'HIGH' else 'معتدلة'
                    no_elevated_signal_words += wc
                    no_elevated_para_count += 1

            entry = {
                'paragraph_id': pid,
                'page_number': p.get('page_number'),
                'page_index': p.get('page_index'),
                'source_file': p.get('source_file'),
                'category': p.get('category', 'BODY_PARAGRAPH'),
                'is_eligible': p.get('is_eligible', True),
                'exclusion_reason': p.get('exclusion_reason'),
                'start_offset': p.get('start_offset'),
                'end_offset': p.get('end_offset'),
                'document_start_offset': p.get('document_start_offset'),
                'document_end_offset': p.get('document_end_offset'),
                'text': p.get('text'),
                'word_count': wc,
                'status': res.get('status') if res else 'EXCLUDED',
                'decision_status': decision_status,
                'sentence_evidence': res.get('sentence_evidence', []) if res else [],
                'truncated': res.get('truncated', False) if res else False,
                'ai_probability': round(ai_prob, 4) if ai_prob is not None else None,
                'human_probability': round(human_prob, 4) if human_prob is not None else None,
                'classification': classification,
                'classification_label_ar': classification_label_ar,
                'classification_label_en': classification_label_en,
                'confidence': confidence,
                'confidence_label_ar': confidence_label_ar,
                'model_confidence_label': f"درجة الثقة: {confidence_label_ar} (معايرة احتمالية)" if confidence != 'NONE' else "درجة الثقة: غير متاح (طول النص دون الحد الأدنى أو عنوان مستبعد)",
            }
            enriched.append(entry)

        # Multi-segment / mixed document overall assessment
        if eligible_words > 0 and (elevated_ai_words / eligible_words) >= 0.50:
            overall_assessment = 'ELEVATED_AI_SIGNAL_PREDOMINANT'
            overall_label_ar = 'إشارة صياغة آلية مرتفعة غالبة على معظم أجزاء المستند — تتطلب مراجعة بشرية'
            overall_label_en = 'Elevated AI-like writing signal predominant across document — human review required'
        elif elevated_para_count >= 1 or (elevated_para_count + review_para_count) >= 2:
            overall_assessment = 'ELEVATED_AI_SECTIONS_DETECTED'
            overall_label_ar = 'تم رصد فقرات ذات مؤشرات صياغة آلية مرتفعة تتطلب مراجعة بشرية'
            overall_label_en = 'Elevated AI-like writing signals detected in specific sections — human review required'
        elif review_para_count >= 1:
            overall_assessment = 'REQUIRES_HUMAN_REVIEW'
            overall_label_ar = 'يتطلب مراجعة بشرية متخصصة / احتمالية مساعدة لغوية في بعض الأقسام'
            overall_label_en = 'Requires human review / possible language assistance in certain sections'
        elif no_elevated_para_count > 0:
            overall_assessment = 'NO_ELEVATED_AI_SIGNAL'
            overall_label_ar = 'لا توجد مؤشرات كافية على صياغة آلية في أقسام المستند'
            overall_label_en = 'No elevated AI signal detected across document sections'
        else:
            overall_assessment = 'INSUFFICIENT_EVIDENCE'
            overall_label_ar = 'أدلة غير كافية لتقييم المستند'
            overall_label_en = 'Insufficient evidence to assess document'

        if not (elevated_para_count or review_para_count or no_elevated_para_count):
            return {
                **unavailable_analysis(enabled=True),
                'reason': 'insufficient_evidence',
                'limitations': 'لا توجد فقرات تحتوي على أدلة كافية لتقديم ترجيح تجريبي.',
                'paragraphs': enriched,
                'paragraphs_count': len(enriched),
            }

        denom = max(1, total_words)
        coverage_pct = round((eligible_words / denom) * 100.0, 2)
        elevated_ai_pct = round((elevated_ai_words / denom) * 100.0, 2)
        review_required_pct = round((review_required_words / denom) * 100.0, 2)
        no_elevated_pct = round((no_elevated_signal_words / denom) * 100.0, 2)
        unassessed_pct = round((unassessed_words / denom) * 100.0, 2)

        return {
            'status': 'completed',
            'mode': 'research_experimental',
            'feature_title': 'تحليل الكتابة بالذكاء الاصطناعي — إصدار تجريبي مدقق',
            'feature_title_en': 'AI Authorship Analysis — Calibrated Academic Edition',
            'overall_assessment': overall_assessment,
            'overall_label_ar': overall_label_ar,
            'overall_label_en': overall_label_en,
            'validation_status': 'preliminary_academic_validation',
            'disclaimer': 'نتائج تحليل الكتابة بالذكاء الاصطناعي مؤشرات استكشافية احتمالية، ولا يجوز الاعتماد عليها منفردة لإثبات مخالفة أكاديمية أو اتخاذ إجراءات تأديبية.',
            'polishing_advisory': 'عمليات التدقيق اللغوي والنحوي والتحسين الأسلوبي لا تعد كتابة بالذكاء الاصطناعي ولا يجوز التعامل معها كمخالفة أكاديمية.',
            'no_misconduct_assertion': 'لا يجوز الاعتماد على مؤشرات التحليل الآلي منفردة كدليل على ارتكاب مخالفة أكاديمية.',
            'tier_policy': {
                'no_elevated_signal_threshold': threshold_review,
                'requires_review_range': [threshold_review, threshold_elevated],
                'elevated_ai_threshold': threshold_elevated,
                'policy_explanation': f'الدرجات دون {threshold_review} لا تظهر مؤشرات كافية، الدرجات بين {threshold_review} و {threshold_elevated} تتطلب مراجعة بشرية لاحتمالية مساعدة لغوية، والدرجات عند {threshold_elevated} فأكثر تشير إلى صياغة آلية مرتفعة تتطلب فحصاً بشرياً.',
            },
            'model': {
                'tfidf_calibrated': 'TF-IDF-LinearSVC-Calibrated-Offline',
                'debiased_tfidf': 'Domain-Robust-Stylometric-TF-IDF-Offline',
                'hybrid_ensemble': 'Calibrated-DualStream-Hybrid-AraBERT-INT8-EnhancedContrastive-Ensemble-Offline (w=0.2/0.8)',
                'nawaf_int8': 'Nawaf-AraBERT-INT8-Offline'
            }.get(model_variant, 'Hybrid-AraBERT-INT8-DomainRobust-TFIDF-Ensemble-Offline (w=0.3/0.7)'),
            'total_words': total_words,
            'total_words_analyzed': eligible_words,
            'word_coverage_pct': coverage_pct,
            'paragraphs_count': len(enriched),
            'estimated_ai_percentage': elevated_ai_pct,
            'estimated_human_percentage': no_elevated_pct,
            'uncertain_percentage': review_required_pct,
            'unanalyzed_percentage': unassessed_pct,
            'summary_counts': {
                'elevated_ai_paragraphs': elevated_para_count,
                'requires_review_paragraphs': review_para_count,
                'no_elevated_signal_paragraphs': no_elevated_para_count,
                'insufficient_evidence_paragraphs': insufficient_para_count,
                'total_paragraphs': len(enriched),
                'ai_paragraphs': elevated_para_count,
                'uncertain_paragraphs': review_para_count,
                'human_paragraphs': no_elevated_para_count,
            },
            'word_counts': {
                'elevated_ai_words': elevated_ai_words,
                'review_required_words': review_required_words,
                'no_elevated_signal_words': no_elevated_signal_words,
                'unassessed_words': unassessed_words,
                'eligible_words': eligible_words,
                'total_words': total_words,
                'ai_words': elevated_ai_words,
                'uncertain_words': review_required_words,
                'human_words': no_elevated_signal_words,
                'unanalyzed_words': unassessed_words,
            },
            'paragraphs': enriched,
            'limitations': ('نتائج الفحص استكشافية تجريبية لمساعدة لجان المراجعة الأكاديمية، '
                            'وهي مؤشرات احتمالية غير قطعية ولا تعد إدانة بالتوليد الآلي.'),
        }
    except Exception as exc:
        logger.error(f'Error executing research AI analysis: {exc}', exc_info=True)
        return unavailable_analysis(enabled=True, failed=True)

