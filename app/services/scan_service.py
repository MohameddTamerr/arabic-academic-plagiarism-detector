# -*- coding: utf-8 -*-
"""
خدمة فحص الأبحاث وإدارة المهام في الخلفية (Scan Service):
- تشغيل عمليات الفحص غير المتزامن في مسارات مستقلة لضمان استجابة وسلاسة الواجهة.
- تحديث مراحل التقدم لحظياً (استخراج، كشف تحايل، مطابقة متواليات، استشهادات، بناء التقرير).
- تسجيل النتائج في قاعدة البيانات وربطها بالتقارير السابقة.
- دعم فحص الرسائل متعددة الملفات (thesis scan) مع حفظ عزو المصدر.
- دعم فحص الدفعات مع تحديد MAX_CONCURRENT_SCANS لحماية الأجهزة المتواضعة.
"""

import os
import uuid
import time
import logging
import datetime
import threading
from functools import wraps
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Optional, List, Dict, Any, Tuple

import config
from app.repositories import report_repo
from app.services.settings_service import get_current_settings
from plagiarism_detector.extraction.page_extractor import extract_document_pages
from plagiarism_detector.extraction.ocr_engine import OCR_MODE_ACCURATE, normalize_ocr_mode
from app.services.self_match_service import reference_ids_for_work, reference_ids_for_scan
from plagiarism_detector.core.categorizer import categorize_text


def analyze_academic_document(*args, **kwargs):
    from plagiarism_detector.reporting.report_builder import analyze_academic_document as analyze
    return analyze(*args, **kwargs)

logger = logging.getLogger(__name__)

class DrainingScanExecutor(ThreadPoolExecutor):
    # Track accepted futures without interrupting running Python threads.
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._drain_lock = threading.Lock()
        self._accepted = set()

    def submit(self, *args, **kwargs):
        with self._drain_lock:
            future = super().submit(*args, **kwargs)
            self._accepted = {f for f in self._accepted if not f.done()}
            self._accepted.add(future)
            return future

    def drain(self, timeout):
        from concurrent.futures import wait
        with self._drain_lock:
            self.shutdown(wait=False, cancel_futures=False)
            pending = set(self._accepted)
        if pending:
            _, pending = wait(pending, timeout=max(0, timeout))
        if pending:
            raise TimeoutError(f"Shutdown incomplete: {len(pending)} accepted scan task(s) still active; retry after completion. Threads remain alive.")


def _new_scan_executor():
    return DrainingScanExecutor(max_workers=max(1, int(os.environ.get(
        "SCAN_EXECUTOR_WORKERS", max(4, config.MAX_CONCURRENT_SCANS + 2)))))


_EXECUTOR = _new_scan_executor()
_ACTIVE_SCANS = {}


def drain_scan_executor(timeout=120):
    _EXECUTOR.drain(timeout)


def resume_scan_executor():
    global _EXECUTOR
    with _EXECUTOR._drain_lock:
        if any(not f.done() for f in _EXECUTOR._accepted):
            raise RuntimeError("Previous scans still draining")
        if _EXECUTOR._shutdown:
            _EXECUTOR = _new_scan_executor()

# Semaphore لتحديد التزامن الحقيقي لمهام الدفعة
_BATCH_SEMAPHORE = threading.Semaphore(config.MAX_CONCURRENT_SCANS)


from app.services import job_queue_service
from app.services.job_queue_service import JobType, JobStatus
from app.errors.error_codes import ErrorCode
from app.services import scan_stream_service
from plagiarism_detector import scan_timing


def run_experimental_analysis(raw_text, pages, settings, enabled, task_id=None):
    if not enabled:
        return None
    if task_id:
        _update_progress(task_id, 82, 'جارٍ التحليل التجريبي للكتابة…', stream=False)
        scan_stream_service.write_event(task_id, {
            'type': 'ai_research_progress', 'stage': 'ai_analysis', 'status': 'processing',
        })
    from plagiarism_detector.ai_detection.analysis import analyze_document_ai_research, unavailable_analysis
    try:
        with scan_timing.stage('experimental_ai', announce=True, pages=len(pages or [])):
            result = analyze_document_ai_research(
                raw_text, pages_data=pages, model_variant=settings.get('ai_research_model') or 'hybrid_ensemble',
            )
    except Exception:
        logger.exception('Experimental inference failed')
        result = unavailable_analysis(enabled=True, failed=True)
    if task_id:
        # Stream status independently of restricted paragraph assessments.
        scan_stream_service.write_event(task_id, {
            'type': 'ai_research_result', 'stage': 'ai_analysis',
            'status': result['status'], 'error': result.get('limitations') if result['status'] != 'completed' else None,
        })
    return result


def _find_exact_reference_match(file_path: str) -> dict | None:
    """Return an active, byte-identical reference and its cached text content."""
    from app.repositories import document_repo
    from app.services.integrity_service import compute_stream_sha256

    if not file_path or not os.path.exists(file_path):
        return None
    try:
        file_hash, _ = compute_stream_sha256(file_path)
        return document_repo.get_active_document_by_hash(file_hash, include_content=True)
    except Exception as exc:
        logger.warning("تعذر التحقق من بصمة التطابق الكامل للملف %s: %s", file_path, exc)
        return None


