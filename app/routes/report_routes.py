# -*- coding: utf-8 -*-
"""
مسارات التقارير ودورة اعتماد الأبحاث الأكاديمية (Report Routes):
- عرض التقارير وتصديرها بصيغة HTML جاهزة للطباعة مع توثيق التدقيق.
- إدارة طابور الفحص الأولي للمدير، والقبول المبدئي، والرفض، والقبول النهائي.
"""

import logging
import os
from flask import Blueprint, request, jsonify, Response, render_template
from werkzeug.utils import secure_filename

import config
from app.repositories import report_repo, document_repo, batch_repo, base_repo
from app.services import audit_service
from app.services.paper_service import import_reference_paper
from plagiarism_detector.extraction.page_extractor import extract_text
from plagiarism_detector.preprocessing.cheating_detector import clean_cheating_text
from plagiarism_detector.reporting.html_exporter import export_report_to_html
from plagiarism_detector.ai_detection.analysis import public_ai_analysis
from app.security.permissions import Permission, Role
from app.security.authorization import require_permission, get_authenticated_user, can_view_report, has_permission, require_authenticated
from app.errors.error_codes import ErrorCode

logger = logging.getLogger(__name__)
report_bp = Blueprint('report_bp', __name__)


def _reviewer_evidence_enabled() -> bool:
    """Stage 6 remains off until its separate storage migration is approved."""
    return bool(config.DEFAULT_SETTINGS.get('enable_reviewer_evidence_workflow', False))


def _reviewer_evidence_disabled_response():
    return jsonify({
        'error': 'مسار مراجعة الشواهد غير مفعل حتى اعتماد ترحيل التخزين وصلاحياته.',
        'code': 'REVIEWER_EVIDENCE_WORKFLOW_DISABLED',
    }), 404


@report_bp.route('/api/reports/<report_id>', methods=['GET'])
@report_bp.route('/api/reports/<report_id>/summary', methods=['GET'])
@require_permission(Permission.REPORT_VIEW)
def get_report_route(report_id):
    """استرجاع تقرير فحص سابق أو موجزه التنفيذي وتوثيق استعراض التقرير (صلاحية report.view)."""
    is_summary_request = request.path.endswith('/summary') or request.args.get('view') == 'summary'
    
    if is_summary_request:
        report = report_repo.get_report_summary(report_id)
    else:
        report = report_repo.get_report(report_id)

    if not report:
        return jsonify({'error': 'التقرير غير موجود'}), 404

    actor = get_authenticated_user()
    if not can_view_report(actor, report):
        return jsonify({
            'error': 'غير مصرح: لا تملك صلاحية الوصول إلى تقارير هذا القسم أو الوحدة التنظيمية',
            'code': ErrorCode.AUTH_FORBIDDEN
        }), 403

    # تسجيل حدث فتح التقرير إذا كان الطلب من مستخدم وليس استعلاماً خلفياً متكرراً
    if request.headers.get('X-Track-Open', '').lower() == 'true' or request.args.get('track', '').lower() == '1':
        audit_service.record_event(
            action="report.opened",
            category="report",
            object_type="report",
            object_id=report_id,
            report_id=report_id,
            research_id=report.get('research_id'),
            research_reference_number=report.get('reference_number', ''),
            success=True,
            metadata={'title': report.get('title', ''), 'view': 'summary' if is_summary_request else 'full'}
        )

    # إرفاق صلاحيات المراجعة ودور المستخدم للواجهة
    if actor:
        r = (actor.get('role') or '').lower()
        report['user_role'] = actor.get('role', '')
        report['can_review'] = r in ('system_admin', 'senior_reviewer', 'reviewer', 'admin')

    report['ai_analysis'] = public_ai_analysis(report.get('ai_analysis'))
    report.setdefault('plagiarism_analysis', {'status': report.get('scan_status') or 'completed'})
    from app.routes.scan_routes import restrict_experimental_result
    return jsonify(restrict_experimental_result(report, actor))

@report_bp.route('/api/reports/<report_id>/ai_research', methods=['GET', 'POST'])
@require_authenticated()
def get_report_ai_research_route(report_id):
    """استرجاع نتائج الفحص الاستكشافي للذكاء الاصطناعي (AI Research Mode) للمستخدمين المصرح لهم فقط."""
    actor = get_authenticated_user()
    role = (actor.get('role') or '').lower() if actor else ''
    from app.routes.scan_routes import can_view_experimental_analysis
    if not can_view_experimental_analysis(actor):
        audit_service.record_event(
            action="report.ai_research_denied",
            category="security",
            object_type="report",
            object_id=report_id,
            report_id=report_id,
            success=False,
            metadata={'user': (actor or {}).get('username', 'anonymous'), 'role': role, 'reason': 'unauthorized_role'}
        )
        return jsonify({
            'error': 'غير مصرح: نمط أبحاث كشف التوليد الآلي متاح حصرياً للباحثين والمشرفين المعتمدين',
            'code': ErrorCode.AUTH_FORBIDDEN
        }), 403

    report = report_repo.get_report(report_id)
    if not report:
        return jsonify({'error': 'التقرير غير موجود'}), 404

    if not can_view_report(actor, report):
        return jsonify({
            'error': 'غير مصرح: لا تملك صلاحية الوصول إلى هذا التقرير',
            'code': ErrorCode.AUTH_FORBIDDEN
        }), 403

    ai_result = report.get('experimental_ai_analysis')
    if request.method == 'POST':
        from app.routes.scan_routes import ai_activation_error, is_ai_research_authorized
        if not is_ai_research_authorized(actor, True):
            return ai_activation_error()
        from app.services.settings_service import get_current_settings
        from app.services.scan_service import run_experimental_analysis
        # An explicit standalone diagnostic leaves the issued report immutable.
        grouped = {}
        for segment in report.get('segments', []):
            key = (segment.get('file_index'), segment.get('page_number'))
            if segment.get('text'):
                grouped.setdefault(key, []).append(segment['text'])
        pages = [{'file_index': part, 'page_number': page, 'text': '\n\n'.join(text)}
                 for (part, page), text in grouped.items()]
        raw_text = report.get('raw_text') or '\n\n'.join(p['text'] for p in pages)
        if not raw_text.strip():
            return jsonify(error='لا يوجد نص محفوظ لإعادة التحليل'), 422
        ai_result = run_experimental_analysis(raw_text, pages, get_current_settings(), True)
    elif not ai_result:
        return jsonify(report_id=report_id, status='unavailable', reason='not_requested', ai_analysis=None)

    audit_service.record_event(
        action="report.ai_research_accessed",
        category="ai_research",
        object_type="report",
        object_id=report_id,
        report_id=report_id,
        research_id=report.get('research_id'),
        research_reference_number=report.get('reference_number', ''),
        success=True,
        metadata={'user': actor.get('username'), 'role': role, 'model': ai_result.get('model')}
    )

    return jsonify({
        'report_id': report_id,
        'title': report.get('title', ''),
        'status': ai_result['status'],
        'mode': 'research_experimental',
        'disclaimer': 'EXPERIMENTAL RESEARCH ONLY - NOT FOR DISCIPLINARY SANCTIONS',
        'disclaimer_ar': 'نتائج بحثية استكشافية فقط - لا تستخدم في الإدانة الأكاديمية أو الإجراءات التأديبية',
        'plagiarism_independent_status': report.get('scan_status') or 'completed',
        'plagiarism_overall_pct': report.get('overall_pct', 0.0),
        'polishing_advisory': 'Language polishing and grammar editing do not constitute machine generation and must not be treated as academic misconduct.',
        'polishing_advisory_ar': 'التحسين اللغوي والتدقيق النحوي لا يعتبران توليداً آلياً ولا يجوز اعتبارهما مخالفة أكاديمية.',
        'no_misconduct_assertion': 'Automated scores cannot be used as proof of academic misconduct.',
        'tier_policy': {
            'no_elevated_signal_threshold': 0.70,
            'requires_review_range': [0.70, 0.8025],
            'elevated_ai_threshold': 0.8025,
            'policy_explanation': 'Scores below 0.70 show no elevated AI signal. Scores between 0.70 and 0.8025 require human review for language assistance. Scores at or above 0.8025 indicate elevated AI-like writing signals requiring human review.',
            'policy_explanation_ar': 'الدرجات دون 0.70 لا تظهر مؤشرات كافية، الدرجات بين 0.70 و 0.8025 تتطلب مراجعة بشرية لاحتمالية مساعدة لغوية، والدرجات عند 0.8025 فأكثر تشير إلى صياغة آلية مرتفعة تتطلب فحصاً بشرياً.',
        },
        'ai_analysis': ai_result
    }), 200


