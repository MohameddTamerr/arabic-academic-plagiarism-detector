# -*- coding: utf-8 -*-
"""
مسارات المكتبة المرجعية للأبحاث والاستيراد الدفعي (Reference Research Library Routes):
- تصفح وإدارة المراجع الأكاديمية المعتمدة مع إحصائيات المقاطع والتضمينات.
- رفع واستيراد حزم الأبحاث المتعددة وأرشيفات ZIP ومجلدات السيرفر المحلية.
- بث تقدم الاستيراد اللحظي عبر SSE ومتابعة الملفات المكررة والمتعثرة.
- إعادة محاولة معالجة الملفات المتعثرة وإعادة الفهرسة بضوابط RBAC الصارمة.
"""

import os
import time
import uuid
from pathlib import Path
from flask import Blueprint, request, jsonify, Response
from werkzeug.utils import secure_filename
from sqlalchemy import text

import config
from app.repositories import base_repo
from app.security.authorization import (
    require_permission, require_any_permission, get_authenticated_user, has_permission
)
from app.security.permissions import Permission
from app.services import (
    bulk_import_service,
    embedding_store_service,
    corpus_governance_service,
    audit_service,
    scan_stream_service,
    upload_validation_service,
)
from app.errors.error_codes import ErrorCode

corpus_library_bp = Blueprint('corpus_library_bp', __name__)


@corpus_library_bp.route('/api/corpus/library', methods=['GET'])
@require_permission(Permission.REFERENCE_VIEW)
def list_library_references():
    """تصفح الأبحاث المرجعية المعتمدة مع التصفية والبحث والإحصائيات المؤسسية."""
    page = max(1, int(request.args.get('page', 1)))
    per_page = max(1, min(100, int(request.args.get('per_page', 20))))
    search = request.args.get('search', '').strip()
    category = request.args.get('category', '').strip()
    status = request.args.get('status', 'active').strip()
    indexing_status = request.args.get('indexing_status', '').strip()

    offset = (page - 1) * per_page
    where_clauses = ["d.current_status = :status"]
    params = {'status': status, 'limit': per_page, 'offset': offset}

    if search:
        where_clauses.append("(d.title LIKE :search OR d.author LIKE :search OR d.reference_id LIKE :search)")
        params['search'] = f"%{search}%"
    if category and category != 'الكل':
        where_clauses.append("d.category = :category")
        params['category'] = category
    if indexing_status:
        where_clauses.append("d.indexing_status = :indexing_status")
        params['indexing_status'] = indexing_status

    where_sql = " AND ".join(where_clauses)

    with base_repo.engine.connect() as conn:
        count_query = f"SELECT COUNT(*) FROM documents d WHERE {where_sql}"
        total = conn.execute(text(count_query), params).fetchone()[0]

        data_query = f"""
            SELECT
                d.id, d.reference_id, d.title, d.author, d.year, d.category,
                d.file_path, d.original_filename, d.size_bytes, d.current_status,
                d.indexing_status, d.passage_count, d.embedding_count,
                d.imported_at, d.created_at, d.added_by
            FROM documents d
            WHERE {where_sql}
            ORDER BY d.id DESC
            LIMIT :limit OFFSET :offset
        """
        rows = conn.execute(text(data_query), params).fetchall()

        # إحصائيات عامة للمكتبة
        stats_row = conn.execute(
            text("""
                SELECT
                    COUNT(DISTINCT d.id) as total_docs,
                    COALESCE(SUM(d.passage_count), 0) as total_passages,
                    (SELECT COUNT(*) FROM passage_embeddings) as total_embeddings
                FROM documents d
                WHERE d.current_status = 'active'
            """)
        ).fetchone()

        c_info = corpus_governance_service.get_current_corpus_info()

    documents_list = []
    for r in rows:
        documents_list.append({
            'id': r[0],
            'reference_id': r[1],
            'title': r[2],
            'author': r[3] or 'غير محدد',
            'year': r[4] or '',
            'category': r[5] or 'عام',
            'file_path': r[6],
            'original_filename': r[7],
            'size_bytes': r[8],
            'current_status': r[9],
            'indexing_status': r[10] or 'ready',
            'passage_count': r[11] or 0,
            'embedding_count': r[12] or 0,
            'imported_at': str(r[13]) if r[13] else '',
            'created_at': str(r[14]) if r[14] else '',
            'added_by': r[15] or 'system'
        })

    return jsonify({
        'success': True,
        'page': page,
        'per_page': per_page,
        'total': total,
        'total_pages': (total + per_page - 1) // per_page,
        'items': documents_list,
        'documents': documents_list,
        'stats': {
            'total_docs': stats_row[0] if stats_row else 0,
            'total_passages': stats_row[1] if stats_row else 0,
            'total_embeddings': stats_row[2] if stats_row else 0
        },
        'corpus_stats': {
            'total_active_documents': stats_row[0],
            'total_indexed_passages': stats_row[1],
            'total_stored_embeddings': stats_row[2],
            'corpus_version': c_info.get('corpus_version', ''),
            'corpus_fingerprint': c_info.get('fingerprint', ''),
            'index_state': c_info.get('index_state', 'current')
        }
    })


