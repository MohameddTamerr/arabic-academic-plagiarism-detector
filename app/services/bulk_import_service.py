# -*- coding: utf-8 -*-
"""
خدمة الاستيراد الدفعي للمكتبة المرجعية للأبحاث (Bulk Research Reference Import Service):
- استيراد حزم الأبحاث والرسائل التاريخية بصيغ PDF و DOCX وأرشيفات ZIP بأمان تام.
- تحصين صارم ضد ثغرات مسارات الأرشيف (Zip Slip / Path Traversal Protection).
- كشف التكرار التام عبر بصمات SHA-256 الثنائية وتخطي المكرر دون إيقاف الدفعة.
- استخراج الصفحات والنصوص وتقطيعها إلى فقرات وحفظ أرقام الصفحات المصدرية بدقة.
- فهرسة المقاطع في محرك SQLite FTS5 BM25 القرصي واحتساب متجهات التضمين الدائم وحفظها.
- آلة حالات محكمة لكل ملف: PENDING -> EXTRACTING -> INDEXING -> READY (أو FAILED).
- بث التقدم اللحظي الدقيق عبر شبكة SSE وإتاحة إعادة محاولة الملفات المتعثرة.
"""

from __future__ import annotations

import os
import sys
import time
import uuid
import zipfile
import shutil
import hashlib
import logging
import threading
from pathlib import Path
from typing import Optional, List, Dict, Any, Tuple
from datetime import datetime

from sqlalchemy import text

import config
from app.repositories import base_repo
from app.services import (
    corpus_governance_service,
    embedding_store_service,
    audit_service,
    scan_stream_service,
)
from app.models.schema import Document, DocumentPage, DocumentSegment, BulkImportBatch, BulkImportItem
from plagiarism_detector.extraction.page_extractor import extract_document_pages
from plagiarism_detector.preprocessing.normalizer import normalize_light, normalize_aggressive
from plagiarism_detector.preprocessing.segmenter import segment_pages
from plagiarism_detector.core.categorizer import categorize_text

logger = logging.getLogger(__name__)

# صيغ الملفات المقبولة للاستيراد المرجعي
ALLOWED_EXTENSIONS = {'.pdf', '.docx', '.txt'}


def is_safe_zip_path(target_dir: Path, member_name: str) -> bool:
    """التحقق من خلو مسار الملف داخل أرشيف ZIP من محاولات الاختراق والهروب (Zip Slip)."""
    # تنقية المسار من الشرطات المائلة والرموز غير الآمنة
    clean_name = member_name.replace('\\', '/')
    if clean_name.startswith('/') or '..' in clean_name.split('/'):
        return False
    # منع أسماء أجهزة نظام ويندوز المحجوزة
    base = os.path.basename(clean_name).split('.')[0].upper()
    if base in {'CON', 'PRN', 'AUX', 'NUL', 'COM1', 'COM2', 'COM3', 'LPT1', 'LPT2'}:
        return False
    # التحقق من أن المسار المستخرج يقع داخل المجلد المستهدف تماماً
    destination = (target_dir / clean_name).resolve()
    return str(destination).startswith(str(target_dir.resolve()))


def compute_file_sha256(file_path: Path) -> Tuple[str, int]:
    """حساب بصمة SHA-256 وحجم الملف بالتدفق المقسم."""
    hasher = hashlib.sha256()
    size = 0
    with open(file_path, 'rb') as f:
        while chunk := f.read(65536):
            hasher.update(chunk)
            size += len(chunk)
    return hasher.hexdigest(), size


