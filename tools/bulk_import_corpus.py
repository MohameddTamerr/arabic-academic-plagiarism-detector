# -*- coding: utf-8 -*-
"""
أداة الاستيراد الدفعي المؤسسي للمكتبة المرجعية للأبحاث (Institutional Bulk Corpus Ingestion CLI):
- استيراد آلاف الأبحاث والرسائل التاريخية (PDF/DOCX) من مجلد محلي أو أرشيف ZIP.
- فحص التكرار التام عبر بصمات SHA-256 قبل المعالجة لتوفير الموارد.
- استخراج النصوص والفقرات والفهرسة المعجمية FTS5 وتوليد التضمينات الدلالية الدائمة.
- معالجة مجزأة آمنة للذاكرة (Memory-Bounded) تناسب الحواسيب المحدودة 8GB RAM.
- دعم المحاكاة (Dry-Run) وإعادة محاولة الملفات المتعثرة.
"""

from __future__ import annotations

import os
import sys
import time
import argparse
from pathlib import Path
from typing import List

# إضافة مجلد المشروع الرئيسي إلى sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

# تهيئة إعدادات بايثون للطرفية لدعم UTF-8 على ويندوز
if sys.platform.startswith('win'):
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')

from app.repositories import base_repo
from app.services import (
    bulk_import_service,
    embedding_store_service,
    corpus_governance_service,
)
from app.security.permissions import Role


def parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="أداة الاستيراد الدفعي لمكتبة راصد المرجعية للأبحاث (RAASID Bulk Corpus Ingestion CLI)",
        formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--dir", type=str, help="مسار مجلد يحوي أبحاث ورسائل تاريخية بصيغ PDF أو DOCX")
    parser.add_argument("--zip-file", type=str, help="مسار أرشيف ZIP يحوي ملفات الأبحاث")
    parser.add_argument("--batch-name", type=str, default="", help="اسم أو وصف الدفعة الاستيرادية")
    parser.add_argument("--admin", type=str, default="admin", help="اسم مستخدم مدير النظام المنفذ للاستيراد")
    parser.add_argument("--department", type=str, default="", help="القسم أو الكلية التابع لها المرجع")
    parser.add_argument("--dry-run", action="store_true", help="محاكاة الاستيراد وفحص التكرار دون إدخال في قاعدة البيانات")
    parser.add_argument("--retry-failed", type=str, default="", help="معرف دفعة سابقة لإعادة محاولة الملفات المتعثرة")
    return parser.parse_args()


def collect_source_files(source_dir: Path) -> List[Path]:
    """جمع كافة ملفات PDF و DOCX من المجلد ومجلداته الفرعية."""
    allowed = {'.pdf', '.docx', '.txt'}
    collected = []
    for p in source_dir.rglob('*'):
        if p.is_file() and p.suffix.lower() in allowed and not p.name.startswith('.'):
            collected.append(p)
    return sorted(collected)