@report_bp.route('/api/reports/<report_id>/academic_section', methods=['POST'])
@require_permission(Permission.REVIEW_PRELIMINARY)
def review_academic_section(report_id):
    actor = get_authenticated_user()
    report = report_repo.get_report(report_id)
    if not report:
        return jsonify(error='التقرير غير موجود'), 404
    if not can_view_report(actor, report):
        return jsonify(error='غير مصرح بالوصول إلى هذا التقرير'), 403

    data = request.get_json(silent=True) or {}
    page = data.get('page_number')
    part = data.get('file_index', 0)
    action = data.get('action')
    if type(page) is not int or page < 1 or type(part) is not int or part < 0:
        return jsonify(error='رقم الصفحة أو الجزء غير صالح'), 400
    section = next((item for item in report.get('academic_sections', [])
                    if item['page_number'] == page and (item.get('file_index') or 0) == part), None)
    if not section:
        return jsonify(error='لا يوجد تصنيف محفوظ لهذه الصفحة'), 404

    if action == 'inspect' and section['excluded']:
        from plagiarism_detector.citations.academic_sections import DEFAULT_EXCLUSIONS
        from plagiarism_detector.reporting.report_builder import analyze_academic_document
        selected = [item['text'] for item in report.get('segments', [])
                    if item.get('page_number') == page and (item.get('file_index') or 0) == part]
        if not selected:
            return jsonify(error='لا يوجد نص محفوظ قابل للفحص في هذه الصفحة'), 422
        raw = '\n\n'.join(selected)
        settings = dict(report.get('settings_snapshot') or {})
        settings.pop('academic_section_decision', None)
        settings['academic_exclusions'] = dict.fromkeys(DEFAULT_EXCLUSIONS, False)
        compared = analyze_academic_document(raw, [{'text': raw, 'page_number': page, 'file_index': part}], settings)
        items = [{key: item.get(key) for key in ('text', 'matched_text', 'match_type', 'source_title', 'source_page')}
                 for item in compared['segments'] if item.get('source_id') and item.get('status') != 'suppressed']
        audit_service.record_event(action='report.excluded_section_inspected', category='review',
                                   user=actor, object_type='report', object_id=report_id, report_id=report_id,
                                   success=True, metadata={'page': page, 'file_index': part})
        return jsonify(items=items, notice='مقارنة مستقلة مع المكتبة الحالية. النتيجة الرسمية محفوظة.')

    if action not in ('include', 'exclude') or not section['needs_confirmation']:
        return jsonify(error='هذا الإجراء مخصص لتصنيف صفحة تحتاج إلى مراجعة'), 400
    if report.get('review_status') in ('final_accepted', 'rejected') or report.get('artifact_status') != 'draft':
        return jsonify(error='إعادة التصنيف متاحة لتقارير المراجعة المفتوحة فقط'), 409

    research_id = report.get('research_id')
    if not research_id:
        return jsonify(error='تتطلب إعادة التصنيف إتاحة الملفات الأصلية عبر مسار رفع الأبحاث'), 422
    from app.repositories import batch_repo
    from app.services.integrity_service import compute_stream_sha256
    from app.services.scan_service import start_thesis_scan
    from pathlib import Path
    registered = batch_repo.get_research_files_ordered(research_id)
    research = batch_repo.get_research(research_id)
    if not research or research.get('report_id') != report_id:
        return jsonify(error='أعد فتح أحدث إصدار للتقرير قبل إعادة التصنيف'), 409
    by_path = {entry['file_path']: entry for entry in registered}
    entries = report.get('files') or [
        {'path': entry['file_path'], 'original_filename': entry['original_filename']}
        for entry in registered
    ]
    if not entries:
        return jsonify(error='الملفات الأصلية غير متاحة'), 422
    for entry in entries:
        original = by_path.get(entry.get('path'))
        if (not original or not Path(entry['path']).is_file() or not original.get('file_hash')
                or compute_stream_sha256(entry['path'])[0] != original['file_hash']):
            return jsonify(error='تعذر التحقق من بصمة أحد الملفات الأصلية'), 409

    decision = {'file_index': part, 'page_number': page, 'section': section['section'],
                'excluded': action == 'exclude', 'report_id': report_id, 'reviewer': actor['username']}
    task = start_thesis_scan(research_id, entries, report['title'], report['author'],
                             requested_by=actor['username'], ocr_mode=report.get('ocr_mode'),
                             section_decision=decision)
    audit_service.record_event(action='report.section_reanalysis_requested', category='review', user=actor,
                               object_type='report', object_id=report_id, report_id=report_id,
                               success=True, metadata={**decision, 'task_id': task})
    return jsonify(task_id=task, file_names=[entry['original_filename'] for entry in entries]), 202