def _pdf_progress_callback(
    task_id: str, start_pct: int, end_pct: int, label: str = 'جارٍ قراءة الصفحات',
    file_index: int = 0,
):
    """Map page-level extraction progress to a throttled persisted job range."""
    state = {'progress': -1, 'completed': 0, 'stage': 'text_extraction'}
    completed_through = 0
    out_of_order = set()

    def on_ocr_start() -> None:
        state['stage'] = 'ocr_processing'
        scan_stream_service.write_event(task_id, {
            'type': 'progress', 'stage': 'ocr_processing',
            'file_index': file_index,
            'completed': None, 'total': None, 'percentage': None,
        })

    def callback(completed: int, total: int, page_number: int) -> None:
        nonlocal completed_through
        if total <= 0:
            return
        if completed == total:
            completed_through = total
            out_of_order.clear()
        elif page_number > completed_through:
            out_of_order.add(page_number)
            while completed_through + 1 in out_of_order:
                completed_through += 1
                out_of_order.remove(completed_through)
        progress = start_pct + int((completed / total) * max(0, end_pct - start_pct))
        should_persist = (
            progress != state['progress']
            or completed == total
            or completed - state['completed'] >= 20
        )
        if not should_persist:
            return
        state['progress'] = progress
        state['completed'] = completed
        _update_progress(task_id, progress, f'{label}: {completed} من {total} صفحة', stream=False)
        scan_stream_service.write_event(task_id, {
            'type': 'progress', 'stage': state['stage'],
            'completed': completed, 'total': total,
            'file_index': file_index,
            'completed_through': completed_through,
            'completed_out_of_order': sorted(out_of_order),
            'percentage': round(100 * completed / total, 2), 'unit': 'pages',
        })

    return callback, on_ocr_start


# ─── فحص بحث واحد (API الحالي — بدون تغيير) ─────────────────────────────────

def start_async_scan(
    file_path: str,
    title: str,
    author: str,
    raw_text: str = '',
    file_name: str = '',
    requested_by: str = '',
    ocr_mode: str = OCR_MODE_ACCURATE,
    enable_ai_research: bool = False,
    research_id: Optional[int] = None,
) -> str:
    """بدء مهمة فحص في الخلفية مع حفظ فوري ومستدام لسجل البحث والملف قبل الاستجابة."""
    from app.repositories import batch_repo
    from app.services import integrity_service
    mode = normalize_ocr_mode(ocr_mode)
    task_id = str(uuid.uuid4())[:10]
    clean_title = (title or file_name or 'بحث جديد').strip()
    clean_author = (author or 'غير محدد').strip()

    # حفظ فوري وحتمي لسجل البحث في قاعدة البيانات قبل إرجاع الاستجابة للعميل
    if research_id is None:
        research_id = batch_repo.create_research(
            title=clean_title,
            author=clean_author,
            created_by=requested_by,
            scan_status='queued',
            review_status='pending_review'
        )
        if file_path and os.path.exists(file_path):
            try:
                f_hash, f_size = integrity_service.compute_stream_sha256(file_path)
            except Exception:
                f_hash, f_size = '', os.path.getsize(file_path) if os.path.exists(file_path) else 0
            ext_clean = os.path.splitext(file_name or file_path)[1].lower().lstrip('.')
            batch_repo.add_research_file(
                research_id=research_id,
                original_filename=file_name or os.path.basename(file_path),
                stored_filename=os.path.basename(file_path),
                file_path=file_path,
                file_type=ext_clean,
                file_size_bytes=f_size,
                file_order=0,
                file_hash=f_hash,
                storage_status='finalized'
            )

    batch_repo.update_research_scan(research_id, task_id)

    _ACTIVE_SCANS[task_id] = {
        'task_id': task_id,
        'status': 'running',
        'progress': 10,
        'stage': 'جارٍ استلام المستند وبدء الفحص...',
        'file_name': file_name or clean_title,
        'file_path': file_path,
        'ocr_mode': mode,
        'research_id': research_id,
        'result': None,
        'error': None
    }

    report_repo.create_scan_job(
        job_id=task_id,
        filename=file_name or clean_title,
        title=clean_title,
        author=clean_author
    )

    queued_id, queue_error = job_queue_service.enqueue_job(
        job_type=JobType.SCAN,
        payload={
            'file_path': file_path,
            'title': clean_title,
            'author': clean_author,
            'file_name': file_name,
            'raw_text': raw_text,
            'ocr_mode': mode,
            'enable_ai_research': enable_ai_research,
            'research_id': research_id
        },
        requested_by=requested_by,
        research_id=research_id,
        max_attempts=1,
        custom_job_id=task_id,
        scan_execution_id=task_id
    )

    if queue_error:
        _ACTIVE_SCANS.pop(task_id, None)
        report_repo.update_scan_job(task_id, 'error', 0, 'Queue rejected', error=str(queue_error))
        batch_repo.update_research_scan_status(research_id, 'failed')
        raise RuntimeError(str(queue_error))

    pipeline_args = (task_id, file_path, clean_title, clean_author, raw_text, file_name, mode, enable_ai_research, research_id)
    _EXECUTOR.submit(_execute_scan_pipeline, *pipeline_args)
    return task_id