def create_import_batch(title: str, created_by: str = 'admin') -> str:
    """إنشاء سجل دفعة استيراد جديدة وإرجاع معرفها الفريد."""
    batch_id = f"bib-{uuid.uuid4().hex[:12]}"
    with base_repo.engine.connect() as conn:
        conn.execute(
            text("""
                INSERT INTO bulk_import_batches
                (id, title, created_by, status, total_files, imported_count, duplicate_count, skipped_count, failed_count, progress_pct, created_at)
                VALUES (:id, :title, :created_by, 'pending', 0, 0, 0, 0, 0, 0.0, CURRENT_TIMESTAMP)
            """),
            {'id': batch_id, 'title': title.strip() or 'دفعة استيراد مراجع', 'created_by': created_by}
        )
        try:
            conn.execute(
                text("""
                    INSERT INTO jobs (id, job_type, status, priority, queued_at, started_at, requested_by, progress, stage, created_at)
                    VALUES (:id, 'bulk_import', 'running', 1, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, :created_by, 0, 'starting', CURRENT_TIMESTAMP)
                """),
                {'id': batch_id, 'created_by': created_by}
            )
        except Exception as e:
            logger.debug("تنبيه تسجيل وظيفة الاستيراد: %s", e)
        conn.commit()
    return batch_id


def get_batch_status(batch_id: str, *, include_items: bool = True) -> Optional[Dict[str, Any]]:
    """استرجاع الحالة الحالية للدفعة وإحصائياتها وقائمة عناصرها."""
    with base_repo.engine.connect() as conn:
        batch_row = conn.execute(
            text("SELECT id, title, created_by, status, total_files, imported_count, duplicate_count, skipped_count, failed_count, current_file, current_stage, progress_pct, error_message, created_at, completed_at FROM bulk_import_batches WHERE id = :id"),
            {'id': batch_id}
        ).fetchone()

        if not batch_row:
            return None

        items_rows = conn.execute(
            text("SELECT id, original_filename, file_size_bytes, status, document_id, error_message, created_at FROM bulk_import_items WHERE batch_id = :id ORDER BY id ASC"),
            {'id': batch_id}
        ).fetchall() if include_items else ()

        items = []
        for ir in items_rows:
            items.append({
                'id': ir[0],
                'original_filename': ir[1],
                'file_size_bytes': ir[2],
                'status': ir[3],
                'document_id': ir[4],
                'error_message': ir[5] or '',
                'created_at': str(ir[6]) if ir[6] else ''
            })

        return {
            'batch_id': batch_row[0],
            'title': batch_row[1],
            'created_by': batch_row[2],
            'status': batch_row[3],
            'total_files': batch_row[4],
            'imported_count': batch_row[5],
            'duplicate_count': batch_row[6],
            'skipped_count': batch_row[7],
            'failed_count': batch_row[8],
            'current_file': batch_row[9],
            'current_stage': batch_row[10],
            'progress_pct': batch_row[11],
            'error_message': batch_row[12] or '',
            'created_at': str(batch_row[13]) if batch_row[13] else '',
            'completed_at': str(batch_row[14]) if batch_row[14] else '',
            'items': items
        }


