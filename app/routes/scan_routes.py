# -*- coding: utf-8 -*-
"""
مسارات الفحص الأكاديمي والتحليل (Scan Routes)
"""

import os
import uuid
from flask import Blueprint, request, jsonify, Response
from werkzeug.utils import secure_filename

import config
from app.services.scan_service import (
    start_async_scan,
    get_scan_status,
    _find_exact_reference_match,
)
from app.repositories import report_repo
from app.security.authorization import (
    require_permission, get_authenticated_user, can_view_report, can_view_scan_owner,
)
from app.security.permissions import Permission, Role
from app.services import integrity_service, audit_service, upload_validation_service
from app.errors.error_codes import ErrorCode
from plagiarism_detector.ai_detection.analysis import public_ai_analysis
from plagiarism_detector.extraction.page_extractor import extract_document_pages
from plagiarism_detector.extraction.ocr_engine import normalize_ocr_mode
from app.services.settings_service import get_current_settings

scan_bp = Blueprint('scan_bp', __name__)


def can_view_experimental_analysis(user):
    role = ((user or {}).get('role') or '').lower()
    return role in {'system_admin', 'senior_reviewer', 'unit_manager', 'reviewer', 'admin'}


def restrict_experimental_result(report, user):
    report = dict(report)
    if not can_view_experimental_analysis(user):
        report.pop('experimental_ai_analysis', None)
    return report


def ai_activation_error():
    enabled = get_current_settings().get('enable_ai_research_mode', False)
    return jsonify(
        error='حسابك غير مخوّل بالفحص التجريبي' if enabled else 'الفحص التجريبي معطّل في إعدادات المنظومة',
        code='AI_RESEARCH_FORBIDDEN' if enabled else 'AI_RESEARCH_DISABLED',
    ), 403


def is_ai_research_authorized(user: dict | None, requested_enable: bool) -> bool:
    """التحقق من تخويل فحص الكتابة بالذكاء الاصطناعي التجريبي بناءً على الإعدادات والصلاحيات المؤسسية."""
    if not requested_enable:
        return False

    actor_username = (user or {}).get('username', 'anonymous')
    settings = get_current_settings()
    is_feature_enabled = bool(settings.get('enable_ai_research_mode', False))

    if not is_feature_enabled:
        audit_service.record_event(
            action='scan.ai_research_denied', category='security', object_type='scan',
            object_id=actor_username, success=False,
            metadata={'reason': 'feature_disabled_in_settings', 'username': actor_username}
        )
        return False

    if not user:
        audit_service.record_event(
            action='scan.ai_research_denied', category='security', object_type='scan',
            object_id='anonymous', success=False,
            metadata={'reason': 'unauthenticated', 'username': 'anonymous'}
        )
        return False

    role = (user.get('role') or '').lower()
    if not can_view_experimental_analysis(user):
        audit_service.record_event(
            action='scan.ai_research_denied', category='security', object_type='scan',
            object_id=actor_username, success=False,
            metadata={'reason': 'unauthorized_role', 'role': role, 'username': actor_username}
        )
        return False

    audit_service.record_event(
        action='scan.ai_research_authorized', category='ai_research', object_type='scan',
        object_id=actor_username, success=True,
        metadata={'role': role, 'username': actor_username, 'model': settings.get('ai_research_model', 'hybrid_ensemble')}
    )
    return True


@scan_bp.route('/api/scan/capabilities')
@require_permission(Permission.SCAN_START)
def get_scan_capabilities():
    return jsonify(experimental_ai=can_view_experimental_analysis(get_authenticated_user())
                   and bool(get_current_settings().get('enable_ai_research_mode')))