def retry_scan_job(job_id: str) -> bool:
    """إعادة تشغيل مهمة فحص منقطعة أو فاشلة اعتماداً على حمولتها المحفوظة."""
    from app.models.schema import JobRecord
    from app.repositories import base_repo, batch_repo
    with base_repo.get_session() as session:
        job = session.get(JobRecord, job_id)
        if not job or not job.payload_json:
            return False
        import json
        payload = json.loads(job.payload_json)
        job_type = job.job_type
        r_id = job.research_id

    if r_id:
        try:
            batch_repo.update_research_scan_status(r_id, 'queued')
        except Exception:
            pass

    if job_type == JobType.SCAN:
        file_path = payload.get('file_path', '')
        title = payload.get('title', '')
        author = payload.get('author', '')
        raw_text = payload.get('raw_text', '')
        file_name = payload.get('file_name', '')
        mode = normalize_ocr_mode(payload.get('ocr_mode'))
        enable_ai = payload.get('enable_ai_research', False)

        _ACTIVE_SCANS[job_id] = {
            'task_id': job_id,
            'status': 'running',
            'progress': 10,
            'stage': 'إعادة تشغيل الفحص...',
            'file_name': file_name or title,
            'file_path': file_path,
            'ocr_mode': mode,
            'research_id': r_id,
            'result': None,
            'error': None
        }
        report_repo.update_scan_job(job_id, status='running', progress=10, stage='إعادة تشغيل الفحص...')
        pipeline_args = (job_id, file_path, title, author, raw_text, file_name, mode, enable_ai, r_id)
        _EXECUTOR.submit(_execute_scan_pipeline, *pipeline_args)
        return True
    elif job_type == JobType.THESIS_SCAN:
        file_entries = payload.get('file_entries', [])
        title = payload.get('title', '')
        author = payload.get('author', '')
        mode = normalize_ocr_mode(payload.get('ocr_mode'))
        enable_ai = payload.get('enable_ai_research', False)
        section_decision = payload.get('section_decision')

        _ACTIVE_SCANS[job_id] = {
            'task_id': job_id,
            'status': 'running',
            'progress': 5,
            'stage': 'إعادة تشغيل فحص الرسالة...',
            'file_name': title or 'رسالة جديدة',
            'file_path': file_entries[0]['path'] if file_entries else '',
            'file_entries': file_entries,
            'ocr_mode': mode,
            'research_id': r_id,
            'result': None,
            'error': None
        }
        report_repo.update_scan_job(job_id, status='running', progress=5, stage='إعادة تشغيل فحص الرسالة...')
        pipeline_args = (job_id, r_id, file_entries, title, author, mode, enable_ai)
        _EXECUTOR.submit(_execute_thesis_pipeline, *pipeline_args, **({'section_decision': section_decision} if section_decision else {}))
        return True
    return False


def get_scan_status(task_id: str) -> dict:
    """استعلام عن تقدم مهمة الفحص."""
    from app.models.schema import JobRecord
    from app.repositories import base_repo
    with base_repo.get_session() as session:
        state = session.query(JobRecord.status, JobRecord.safe_error_message).filter(JobRecord.id == task_id).first()
    if state and state.status in ('cancelled', 'cancel_requested', 'interrupted', 'failed'):
        return {'task_id': task_id, 'status': state.status, 'error': state.safe_error_message, 'result': None}
    if state and state.status == 'completed':
        return report_repo.get_scan_job(task_id) or {'task_id': task_id, 'status': 'completed', 'result': None}
    if task_id in _ACTIVE_SCANS:
        return _ACTIVE_SCANS[task_id]
    job = report_repo.get_scan_job(task_id)
    if job:
        return job
    return {'error': 'المهمة غير موجودة'}


# ─── فحص رسالة متعددة الملفات (Thesis Scan) ─────────────────────────────────

def start_thesis_scan(
    research_id: int,
    file_entries: list[dict],   # [{'path': str, 'original_filename': str, 'file_type': str}, ...]
    title: str,
    author: str,
    requested_by: str = '',
    ocr_mode: str = OCR_MODE_ACCURATE,
    enable_ai_research: bool = False,
    section_decision: dict | None = None,
) -> str:
    """
    فحص رسالة تتكون من عدة ملفات مرتبة.
    يُدمج نصوص الملفات منطقياً ويفحصها كوثيقة واحدة،
    مع حفظ عزو المصدر (اسم الملف + رقم الصفحة) في التقرير.
    يُعيد task_id.
    """
    mode = normalize_ocr_mode(ocr_mode)
    task_id = str(uuid.uuid4())[:10]

    _ACTIVE_SCANS[task_id] = {
        'task_id': task_id,
        'status': 'running',
        'progress': 5,
        'stage': 'جارٍ استقبال ملفات الرسالة...',
        'file_name': title or 'رسالة جديدة',
        'file_path': file_entries[0]['path'] if file_entries else '',
        'file_entries': file_entries,
        'ocr_mode': mode,
        'result': None,
        'error': None
    }

    report_repo.create_scan_job(
        job_id=task_id,
        filename=title or 'رسالة جديدة',
        title=title,
        author=author
    )

    queued_id, queue_error = job_queue_service.enqueue_job(
        job_type=JobType.THESIS_SCAN,
        payload={'research_id': research_id, 'file_entries': file_entries, 'title': title, 'author': author, 'ocr_mode': mode, 'enable_ai_research': enable_ai_research, 'section_decision': section_decision},
        requested_by=requested_by,
        research_id=research_id,
        max_attempts=1,
        custom_job_id=task_id,
        scan_execution_id=task_id
    )

    if queue_error:
        _ACTIVE_SCANS.pop(task_id, None)
        report_repo.update_scan_job(task_id, 'error', 0, 'Queue rejected', error=str(queue_error))
        raise RuntimeError(str(queue_error))

    from app.repositories import batch_repo
    batch_repo.update_research_scan(research_id, task_id)
    batch_repo.update_research_scan_status(research_id, 'processing')

    pipeline_args = (task_id, research_id, file_entries, title, author, mode, enable_ai_research)
    _EXECUTOR.submit(_execute_thesis_pipeline, *pipeline_args, **({"section_decision": section_decision} if section_decision else {}))
    return task_id