def process_single_reference_document(
    file_path: Path,
    original_filename: str,
    batch_id: str,
    item_id: int,
    added_by: str = 'admin',
    department_id: Optional[str] = None
) -> Dict[str, Any]:
    """
    تنفيذ خط الأنابيب المتكامل لاستيراد مرجع واحد وفهرسته وتضمينه:
    1. التحقق من البصمة ومنع التكرار التام.
    2. استخراج الصفحات والنصوص.
    3. تقطيع النص وحفظ الصفحات والمقاطع.
    4. الفهرسة المعجمية في SQLite FTS5.
    5. احتساب متجهات التضمين وحفظها في passage_embeddings.
    6. تحديث حالة المرجع إلى READY.
    """
    f_hash, f_size = compute_file_sha256(file_path)

    # 1. فحص التكرار التام ضد المراجع النشطة
    with base_repo.engine.connect() as conn:
        existing = conn.execute(
            text("SELECT id, reference_id, title FROM documents WHERE file_hash = :hash AND current_status = 'active'"),
            {'hash': f_hash}
        ).fetchone()

        if existing:
            conn.execute(
                text("UPDATE bulk_import_items SET status = 'duplicate', document_id = :did, error_message = :msg WHERE id = :item_id"),
                {'did': existing[0], 'msg': f"الملف مطابق لمرجع موجود: «{existing[2]}» ({existing[1]})", 'item_id': item_id}
            )
            conn.commit()
            return {'status': 'duplicate', 'existing_id': existing[0], 'title': existing[2]}

    # 2. استخراج الصفحات والنصوص (حالة EXTRACTING)
    with base_repo.engine.connect() as conn:
        conn.execute(
            text("UPDATE bulk_import_items SET status = 'extracting' WHERE id = :item_id"),
            {'item_id': item_id}
        )
        conn.commit()

    pages = extract_document_pages(str(file_path), enable_ocr=config.DEFAULT_SETTINGS.get('enable_ocr', True))
    if not pages:
        raise ValueError("لم يتم العثور على صفحات أو نصوص قابلة للاستخراج من هذا الملف.")

    raw_text = '\n\n'.join(p.get('text', '') for p in pages if p.get('text', ''))
    if not raw_text.strip():
        raise ValueError("الملف لا يحتوي على نصوص صالحة بعد القراءة.")

    # 3. التقطيع إلى فقرات وحفظ الصفحات والمقاطع (حالة INDEXING)
    with base_repo.engine.connect() as conn:
        conn.execute(
            text("UPDATE bulk_import_items SET status = 'indexing' WHERE id = :item_id"),
            {'item_id': item_id}
        )
        conn.commit()

    segments = segment_pages(pages, min_words=config.DEFAULT_SETTINGS.get('min_sentence_words', 4))
    if not segments:
        raise ValueError("لم يتولد أي مقاطع مؤهلة للتحليل بعد التقسيم.")

    # استنتاج العنوان والتخصص
    base_title = os.path.splitext(original_filename)[0].replace('_', ' ').strip()
    category = categorize_text(raw_text) or 'عام'
    ref_uuid = f"ref-{uuid.uuid4().hex[:12]}"

    # حفظ الملف بشكل دائم في مجلد التخزين
    permanent_dir = config.STORAGE_ROOT / "Documents" / f_hash[:2] / f_hash[2:4]
    permanent_dir.mkdir(parents=True, exist_ok=True)
    permanent_path = permanent_dir / f"{f_hash[:16]}_{original_filename}"
    if not permanent_path.exists():
        shutil.copy2(str(file_path), str(permanent_path))

    doc_id = None
    created_segments = []

    # 4. إدراج الوثيقة والصفحات والمقاطع في قاعدة البيانات ذرياً
    with base_repo.engine.connect() as conn:
        # إدراج Document بحالة pending أثناء المعالجة
        ins_doc = conn.execute(
            text("""
                INSERT INTO documents
                (reference_id, title, author, year, document_type, source_category, category, file_path, original_filename, size_bytes, file_hash, current_status, added_by, indexing_status, import_batch_id, imported_at, department_id, created_at)
                VALUES (:ref_id, :title, '', '', 'paper', 'academic', :cat, :fpath, :orig_name, :size, :fhash, 'active', :added_by, 'indexing', :batch_id, CURRENT_TIMESTAMP, :dept, CURRENT_TIMESTAMP)
            """),
            {
                'ref_id': ref_uuid, 'title': base_title, 'cat': category, 'fpath': str(permanent_path),
                'orig_name': original_filename, 'size': f_size, 'fhash': f_hash, 'added_by': added_by,
                'batch_id': batch_id, 'dept': department_id
            }
        )
        doc_id = ins_doc.lastrowid

        # إدراج الصفحات
        for p in pages:
            conn.execute(
                text("""
                    INSERT INTO document_pages (document_id, page_number, raw_text, normalized_text)
                    VALUES (:did, :pnum, :raw_t, :norm_t)
                """),
                {
                    'did': doc_id, 'pnum': p.get('page_number'),
                    'raw_t': p.get('text', ''),
                    'norm_t': normalize_light(p.get('text', ''))
                }
            )

        # إدراج المقاطع
        for s in segments:
            raw_s = getattr(s, 'raw_text', '') if not isinstance(s, dict) else s.get('raw_text', '')
            norm_s = getattr(s, 'normalized_light', '') if not isinstance(s, dict) else s.get('normalized_light', '')
            p_num = getattr(s, 'page_number', None) if not isinstance(s, dict) else s.get('page_number')
            s_num = getattr(s, 'segment_number', 1) if not isinstance(s, dict) else s.get('segment_number', 1)
            w_cnt = getattr(s, 'word_count', 0) if not isinstance(s, dict) else s.get('word_count', 0)

            ins_seg = conn.execute(
                text("""
                    INSERT INTO document_segments (document_id, page_number, segment_number, raw_text, normalized_text, word_count)
                    VALUES (:did, :pnum, :snum, :raw_t, :norm_t, :wcnt)
                """),
                {
                    'did': doc_id, 'pnum': p_num, 'snum': s_num,
                    'raw_t': raw_s, 'norm_t': norm_s or normalize_light(raw_s), 'wcnt': w_cnt
                }
            )
            created_segments.append({
                'id': ins_seg.lastrowid,
                'document_id': doc_id,
                'page_number': p_num,
                'segment_number': s_num,
                'raw_text': raw_s,
                'normalized_text': norm_s or normalize_light(raw_s),
            })

        # 5. إدراج المقاطع في جدول الفهرس القرصي SQLite FTS5
        for cs in created_segments:
            conn.execute(
                text("""
                    INSERT INTO document_segments_fts
                    (segment_id, document_id, page_number, segment_number, raw_text, normalized_text)
                    VALUES (:sid, :did, :pnum, :snum, :raw_t, :norm_t)
                """),
                {
                    'sid': cs['id'], 'did': doc_id, 'pnum': cs['page_number'],
                    'snum': cs['segment_number'], 'raw_t': cs['raw_text'], 'norm_t': cs['normalized_text']
                }
            )

        conn.commit()

    # 6. احتساب وحفظ التضمينات الدلالية الدائمة للمقاطع الجديدة
    try:
        embedding_store_service.get_or_compute_embeddings_for_segments(created_segments)
    except Exception as emb_exc:
        logger.warning("تنبيه احتساب التضمين للمرجع %d: %s", doc_id, emb_exc)

    # 7. اعتماد الوثيقة نهائياً بحالة READY وتحديث الإحصائيات
    with base_repo.engine.connect() as conn:
        conn.execute(
            text("""
                UPDATE documents SET
                    indexing_status = 'ready',
                    passage_count = :cnt,
                    embedding_count = (SELECT COUNT(*) FROM passage_embeddings WHERE document_id = :did),
                    indexed_at = CURRENT_TIMESTAMP
                WHERE id = :did
            """),
            {'cnt': len(created_segments), 'did': doc_id}
        )
        conn.execute(
            text("UPDATE bulk_import_items SET status = 'ready', document_id = :did WHERE id = :item_id"),
            {'did': doc_id, 'item_id': item_id}
        )
        conn.commit()

    # تحديث وتوثيق إصدار قاعدة المراجع
    try:
        corpus_governance_service.allocate_corpus_version(
            change_type="bulk_add",
            reference_id=ref_uuid,
            actor=added_by,
            reason=f"استيراد مرجع جديد ضمن الدفعة {batch_id}: {base_title}"
        )
    except Exception as c_exc:
        logger.debug("تحديث إصدار الكوربس: %s", c_exc)

    return {'status': 'ready', 'document_id': doc_id, 'title': base_title, 'segments': len(created_segments)}