@report_bp.route('/api/reports/<report_id>/evidence', methods=['GET'])
@require_permission(Permission.REPORT_VIEW)
def get_report_evidence_route(report_id):
    """استرجاع شواهد التطابق المقسمة والمفلترة للتقرير (صلاحية report.view)."""
    # التحقق من الصلاحية والوصول للتقرير
    summary = report_repo.get_report_scope(report_id)
    if not summary:
        return jsonify({'error': 'التقرير غير موجود'}), 404

    actor = get_authenticated_user()
    if not can_view_report(actor, summary):
        return jsonify({
            'error': 'غير مصرح: لا تملك صلاحية الوصول إلى تقارير هذا القسم أو الوحدة التنظيمية',
            'code': ErrorCode.AUTH_FORBIDDEN
        }), 403

    page = request.args.get('page', 1, type=int)
    page_size = request.args.get('page_size', 25, type=int)
    match_type = request.args.get('match_type')
    source_id = request.args.get('source_id', type=int)
    source_title = request.args.get('source_title')
    part_id = request.args.get('part_id', type=int)
    page_number = request.args.get('page_number', type=int)
    min_pct = request.args.get('min_pct', type=float)
    query = request.args.get('q') or request.args.get('search')
    group_by_source = request.args.get('group_by_source', '').lower() in ('1', 'true')

    evidence_data = report_repo.get_report_evidence_paginated(
        report_id=report_id,
        page=page,
        page_size=page_size,
        match_type=match_type,
        source_id=source_id,
        source_title=source_title,
        part_id=part_id,
        page_number=page_number,
        min_pct=min_pct,
        query=query,
        group_by_source=group_by_source
    )
    return jsonify(evidence_data)


@report_bp.route('/api/reports/<report_id>/reviewer-evidence', methods=['GET'])
@require_permission(Permission.REPORT_VIEW)
def get_reviewer_evidence_route(report_id):
    """Stage 6 review view; all source alternatives remain visible."""
    if not _reviewer_evidence_enabled():
        return _reviewer_evidence_disabled_response()
    report = report_repo.get_report(report_id)
    actor = get_authenticated_user()
    if not report:
        return jsonify({'error': 'التقرير غير موجود'}), 404
    if not can_view_report(actor, report):
        return jsonify({'error': 'غير مصرح', 'code': ErrorCode.AUTH_FORBIDDEN}), 403
    from sqlalchemy.exc import SQLAlchemyError
    from plagiarism_detector.reporting.reviewer_evidence import build_evidence_catalog, calculate_reviewer_adjusted_coverage
    from app.services.reviewer_workflow_service import list_decisions
    try:
        with base_repo.get_session() as session:
            decisions = list_decisions(session, report_id)
    except SQLAlchemyError:
        return jsonify({'error': 'مخزن قرارات المراجعة غير مهيأ بعد.', 'code': 'REVIEWER_STORAGE_NOT_MIGRATED'}), 503
    return jsonify({
        'report_id': report_id,
        'raw_lexical_similarity_pct': report.get('raw_lexical_similarity_pct', report.get('overall_pct')),
        'citation_aware_similarity_pct': report.get('citation_adjusted_similarity_pct', report.get('overall_pct')),
        'semantic_candidate_evidence_is_non_counting': True,
        'evidence': build_evidence_catalog(report),
        'decisions': decisions,
        'reviewer_adjusted': calculate_reviewer_adjusted_coverage(report, decisions),
    })


@report_bp.route('/api/reports/<report_id>/reviewer-evidence/<evidence_id>/decision', methods=['POST'])
@require_permission(Permission.REVIEW_VIEW)
def record_reviewer_evidence_decision_route(report_id, evidence_id):
    """Append a permission-checked evidence decision; raw reports are immutable."""
    if not _reviewer_evidence_enabled():
        return _reviewer_evidence_disabled_response()
    report = report_repo.get_report(report_id)
    actor = get_authenticated_user()
    if not report:
        return jsonify({'error': 'التقرير غير موجود'}), 404
    if not can_view_report(actor, report):
        return jsonify({'error': 'غير مصرح', 'code': ErrorCode.AUTH_FORBIDDEN}), 403
    data = request.get_json(silent=True) or request.form or {}
    decision_type = str(data.get('decision_type') or '').upper()
    required_permission = (
        Permission.REVIEW_FINAL if decision_type == 'EXCLUDED_WITH_JUSTIFICATION' else
        Permission.REVIEW_REJECT if decision_type == 'REJECTED' else
        Permission.REVIEW_PRELIMINARY
    )
    if not has_permission(actor, required_permission):
        return jsonify({'error': 'غير مصرح لاتخاذ هذا القرار', 'code': ErrorCode.AUTH_FORBIDDEN}), 403
    if report.get('submitted_by_user_id') and actor and actor.get('id') == report.get('submitted_by_user_id'):
        return jsonify({'error': 'لا يجوز للمستخدم مراجعة شواهد تقرير قام برفعه.', 'code': ErrorCode.AUTH_FORBIDDEN}), 403
    from plagiarism_detector.reporting.reviewer_evidence import build_evidence_catalog, evidence_version
    evidence = next((item for item in build_evidence_catalog(report) if item['evidence_id'] == evidence_id), None)
    if not evidence:
        return jsonify({'error': 'الشاهد غير موجود أو لا ينتمي إلى هذا الإصدار من التقرير'}), 404
    if decision_type == 'EXCLUDED_WITH_JUSTIFICATION' and evidence['kind'] != 'lexical':
        return jsonify({'error': 'لا يمكن استبعاد شاهد دلالي من التغطية المعجمية.'}), 400
    if data.get('evidence_version') != evidence_version(report):
        return jsonify({'error': 'إصدار الشاهد قديم؛ أعد تحميل التقرير.', 'code': 'STALE_EVIDENCE_VERSION'}), 409
    idempotency_key = str(data.get('idempotency_key') or '')
    if not idempotency_key:
        return jsonify({'error': 'مفتاح منع التكرار مطلوب.'}), 400
    from sqlalchemy.exc import SQLAlchemyError
    from app.services.reviewer_workflow_service import record_decision, ReviewWorkflowError
    try:
        with base_repo.get_session() as session:
            decision = record_decision(
                session, report_id=report_id, evidence_id=evidence_id,
                evidence_version=evidence_version(report), actor=actor or {},
                decision_type=decision_type, justification=data.get('justification', ''),
                source_ids=[str(evidence.get('source_id') or '')], idempotency_key=idempotency_key,
                expected_previous_decision_id=data.get('expected_previous_decision_id'),
                allow_other_reviewer_revision=has_permission(actor, Permission.REVIEW_FINAL),
                request_id=request.headers.get('X-Request-ID', ''),
            )
    except ReviewWorkflowError as exc:
        return jsonify({'error': str(exc), 'code': str(exc)}), 409 if str(exc) == 'STALE_DECISION_CONFLICT' else 400
    except SQLAlchemyError:
        return jsonify({'error': 'مخزن قرارات المراجعة غير مهيأ بعد.', 'code': 'REVIEWER_STORAGE_NOT_MIGRATED'}), 503
    audit_service.record_event(
        action='review.evidence_decision_recorded', category='review', user=actor,
        object_type='evidence_review_decision', object_id=decision['id'], report_id=report_id,
        research_id=report.get('research_id'), success=True,
        metadata={'evidence_id': evidence_id, 'decision_type': decision_type, 'evidence_version': decision['evidence_version']},
    )
    return jsonify({'success': True, 'decision': decision}), 201