@corpus_library_bp.route('/api/corpus/bulk-import', methods=['POST'])
@require_any_permission(Permission.REFERENCE_ADD, Permission.REFERENCE_MANAGE)
def start_bulk_import_upload():
    """بدء استيراد دفعة ملفات مرفوعة (PDF/DOCX أو أرشيف ZIP)."""
    current_user = get_authenticated_user() or {}
    actor_name = current_user.get('username', 'admin')
    batch_title = request.form.get('title', '').strip()
    department_id = request.form.get('department_id', '').strip() or None

    saved_files = []
    temp_stage_dir = config.TEMP_UPLOAD_DIR / f"_bulk_stage_{uuid.uuid4().hex[:8]}"
    temp_stage_dir.mkdir(parents=True, exist_ok=True)

    try:
        # 1. فحص إذا كان الرفع أرشيف ZIP
        if 'zip_file' in request.files and request.files['zip_file'].filename:
            z_file = request.files['zip_file']
            safe_name = secure_filename(z_file.filename) or "archive.zip"
            zip_dest = temp_stage_dir / safe_name
            z_file.save(str(zip_dest))
            extracted = bulk_import_service.unpack_zip_archive_safely(zip_dest, temp_stage_dir / "unpacked")
            saved_files.extend(extracted)
            if not batch_title:
                batch_title = f"استيراد أرشيف: {safe_name}"

        # 2. فحص إذا كانت ملفات متعددة
        if 'files' in request.files:
            file_list = request.files.getlist('files')
            for f in file_list:
                if f.filename:
                    safe_fname = secure_filename(f.filename) or f"doc_{uuid.uuid4().hex[:6]}.pdf"
                    dest = temp_stage_dir / safe_fname
                    f.save(str(dest))
                    saved_files.append(dest)

        if not saved_files:
            return jsonify({
                'success': False,
                'error_code': ErrorCode.VALIDATION_ERROR,
                'error': 'يرجى اختيار ملفات PDF/DOCX صالحة أو أرشيف ZIP للاستيراد'
            }), 400

        batch_id = bulk_import_service.create_import_batch(
            title=batch_title or f"استيراد {len(saved_files)} أبحاث",
            created_by=actor_name
        )

        bulk_import_service.process_bulk_import_batch_async(
            batch_id=batch_id,
            source_paths=saved_files,
            added_by=actor_name,
            department_id=department_id
        )

        return jsonify({
            'success': True,
            'batch_id': batch_id,
            'status': 'running',
            'total_files': len(saved_files),
            'message': f"تم بدء استيراد {len(saved_files)} ملفاً بنجاح في الخلفية"
        })

    except Exception as exc:
        logger.error("فشل إطلاق الاستيراد الدفعي: %s", exc, exc_info=True)
        return jsonify({
            'success': False,
            'error_code': ErrorCode.INTERNAL_ERROR,
            'error': f"حدث خطأ أثناء استقبال ملفات الاستيراد: {str(exc)}"
        }), 500