def process_bulk_import_batch_async(
    batch_id: str,
    source_paths: List[Path],
    added_by: str = 'admin',
    department_id: Optional[str] = None
) -> None:
    """
    تشغيل خط أنابيب الاستيراد الدفعي في مسار خلفي مستقل (Background Thread):
    - معالجة كل ملف على حدة دون استهلاك الذاكرة.
    - بث التقدم لحظياً عبر SSE.
    - حصر الملفات الناجحة والمكررة والمتعثرة.
    """
    def _worker():
        total = len(source_paths)
        imported = 0
        duplicate = 0
        skipped = 0
        failed = 0

        # تحديث حالة الدفعة إلى running
        with base_repo.engine.connect() as conn:
            conn.execute(
                text("UPDATE bulk_import_batches SET status = 'running', total_files = :total WHERE id = :id"),
                {'total': total, 'id': batch_id}
            )
            conn.commit()

        # إدراج عناصر الدفعة في bulk_import_items
        item_ids: Dict[str, int] = {}
        with base_repo.engine.connect() as conn:
            for p in source_paths:
                f_name = p.name
                f_size = p.stat().st_size if p.exists() else 0
                ins = conn.execute(
                    text("""
                        INSERT INTO bulk_import_items (batch_id, original_filename, file_path, file_size_bytes, status, created_at)
                        VALUES (:bid, :fname, :fpath, :fsize, 'pending', CURRENT_TIMESTAMP)
                    """),
                    {'bid': batch_id, 'fname': f_name, 'fpath': str(p), 'fsize': f_size}
                )
                item_ids[str(p)] = ins.lastrowid
            conn.commit()

        # بث بدء الدفعة
        _emit_batch_progress(batch_id, 0, total, imported, duplicate, skipped, failed, "بدء استيراد ملفات الدفعة...")

        for idx, file_path in enumerate(source_paths):
            f_name = file_path.name
            item_id = item_ids.get(str(file_path), 0)

            _emit_batch_progress(
                batch_id, idx, total, imported, duplicate, skipped, failed,
                f"جاري معالجة الملف {idx + 1} من {total}: {f_name}", current_file=f_name
            )

            try:
                # التحقق من نوع الملف
                ext = file_path.suffix.lower()
                if ext not in ALLOWED_EXTENSIONS:
                    skipped += 1
                    with base_repo.engine.connect() as conn:
                        conn.execute(
                            text("UPDATE bulk_import_items SET status = 'skipped', error_message = 'نوع الملف غير مدعوم' WHERE id = :item_id"),
                            {'item_id': item_id}
                        )
                        conn.commit()
                    continue

                res = process_single_reference_document(
                    file_path=file_path,
                    original_filename=f_name,
                    batch_id=batch_id,
                    item_id=item_id,
                    added_by=added_by,
                    department_id=department_id
                )

                if res.get('status') == 'ready':
                    imported += 1
                elif res.get('status') == 'duplicate':
                    duplicate += 1
                else:
                    skipped += 1

            except Exception as e:
                logger.error("فشل استيراد الملف %s في الدفعة %s: %s", f_name, batch_id, e, exc_info=True)
                failed += 1
                with base_repo.engine.connect() as conn:
                    conn.execute(
                        text("UPDATE bulk_import_items SET status = 'failed', error_message = :err WHERE id = :item_id"),
                        {'err': str(e)[:500], 'item_id': item_id}
                    )
                    conn.commit()

            # تحديث عدادات الدفعة في قاعدة البيانات
            pct = round(((idx + 1) / total) * 100.0, 1)
            with base_repo.engine.connect() as conn:
                conn.execute(
                    text("""
                        UPDATE bulk_import_batches SET
                            imported_count = :imp, duplicate_count = :dup, skipped_count = :skp,
                            failed_count = :fail, progress_pct = :pct, current_file = :cfile
                        WHERE id = :bid
                    """),
                    {'imp': imported, 'dup': duplicate, 'skp': skipped, 'fail': failed, 'pct': pct, 'cfile': f_name, 'bid': batch_id}
                )
                conn.commit()

        # اكتمال الدفعة وتحديث الفهرس
        embedding_store_service.invalidate_active_corpus_cache()
        with base_repo.engine.connect() as conn:
            conn.execute(
                text("""
                    UPDATE bulk_import_batches SET
                        status = 'completed', progress_pct = 100.0, current_file = '',
                        imported_count = :imported, duplicate_count = :duplicate,
                        skipped_count = :skipped, failed_count = :failed,
                        current_stage = 'اكتملت الدفعة بنجاح', completed_at = CURRENT_TIMESTAMP
                    WHERE id = :bid
                """),
                {'bid': batch_id, 'imported': imported, 'duplicate': duplicate, 'skipped': skipped, 'failed': failed}
            )
            conn.commit()

        _emit_batch_progress(
            batch_id, total, total, imported, duplicate, skipped, failed,
            f"اكتمل الاستيراد: {imported} جديد، {duplicate} مكرر، {failed} متعثر.", completed=True
        )

        audit_service.record_event(
            action="corpus.bulk_import_completed",
            category="reference",
            object_type="bulk_import_batch",
            object_id=batch_id,
            success=True,
            metadata={
                'total': total, 'imported': imported, 'duplicate': duplicate,
                'failed': failed, 'skipped': skipped, 'added_by': added_by
            }
        )

    t = threading.Thread(target=_worker, daemon=True, name=f"bulk-import-{batch_id}")
    t.start()