@report_bp.route('/reports/<report_id>/review-dashboard', methods=['GET'])
@require_permission(Permission.REVIEW_VIEW)
def reviewer_evidence_dashboard(report_id):
    """Small RTL dashboard shell; data and state changes stay on protected APIs."""
    if not _reviewer_evidence_enabled():
        return _reviewer_evidence_disabled_response()
    report = report_repo.get_report(report_id)
    actor = get_authenticated_user()
    if not report:
        return jsonify({'error': 'التقرير غير موجود'}), 404
    if not can_view_report(actor, report):
        return jsonify({'error': 'غير مصرح', 'code': ErrorCode.AUTH_FORBIDDEN}), 403
    return render_template('reviewer_evidence.html', report_id=report_id, title=report.get('title', ''))


@report_bp.route('/api/reports/<report_id>/sources', methods=['GET'])
@require_permission(Permission.REPORT_VIEW)
def get_report_sources_route(report_id):
    """استرجاع قائمة المصادر المرجعية المطابقة مع الترقيم والبحث (صلاحية report.view)."""
    summary = report_repo.get_report_scope(report_id)
    if not summary:
        return jsonify({'error': 'التقرير غير موجود'}), 404

    actor = get_authenticated_user()
    if not can_view_report(actor, summary):
        return jsonify({
            'error': 'غير مصرح: لا تملك صلاحية الوصول إلى تقارير هذا القسم أو الوحدة التنظيمية',
            'code': ErrorCode.AUTH_FORBIDDEN
        }), 403

    page = request.args.get('page', 1, type=int)
    page_size = request.args.get('page_size', 25, type=int)
    query = request.args.get('q') or request.args.get('search')

    sources_data = report_repo.get_report_sources_paginated(
        report_id=report_id,
        page=page,
        page_size=page_size,
        query=query
    )
    return jsonify(sources_data)


@report_bp.route('/api/reports/<report_id>/page_evidence', methods=['GET'])
@require_permission(Permission.REPORT_VIEW)
def get_report_page_evidence_route(report_id):
    """استرجاع نصوص وشواهد صفحة محددة فقط لعارض المستند عند الطلب (صلاحية report.view)."""
    summary = report_repo.get_report_scope(report_id)
    if not summary:
        return jsonify({'error': 'التقرير غير موجود'}), 404

    actor = get_authenticated_user()
    if not can_view_report(actor, summary):
        return jsonify({
            'error': 'غير مصرح: لا تملك صلاحية الوصول إلى تقارير هذا القسم أو الوحدة التنظيمية',
            'code': ErrorCode.AUTH_FORBIDDEN
        }), 403

    page_number = request.args.get('page', type=int)
    part_id = request.args.get('part_id', type=int)

    if not page_number:
        return jsonify({'error': 'رقم الصفحة مطلوب'}), 400

    page_data = report_repo.get_report_page_evidence(
        report_id=report_id,
        page_number=page_number,
        part_id=part_id
    )
    return jsonify(page_data)


@report_bp.route('/api/reports/<report_id>', methods=['DELETE'])
@require_permission(Permission.USERS_MANAGE)
def delete_report_route(report_id):
    """حذف تقرير من الأرشيف وتوثيق الحدث (صلاحية users.manage)."""
    report = report_repo.get_report(report_id)
    if not report:
        return jsonify({'error': 'التقرير غير موجود'}), 404

    from app.errors.error_codes import ErrorCode
    if report.get('artifact_status') == 'finalized' and request.args.get('force_maintenance', '').lower() != 'true':
        return jsonify({
            'success': False,
            'error': 'لا يمكن حذف تقرير معتمد رسمياً. يجب إبطال التقرير أولاً للحفاظ على سلسلة التدقيق المؤسسية.',
            'code': ErrorCode.VALIDATION_ERROR
        }), 400

    ref_num = report.get('reference_number', '') if report else ''
    res_id = report.get('research_id') if report else None

    report_repo.delete_report(report_id, allow_finalized=True)

    audit_service.record_event(
        action="report.deleted",
        category="report",
        object_type="report",
        object_id=report_id,
        report_id=report_id,
        research_id=res_id,
        research_reference_number=ref_num,
        success=True
    )
    return jsonify({'success': True})


@report_bp.route('/api/reports/<report_id>/submit_to_admin', methods=['POST'])
@require_permission(Permission.RESEARCH_UPLOAD)
def submit_to_admin(report_id):
    """إرسال بحث من موظف لمدير النظام للاعتماد والفحص الأولي."""
    data = request.get_json(silent=True) or request.form or {}
    actor = get_authenticated_user()
    emp_name = actor['username']
    notes = data.get('notes', '').strip()

    report = report_repo.get_report(report_id)
    if not report:
        return jsonify({'error': 'التقرير غير موجود'}), 404
    if not can_view_report(actor, report):
        return jsonify(error='غير مصرح بالوصول إلى هذا التقرير', code=ErrorCode.AUTH_FORBIDDEN), 403
    if not report_repo.submit_report_to_admin(report_id, emp_name, notes):
        return jsonify(error='حالة التقرير الحالية لا تسمح بإرساله للمراجعة.'), 409

    audit_service.record_event(
        action="review.submitted_to_admin",
        category="review",
        user=actor,
        object_type="report",
        object_id=report_id,
        report_id=report_id,
        research_id=report.get('research_id'),
        research_reference_number=report.get('reference_number', ''),
        success=True,
        metadata={'employee_name': emp_name, 'notes': notes, 'previous_status': report.get('status')}
    )

    return jsonify({
        'success': True,
        'id': report_id,
        'status': 'بانتظار الفحص الأولي',
        'message': 'تم إرسال البحث بنجاح إلى مدير النظام للفحص الأولي واتخاذ القرار.'
    })