def main():
    args = parse_arguments()
    print("=" * 70)
    print("  منظومة راصد (RAASID) — أداة الاستيراد الدفعي للمكتبة المرجعية للأبحاث")
    print("  Reference Research Library Bulk Ingestion Tool")
    print("=" * 70)

    # 1. حالة إعادة محاولة دفعة سابقة
    if args.retry_failed:
        batch_id = args.retry_failed.strip()
        print(f"\n[+] جارٍ التحقق من عناصر الدفعة المتعثرة: {batch_id}...")
        status = bulk_import_service.get_batch_status(batch_id)
        if not status:
            print(f"[!] خطأ: الدفعة {batch_id} غير موجودة.")
            sys.exit(1)

        failed_count = status.get('failed_count', 0)
        print(f"[*] تم العثور على {failed_count} ملفاً متعثراً في الدفعة «{status.get('title')}».")
        if failed_count == 0:
            print("[+] لا توجد ملفات متعثرة لإعادة محاولتها.")
            sys.exit(0)

        print("[+] بدء إعادة المحاولة في الخلفية...")
        bulk_import_service.retry_failed_batch_items_async(batch_id, added_by=args.admin)
        print("[+] تم إطلاق عملية إعادة المحاولة بنجاح. يمكنك متابعة التقدم عبر الواجهة.")
        sys.exit(0)

    # 2. جمع الملفات من المجلد أو أرشيف ZIP
    source_files: List[Path] = []
    temp_extract_dir = None

    if args.zip_file:
        zip_path = Path(args.zip_file).resolve()
        if not zip_path.exists() or not zip_path.is_file():
            print(f"[!] خطأ: ملف ZIP غير موجود: {zip_path}")
            sys.exit(1)
        print(f"\n[*] جارٍ فحص وفك ضغط الأرشيف الآمن: {zip_path.name}...")
        temp_extract_dir = PROJECT_ROOT / "temp_uploads" / f"_cli_zip_{int(time.time())}"
        source_files = bulk_import_service.unpack_zip_archive_safely(zip_path, temp_extract_dir)
        print(f"[+] تم استخراج {len(source_files)} ملفاً صالحاً للاستيراد.")

    elif args.dir:
        target_dir = Path(args.dir).resolve()
        if not target_dir.exists() or not target_dir.is_dir():
            print(f"[!] خطأ: المجلد المحدد غير موجود: {target_dir}")
            sys.exit(1)
        print(f"\n[*] مسح المجلد: {target_dir}...")
        source_files = collect_source_files(target_dir)
        print(f"[+] تم العثور على {len(source_files)} ملفاً (PDF/DOCX/TXT).")

    else:
        print("[!] خطأ: يرجى تحديد مسار مجلد (--dir) أو أرشيف ZIP (--zip-file).")
        sys.exit(1)

    if not source_files:
        print("[!] لم يتم العثور على أي ملفات صالحة للاستيراد.")
        sys.exit(0)

    # 3. نمط المحاكاة (Dry Run)
    if args.dry_run:
        print("\n" + "-" * 70)
        print("  وضع المحاكاة وفحص التكرار (DRY-RUN MODE) — لن يتم تعديل قاعدة البيانات")
        print("-" * 70)
        from app.services import integrity_service

        duplicate_count = 0
        new_count = 0
        total_bytes = 0

        for idx, fpath in enumerate(source_files):
            f_hash, f_size = bulk_import_service.compute_file_sha256(fpath)
            total_bytes += f_size
            dup = integrity_service.check_file_duplicate_in_repository(f_hash)
            if dup:
                duplicate_count += 1
                status_str = f"مكرر (موجود مسبقاً برقم: {dup.get('existing_research_reference', 'Doc')})"
            else:
                new_count += 1
                status_str = "جديد (جاهز للاستيراد)"
            print(f"[{idx+1}/{len(source_files)}] {fpath.name[:45]:<45} | {f_size/(1024*1024):.2f} MB | {status_str}")

        print("\n" + "=" * 70)
        print(f"  ملخص المحاكاة: {len(source_files)} ملف ({total_bytes/(1024*1024):.2f} MB)")
        print(f"  - مستندات جديدة: {new_count}")
        print(f"  - مستندات مكررة مسبقاً: {duplicate_count}")
        print("=" * 70)
        sys.exit(0)

    # 4. التنفيذ الفعلي للاستيراد
    batch_title = args.batch_name.strip() or f"استيراد دفعي — {time.strftime('%Y-%m-%d %H:%M')}"
    batch_id = bulk_import_service.create_import_batch(title=batch_title, created_by=args.admin)
    print(f"\n[+] تم إنشاء الدفعة المرجعية: {batch_id} («{batch_title}»)")
    print(f"[*] المشغل: {args.admin} | القسم: {args.department or 'عام'}")
    print(f"[*] إجمالي الملفات المجدولة: {len(source_files)}")
    print("\n[+] بدء المعالجة التدريجية...")

    start_time = time.perf_counter()
    bulk_import_service.process_bulk_import_batch_async(
        batch_id=batch_id,
        source_paths=source_files,
        added_by=args.admin,
        department_id=args.department or None
    )

    # مراقبة التقدم في الطرفية
    last_processed = -1
    while True:
        status = bulk_import_service.get_batch_status(batch_id)
        if not status:
            time.sleep(1)
            continue

        p_files = (status.get('imported_count', 0) + status.get('duplicate_count', 0) +
                   status.get('skipped_count', 0) + status.get('failed_count', 0))
        total_f = status.get('total_files', len(source_files))
        pct = status.get('progress_pct', 0.0)
        c_file = status.get('current_file', '')

        if p_files != last_processed:
            last_processed = p_files
            print(f"  [{pct:5.1f}%] {p_files}/{total_f} | ناجح: {status.get('imported_count')} | مكرر: {status.get('duplicate_count')} | متعثر: {status.get('failed_count')} | الملف: {c_file[:30]}")

        if status.get('status') in {'completed', 'failed', 'cancelled'}:
            break
        time.sleep(1.5)

    duration = time.perf_counter() - start_time
    final_status = bulk_import_service.get_batch_status(batch_id)

    print("\n" + "=" * 70)
    print(f"  اكتملت عملية الاستيراد الدفعي بنجاح خلال {duration:.2f} ثانية!")
    print(f"  - معرف الدفعة: {batch_id}")
    print(f"  - إجمالي الملفات: {final_status.get('total_files')}")
    print(f"  - تم الاستيراد والفهرسة بنجاح: {final_status.get('imported_count')}")
    print(f"  - تم التخطي للتكرار: {final_status.get('duplicate_count')}")
    print(f"  - ملفات متعثرة: {final_status.get('failed_count')}")
    print("=" * 70)

    # تنظيف مجلد فك الأرشيف المؤقت إن وجد
    if temp_extract_dir and temp_extract_dir.exists():
        shutil.rmtree(str(temp_extract_dir), ignore_errors=True)


if __name__ == '__main__':
    main()