def retry_failed_batch_items_async(batch_id: str, added_by: str = 'admin') -> bool:
    """إعادة محاولة معالجة الملفات المتعثرة داخل دفعة محددة."""
    with base_repo.engine.connect() as conn:
        failed_items = conn.execute(
            text("SELECT id, original_filename, file_path FROM bulk_import_items WHERE batch_id = :bid AND status = 'failed'"),
            {'bid': batch_id}
        ).fetchall()

    if not failed_items:
        return False

    def _retry_worker():
        for r in failed_items:
            item_id, orig_name, f_path = r
            p = Path(f_path)
            if not p.exists():
                continue
            try:
                res = process_single_reference_document(
                    file_path=p,
                    original_filename=orig_name,
                    batch_id=batch_id,
                    item_id=item_id,
                    added_by=added_by
                )
                if res.get('status') == 'ready':
                    with base_repo.engine.connect() as conn:
                        conn.execute(
                            text("UPDATE bulk_import_batches SET imported_count = imported_count + 1, failed_count = MAX(0, failed_count - 1) WHERE id = :bid"),
                            {'bid': batch_id}
                        )
                        conn.commit()
            except Exception as exc:
                logger.warning("فشلت إعادة محاولة %s: %s", orig_name, exc)

        embedding_store_service.invalidate_active_corpus_cache()

    t = threading.Thread(target=_retry_worker, daemon=True, name=f"bulk-retry-{batch_id}")
    t.start()
    return True