@scan_bp.route('/api/scan', methods=['POST'])
@scan_bp.route('/api/analyze_async', methods=['POST'])
@require_permission(Permission.SCAN_START)
def start_scan_route():
    """بدء فحص أكاديمي غير متزامن (صلاحية scan.start)."""
    title = request.form.get('title', '').strip()
    author = request.form.get('author', '').strip()
    raw_text = request.form.get('text', '').strip()
    allow_rescan = request.form.get('allow_rescan', '0') in ('1', 'true', 'True')
    current_user = get_authenticated_user()
    requested_ai = request.form.get('enable_ai_research', '0') in ('1', 'true', 'True')
    enable_ai_research = is_ai_research_authorized(current_user, requested_ai)
    if requested_ai and not enable_ai_research:
        return ai_activation_error()
    ocr_mode = normalize_ocr_mode(request.form.get('ocr_mode'))
    file_path = ''
    file_name = ''
    safe_stored_name = ''

    if 'file' in request.files and request.files['file'].filename:
        file = request.files['file']
        orig_name = file.filename

        # تدقيق وتحصين الملف المرفوع في بيئة Staging
        val_res = upload_validation_service.validate_and_stage_upload(
            file_stream=file,
            original_filename=orig_name,
            max_bytes=config.MAX_UPLOAD_BYTES,
            allowed_extensions=config.ALLOWED_EXTENSIONS
        )

        file_hash = val_res['sha256']
        file_name = val_res['original_filename']
        if not title:
            title = os.path.splitext(file_name)[0]

        # فحص التكرار الدقيق قبل إطلاق الفحص المكلف
        if not allow_rescan and file_hash:
            dup_info = integrity_service.check_file_duplicate_in_repository(file_hash, current_user=current_user)
            if dup_info:
                upload_validation_service.cleanup_staging_file(val_res['staging_path'])
                audit_service.record_event(
                    action="research.duplicate_detected",
                    category="research",
                    object_type="research",
                    object_id=str(dup_info.get('existing_research_id', '')),
                    research_reference_number=dup_info.get('existing_research_reference', ''),
                    success=True,
                    metadata={
                        "filename": file_name,
                        "hash_prefix": file_hash[:16],
                        "scope": "existing_research"
                    }
                )
                return jsonify(dup_info), 200

        # النقل الذري من Staging إلى التخزين المعتمد
        final_res = upload_validation_service.finalize_validated_upload(
            val_res,
            target_dir=config.TEMP_UPLOAD_DIR
        )
        safe_stored_name = final_res['stored_filename']
        file_path = final_res['file_path']

        if allow_rescan and file_hash:
            audit_service.record_event(
                action="research.duplicate_rescan_requested",
                category="research",
                object_type="research",
                success=True,
                metadata={
                    "filename": file_name,
                    "hash_prefix": file_hash[:16],
                    "title": title
                }
            )

    task_id = start_async_scan(
        file_path=file_path,
        title=title,
        author=author,
        raw_text=raw_text,
        file_name=file_name,
        requested_by=current_user['username'],
        ocr_mode=ocr_mode,
        enable_ai_research=enable_ai_research,
    )

    return jsonify({'task_id': task_id, 'status': 'queued'})


@scan_bp.route('/api/tasks/<task_id>', methods=['GET'])
@require_permission(Permission.RESEARCH_VIEW)
def get_task_status_route(task_id):
    """استعلام عن تقدم مهمة الفحص (صلاحية research.view)."""
    res = get_scan_status(task_id)
    if 'error' in res and res['error'] == 'المهمة غير موجودة':
        return jsonify(res), 404
    actor = get_authenticated_user()
    report = res.get('result')
    if isinstance(report, dict) and report.get('id'):
        if not can_view_report(actor, report):
            return jsonify(error='غير مصرح بالوصول إلى هذا التقرير', code=ErrorCode.AUTH_FORBIDDEN), 403
        res = {**res, 'result': restrict_experimental_result(
            {**report, 'ai_analysis': public_ai_analysis(report.get('ai_analysis'))}, actor,
        )}
    else:
        from app.services.job_queue_service import get_job

        job = get_job(task_id)
        if not can_view_scan_owner(actor, (job or {}).get('requested_by')):
            return jsonify(error='غير مصرح بالوصول إلى مهمة الفحص', code=ErrorCode.AUTH_FORBIDDEN), 403
    return jsonify(res)