@report_bp.route('/api/initial_reviews', methods=['GET'])
@require_permission(Permission.REVIEW_VIEW)
def get_initial_reviews():
    """استرجاع قائمة الأبحاث المنتظرة في طابور الفحص الأولي مع دعم التقسيم والبحث وفلترة التواريخ."""
    from app.utils.pagination import get_pagination_params, format_paginated_response
    params = get_pagination_params(default_size=25, max_size=100)
    
    # إذا لم يُحدد العميل معيار page_size صراحة وكان طلباً موروثاً
    has_page_param = 'page' in request.args or 'page_size' in request.args or 'per_page' in request.args
    limit_val = params['limit'] if has_page_param else None
    offset_val = params['offset'] if has_page_param else 0

    papers, total_count = report_repo.get_pending_initial_reviews(
        query=params['q'],
        date_from=params['date_from'],
        date_to=params['date_to'],
        offset=offset_val,
        limit=limit_val,
        as_tuple=True
    )

    resp = format_paginated_response(
        items=papers,
        total_items=total_count,
        page=params['page'],
        page_size=params['page_size'] if has_page_param else total_count or 1,
        legacy_key='papers'
    )
    resp['count'] = total_count
    return jsonify(resp)


@report_bp.route('/api/initial_reviews/count', methods=['GET'])
@require_permission(Permission.REVIEW_VIEW)
def get_initial_reviews_count():
    """عدد الأبحاث المعلقة لتحديث شارة الإشعارات."""
    return jsonify({'count': report_repo.get_pending_initial_reviews_count()})


@report_bp.route('/api/reports', methods=['GET'])
@require_permission(Permission.REPORT_VIEW)
def list_reports_paginated():
    """استرجاع وبحث قائمة التقارير الأكاديمية المفحوصة مع التقسيم والفلترة (صلاحية report.view)."""
    from app.utils.pagination import get_pagination_params, format_paginated_response
    params = get_pagination_params(
        default_size=25,
        max_size=100,
        allowed_sort_fields=['created_at', 'title', 'overall_pct', 'review_status'],
        default_sort='created_at',
        default_order='desc'
    )

    review_status = request.args.get('review_status')
    scan_status = request.args.get('scan_status')

    items, total_count = report_repo.search_reports(
        query=params['q'],
        review_status=review_status,
        scan_status=scan_status,
        date_from=params['date_from'],
        date_to=params['date_to'],
        sort_field=params['sort'],
        order_direction=params['order'],
        offset=params['offset'],
        limit=params['limit']
    )

    return jsonify(format_paginated_response(
        items=items,
        total_items=total_count,
        page=params['page'],
        page_size=params['page_size'],
        legacy_key='reports'
    ))


@report_bp.route('/api/reports/<report_id>/initial_accept', methods=['POST'])
@require_permission(Permission.REVIEW_PRELIMINARY)
def initial_accept(report_id):
    """قبول مبدئي للبحث مع التحقق من صحة الانتقال وفصل المهام (صلاحية review.preliminary)."""
    report = report_repo.get_report(report_id)
    if not report:
        return jsonify({'error': 'التقرير غير موجود'}), 404

    actor = get_authenticated_user()
    if not can_view_report(actor, report):
        return jsonify({
            'error': 'غير مصرح: لا تملك صلاحية الوصول إلى تقارير هذا القسم أو الوحدة التنظيمية',
            'code': ErrorCode.AUTH_FORBIDDEN
        }), 403

    # فحص الحماية ضد المراجعة الذاتية (Self-Review Protection)
    submitted_by_uid = report.get('submitted_by_user_id')
    submitted_by_name = report.get('submitted_by')
    if actor:
        if (submitted_by_uid and actor.get('id') == submitted_by_uid) or \
           (submitted_by_name and actor.get('username') and actor.get('username').lower() == submitted_by_name.lower()):
            audit_service.record_event(
                action="REVIEW_DECISION_ATTEMPT_DENIED",
                category="review",
                user=actor,
                object_type="report",
                object_id=report_id,
                success=False,
                failure_reason_code="SELF_REVIEW_FORBIDDEN",
                metadata={'report_id': report_id, 'attempted_action': 'initial_accept'}
            )
            return jsonify({
                'error': 'غير مصرح: لا يمكن للمستخدم مراجعة أو تحكيم بحث قام برفعه بنفسه (مبدأ فصل المهام المؤسسي)',
                'code': ErrorCode.AUTH_FORBIDDEN
            }), 403

    prev_review_status = report.get('review_status', 'pending_review')
    prev_status = report.get('status', 'مفحوص')

    data = request.get_json(silent=True) or request.form or {}
    comment = data.get('comment', '')

    success, err_msg = report_repo.update_report_review_status(report_id, 'preliminary_accepted')
    if not success:
        return jsonify({'error': err_msg or 'انتقال تحكيمي غير قانوني'}), 400

    # تسجيل سجل قرار التحكيم في DB
    from app.models.schema import ReviewDecisionRecord
    with base_repo.get_session() as session:
        dec_rec = ReviewDecisionRecord(
            report_id=report_id,
            research_id=report.get('research_id'),
            thesis_id=report.get('thesis_id'),
            report_revision=report.get('revision_number', 1),
            previous_review_status=prev_review_status,
            new_review_status='preliminary_accepted',
            decision='preliminary_accepted',
            reviewer=actor.get('username', 'مراجع') if actor else 'مراجع',
            reviewer_user_id=actor.get('id') if actor else None,
            reviewer_role_snapshot=actor.get('role', '') if actor else '',
            comment=comment,
            request_id=request.headers.get('X-Request-ID', '')
        )
        session.add(dec_rec)

    audit_service.record_event(
        action="review.preliminary_accepted",
        category="review",
        user=actor,
        object_type="report",
        object_id=report_id,
        report_id=report_id,
        research_id=report.get('research_id'),
        research_reference_number=report.get('reference_number', ''),
        success=True,
        metadata={
            'previous_review_status': prev_review_status,
            'new_review_status': 'preliminary_accepted',
            'previous_status': prev_status,
            'new_status': 'قبول مبدئي',
            'comment': comment
        }
    )

    return jsonify({
        'success': True,
        'id': report_id,
        'scan_status': report.get('scan_status', 'completed'),
        'review_status': 'preliminary_accepted',
        'status': 'قبول مبدئي'
    })