@corpus_library_bp.route('/api/corpus/bulk-import/folder', methods=['POST'])
@require_any_permission(Permission.SYSTEM_MAINTENANCE, Permission.REFERENCE_CORPUS_MANAGE)
def start_folder_import():
    """استيراد مجلد أبحاث محلي على خادم المنظومة (صلاحية مدير النظام حصراً)."""
    current_user = get_authenticated_user() or {}
    actor_name = current_user.get('username', 'admin')
    data = request.get_json(silent=True) or request.form

    folder_path_str = data.get('folder_path', '').strip()
    batch_title = data.get('title', '').strip()
    department_id = data.get('department_id', '').strip() or None

    if not folder_path_str:
        return jsonify({'success': False, 'error': 'مسار المجلد مطلوب', 'error_code': ErrorCode.VALIDATION_ERROR}), 400

    folder_path = Path(folder_path_str).resolve()
    if not folder_path.exists() or not folder_path.is_dir():
        return jsonify({'success': False, 'error': f'المجلد غير موجود على الخادم: {folder_path_str}', 'error_code': ErrorCode.VALIDATION_ERROR}), 400

    allowed = {'.pdf', '.docx', '.txt'}
    collected_files = [
        p for p in folder_path.rglob('*')
        if p.is_file() and p.suffix.lower() in allowed and not p.name.startswith('.')
    ]

    if not collected_files:
        return jsonify({'success': False, 'error': 'لم يتم العثور على ملفات أبحاث صالحة في هذا المجلد', 'error_code': ErrorCode.VALIDATION_ERROR}), 400

    batch_id = bulk_import_service.create_import_batch(
        title=batch_title or f"استيراد مجلد: {folder_path.name} ({len(collected_files)} ملف)",
        created_by=actor_name
    )

    bulk_import_service.process_bulk_import_batch_async(
        batch_id=batch_id,
        source_paths=collected_files,
        added_by=actor_name,
        department_id=department_id
    )

    return jsonify({
        'success': True,
        'batch_id': batch_id,
        'status': 'running',
        'total_files': len(collected_files),
        'message': f"تم العثور على {len(collected_files)} ملفاً، وبدأت الفهرسة التراكمية في الخلفية."
    })


@corpus_library_bp.route('/api/corpus/bulk-import/<batch_id>', methods=['GET'])
@require_permission(Permission.REFERENCE_VIEW)
def get_bulk_batch_status_route(batch_id):
    """استعلام عن تقدم وتفاصيل دفعة الاستيراد وعناصرها."""
    status = bulk_import_service.get_batch_status(batch_id)
    if not status:
        return jsonify({'success': False, 'error': 'الدفعة غير موجودة', 'error_code': ErrorCode.NOT_FOUND}), 404
    return jsonify({'success': True, 'batch': status})