def _bounded_scan_execution(fn):
    @wraps(fn)
    def run(task_id, *args, **kwargs):
        from sqlalchemy import text
        from app.repositories import base_repo
        from app.models.schema import JobRecord
        try:
            with _BATCH_SEMAPHORE:
                while True:
                    with base_repo.get_session() as session:
                        state = session.get(JobRecord, task_id)
                        if state is None or state.status != JobStatus.QUEUED:
                            return
                        claimed = session.execute(text("""
                            UPDATE job_records SET status='running', attempt_count=attempt_count+1,
                                started_at=:now, heartbeat_at=:now, worker_pid=:pid
                            WHERE id=:id AND status='queued' AND
                                (SELECT COUNT(*) FROM job_records WHERE
                                 status IN ('running','cancel_requested') AND
                                 job_type IN ('scan','batch_scan','thesis_scan')) < :capacity
                        """), {'id': task_id, 'now': datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None),
                               'pid': os.getpid(), 'capacity': max(1, config.MAX_CONCURRENT_SCANS)})
                        if claimed.rowcount:
                            from app.models.schema import ScanStreamRecord
                            session.query(ScanStreamRecord).filter_by(job_id=task_id).delete()
                            session.commit()
                            break
                        session.commit()
                    time.sleep(.25)
                if not scan_timing.ENABLED:
                    return fn(task_id, *args, **kwargs)
                token = scan_timing.job.set(task_id)
                try:
                    with scan_timing.stage('scan_worker', announce=True):
                        return fn(task_id, *args, **kwargs)
                finally:
                    scan_timing.job.reset(token)
        finally:
            # Reports remain durable; never retain entire finished reports forever.
            _ACTIVE_SCANS.pop(task_id, None)
    return run