@scan_bp.route('/api/analyze', methods=['POST'])
@require_permission(Permission.SCAN_START)
def analyze_sync_route():
    """فحص متزامن سريع للنصوص المباشرة (صلاحية scan.start)."""
    current_user = get_authenticated_user()
    raw_ai_req = request.form.get('enable_ai_research', '0') in ('1', 'true', 'True')
    enable_ai_research = is_ai_research_authorized(current_user, raw_ai_req)
    settings = get_current_settings()
    if raw_ai_req and not enable_ai_research:
        return ai_activation_error()

    title = request.form.get('title', '').strip()
    author = request.form.get('author', '').strip()
    raw_text = request.form.get('text', '').strip()
    ocr_mode = normalize_ocr_mode(request.form.get('ocr_mode'))
    file_path = ''
    pages_data = []
    exact_reference_match = None

    if 'file' in request.files and request.files['file'].filename:
        file = request.files['file']
        orig_name = file.filename

        val_res = upload_validation_service.validate_and_stage_upload(
            file_stream=file,
            original_filename=orig_name,
            max_bytes=config.MAX_UPLOAD_BYTES,
            allowed_extensions=config.ALLOWED_EXTENSIONS
        )
        final_res = upload_validation_service.finalize_validated_upload(
            val_res,
            target_dir=config.TEMP_UPLOAD_DIR
        )
        file_path = final_res['file_path']
        file_name = final_res['original_filename']
        if not title:
            title = os.path.splitext(file_name)[0]

        exact_reference_match = _find_exact_reference_match(file_path)
        if exact_reference_match:
            pages_data = [dict(page) for page in exact_reference_match.get('pages', [])]
        else:
            pages_data = extract_document_pages(file_path, enable_ocr=True, ocr_mode=ocr_mode)
        if not raw_text:
            raw_text = '\n\n'.join(p['text'] for p in pages_data if p['text'])

    if not raw_text.strip():
        return jsonify({'error': 'لم يتم العثور على نص لتحليله'}), 400

    from plagiarism_detector.reporting.report_builder import analyze_academic_document

    report = analyze_academic_document(
        raw_text=raw_text,
        pages_data=pages_data if pages_data else None,
        settings_override=settings,
        exact_reference_match=exact_reference_match,
    )

    from app.services.scan_service import run_experimental_analysis
    report['experimental_ai_analysis'] = run_experimental_analysis(
        raw_text, pages_data, settings, enable_ai_research,
    )
    report_id = str(uuid.uuid4())[:8]
    now_str = os.getenv('CURRENT_DATE', '2026-09-02 14:00')

    report['id'] = report_id
    report['title'] = title or 'بحث جديد'
    report['author'] = author or 'غير محدد'
    report['date'] = now_str
    report['file_path'] = file_path
    report['status'] = 'مفحوص'
    report['ocr_mode'] = ocr_mode

    report_repo.save_report(
        report_id=report_id,
        title=report['title'],
        overall_pct=report['overall_pct'],
        copied_pct=report['copied_pct'],
        para_pct=report['paraphrase_pct'],
        report_dict=report,
        status='مفحوص',
        author=report['author'],
        file_path=file_path
    )

    return jsonify(report)


@scan_bp.route('/api/tasks/<task_id>/events', methods=['GET'])
@require_permission(Permission.RESEARCH_VIEW)
def stream_task_events(task_id):
    from app.models.schema import JobRecord
    from app.repositories import base_repo
    from app.services.scan_stream_service import sse_batch

    # Authorize before constructing a streaming response, on every reconnect.
    with base_repo.get_session() as session:
        job = session.query(JobRecord.requested_by, JobRecord.report_id).filter(JobRecord.id == task_id).first()
    if job is None:
        return jsonify(error='المهمة غير موجودة'), 404
    actor = get_authenticated_user()
    allowed = can_view_scan_owner(actor, job.requested_by)
    if job.report_id:
        report = report_repo.get_report(job.report_id)
        allowed = report is not None and can_view_report(actor, report)
    if not allowed:
        return jsonify(error='غير مصرح بالوصول إلى مهمة الفحص', code=ErrorCode.AUTH_FORBIDDEN), 403
    try:
        cursor = request.headers.get('Last-Event-ID') or request.args.get('after', '0:0')
        attempt, after = (int(part) for part in cursor.split(':'))
        if attempt < 0 or after < 0:
            raise ValueError()
    except (ValueError, TypeError):
        return jsonify(error='Invalid event cursor'), 400
    return Response(sse_batch(task_id, after, attempt, include_experimental=can_view_experimental_analysis(actor)), mimetype='text/event-stream', headers={
        'Cache-Control': 'no-cache, no-store', 'X-Accel-Buffering': 'no',
    })