@corpus_library_bp.route('/api/corpus/bulk-import/<batch_id>/stream', methods=['GET'])
@require_permission(Permission.REFERENCE_VIEW)
def stream_batch_progress_route(batch_id):
    """بث أحداث تقدم الدفعة الاستيرادية لحظياً عبر SSE."""
    initial = bulk_import_service.get_batch_status(batch_id, include_items=False)
    if initial is None:
        return jsonify(success=False, error='الدفعة غير موجودة', error_code=ErrorCode.NOT_FOUND), 404

    def generate(batch):
        previous = None
        # Limit the lifetime of each connection on the fixed Waitress thread pool.
        for poll in range(60):
            status = batch['status']
            if batch != previous:
                counts = {key: batch[key] for key in ('imported_count', 'duplicate_count', 'skipped_count', 'failed_count')}
                yield scan_stream_service.encode_event({
                    'type': 'progress', 'batch_id': batch_id,
                    'processed': sum(counts.values()), 'total': batch['total_files'],
                    'success': counts['imported_count'], 'duplicate': counts['duplicate_count'],
                    'failed': counts['failed_count'], 'current_file': batch['current_file'] or '',
                })
                previous = batch
            if status in scan_stream_service.TERMINAL or status == 'completed_with_errors':
                yield scan_stream_service.encode_event({'type': 'complete', 'batch': batch})
                return
            if poll != 59:
                time.sleep(0.5)
                batch = bulk_import_service.get_batch_status(batch_id, include_items=False)
                if batch is None:
                    return

    return Response(generate(initial), mimetype='text/event-stream', headers={
        'Cache-Control': 'no-cache',
        'X-Accel-Buffering': 'no',
    })


@corpus_library_bp.route('/api/corpus/bulk-import/<batch_id>/retry', methods=['POST'])
@require_any_permission(Permission.REFERENCE_MANAGE, Permission.REFERENCE_CORPUS_MANAGE)
def retry_failed_items_route(batch_id):
    """إعادة محاولة استيراد الملفات المتعثرة داخل دفعة محددة."""
    user = get_authenticated_user() or {}
    success = bulk_import_service.retry_failed_batch_items_async(batch_id, added_by=user.get('username', 'admin'))
    if not success:
        return jsonify({'success': False, 'error': 'لا توجد ملفات متعثرة لإعادة محاولتها'}), 400
    return jsonify({'success': True, 'message': 'تم بدء إعادة محاولة الملفات المتعثرة بنجاح.'})


@corpus_library_bp.route('/api/corpus/import-batches', methods=['GET'])
@require_permission(Permission.REFERENCE_VIEW)
def list_import_batches_route():
    """استرجاع سجل دفعات الاستيراد السابقة للمكتبة المرجعية."""
    limit = max(1, min(50, int(request.args.get('limit', 15))))
    with base_repo.engine.connect() as conn:
        rows = conn.execute(
            text("""
                SELECT id, title, created_by, status, total_files, imported_count, duplicate_count, skipped_count, failed_count, progress_pct, created_at, completed_at
                FROM bulk_import_batches
                ORDER BY created_at DESC
                LIMIT :limit
            """),
            {'limit': limit}
        ).fetchall()

    batches = []
    for r in rows:
        batches.append({
            'id': r[0],
            'batch_id': r[0],
            'title': r[1],
            'batch_name': r[1],
            'created_by': r[2],
            'status': r[3],
            'source_type': 'حزمة ملفات' if 'أرشيف' not in (r[1] or '') else 'أرشيف ZIP',
            'total_files': r[4] or 0,
            'imported_count': r[5] or 0,
            'successful_files': r[5] or 0,
            'duplicate_count': r[6] or 0,
            'duplicate_files': r[6] or 0,
            'skipped_count': r[7] or 0,
            'failed_count': r[8] or 0,
            'failed_files': r[8] or 0,
            'progress_pct': r[9] or 0.0,
            'created_at': str(r[10]) if r[10] else '',
            'started_at': str(r[10]) if r[10] else '',
            'completed_at': str(r[11]) if r[11] else ''
        })

    return jsonify({'success': True, 'batches': batches})