@_bounded_scan_execution
def _execute_thesis_pipeline(
    task_id: str,
    research_id: int,
    file_entries: list[dict],
    title: str,
    author: str,
    ocr_mode: str = OCR_MODE_ACCURATE,
    enable_ai_research: bool = False,
    section_decision: dict | None = None,
):
    """
    خط أنابيب فحص الرسالة متعددة الملفات.
    يستخرج كل ملف على حدة، ينسب كل صفحة لملفها الأصلي،
    ثم يُشغّل المحرك الأكاديمي على النص الموحد.
    """
    try:
        pipeline_started = time.perf_counter()
        mode = normalize_ocr_mode(ocr_mode)
        if job_queue_service.is_cancellation_requested(task_id):
            job_queue_service.finalize_cancellation(task_id)
            return

        settings = get_current_settings()
        if section_decision:
            settings["academic_section_decision"] = section_decision
        all_pages_data = []    # قائمة موحدة بجميع الصفحات من جميع الملفات
        file_page_ranges = []
        page_offset = 0
        total_files = len(file_entries)
        exact_reference_match = (
            _find_exact_reference_match(file_entries[0].get('path', ''))
            if total_files == 1 else None
        )

        for f_idx, entry in enumerate(file_entries):
            if job_queue_service.is_cancellation_requested(task_id):
                job_queue_service.finalize_cancellation(task_id)
                return

            prog = 10 + int((f_idx / total_files) * 40)
            _update_progress(
                task_id, prog,
                f'جاري استخراج الملف {f_idx + 1} من {total_files}: {entry["original_filename"]}'
            )

            file_path = entry['path']
            orig_name = entry['original_filename']

            if not os.path.exists(file_path):
                logger.warning(f"ملف الرسالة غير موجود: {file_path}")
                continue

            file_start = 10 + int((f_idx / total_files) * 40)
            file_end = 10 + int(((f_idx + 1) / total_files) * 40)
            extraction_started = time.perf_counter()
            if exact_reference_match:
                _update_progress(
                    task_id,
                    file_end,
                    'تم اكتشاف ملف مطابق تماماً لمرجع نشط — تم تجاوز OCR',
                )
                pages = [dict(page) for page in exact_reference_match.get('pages', [])]
            else:
                on_page, on_ocr = _pdf_progress_callback(
                    task_id, file_start, file_end, f'قراءة الملف {f_idx + 1} من {total_files}', f_idx,
                )
                pages = extract_document_pages(
                    file_path,
                    enable_ocr=settings.get('enable_ocr', True),
                    progress_callback=on_page,
                    ocr_mode=mode,
                    on_ocr_start=on_ocr,
                )
            logger.info(
                "توقيت فحص %s: استخراج الملف %s استغرق %.2f ثانية (%s صفحة).",
                task_id,
                f_idx + 1,
                time.perf_counter() - extraction_started,
                len(pages),
            )

            # إضافة معرف الملف الأصلي وترقيم الصفحات تسلسلياً على مستوى الرسالة
            for pg in pages:
                local_p = pg.get('page_number') or 1
                pg['local_page_number'] = local_p
                pg['global_page_number'] = page_offset + local_p
                pg['page_number'] = page_offset + local_p
                pg['source_file'] = orig_name
                pg['file_index'] = f_idx

            part_pages = max(1, max((pg.get('local_page_number') or 1 for pg in pages), default=len(pages))) if pages else 0
            file_page_ranges.append({
                'file_index': f_idx,
                'original_filename': orig_name,
                'path': file_path,
                'file_type': os.path.splitext(orig_name)[1].lower().lstrip('.'),
                'offset': page_offset,
                'page_count': part_pages,
                'start_page': page_offset + 1,
                'end_page': page_offset + part_pages,
            })
            page_offset += part_pages
            all_pages_data.extend(pages)

        if job_queue_service.is_cancellation_requested(task_id):
            job_queue_service.finalize_cancellation(task_id)
            return

        if not all_pages_data:
            _fail_scan(task_id, 'لم يتم العثور على نصوص قابلة للقراءة في ملفات الرسالة.')
            return

        raw_text = '\n\n'.join(p['text'] for p in all_pages_data if p.get('text'))
        if not raw_text.strip():
            _fail_scan(task_id, 'لم يتم العثور على نصوص قابلة للقراءة في ملفات الرسالة.')
            return

        _update_progress(task_id, 55, 'جاري تحليل الرسالة واكتشاف التطابقات...')

        analysis_started = time.perf_counter()
        if enable_ai_research:
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=2) as executor:
                fut_plag = executor.submit(
                    analyze_academic_document,
                    raw_text=raw_text,
                    pages_data=all_pages_data,
                    settings_override=settings,
                    exact_reference_match=exact_reference_match,
                    excluded_doc_ids=reference_ids_for_work(research_id=research_id),
                    event_callback=scan_stream_service.pipeline_callback(task_id),
                )
                fut_ai = executor.submit(
                    run_experimental_analysis,
                    raw_text, all_pages_data, settings, enable_ai_research, task_id,
                )
                report = fut_plag.result()
                report['experimental_ai_analysis'] = fut_ai.result()
        else:
            report = analyze_academic_document(
                raw_text=raw_text,
                pages_data=all_pages_data,
                settings_override=settings,
                exact_reference_match=exact_reference_match,
                excluded_doc_ids=reference_ids_for_work(research_id=research_id),
                event_callback=scan_stream_service.pipeline_callback(task_id),
            )
            report['experimental_ai_analysis'] = None

        logger.info(
            "توقيت فحص %s: التحليل والمطابقة استغرق %.2f ثانية.",
            task_id,
            time.perf_counter() - analysis_started,
        )

        if job_queue_service.is_cancellation_requested(task_id):
            job_queue_service.finalize_cancellation(task_id)
            return

        _update_progress(task_id, 88, 'جاري بناء التقرير النهائي وعزو المصادر...')

        # إثراء بيانات المطابقات بعزو الملف الأصلي
        _enrich_matches_with_file_provenance(report, all_pages_data, file_page_ranges)

        category = categorize_text(raw_text)
        report_id = str(uuid.uuid4())[:8]
        now_str = datetime.datetime.now().strftime('%Y-%m-%d %H:%M')

        # جلب الرقم المرجعي الرسمي للرسالة
        from app.repositories import batch_repo
        from app.repositories.batch_repo import update_research_scan
        r_obj = batch_repo.get_research(research_id)
        ref_no = r_obj.get('reference_number', '') if r_obj else ''

        report['id'] = report_id
        report['title'] = title or 'رسالة جديدة'
        report['author'] = author or 'غير محدد'
        report['date'] = now_str
        report['category'] = category
        report['status'] = 'مفحوص'
        report['research_id'] = research_id
        report['reference_number'] = ref_no
        report['research_reference_number'] = ref_no
        report['file_count'] = len(file_entries)
        report['file_names'] = [e['original_filename'] for e in file_entries]
        report['file_page_ranges'] = file_page_ranges
        report['files'] = file_entries
        report['ocr_mode'] = mode
        report['page_count'] = len(all_pages_data)
        report['total_pages'] = len(all_pages_data)
        report['is_combined_thesis'] = True
        # إدارة الإصدارات وسلسلة النسب (Revision Lineage)
        from app.services import report_integrity_service
        rev_num, prev_rep_id = report_integrity_service.create_report_revision(
            research_id=research_id,
            new_report_id=report_id,
            scan_execution_id=task_id
        )
        report['revision_number'] = rev_num
        report['supersedes_report_id'] = prev_rep_id
        report['scan_execution_id'] = task_id

        report_repo.save_report(
            report_id=report_id,
            title=report['title'],
            overall_pct=report['overall_pct'],
            copied_pct=report['copied_pct'],
            para_pct=report['paraphrase_pct'],
            report_dict=report,
            category=category,
            status='مفحوص',
            author=report['author'],
            file_path=file_path,
            research_id=research_id,
            scan_execution_id=task_id,
            revision_number=rev_num,
            supersedes_report_id=prev_rep_id
        )

        # حفظ لقطة تشغيل ومعايير الفحص الأكاديمي الثابتة (Report Execution Snapshot)
        from app.services import snapshot_service
        snapshot_service.create_report_snapshot(
            report_id=report_id,
            research_id=research_id,
            research_reference_number=ref_no,
            settings_used=settings
        )
        report['snapshot'] = snapshot_service.get_report_snapshot(report_id)

        # تحديث Research بمعرف التقرير
        update_research_scan(research_id, task_id, report_id)

        report_repo.update_scan_job(
            job_id=task_id,
            status='completed',
            progress=100,
            stage='اكتمل تحليل الرسالة بنجاح!',
            result_dict=report
        )
        job_queue_service.complete_job(task_id, result=report, report_id=report_id)
        if task_id in _ACTIVE_SCANS:
            _ACTIVE_SCANS[task_id].update({
                'stage': 'اكتمل تحليل الرسالة بنجاح!',
                'progress': 100,
                'status': 'completed',
                'result': report,
            })
        logger.info(
            "توقيت فحص %s: إجمالي خط المعالجة %.2f ثانية.",
            task_id,
            time.perf_counter() - pipeline_started,
        )

    except scan_stream_service.ScanCancelled:
        if job_queue_service.is_cancellation_requested(task_id):
            job_queue_service.finalize_cancellation(task_id)
    except Exception as e:
        logger.error(f"خطأ أثناء فحص الرسالة {task_id}: {e}", exc_info=True)
        _fail_scan(task_id, f"حدث خطأ أثناء تحليل الرسالة: {str(e)}")