@report_bp.route('/api/reports/<report_id>/reject', methods=['POST'])
@require_permission(Permission.REVIEW_REJECT)
def reject_report(report_id):
    """رفض البحث أكاديمياً مع التحقق من صحة الانتقال وحفظ سبب الرفض (صلاحية review.reject)."""
    report = report_repo.get_report(report_id)
    if not report:
        return jsonify({'error': 'التقرير غير موجود'}), 404

    actor = get_authenticated_user()
    if not can_view_report(actor, report):
        return jsonify({
            'error': 'غير مصرح: لا تملك صلاحية الوصول إلى تقارير هذا القسم أو الوحدة التنظيمية',
            'code': ErrorCode.AUTH_FORBIDDEN
        }), 403

    # فحص الحماية ضد المراجعة الذاتية (Self-Review Protection)
    submitted_by_uid = report.get('submitted_by_user_id')
    submitted_by_name = report.get('submitted_by')
    if actor:
        if (submitted_by_uid and actor.get('id') == submitted_by_uid) or \
           (submitted_by_name and actor.get('username') and actor.get('username').lower() == submitted_by_name.lower()):
            audit_service.record_event(
                action="REVIEW_DECISION_ATTEMPT_DENIED",
                category="review",
                user=actor,
                object_type="report",
                object_id=report_id,
                success=False,
                failure_reason_code="SELF_REVIEW_FORBIDDEN",
                metadata={'report_id': report_id, 'attempted_action': 'reject'}
            )
            return jsonify({
                'error': 'غير مصرح: لا يمكن للمستخدم مراجعة أو تحكيم بحث قام برفعه بنفسه (مبدأ فصل المهام المؤسسي)',
                'code': ErrorCode.AUTH_FORBIDDEN
            }), 403

    prev_review_status = report.get('review_status', 'pending_review')
    prev_status = report.get('status', 'مفحوص')

    data = request.get_json(silent=True) or request.form or {}
    rejection_reason = (data.get('reason') or data.get('comment') or '').strip()

    success, err_msg = report_repo.update_report_review_status(report_id, 'rejected')
    if not success:
        return jsonify({'error': err_msg or 'انتقال تحكيمي غير قانوني'}), 400

    # تسجيل سجل قرار التحكيم في DB
    from app.models.schema import ReviewDecisionRecord
    with base_repo.get_session() as session:
        dec_rec = ReviewDecisionRecord(
            report_id=report_id,
            research_id=report.get('research_id'),
            thesis_id=report.get('thesis_id'),
            report_revision=report.get('revision_number', 1),
            previous_review_status=prev_review_status,
            new_review_status='rejected',
            decision='rejected',
            reviewer=actor.get('username', 'مراجع') if actor else 'مراجع',
            reviewer_user_id=actor.get('id') if actor else None,
            reviewer_role_snapshot=actor.get('role', '') if actor else '',
            rejection_reason=rejection_reason,
            comment=rejection_reason,
            request_id=request.headers.get('X-Request-ID', '')
        )
        session.add(dec_rec)

    audit_service.record_event(
        action="review.rejected",
        category="review",
        user=actor,
        object_type="report",
        object_id=report_id,
        report_id=report_id,
        research_id=report.get('research_id'),
        research_reference_number=report.get('reference_number', ''),
        success=True,
        metadata={
            'previous_review_status': prev_review_status,
            'new_review_status': 'rejected',
            'previous_status': prev_status,
            'new_status': 'مرفوض',
            'rejection_reason': rejection_reason
        }
    )

    return jsonify({
        'success': True,
        'id': report_id,
        'scan_status': report.get('scan_status', 'completed'),
        'review_status': 'rejected',
        'status': 'مرفوض'
    })


@report_bp.route('/api/preliminary_papers', methods=['GET'])
@require_permission(Permission.REVIEW_VIEW)
def get_preliminary():
    """استرجاع الأبحاث المقبولة مبدئياً مع دعم التقسيم والبحث والفلترة."""
    from app.utils.pagination import get_pagination_params, format_paginated_response
    params = get_pagination_params(default_size=25, max_size=100)

    has_page_param = 'page' in request.args or 'page_size' in request.args or 'per_page' in request.args
    limit_val = params['limit'] if has_page_param else None
    offset_val = params['offset'] if has_page_param else 0

    papers, total_count = report_repo.get_preliminary_reports(
        query=params['q'],
        date_from=params['date_from'],
        date_to=params['date_to'],
        offset=offset_val,
        limit=limit_val,
        as_tuple=True
    )

    resp = format_paginated_response(
        items=papers,
        total_items=total_count,
        page=params['page'],
        page_size=params['page_size'] if has_page_param else total_count or 1,
        legacy_key='papers'
    )
    resp['count'] = total_count
    return jsonify(resp)


@report_bp.route('/api/rejected_papers', methods=['GET'])
@require_permission(Permission.REVIEW_VIEW)
def get_rejected():
    """استرجاع الأبحاث المرفوضة مع دعم التقسيم والبحث والفلترة."""
    from app.utils.pagination import get_pagination_params, format_paginated_response
    params = get_pagination_params(default_size=25, max_size=100)

    has_page_param = 'page' in request.args or 'page_size' in request.args or 'per_page' in request.args
    limit_val = params['limit'] if has_page_param else None
    offset_val = params['offset'] if has_page_param else 0

    papers, total_count = report_repo.get_rejected_reports(
        query=params['q'],
        date_from=params['date_from'],
        date_to=params['date_to'],
        offset=offset_val,
        limit=limit_val,
        as_tuple=True
    )

    resp = format_paginated_response(
        items=papers,
        total_items=total_count,
        page=params['page'],
        page_size=params['page_size'] if has_page_param else total_count or 1,
        legacy_key='papers'
    )
    resp['count'] = total_count
    return jsonify(resp)