@corpus_library_bp.route('/api/corpus/reindex', methods=['POST'])
@require_any_permission(Permission.REFERENCE_CORPUS_MANAGE, Permission.REFERENCE_MANAGE)
def reindex_corpus_route():
    """إعادة فهرسة المكتبة المرجعية وتحديث فهارس FTS5 والتضمينات الدلالية التراكمية."""
    user = get_authenticated_user() or {}
    actor_name = user.get('username', 'admin')

    try:
        from plagiarism_detector.reporting.report_builder import invalidate_pipeline_index, build_pipeline_index
        invalidate_pipeline_index(mark_stale_in_db=True)
        embedding_store_service.invalidate_active_corpus_cache()

        # بناء الفهرس متزامناً أو استرجاع المصفوفة
        idx = build_pipeline_index()
        matrix, meta, _ = embedding_store_service.get_active_corpus_embeddings(force_refresh=True)

        audit_service.record_event(
            action="corpus.reindex_completed",
            category="reference",
            object_type="reference_corpus",
            user=user,
            success=True,
            metadata={'total_segments': len(meta), 'embeddings_shape': list(matrix.shape)}
        )

        return jsonify({
            'success': True,
            'message': f'تمت إعادة الفهرسة بنجاح: {len(meta)} مقطعاً مفهرساً، و {matrix.shape[0]} متجهاً دلالياً جاهزاً للمقارنة.',
            'total_segments': len(meta),
            'embedding_vectors': matrix.shape[0]
        })
    except Exception as exc:
        logger.error("فشل إعادة فهرسة الكوربس: %s", exc, exc_info=True)
        return jsonify({'success': False, 'error': f'فشل تحديث الفهرس: {str(exc)}'}), 500


@corpus_library_bp.route('/api/corpus/reference/<int:doc_id>', methods=['GET'])
@require_any_permission(Permission.REFERENCE_VIEW, Permission.REFERENCE_MANAGE, Permission.REFERENCE_CORPUS_MANAGE)
def get_reference_details_route(doc_id: int):
    """إرجاع البطاقة التفصيلية للمرجع المعتمد مع عينات من الفقرات المفهرسة."""
    with base_repo.engine.connect() as conn:
        doc = conn.execute(text("""
            SELECT id, reference_id, title, author, category, original_filename,
                   size_bytes, file_hash, current_status, indexing_status, indexing_error,
                   imported_at, indexed_at, passage_count, embedding_count, import_batch_id
            FROM documents
            WHERE id = :id
        """), {'id': doc_id}).mappings().first()

        if not doc:
            return jsonify({'success': False, 'error': 'المرجع غير موجود'}), 404

        segments = conn.execute(text("""
            SELECT id, segment_number, page_number, word_count, raw_text
            FROM document_segments
            WHERE document_id = :id
            ORDER BY segment_number ASC
            LIMIT 5
        """), {'id': doc_id}).mappings().all()

        embed_count = conn.execute(text("""
            SELECT COUNT(*) FROM passage_embeddings WHERE document_id = :id
        """), {'id': doc_id}).scalar() or 0

    return jsonify({
        'success': True,
        'reference': {
            'id': doc['id'],
            'reference_id': doc['reference_id'] or '',
            'title': doc['title'] or '',
            'author': doc['author'] or 'غير محدد',
            'department': doc['category'] or 'عام',
            'file_name': doc['original_filename'] or '',
            'file_size': doc['size_bytes'] or 0,
            'file_hash': doc['file_hash'] or '',
            'indexing_status': doc['indexing_status'] or 'indexed',
            'indexing_error': doc['indexing_error'] or '',
            'imported_at': str(doc['imported_at']) if doc['imported_at'] else '',
            'indexed_at': str(doc['indexed_at']) if doc['indexed_at'] else '',
            'passage_count': doc['passage_count'] or len(segments),
            'embedding_count': embed_count,
            'import_batch_id': doc['import_batch_id'] or '',
            'is_active': (doc['current_status'] == 'active')
        },
        'sample_segments': [
            {
                'id': s['id'],
                'segment_index': s['segment_number'],
                'page_number': s['page_number'],
                'word_count': s['word_count'],
                'text': (s['raw_text'] or '')[:350] + ('...' if len(s['raw_text'] or '') > 350 else '')
            }
            for s in segments
        ]
    })