def _enrich_matches_with_file_provenance(report: dict, all_pages_data: list[dict], file_page_ranges: list[dict]):
    """
    إثراء المطابقات في التقرير بمعلومات عزو المصدر:
    اسم الملف الأصلي + رقم الصفحة الحقيقي والترقيم العام.
    """
    page_map = {}
    for pg in all_pages_data:
        g_num = pg.get('page_number')
        page_map[g_num] = {
            'source_file': pg.get('source_file', ''),
            'file_index': pg.get('file_index', 0),
            'local_page_number': pg.get('local_page_number', g_num),
            'global_page_number': g_num
        }

    for key in ('matches', 'segments'):
        for match in report.get(key, []):
            p_num = match.get('page_number') or match.get('submitted_page')
            if p_num in page_map:
                info = page_map[p_num]
                match['source_file'] = info['source_file']
                match['file_index'] = info['file_index']
                match['local_page_number'] = info['local_page_number']
                match['thesis_page_number'] = info['global_page_number']


# ─── فحص دفعة أبحاث مستقلة (Batch Scan) ─────────────────────────────────────

def start_batch_scan(
    batch_id: str,
    batch_items: list[dict],
    requested_by: str = '',
    ocr_mode: str = OCR_MODE_ACCURATE,
    enable_ai_research: bool = False,
):
    """
    جدولة فحص دفعة أبحاث مستقلة في الخلفية.
    batch_items: [{'research_id': int, 'file_path': str, 'title': str, 'author': str, 'file_name': str}, ...]
    يُشغَّل بحد أقصى MAX_CONCURRENT_SCANS متزامن.
    فشل عنصر واحد لا يوقف البقية.
    """
    from app.repositories import batch_repo
    mode = normalize_ocr_mode(ocr_mode)

    def run_batch():
        batch_repo.start_batch(batch_id)
        futures = {}

        with ThreadPoolExecutor(max_workers=config.MAX_CONCURRENT_SCANS) as batch_executor:
            for item in batch_items:
                future = batch_executor.submit(
                    _execute_batch_item,
                    batch_id,
                    item['research_id'],
                    item.get('file_path', ''),
                    item['title'],
                    item['author'],
                    item.get('file_name', ''),
                    item.get('raw_text', ''),
                    requested_by,
                    mode,
                    enable_ai_research,
                )
                futures[future] = item['research_id']

            for future in as_completed(futures):
                research_id = futures[future]
                try:
                    future.result()
                except Exception as e:
                    logger.error(f"فشل عنصر batch research_id={research_id}: {e}", exc_info=True)
                    batch_repo.update_batch_item(
                        batch_id=batch_id,
                        research_id=research_id,
                        status='error',
                        progress=0,
                        error_message=str(e)
                    )

    _EXECUTOR.submit(run_batch)


def _execute_batch_item(
    batch_id: str,
    research_id: int,
    file_path: str,
    title: str,
    author: str,
    file_name: str,
    raw_text: str,
    requested_by: str = '',
    ocr_mode: str = OCR_MODE_ACCURATE,
    enable_ai_research: bool = False,
):
    """تنفيذ فحص عنصر واحد داخل الدفعة."""
    from app.repositories import batch_repo

    mode = normalize_ocr_mode(ocr_mode)
    task_id = str(uuid.uuid4())[:10]

    try:
        batch_repo.update_batch_item(
            batch_id=batch_id,
            research_id=research_id,
            status='running',
            progress=10,
            scan_job_id=task_id
        )

        _ACTIVE_SCANS[task_id] = {
            'task_id': task_id,
            'status': 'running',
            'progress': 10,
            'stage': 'جارٍ بدء الفحص...',
            'file_name': file_name or title,
            'file_path': file_path,
            'ocr_mode': mode,
            'result': None,
            'error': None
        }

        report_repo.create_scan_job(
            job_id=task_id,
            filename=file_name or title or 'نص مدخل',
            title=title,
            author=author
        )

        queued_id, queue_error = job_queue_service.enqueue_job(
            job_type=JobType.BATCH_SCAN,
            payload={'batch_id': batch_id, 'research_id': research_id, 'file_path': file_path, 'title': title, 'author': author, 'ocr_mode': mode, 'enable_ai_research': enable_ai_research},
            requested_by=requested_by,
            batch_id=batch_id,
            research_id=research_id,
            max_attempts=1,
            custom_job_id=task_id,
            scan_execution_id=task_id
        )

        if queue_error:
            _ACTIVE_SCANS.pop(task_id, None)
            raise RuntimeError(str(queue_error))

        # اربط مهمة الفحص بسجل البحث الذي أنشأه مسار الدفعة قبل بدء خط
        # الأنابيب. بدون هذا الربط لم يكن الخط يجد السجل، فكان ينشئ Research
        # ثانياً لنفس الملف ويترك التقرير من دون research_id صحيح.
        batch_repo.update_research_scan(research_id, task_id)

        # تنفيذ الفحص الفعلي مع Semaphore
        pipeline_args = (task_id, file_path, title, author, raw_text, file_name, mode, enable_ai_research)
        _execute_scan_pipeline(*pipeline_args, research_id=research_id)

        # جلب النتيجة وتحديث الدفعة
        result = get_scan_status(task_id)
        status = result.get('status', 'error')
        report = result.get('result')
        similarity_pct = report.get('overall_pct') if report else None
        report_id = report.get('id') if report else None

        batch_repo.update_batch_item(
            batch_id=batch_id,
            research_id=research_id,
            status='completed' if status == 'completed' else 'error',
            progress=100,
            report_id=report_id,
            error_message=result.get('error') or '',
            similarity_pct=similarity_pct
        )

        # تحديث Research بمعرف التقرير
        if report_id:
            batch_repo.update_research_scan(research_id, task_id, report_id)
        elif status in ('cancelled', 'interrupted'):
            batch_repo.update_research_scan_status(research_id, status)

    except Exception as e:
        logger.error(f"خطأ في _execute_batch_item research_id={research_id}: {e}", exc_info=True)
        from app.repositories import batch_repo as br
        br.update_batch_item(
            batch_id=batch_id,
            research_id=research_id,
            status='error',
            progress=0,
            error_message=f"خطأ داخلي: {str(e)}"
        )