@report_bp.route('/api/reports/<report_id>/upload_latest_pdf', methods=['POST'])
@require_permission(Permission.RESEARCH_UPLOAD)
def upload_latest_pdf(report_id):
    """رفع أحدث نسخة معدلة لبحث مقبول مبدئياً (صلاحية research.upload)."""
    report = report_repo.get_report(report_id)
    if not report:
        return jsonify({'error': 'التقرير غير موجود'}), 404
    if not can_view_report(get_authenticated_user(), report):
        return jsonify(error='غير مصرح بالوصول إلى هذا التقرير', code=ErrorCode.AUTH_FORBIDDEN), 403
    if report['review_status'] != 'preliminary_accepted' or report['artifact_status'] != 'draft':
        return jsonify(error='يمكن تحديث ملف البحث المقبول مبدئياً فقط.'), 409

    if 'file' not in request.files or not request.files['file'].filename:
        return jsonify({'error': 'لم يتم اختيار ملف PDF جديد'}), 400

    file = request.files['file']
    orig_name = file.filename

    from app.services import upload_validation_service
    val_res = upload_validation_service.validate_and_stage_upload(
        file_stream=file,
        original_filename=orig_name,
        max_bytes=config.MAX_UPLOAD_BYTES,
        allowed_extensions={'.pdf'}
    )
    final_res = upload_validation_service.finalize_validated_upload(
        validation_result=val_res,
        target_dir=config.TEMP_UPLOAD_DIR
    )
    save_path = final_res['file_path']
    filename = final_res['original_filename']

    extracted_text = extract_text(str(save_path))
    cleaned = clean_cheating_text(extracted_text) if extracted_text else ''

    if not report_repo.update_report_latest_pdf(report_id, str(save_path), cleaned, require_preliminary=True):
        return jsonify(error='تغيرت حالة التقرير قبل حفظ ملف PDF.'), 409

    audit_service.record_event(
        action="research.latest_pdf_uploaded",
        category="research",
        object_type="report",
        object_id=report_id,
        report_id=report_id,
        research_id=report.get('research_id'),
        research_reference_number=report.get('reference_number', ''),
        success=True,
        metadata={'filename': filename}
    )

    return jsonify({'success': True, 'file_path': str(save_path), 'text_length': len(cleaned)})


@report_bp.route('/api/reports/<report_id>/final_accept', methods=['POST'])
@report_bp.route('/api/accept_paper/<report_id>', methods=['POST'])
@require_permission(Permission.REVIEW_FINAL)
def final_accept(report_id):
    """القبول النهائي للبحث وإدراجه رسمياً في قاعدة المراجع المعتمدة (صلاحية review.final)."""
    report = report_repo.get_report(report_id)
    if not report:
        return jsonify({'error': 'التقرير غير موجود'}), 404

    actor = get_authenticated_user()
    if not can_view_report(actor, report):
        return jsonify({
            'error': 'غير مصرح: لا تملك صلاحية الوصول إلى تقارير هذا القسم أو الوحدة التنظيمية',
            'code': ErrorCode.AUTH_FORBIDDEN
        }), 403

    # فحص الحماية ضد المراجعة الذاتية (Self-Review Protection)
    submitted_by_uid = report.get('submitted_by_user_id')
    submitted_by_name = report.get('submitted_by')
    if actor:
        if (submitted_by_uid and actor.get('id') == submitted_by_uid) or \
           (submitted_by_name and actor.get('username') and actor.get('username').lower() == submitted_by_name.lower()):
            audit_service.record_event(
                action="REVIEW_DECISION_ATTEMPT_DENIED",
                category="review",
                user=actor,
                object_type="report",
                object_id=report_id,
                success=False,
                failure_reason_code="SELF_REVIEW_FORBIDDEN",
                metadata={'report_id': report_id, 'attempted_action': 'final_accept'}
            )
            return jsonify({
                'error': 'غير مصرح: لا يمكن للمستخدم مراجعة أو تحكيم بحث قام برفعه بنفسه (مبدأ فصل المهام المؤسسي)',
                'code': ErrorCode.AUTH_FORBIDDEN
            }), 403

    # التحقق من أن البحث/الرسالة مكتملة الفحص وليست معلقة أو فاشلة
    if report.get('scan_status') not in ('completed', 'مفحوص'):
        return jsonify({
            'error': 'لا يمكن الاعتماد النهائي لبحث أو رسالة لم يكتمل فحصها التقني بنجاح',
            'code': ErrorCode.VALIDATION_ERROR
        }), 400

    prev_review_status = report.get('review_status', 'pending_review')
    prev_status = report.get('status', 'مفحوص')

    from app.services.final_acceptance_service import accept_report
    try:
        references = accept_report(report, actor or {})
    except ValueError as error:
        return jsonify(error=str(error), success=False), 400
    except Exception:
        return jsonify(error='تعذر اعتماد التقرير وإضافة مراجعه؛ لم يتم إكمال العملية', success=False), 500
    res = references[0]
    title = report.get('title', '')
    author = report.get('author', '')

    audit_service.record_event(
        action="review.final_accepted",
        category="review",
        user=actor,
        object_type="report",
        object_id=report_id,
        report_id=report_id,
        research_id=report.get('research_id'),
        research_reference_number=report.get('reference_number', ''),
        success=True,
        metadata={
            'title': title,
            'author': author,
            'previous_review_status': prev_review_status,
            'new_review_status': 'final_accepted',
            'previous_status': prev_status,
            'new_status': 'قبول نهائي',
            'indexed_doc_id': res.get('id')
        }
    )

    return jsonify({
        'success': True,
        'paper_id': res.get('id'),
        'title': title,
        'author': author,
        'scan_status': report.get('scan_status', 'completed'),
        'review_status': 'final_accepted',
        'status': 'قبول نهائي',
        'certificate_url': f'/api/reports/{report_id}/certificate'
    })


@report_bp.route('/api/reports/<report_id>/certificate', methods=['GET'])
@require_permission(Permission.REPORT_EXPORT)
def report_certificate(report_id):
    """عرض شهادة الفحص الرسمية القابلة للطباعة للتقارير المعتمدة نهائياً فقط."""
    report = report_repo.get_report(report_id)
    if not report:
        return jsonify({'error': 'التقرير غير موجود'}), 404

    actor = get_authenticated_user()
    if not can_view_report(actor, report):
        return jsonify({
            'error': 'غير مصرح: لا تملك صلاحية الوصول إلى شهادة هذا البحث',
            'code': ErrorCode.AUTH_FORBIDDEN,
        }), 403
    if report.get('review_status') != 'final_accepted':
        return jsonify({
            'error': 'لا يمكن إصدار الشهادة قبل الاعتماد النهائي للبحث',
            'code': ErrorCode.VALIDATION_ERROR,
        }), 409

    from app.models.schema import ReviewDecisionRecord
    from app.services.certificate_service import build_certificate_payload

    approved_at = None
    approved_by = ''
    with base_repo.get_session() as session:
        decision = (
            session.query(ReviewDecisionRecord)
            .filter(
                ReviewDecisionRecord.report_id == report_id,
                ReviewDecisionRecord.decision == 'final_accepted',
            )
            .order_by(ReviewDecisionRecord.created_at.desc(), ReviewDecisionRecord.id.desc())
            .first()
        )
        if decision:
            approved_at = decision.created_at
            approved_by = decision.reviewer or ''

    certificate = build_certificate_payload(report, approved_at=approved_at, approved_by=approved_by)
    audit_service.record_event(
        action='certificate.opened',
        category='report',
        user=actor,
        object_type='certificate',
        object_id=certificate['certificate_number'],
        report_id=report_id,
        research_id=report.get('research_id'),
        research_reference_number=report.get('reference_number', ''),
        success=True,
        metadata={'certificate_fingerprint': certificate['certificate_fingerprint']},
    )
    return Response(
        render_template('certificate.html', certificate=certificate),
        mimetype='text/html; charset=utf-8',
    )