def unpack_zip_archive_safely(zip_path: Path, extract_dir: Path) -> List[Path]:
    """فك ضغط أرشيف ZIP بأمان تام مع تحصين كامل ضد Zip Slip."""
    extract_dir.mkdir(parents=True, exist_ok=True)
    extracted_files: List[Path] = []

    with zipfile.ZipFile(zip_path, 'r') as zf:
        for member in zf.infolist():
            # تجاهل المجلدات والملفات المخفية
            if member.is_dir() or member.filename.startswith('__MACOSX') or '/.' in member.filename:
                continue

            # فحص أمني للمسار
            if not is_safe_zip_path(extract_dir, member.filename):
                logger.warning("تخطي ملف غير آمن في الأرشيف (Zip Slip Attempt): %s", member.filename)
                continue

            target_path = extract_dir / member.filename
            target_path.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(member) as source, open(target_path, 'wb') as target:
                shutil.copyfileobj(source, target)

            ext = target_path.suffix.lower()
            if ext in ALLOWED_EXTENSIONS:
                extracted_files.append(target_path)

    return extracted_files


def _emit_batch_progress(
    batch_id: str,
    processed: int,
    total: int,
    imported: int,
    duplicate: int,
    skipped: int,
    failed: int,
    stage_label: str,
    current_file: str = '',
    completed: bool = False
):
    """بث أحداث تقدم الدفعة الاستيرادية لحظياً عبر SSE دون تعطيل العملية في حال الانقطاع."""
    pct = round((processed / max(total, 1)) * 100.0, 1) if not completed else 100.0
    try:
        scan_stream_service.write_event(batch_id, {
            'type': 'bulk_import_progress',
            'paragraph_id': processed,
            'batch_id': batch_id,
            'completed': completed,
            'processed_files': processed,
            'total_files': total,
            'imported_count': imported,
            'duplicate_count': duplicate,
            'skipped_count': skipped,
            'failed_count': failed,
            'progress_percentage': pct,
            'stage_label': stage_label,
            'current_file': current_file,
        })
        if completed:
            with base_repo.engine.connect() as conn:
                conn.execute(
                    text("UPDATE jobs SET status = 'completed', finished_at = CURRENT_TIMESTAMP WHERE id = :id"),
                    {'id': batch_id}
                )
                conn.commit()
    except Exception as exc:
        logger.debug("تنبيه بث أحداث التقدم SSE: %s", exc)