# ─── خط الأنابيب الأصلي (بدون تغيير جوهري) ──────────────────────────────────

@_bounded_scan_execution
def _execute_scan_pipeline(
    task_id: str,
    file_path: str,
    title: str,
    author: str,
    raw_text: str,
    file_name: str,
    ocr_mode: str = OCR_MODE_ACCURATE,
    enable_ai_research: bool = False,
    research_id: Optional[int] = None,
):
    """تنفيذ خط أنابيب الفحص الأكاديمي الشامل في مسار الخلفية."""
    try:
        from app.repositories import batch_repo
        if research_id:
            batch_repo.update_research_scan_status(research_id, 'processing')
        pipeline_started = time.perf_counter()
        mode = normalize_ocr_mode(ocr_mode)
        if job_queue_service.is_cancellation_requested(task_id):
            job_queue_service.finalize_cancellation(task_id)
            if research_id:
                batch_repo.update_research_scan_status(research_id, 'cancelled')
            return

        # المرحلة 1: استخراج الصفحات والنصوص
        _update_progress(task_id, 20, 'جاري استخراج وقراءة النصوص والصفحات من المستند...')
        pages_data = []
        exact_reference_match = _find_exact_reference_match(file_path)

        if file_path and os.path.exists(file_path):
            extraction_started = time.perf_counter()
            settings = get_current_settings()
            if exact_reference_match:
                _update_progress(
                    task_id,
                    44,
                    'تم اكتشاف ملف مطابق تماماً لمرجع نشط — تم تجاوز OCR',
                )
                pages_data = [dict(page) for page in exact_reference_match.get('pages', [])]
            else:
                on_page, on_ocr = _pdf_progress_callback(task_id, 20, 44)
                pages_data = extract_document_pages(
                    file_path,
                    enable_ocr=settings.get('enable_ocr', True),
                    progress_callback=on_page,
                    ocr_mode=mode,
                    on_ocr_start=on_ocr,
                )
            logger.info(
                "توقيت فحص %s: استخراج المستند استغرق %.2f ثانية (%s صفحة).",
                task_id,
                time.perf_counter() - extraction_started,
                len(pages_data),
            )
            if not raw_text:
                raw_text = '\n\n'.join(p['text'] for p in pages_data if p['text'])

        if job_queue_service.is_cancellation_requested(task_id):
            job_queue_service.finalize_cancellation(task_id)
            return

        if not raw_text.strip():
            _fail_scan(task_id, 'لم يتم العثور على نصوص قابلة للقراءة في هذا الملف.')
            return

        # المرحلة 2: كشف التلاعب وتحليل الاستشهاد
        _update_progress(task_id, 45, 'جاري فحص المسافات المخفية وعلامات التنصيص والتوثيق...')

        if job_queue_service.is_cancellation_requested(task_id):
            job_queue_service.finalize_cancellation(task_id)
            return

        # المرحلة 3: المطابقة متعددة المراحل واسترجاع المرشحين
        _update_progress(task_id, 70, 'جاري مطابقة المتواليات واسترجاع المرشحين من المراجع...')
        settings = get_current_settings()
        analysis_started = time.perf_counter()
        if enable_ai_research:
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=2) as executor:
                fut_plag = executor.submit(
                    analyze_academic_document,
                    raw_text=raw_text,
                    pages_data=pages_data if pages_data else None,
                    settings_override=settings,
                    exact_reference_match=exact_reference_match,
                    excluded_doc_ids=reference_ids_for_scan(task_id),
                    event_callback=scan_stream_service.pipeline_callback(task_id),
                )
                fut_ai = executor.submit(
                    run_experimental_analysis,
                    raw_text, pages_data, settings, enable_ai_research, task_id,
                )
                report = fut_plag.result()
                report['experimental_ai_analysis'] = fut_ai.result()
        else:
            report = analyze_academic_document(
                raw_text=raw_text,
                pages_data=pages_data if pages_data else None,
                settings_override=settings,
                exact_reference_match=exact_reference_match,
                excluded_doc_ids=reference_ids_for_scan(task_id),
                event_callback=scan_stream_service.pipeline_callback(task_id),
            )
            report['experimental_ai_analysis'] = None

        logger.info(
            "توقيت فحص %s: التحليل والمطابقة استغرق %.2f ثانية.",
            task_id,
            time.perf_counter() - analysis_started,
        )

        if job_queue_service.is_cancellation_requested(task_id):
            job_queue_service.finalize_cancellation(task_id)
            return

        # المرحلة 4: تصنيف التخصص واللمسات النهائية
        _update_progress(task_id, 90, 'جاري حساب أرقام الصفحات المصدرية والصفحات المسموحة...')
        category = categorize_text(raw_text)

        report_id = str(uuid.uuid4())[:8]
        now_str = datetime.datetime.now().strftime('%Y-%m-%d %H:%M')

        report['id'] = report_id
        report['title'] = title if title else (file_name if file_name else 'بحث جديد')
        report['author'] = author if author else 'غير محدد'
        report['date'] = now_str
        report['category'] = category
        report['file_path'] = file_path
        report['status'] = 'مفحوص'
        report['ocr_mode'] = mode

        # ربط أو إنشاء سجل Research للبحث وتعيين الرقم المرجعي
        from app.repositories import batch_repo
        from app.models.research_schema import Research
        from app.repositories.base_repo import get_session

        research_ref_no = ''
        r_target_id = None
        with get_session() as session:
            existing_res = session.query(Research).filter(
                (Research.scan_job_id == task_id) | (Research.report_id == report_id)
            ).first()
            if existing_res:
                existing_res.report_id = report_id
                existing_res.scan_status = 'completed'
                research_ref_no = existing_res.reference_number or ''
                r_target_id = existing_res.id
                if existing_res.department:
                    report['department'] = existing_res.department
                if existing_res.publication_year:
                    report['publication_year'] = existing_res.publication_year
            else:
                r_id = batch_repo.create_research(
                    title=report['title'],
                    author=report['author'],
                    created_by=''
                )
                r_target_id = r_id
                batch_repo.update_research_scan(r_id, task_id, report_id)
                if file_path and os.path.exists(file_path):
                    from app.services.integrity_service import compute_stream_sha256
                    f_hash, f_size = compute_stream_sha256(file_path)
                    ext_clean = os.path.splitext(file_name or file_path)[1].lower().lstrip('.')
                    batch_repo.add_research_file(
                        research_id=r_id,
                        original_filename=file_name or os.path.basename(file_path),
                        stored_filename=os.path.basename(file_path),
                        file_path=file_path,
                        file_type=ext_clean,
                        file_size_bytes=f_size,
                        file_order=0,
                        file_hash=f_hash
                    )
                r_obj = batch_repo.get_research(r_id)
                research_ref_no = r_obj.get('reference_number', '') if r_obj else ''

        report['reference_number'] = research_ref_no
        report['research_reference_number'] = research_ref_no

        rev_num, prev_rep_id = 1, None
        if r_target_id:
            from app.services import report_integrity_service
            rev_num, prev_rep_id = report_integrity_service.create_report_revision(
                research_id=r_target_id,
                new_report_id=report_id,
                scan_execution_id=task_id
            )
        report['revision_number'] = rev_num
        report['supersedes_report_id'] = prev_rep_id
        report['scan_execution_id'] = task_id

        # حفظ التقرير في قاعدة البيانات
        report_repo.save_report(
            report_id=report_id,
            title=report['title'],
            overall_pct=report['overall_pct'],
            copied_pct=report['copied_pct'],
            para_pct=report['paraphrase_pct'],
            report_dict=report,
            category=category,
            status='مفحوص',
            author=report['author'],
            file_path=file_path,
            research_id=r_target_id,
            scan_execution_id=task_id,
            revision_number=rev_num,
            supersedes_report_id=prev_rep_id
        )

        # حفظ لقطة تشغيل ومعايير الفحص الأكاديمي الثابتة (Report Execution Snapshot)
        from app.services import snapshot_service
        snapshot_service.create_report_snapshot(
            report_id=report_id,
            research_id=r_target_id,
            research_reference_number=research_ref_no,
            settings_used=settings
        )
        report['snapshot'] = snapshot_service.get_report_snapshot(report_id)

        # اكتمال المهمة
        report_repo.update_scan_job(
            job_id=task_id,
            status='completed',
            progress=100,
            stage='اكتمل التحليل بنجاح!',
            result_dict=report
        )
        job_queue_service.complete_job(task_id, result=report, report_id=report_id)
        if task_id in _ACTIVE_SCANS:
            _ACTIVE_SCANS[task_id].update({
                'stage': 'اكتمل التحليل بنجاح!',
                'progress': 100,
                'status': 'completed',
                'result': report,
            })
        logger.info(
            "توقيت فحص %s: إجمالي خط المعالجة %.2f ثانية.",
            task_id,
            time.perf_counter() - pipeline_started,
        )

    except scan_stream_service.ScanCancelled:
        if job_queue_service.is_cancellation_requested(task_id):
            job_queue_service.finalize_cancellation(task_id)
    except Exception as e:
        logger.error(f"خطأ أثناء فحص المهمة {task_id}: {e}", exc_info=True)
        _fail_scan(task_id, f"حدث خطأ أثناء المعالجة: {str(e)}")