@report_bp.route('/api/export_html/<report_id>', methods=['GET'])
@require_permission(Permission.REPORT_EXPORT)
def export_html(report_id):
    """تصدير التقرير كملف HTML ملون ومناسب للطباعة الرسمية (صلاحية report.export)."""
    report = report_repo.get_report(report_id)
    if not report:
        return jsonify({'error': 'التقرير غير موجود'}), 404

    actor = get_authenticated_user()
    if not can_view_report(actor, report):
        return jsonify({
            'error': 'غير مصرح: لا تملك صلاحية الوصول إلى تقارير هذا القسم أو الوحدة التنظيمية',
            'code': ErrorCode.AUTH_FORBIDDEN
        }), 403

    audit_service.record_event(
        action="report.exported",
        category="report",
        object_type="report",
        object_id=report_id,
        report_id=report_id,
        research_id=report.get('research_id'),
        research_reference_number=report.get('reference_number', ''),
        success=True,
        metadata={'format': 'html'}
    )

    html_content = export_report_to_html(report)
    response = Response(html_content, mimetype='text/html; charset=utf-8')
    response.headers['Content-Disposition'] = f'attachment; filename="academic_report_{report_id}.html"'
    return response


# ─── مسارات نزاهة التقارير والاعتماد وإدارة المراجعات (Phase 15 Endpoints) ──────

@report_bp.route('/api/reports/<report_id>/finalize', methods=['POST'])
@require_permission(Permission.REPORT_FINALIZE)
def finalize_report_route(report_id):
    """اعتماد التقرير رسمياً وتجميد محتواه وبصمته الرقمية (صلاحية report.finalize)."""
    report = report_repo.get_report(report_id)
    if not report:
        return jsonify({'error': 'التقرير غير موجود'}), 404

    actor = get_authenticated_user()
    if not can_view_report(actor, report):
        return jsonify({
            'error': 'غير مصرح: لا تملك صلاحية الوصول إلى تقارير هذا القسم أو الوحدة التنظيمية',
            'code': ErrorCode.AUTH_FORBIDDEN
        }), 403

    from flask import session as flask_session
    from app.services import report_integrity_service
    user_name = actor.get('username') if actor else (flask_session.get('user', {}).get('username') or 'senior_reviewer')

    ok, rep_data, msg, err_code = report_integrity_service.finalize_report(report_id, finalized_by=user_name)
    if not ok:
        status_code = 400
        if err_code == ErrorCode.NOT_FOUND:
            status_code = 404
        return jsonify({'success': False, 'error': msg, 'code': err_code}), status_code

    return jsonify({
        'success': True,
        'message': msg,
        'report': rep_data
    })


@report_bp.route('/api/reports/<report_id>/integrity', methods=['GET'])
@require_permission(Permission.REPORT_VIEW)
def get_report_integrity_route(report_id):
    """التحقق من سلامة ونزاهة وبصمة التقرير (صلاحية report.view)."""
    report = report_repo.get_report(report_id)
    if not report:
        return jsonify({'error': 'التقرير غير موجود'}), 404

    actor = get_authenticated_user()
    if not can_view_report(actor, report):
        return jsonify({
            'error': 'غير مصرح: لا تملك صلاحية الوصول إلى تقارير هذا القسم أو الوحدة التنظيمية',
            'code': ErrorCode.AUTH_FORBIDDEN
        }), 403

    from app.services import report_integrity_service
    res = report_integrity_service.verify_report_integrity(report_id)
    if res.get('error'):
        return jsonify({'success': False, 'error': res['error']}), 404
    return jsonify(res)


@report_bp.route('/api/reports/<report_id>/void', methods=['POST'])
@require_permission(Permission.REPORT_VOID)
def void_report_route(report_id):
    """إبطال تقرير معتمد مع توثيق السبب والفاعل (صلاحية report.void)."""
    report = report_repo.get_report(report_id)
    if not report:
        return jsonify({'error': 'التقرير غير موجود'}), 404

    actor = get_authenticated_user()
    if not can_view_report(actor, report):
        return jsonify({
            'error': 'غير مصرح: لا تملك صلاحية الوصول إلى تقارير هذا القسم أو الوحدة التنظيمية',
            'code': ErrorCode.AUTH_FORBIDDEN
        }), 403

    from flask import session as flask_session
    from app.services import report_integrity_service
    user_name = actor.get('username') if actor else (flask_session.get('user', {}).get('username') or 'system_admin')
    data = request.get_json(silent=True) or request.form or {}
    reason = data.get('reason', '').strip()

    ok, msg, err_code = report_integrity_service.void_report(report_id, voided_by=user_name, reason=reason)
    if not ok:
        status_code = 400
        if err_code == ErrorCode.NOT_FOUND:
            status_code = 404
        return jsonify({'success': False, 'error': msg, 'code': err_code}), status_code

    return jsonify({'success': True, 'message': msg})


@report_bp.route('/api/reports/<report_id>/revisions', methods=['GET'])
@require_permission(Permission.REPORT_VIEW)
def get_report_revisions_route(report_id):
    """استرجاع خط النسب الزمني وتاريخ مراجعات البحث للتقرير (صلاحية report.view)."""
    report = report_repo.get_report(report_id)
    if not report:
        return jsonify({'error': 'التقرير غير موجود'}), 404

    actor = get_authenticated_user()
    if not can_view_report(actor, report):
        return jsonify({
            'error': 'غير مصرح: لا تملك صلاحية الوصول إلى تقارير هذا القسم أو الوحدة التنظيمية',
            'code': ErrorCode.AUTH_FORBIDDEN
        }), 403

    from app.services import report_integrity_service

    research_id = report.get('research_id')
    if not research_id:
        return jsonify({'research_id': None, 'revisions': []})

    revisions = report_integrity_service.get_research_revisions_lineage(research_id)
    return jsonify({
        'research_id': research_id,
        'research_reference_number': report.get('reference_number', ''),
        'revisions': revisions
    })