class BulkImportService:
    """واجهة كائنية لخدمة الاستيراد الدفعي للأبحاث المرجعية."""

    def create_batch(self, batch_name: str, source_type: str = 'files', total_files: int = 0, created_by: str = 'admin', department: str = 'عام'):
        batch_id = create_import_batch(batch_name, created_by=created_by)
        with base_repo.engine.connect() as conn:
            conn.execute(text("""
                UPDATE bulk_import_batches
                SET total_files = :tf
                WHERE id = :bid
            """), {'tf': total_files, 'bid': batch_id})
            conn.commit()
            row = conn.execute(text("SELECT id, title, status, total_files FROM bulk_import_batches WHERE id = :bid"), {'bid': batch_id}).mappings().first()
        from types import SimpleNamespace
        ns_dict = dict(row)
        ns_dict['batch_id'] = ns_dict['id']
        ns_dict['batch_name'] = ns_dict['title']
        return SimpleNamespace(**ns_dict)

    def check_duplicate(self, file_hash: str) -> bool:
        with base_repo.engine.connect() as conn:
            exists = conn.execute(text("SELECT 1 FROM documents WHERE file_hash = :h AND current_status = 'active' LIMIT 1"), {'h': file_hash}).scalar()
            return bool(exists)

    def record_item_result(self, batch_id: str, filename: str, status: str, file_format: str = '', file_size: int = 0, file_hash: str = '', error_message: str = '', passages: int = 0, embeddings: int = 0) -> int:
        with base_repo.engine.connect() as conn:
            res = conn.execute(text("""
                INSERT INTO bulk_import_items (batch_id, original_filename, stored_filename, file_path, file_hash, file_size_bytes, status, error_message)
                VALUES (:bid, :fn, :sfn, :fp, :fh, :fsb, :st, :err)
            """), {
                'bid': batch_id, 'fn': filename, 'sfn': filename, 'fp': '', 'fh': file_hash,
                'fsb': file_size, 'st': status, 'err': error_message
            })
            conn.commit()
            return res.lastrowid or 1

    def finalize_batch(self, batch_id: str):
        with base_repo.engine.connect() as conn:
            items = conn.execute(text("SELECT status FROM bulk_import_items WHERE batch_id = :bid"), {'bid': batch_id}).fetchall()
            succ = sum(1 for it in items if it[0] in ('imported', 'success'))
            fail = sum(1 for it in items if it[0] == 'failed')
            dup = sum(1 for it in items if it[0] == 'duplicate')
            overall = 'completed' if fail == 0 else 'completed_with_errors'
            conn.execute(text("""
                UPDATE bulk_import_batches
                SET status = :st, imported_count = :succ, failed_count = :fail, duplicate_count = :dup, completed_at = CURRENT_TIMESTAMP
                WHERE id = :bid
            """), {'st': overall, 'succ': succ, 'fail': fail, 'dup': dup, 'bid': batch_id})
            conn.commit()
            row = conn.execute(text("SELECT * FROM bulk_import_batches WHERE id = :bid"), {'bid': batch_id}).mappings().first()
        from types import SimpleNamespace
        ns_dict = dict(row)
        ns_dict['batch_id'] = ns_dict['id']
        ns_dict['successful_files'] = ns_dict.get('imported_count', 0)
        ns_dict['failed_files'] = ns_dict.get('failed_count', 0)
        ns_dict['duplicate_files'] = ns_dict.get('duplicate_count', 0)
        return SimpleNamespace(**ns_dict)

    def _safe_extract_zip(self, zip_path: Path, extract_dir: Path) -> List[Path]:
        return unpack_zip_archive_safely(zip_path, extract_dir)

    def get_batch_status(self, batch_id: str):
        return get_batch_status(batch_id)

    def process_bulk_import_batch_async(self, batch_id: str, file_paths: List[Path], department: str = 'عام', added_by: str = 'admin'):
        return process_bulk_import_batch_async(batch_id, file_paths, department=department, added_by=added_by)

    def retry_failed_batch_items_async(self, batch_id: str, added_by: str = 'admin') -> bool:
        return retry_failed_batch_items_async(batch_id, added_by=added_by)


bulk_import_service = BulkImportService()