def _update_progress(task_id: str, progress: int, stage: str, *, stream: bool = True):
    if stream:
        scan_stream_service.write_event(task_id, {
            'type': 'progress', 'stage': 'processing',
            'stage_label': stage, 'completed': None, 'total': None, 'percentage': None,
        })
    if task_id in _ACTIVE_SCANS:
        _ACTIVE_SCANS[task_id]['progress'] = progress
        _ACTIVE_SCANS[task_id]['stage'] = stage
    report_repo.update_scan_job(job_id=task_id, status='running', progress=progress, stage=stage)
    job_queue_service.update_job_progress(task_id, progress=progress, stage=stage)


def _fail_scan(task_id: str, error_msg: str, error_code: str = ErrorCode.SCAN_FAILED):
    if task_id in _ACTIVE_SCANS:
        _ACTIVE_SCANS[task_id]['status'] = 'error'
        _ACTIVE_SCANS[task_id]['error'] = error_msg
    report_repo.update_scan_job(job_id=task_id, status='error', progress=0, stage='حدث خطأ', error=error_msg)
    job_queue_service.fail_job(task_id, error_code=error_code, error_message=error_msg)
    try:
        from app.repositories import base_repo, batch_repo
        from app.models.research_schema import Research
        with base_repo.get_session() as session:
            res = session.query(Research).filter(Research.scan_job_id == task_id).first()
            if res and res.scan_status != 'completed':
                res.scan_status = 'failed'
                session.commit()
    except Exception as e:
        logger.debug(f"Could not update research failure status: {e}")
