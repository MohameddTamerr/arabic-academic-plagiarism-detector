# -*- coding: utf-8 -*-
"""
مستودع بيانات التقارير والفحوصات (Report & Scan Repository):
- إدارة حفظ واسترجاع التقارير المفصلة وحالاتها.
- متابعة طابور الفحص الأولي والأبحاث المقبولة/المرفوضة.
- تخزين التطابقات المصدرية (Matches).
"""

import json
import logging
from datetime import datetime
from typing import Optional, Tuple
from sqlalchemy import desc, func, or_

from app.repositories.base_repo import get_session
from plagiarism_detector.scan_timing import timed
from app.models.schema import LegacyReport, ScanJob, Match
from app.workflow.statuses import (
    ScanStatus, ReviewStatus, SCAN_STATUS_LABELS_AR, REVIEW_STATUS_LABELS_AR,
    derive_legacy_status, map_legacy_status
)
from plagiarism_detector.preprocessing.normalizer import normalize_light, normalize_aggressive

logger = logging.getLogger(__name__)


@timed('report_persistence', announce=True)
def save_report(
    report_id: str,
    title: str,
    overall_pct: float,
    copied_pct: float,
    para_pct: float,
    report_dict: dict,
    category: str = 'عام',
    status: str = '',
    author: str = '',
    file_path: str = '',
    submitted_by: str = '',
    submitted_notes: str = '',
    scan_status: str = 'completed',
    review_status: str = 'pending_review',
    research_id: Optional[int] = None,
    scan_execution_id: str = '',
    revision_number: int = 1,
    supersedes_report_id: Optional[str] = None
):
    """حفظ أو تحديث تقرير فحص كامل مع حالتي الفحص والمراجعة وبيانات خط النسب."""
    if status and not (scan_status != 'completed' or review_status != 'pending_review'):
        mapped_scan, mapped_rev = map_legacy_status(status)
        scan_status = mapped_scan
        review_status = mapped_rev

    legacy_status_val = status or derive_legacy_status(scan_status, review_status)
    with get_session() as session:
        rep = session.query(LegacyReport).filter(LegacyReport.id == report_id).first()
        if rep and rep.artifact_status == 'finalized':
            logger.warning(f"محاولة تحديث تقرير معتمد مسبقاً تم تجاهلها للحفاظ على النزاهة: {report_id}")
            return
        stored_report = dict(report_dict)
        if file_path:
            from pathlib import Path
            source = Path(file_path)
            if source.is_file():
                from app.services.integrity_service import compute_stream_sha256
                stored_report['source_sha256'] = compute_stream_sha256(source)[0]
        report_json_str = json.dumps(stored_report, ensure_ascii=False)
        if rep:
            # حماية التقرير المعتمد من التعديل الصامت للمقاييس
            rep.title = title
            rep.author = author
            rep.overall_pct = overall_pct
            rep.copied_pct = copied_pct
            rep.para_pct = para_pct
            rep.category = category
            rep.status = legacy_status_val
            rep.scan_status = scan_status
            rep.review_status = review_status
            rep.file_path = file_path
            rep.submitted_by = submitted_by
            rep.submitted_notes = submitted_notes
            rep.report_json = report_json_str
            if research_id is not None:
                rep.research_id = research_id
            if scan_execution_id:
                rep.scan_execution_id = scan_execution_id
            if revision_number:
                rep.revision_number = revision_number
            if supersedes_report_id:
                rep.supersedes_report_id = supersedes_report_id
        else:
            rep = LegacyReport(
                id=report_id,
                title=title,
                author=author,
                overall_pct=overall_pct,
                copied_pct=copied_pct,
                para_pct=para_pct,
                category=category,
                status=legacy_status_val,
                scan_status=scan_status,
                review_status=review_status,
                file_path=file_path,
                submitted_by=submitted_by,
                submitted_notes=submitted_notes,
                report_json=report_json_str,
                research_id=research_id,
                scan_execution_id=scan_execution_id or report_id,
                revision_number=revision_number,
                supersedes_report_id=supersedes_report_id,
                artifact_status='draft'
            )
            session.add(rep)


def get_report_scope(report_id: str, *, preview=False) -> Optional[dict]:
    # Fetch preview metadata without materializing report evidence.
    with get_session() as session:
        if session.get_bind().dialect.name != 'sqlite':
            return get_report(report_id)
        from sqlalchemy import case
        payload = case((func.json_valid(LegacyReport.report_json) == 1, LegacyReport.report_json), else_='{}')
        fields = [
            LegacyReport.category,
            func.json_extract(payload, '$.department').label('department'),
        ]
        if preview:
            fields.extend([
                LegacyReport.file_path, LegacyReport.research_id,
                func.json_extract(payload, '$.final_file_path').label('final_file_path'),
                func.json_extract(payload, '$.thesis_part_id').label('thesis_part_id'),
                func.json_extract(payload, '$.files').label('files'),
            ])
        row = session.query(*fields).filter(LegacyReport.id == report_id).first()
        if row is None:
            return None
        data = dict(row._mapping)
        if preview and data['files']:
            data['files'] = json.loads(data['files'])
        return data


def get_report(report_id: str) -> Optional[dict]:
    """استرجاع تقرير محدد بمعرفه مع الرقم المرجعي الرسمي وحالتي الفحص والتحكيم وحالة النزاهة."""
    with get_session() as session:
        rep = session.query(LegacyReport).filter(LegacyReport.id == report_id).first()
        if not rep:
            return None
        try:
            data = json.loads(rep.report_json)
        except Exception:
            data = {}
        data['overall_pct'] = rep.overall_pct if rep.overall_pct is not None else data.get('overall_pct', 0.0)
        data['copied_pct'] = rep.copied_pct if rep.copied_pct is not None else data.get('copied_pct', 0.0)
        data['para_pct'] = rep.para_pct if rep.para_pct is not None else data.get('para_pct', 0.0)
        data['id'] = rep.id
        data['report_id'] = rep.id
        data['title'] = rep.title
        data['author'] = rep.author or 'غير محدد'
        data['category'] = rep.category or 'عام'
        data['status'] = rep.status or derive_legacy_status(rep.scan_status, rep.review_status)
        data['scan_status'] = rep.scan_status or 'completed'
        data['review_status'] = rep.review_status or 'pending_review'
        data['scan_status_label'] = SCAN_STATUS_LABELS_AR.get(data['scan_status'], data['scan_status'])
        data['review_status_label'] = REVIEW_STATUS_LABELS_AR.get(data['review_status'], data['review_status'])
        data['file_path'] = rep.file_path
        data['submitted_by'] = rep.submitted_by
        data['submitted_notes'] = rep.submitted_notes
        data['created_at'] = rep.created_at.strftime('%Y-%m-%d %H:%M') if rep.created_at else ''

        # بيانات النزاهة وإدارة المراجعات (Phase 15 Integrity & Lineage)
        data['research_id'] = rep.research_id
        data['scan_execution_id'] = rep.scan_execution_id or rep.id
        data['revision_number'] = rep.revision_number or 1
        data['supersedes_report_id'] = rep.supersedes_report_id
        data['artifact_status'] = rep.artifact_status or 'draft'
        data['finalization_hash'] = rep.finalization_hash or ''
        data['finalized_at'] = rep.finalized_at.strftime('%Y-%m-%d %H:%M') if rep.finalized_at else None
        data['finalized_by'] = rep.finalized_by or ''
        data['void_reason'] = rep.void_reason or ''
        data['voided_by'] = rep.voided_by or ''
        data['voided_at'] = rep.voided_at.strftime('%Y-%m-%d %H:%M') if rep.voided_at else None

        # جلب الرقم المرجعي للبحث المرتبط
        from app.models.research_schema import Research
        res = None
        if rep.research_id:
            res = session.query(Research).filter(Research.id == rep.research_id).first()
        if not res:
            res = session.query(Research).filter(Research.report_id == report_id).first()

        if res and res.reference_number:
            data['reference_number'] = res.reference_number
            data['research_reference_number'] = res.reference_number
            data['research_id'] = res.id
        elif not data.get('reference_number'):
            data['reference_number'] = data.get('research_reference_number', '')
        if res:
            data['batch_id'] = res.batch_id or data.get('batch_id')
            data['specialization'] = res.specialization or data.get('specialization') or data.get('category', 'عام')
            data['degree_type'] = res.degree_type or data.get('degree_type') or ''

        # الرسائل المجمعة قد لا يكون لها سجل Research مستقل؛ استكمل بيانات
        # الشهادة من سجل الرسالة المرتبط بالتقرير المجمع.
        if not res and (data.get('is_combined_thesis') or data.get('thesis_id')):
            from app.models.research_schema import Thesis
            thesis = None
            if data.get('thesis_id'):
                thesis = session.get(Thesis, data['thesis_id'])
            if not thesis:
                thesis = session.query(Thesis).filter(Thesis.combined_report_id == report_id).first()
            if thesis:
                data['reference_number'] = thesis.reference_number or data.get('reference_number', '')
                data['specialization'] = thesis.department or data.get('specialization') or data.get('category', 'عام')
                data['department'] = thesis.department or data.get('department', '')
                data['degree_type'] = thesis.degree_type or data.get('degree_type', '')

        # جلب لقطة تشغيل ومعايير الفحص الأكاديمي (Snapshot)
        from app.services import snapshot_service
        data['snapshot'] = snapshot_service.get_report_snapshot(report_id)

        # حساب وتجهيز إحصائيات المراجع والمواضع لشارات التقرير
        sources_list = data.get('sources') or []
        data['sources_count'] = len(sources_list)
        data['matched_sources_count'] = len(sources_list)
        if not data.get('top_sources'):
            data['top_sources'] = sources_list[:5]

        segments_list = data.get('segments') or data.get('matches') or []
        matched_segs = [s for s in segments_list if s.get('status') in ('copied', 'paraphrased', 'cited')]
        data['matched_count'] = len(matched_segs)
        data['evidence_total_count'] = len(matched_segs)

        return data


def get_review_history_segments(review_statuses: tuple[str, ...]) -> list[dict]:
    """Return submitted passages from completed reviewed reports.

    These reports are intentionally kept outside the authoritative reference
    corpus.  Callers decide whether a status contributes to the official
    similarity score (preliminary) or to a separate resubmission signal
    (rejected).
    """
    statuses = tuple(status for status in review_statuses if status)
    if not statuses:
        return []

    with get_session() as session:
        reports = (
            session.query(LegacyReport)
            .filter(
                LegacyReport.scan_status == 'completed',
                LegacyReport.review_status.in_(statuses),
                or_(LegacyReport.artifact_status.is_(None), LegacyReport.artifact_status != 'voided'),
            )
            .order_by(LegacyReport.created_at.desc(), LegacyReport.id.desc())
            .all()
        )

        history_segments = []
        for report in reports:
            try:
                payload = json.loads(report.report_json or '{}')
            except Exception:
                continue
            segments = payload.get('segments') or payload.get('matches') or []
            for position, segment in enumerate(segments, start=1):
                if segment.get('is_bibliography'):
                    continue
                raw_text = str(segment.get('text') or segment.get('suspect_text') or '').strip()
                norm_aggr = normalize_aggressive(raw_text)
                if len(norm_aggr.split()) < 4:
                    continue
                history_segments.append({
                    'report_id': report.id,
                    'research_id': report.research_id,
                    'review_status': report.review_status,
                    'title': report.title,
                    'author': report.author or '',
                    'page_number': segment.get('page_number') or segment.get('suspect_page'),
                    'segment_number': segment.get('segment_number', position),
                    'raw_text': raw_text,
                    'normalized_text': normalize_light(raw_text),
                })
        return history_segments


def delete_report(report_id: str, allow_finalized: bool = False) -> bool:
    """حذف تقرير من الأرشيف (التقارير المعتمدة محمية من الحذف العادي للحفاظ على النزاهة)."""
    with get_session() as session:
        rep = session.query(LegacyReport).filter(LegacyReport.id == report_id).first()
        if rep:
            if rep.artifact_status == 'finalized' and not allow_finalized:
                logger.warning(f"محاولة حذف تقرير معتمد محظورة: report_id={report_id}")
                return False
            session.delete(rep)
            return True
    return False


def update_report_review_status(
    report_id: str,
    new_review_status: str,
    reviewer: str = 'system_user',
    comment: str = ''
) -> Tuple[bool, Optional[str]]:
    """
    تحديث حالة التحكيم الأكاديمي للتقرير والبحث المرتبط به مع توثيق قرار التحكيم في سجل الإصدار.
    يُعيد (نجاح, رسالة_خطأ_إن_وجدت).
    """
    with get_session() as session:
        rep = session.query(LegacyReport).filter(LegacyReport.id == report_id).first()
        if not rep:
            return False, "التقرير غير موجود"

        current_review = rep.review_status or 'pending_review'
        from app.workflow.statuses import validate_review_transition, derive_legacy_status, REVIEW_STATUS_LABELS_AR
        if not validate_review_transition(current_review, new_review_status):
            curr_label = REVIEW_STATUS_LABELS_AR.get(current_review, current_review)
            target_label = REVIEW_STATUS_LABELS_AR.get(new_review_status, new_review_status)
            return False, f"انتقال إجرائي غير مسموح به من «{curr_label}» إلى «{target_label}»"

        rep.review_status = new_review_status
        rep.status = derive_legacy_status(rep.scan_status or 'completed', new_review_status)
        data = {}
        try:
            data = json.loads(rep.report_json)
            data['review_status'] = new_review_status
            data['status'] = rep.status
            rep.report_json = json.dumps(data, ensure_ascii=False)
        except Exception:
            pass

        # مزامنة الحالة مع سجل البحث Research
        from app.models.research_schema import Research
        res = session.query(Research).filter(Research.report_id == report_id).first()
        if res:
            res.review_status = new_review_status

        if data.get('is_combined_thesis') and data.get('thesis_id'):
            from app.repositories.thesis_repo import Thesis
            thesis = session.get(Thesis, data['thesis_id'])
            if thesis and thesis.combined_report_id == report_id:
                thesis.review_status = new_review_status

        # توثيق القرار مرتبطاً بهذا التقرير تحديداً
        from app.services import report_integrity_service
        report_integrity_service.record_review_decision(
            report_id=report_id,
            research_id=rep.research_id or (res.id if res else None),
            decision=new_review_status,
            reviewer=reviewer,
            comment=comment
        )

        return True, None


def set_report_status(report_id: str, status: str) -> bool:
    """تحديث حالة التقرير (مقبول مبدئياً، مرفوض، قبول نهائي...)."""
    mapped_scan, mapped_rev = map_legacy_status(status)
    success, _ = update_report_review_status(report_id, mapped_rev)
    return success


def reconcile_orphan_reports():
    """مزامنة أي تقارير تاريخية ليس لها سجل Research مقابل لضمان استدامة وشمولية الأرشيف."""
    try:
        from app.models.research_schema import Research
        from app.services import reference_service
        with get_session() as session:
            orphans = (
                session.query(LegacyReport)
                .outerjoin(Research, Research.report_id == LegacyReport.id)
                .filter(Research.id == None)
                .all()
            )
            if orphans:
                for rep in orphans:
                    ref_num = reference_service.get_next_research_reference()
                    res = Research(
                        reference_number=ref_num,
                        title=rep.title or 'بحث غير مسمى',
                        author=rep.author or 'غير محدد',
                        created_at=rep.created_at,
                        report_id=rep.id,
                        scan_status='completed',
                        review_status=rep.review_status or 'pending_review',
                    )
                    session.add(res)
                session.commit()
    except Exception as e:
        logger.warning(f"تنبيه أثناء مزامنة سجلات الأبحاث التاريخية: {e}")


def get_reports_stats() -> dict:
    """حساب إحصائيات لوحة التحكم بناءً على حالات المراجعة الصريحة والأبحاث المسجلة كافة."""
    with get_session() as session:
        from app.models.research_schema import Research
        total_researches = session.query(Research).count()
        total_scans = session.query(LegacyReport).count()
        avg_plagiarism = session.query(func.avg(LegacyReport.overall_pct)).scalar() or 0.0
        preliminary_count = session.query(LegacyReport).filter(LegacyReport.review_status == ReviewStatus.PRELIMINARY_ACCEPTED.value).count()
        final_count = session.query(LegacyReport).filter(LegacyReport.review_status == ReviewStatus.FINAL_ACCEPTED.value).count()
        rejected_count = session.query(LegacyReport).filter(LegacyReport.review_status == ReviewStatus.REJECTED.value).count()
        pending_count = session.query(LegacyReport).filter(LegacyReport.review_status == ReviewStatus.PENDING_REVIEW.value).count()
        active_jobs_count = session.query(Research).filter(Research.scan_status.in_(['queued', 'running', 'processing'])).count()

        return {
            'total_scans': max(total_researches, total_scans),
            'completed_scans': total_scans,
            'active_jobs_count': active_jobs_count,
            'avg_plagiarism': round(float(avg_plagiarism), 1),
            'preliminary_count': preliminary_count,
            'final_count': final_count,
            'rejected_count': rejected_count,
            'pending_initial_count': pending_count
        }


def get_recent_reports(limit: int = 10) -> list[dict]:
    """استرجاع أحدث الأبحاث والتقارير متضمنة الرقم المرجعي وحالتي الفحص والتحكيم حتى أثناء التنفيذ."""
    from app.models.research_schema import Research
    with get_session() as session:
        rows = (
            session.query(Research, LegacyReport)
            .outerjoin(LegacyReport, LegacyReport.id == Research.report_id)
            .order_by(Research.created_at.desc(), Research.id.desc())
            .limit(limit)
            .all()
        )
        # Synchronous scans and older reports may have no research record.
        standalone = (
            session.query(LegacyReport)
            .filter(LegacyReport.research_id.is_(None))
            .filter(~session.query(Research.id).filter(Research.report_id == LegacyReport.id).exists())
            .order_by(LegacyReport.created_at.desc(), LegacyReport.id.desc())
            .limit(limit)
            .all()
        )
        candidates = [(res, report) for res, report in rows] + [(None, report) for report in standalone]
        candidates.sort(key=lambda pair: (pair[0] or pair[1]).created_at or datetime.min, reverse=True)

        result = []
        for res, r in candidates[:limit]:
            scan_st = (res.scan_status if res else None) or (r.scan_status if r else None) or 'completed'
            rev_st = (res.review_status if res else None) or (r.review_status if r else None) or 'pending_review'
            created_at = (res.created_at if res else None) or (r.created_at if r else None)
            result.append({
                'id': r.id if r else (res.report_id or ''),
                'scan_job_id': (res.scan_job_id or '') if res else '',
                'research_id': res.id if res else None,
                'reference_number': (res.reference_number or '') if res else '',
                'title': (res.title if res else None) or (r.title if r else None) or 'بحث جديد',
                'author': (res.author if res else None) or (r.author if r else None) or 'غير محدد',
                'created_at': created_at.strftime('%Y-%m-%d %H:%M') if created_at else '',
                'overall_pct': r.overall_pct if r else 0.0,
                'status': r.status if r else derive_legacy_status(scan_st, rev_st),
                'scan_status': scan_st,
                'review_status': rev_st,
                'scan_status_label': SCAN_STATUS_LABELS_AR.get(scan_st, scan_st),
                'review_status_label': REVIEW_STATUS_LABELS_AR.get(rev_st, rev_st),
                'has_report': bool(r and r.id)
            })
        return result


def get_preliminary_reports(
    query: str = '',
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    offset: int = 0,
    limit: Optional[int] = None,
    as_tuple: bool = False
):
    """الأبحاث المقبولة مبدئياً مع دعم البحث وفلترة التواريخ وترقيم الصفحات الموحد."""
    from app.models.research_schema import Research
    from app.utils.search_normalizer import normalize_search_query
    from sqlalchemy import or_

    with get_session() as session:
        q = (
            session.query(LegacyReport, Research.reference_number)
            .outerjoin(Research, Research.report_id == LegacyReport.id)
            .filter(LegacyReport.review_status == ReviewStatus.PRELIMINARY_ACCEPTED.value)
        )

        if date_from:
            try:
                dt_from = datetime.strptime(date_from[:10], '%Y-%m-%d')
                q = q.filter(LegacyReport.created_at >= dt_from)
            except ValueError:
                pass
        if date_to:
            try:
                dt_to = datetime.strptime(date_to[:10], '%Y-%m-%d')
                dt_to = dt_to.replace(hour=23, minute=59, second=59)
                q = q.filter(LegacyReport.created_at <= dt_to)
            except ValueError:
                pass

        if query:
            clean_q = normalize_search_query(query)
            q = q.filter(
                or_(
                    LegacyReport.title.ilike(f"%{clean_q}%"),
                    LegacyReport.author.ilike(f"%{clean_q}%"),
                    Research.reference_number.ilike(f"%{clean_q}%"),
                    LegacyReport.id.ilike(f"%{clean_q}%")
                )
            )

        total_count = q.order_by(None).count()
        q = q.order_by(desc(LegacyReport.created_at))

        if limit is not None:
            rows = q.offset(offset).limit(limit).all()
        else:
            rows = q.all()

        result = []
        for r, ref_no in rows:
            result.append({
                'id': r.id,
                'reference_number': ref_no or '',
                'title': r.title,
                'author': r.author,
                'category': r.category,
                'created_at': r.created_at.strftime('%Y-%m-%d %H:%M') if r.created_at else '',
                'date': r.created_at.strftime('%Y-%m-%d %H:%M') if r.created_at else '',
                'overall_pct': r.overall_pct,
                'scan_status': r.scan_status or 'completed',
                'review_status': r.review_status or ReviewStatus.PRELIMINARY_ACCEPTED.value,
                'review_status_label': REVIEW_STATUS_LABELS_AR.get(r.review_status, 'قبول مبدئي')
            })

        if as_tuple:
            return result, total_count
        return result


def get_rejected_reports(
    query: str = '',
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    offset: int = 0,
    limit: Optional[int] = None,
    as_tuple: bool = False
):
    """الأبحاث المرفوضة أكاديمياً مع دعم البحث وفلترة التواريخ وترقيم الصفحات الموحد."""
    from app.models.research_schema import Research
    from app.utils.search_normalizer import normalize_search_query
    from sqlalchemy import or_

    with get_session() as session:
        q = (
            session.query(LegacyReport, Research.reference_number)
            .outerjoin(Research, Research.report_id == LegacyReport.id)
            .filter(LegacyReport.review_status == ReviewStatus.REJECTED.value)
        )

        if date_from:
            try:
                dt_from = datetime.strptime(date_from[:10], '%Y-%m-%d')
                q = q.filter(LegacyReport.created_at >= dt_from)
            except ValueError:
                pass
        if date_to:
            try:
                dt_to = datetime.strptime(date_to[:10], '%Y-%m-%d')
                dt_to = dt_to.replace(hour=23, minute=59, second=59)
                q = q.filter(LegacyReport.created_at <= dt_to)
            except ValueError:
                pass

        if query:
            clean_q = normalize_search_query(query)
            q = q.filter(
                or_(
                    LegacyReport.title.ilike(f"%{clean_q}%"),
                    LegacyReport.author.ilike(f"%{clean_q}%"),
                    Research.reference_number.ilike(f"%{clean_q}%"),
                    LegacyReport.id.ilike(f"%{clean_q}%")
                )
            )

        total_count = q.order_by(None).count()
        q = q.order_by(desc(LegacyReport.created_at))

        if limit is not None:
            rows = q.offset(offset).limit(limit).all()
        else:
            rows = q.all()

        result = []
        for r, ref_no in rows:
            result.append({
                'id': r.id,
                'reference_number': ref_no or '',
                'title': r.title,
                'author': r.author,
                'category': r.category,
                'created_at': r.created_at.strftime('%Y-%m-%d %H:%M') if r.created_at else '',
                'date': r.created_at.strftime('%Y-%m-%d %H:%M') if r.created_at else '',
                'overall_pct': r.overall_pct,
                'scan_status': r.scan_status or 'completed',
                'review_status': r.review_status or ReviewStatus.REJECTED.value,
                'review_status_label': REVIEW_STATUS_LABELS_AR.get(r.review_status, 'مرفوض')
            })

        if as_tuple:
            return result, total_count
        return result


def get_pending_initial_reviews(
    query: str = '',
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    offset: int = 0,
    limit: Optional[int] = None,
    as_tuple: bool = False
):
    """طابور الأبحاث المنتظرة للفحص الأولي مع دعم البحث وفلترة التواريخ والتقسيم المكتبي."""
    from app.models.research_schema import Research
    from app.utils.search_normalizer import normalize_search_query
    from sqlalchemy import or_

    with get_session() as session:
        q = (
            session.query(LegacyReport, Research.reference_number)
            .outerjoin(Research, Research.report_id == LegacyReport.id)
            .filter(LegacyReport.review_status == ReviewStatus.PENDING_REVIEW.value)
        )

        if date_from:
            try:
                dt_from = datetime.strptime(date_from[:10], '%Y-%m-%d')
                q = q.filter(LegacyReport.created_at >= dt_from)
            except ValueError:
                pass
        if date_to:
            try:
                dt_to = datetime.strptime(date_to[:10], '%Y-%m-%d')
                dt_to = dt_to.replace(hour=23, minute=59, second=59)
                q = q.filter(LegacyReport.created_at <= dt_to)
            except ValueError:
                pass

        if query:
            clean_q = normalize_search_query(query)
            q = q.filter(
                or_(
                    LegacyReport.title.ilike(f"%{clean_q}%"),
                    LegacyReport.author.ilike(f"%{clean_q}%"),
                    Research.reference_number.ilike(f"%{clean_q}%"),
                    LegacyReport.id.ilike(f"%{clean_q}%")
                )
            )

        total_count = q.order_by(None).count()
        q = q.order_by(desc(LegacyReport.created_at))

        if limit is not None:
            rows = q.offset(offset).limit(limit).all()
        else:
            rows = q.all()

        result = []
        for r, ref_no in rows:
            result.append({
                'id': r.id,
                'reference_number': ref_no or '',
                'title': r.title,
                'author': r.author,
                'created_at': r.created_at.strftime('%Y-%m-%d %H:%M') if r.created_at else '',
                'date': r.created_at.strftime('%Y-%m-%d %H:%M') if r.created_at else '',
                'overall_pct': r.overall_pct,
                'scan_status': r.scan_status or 'completed',
                'review_status': r.review_status or ReviewStatus.PENDING_REVIEW.value,
                'review_status_label': REVIEW_STATUS_LABELS_AR.get(r.review_status, 'قيد المراجعة'),
                'submitted_by': r.submitted_by,
                'submitted_notes': r.submitted_notes,
                'notes': r.submitted_notes
            })

        if as_tuple:
            return result, total_count
        return result


def search_reports(
    query: str = '',
    review_status: Optional[str] = None,
    scan_status: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    sort_field: str = 'created_at',
    order_direction: str = 'desc',
    offset: int = 0,
    limit: int = 25
) -> tuple[list[dict], int]:
    """استعلام مقسم وموحد لكافة الأبحاث والتقارير الأكاديمية (سواء مكتملة، قيد التنفيذ، منقطعة، أو ملغاة)."""
    from app.models.research_schema import Research
    from app.utils.search_normalizer import normalize_search_query
    from sqlalchemy import or_, desc, asc

    with get_session() as session:
        q = (
            session.query(Research, LegacyReport)
            .outerjoin(LegacyReport, LegacyReport.id == Research.report_id)
        )

        if review_status and review_status != 'all':
            q = q.filter(Research.review_status == review_status)
        if scan_status and scan_status != 'all':
            if scan_status in ('running', 'processing'):
                q = q.filter(Research.scan_status.in_(['running', 'processing']))
            else:
                q = q.filter(Research.scan_status == scan_status)

        if date_from:
            try:
                dt_from = datetime.strptime(date_from[:10], '%Y-%m-%d')
                q = q.filter(Research.created_at >= dt_from)
            except ValueError:
                pass
        if date_to:
            try:
                dt_to = datetime.strptime(date_to[:10], '%Y-%m-%d')
                dt_to = dt_to.replace(hour=23, minute=59, second=59)
                q = q.filter(Research.created_at <= dt_to)
            except ValueError:
                pass

        if query:
            clean_q = normalize_search_query(query)
            q = q.filter(
                or_(
                    Research.title.ilike(f"%{clean_q}%"),
                    Research.author.ilike(f"%{clean_q}%"),
                    Research.reference_number.ilike(f"%{clean_q}%"),
                    Research.report_id.ilike(f"%{clean_q}%"),
                    Research.scan_job_id.ilike(f"%{clean_q}%")
                )
            )

        total_count = q.order_by(None).count()

        sort_map = {
            'created_at': Research.created_at,
            'title': Research.title,
            'overall_pct': LegacyReport.overall_pct,
            'review_status': Research.review_status,
            'scan_status': Research.scan_status
        }
        sort_col = sort_map.get(sort_field, Research.created_at)
        if order_direction == 'asc':
            q = q.order_by(sort_col.asc())
        else:
            q = q.order_by(sort_col.desc())

        rows = q.offset(offset).limit(limit).all()

        items = []
        for res, r in rows:
            scan_st = res.scan_status or (r.scan_status if r else 'completed')
            rev_st = res.review_status or (r.review_status if r else 'pending_review')
            rep_id = r.id if r else (res.report_id or '')
            job_id = res.scan_job_id or (r.scan_execution_id if r else '')
            items.append({
                'id': rep_id,
                'scan_job_id': job_id,
                'research_id': res.id,
                'reference_number': res.reference_number or '',
                'title': res.title or (r.title if r else 'بحث جديد'),
                'author': res.author or (r.author if r else 'غير محدد'),
                'created_at': res.created_at.strftime('%Y-%m-%d %H:%M') if res.created_at else (r.created_at.strftime('%Y-%m-%d %H:%M') if r and r.created_at else ''),
                'date': res.created_at.strftime('%Y-%m-%d %H:%M') if res.created_at else (r.created_at.strftime('%Y-%m-%d %H:%M') if r and r.created_at else ''),
                'overall_pct': r.overall_pct if r else 0.0,
                'status': r.status if r else derive_legacy_status(scan_st, rev_st),
                'scan_status': scan_st,
                'review_status': rev_st,
                'scan_status_label': SCAN_STATUS_LABELS_AR.get(scan_st, scan_st),
                'review_status_label': REVIEW_STATUS_LABELS_AR.get(rev_st, rev_st),
                'has_report': bool(r and r.id)
            })

        return items, total_count


def get_pending_initial_reviews_count() -> int:
    with get_session() as session:
        return session.query(LegacyReport).filter(LegacyReport.review_status == ReviewStatus.PENDING_REVIEW.value).count()


def submit_report_to_admin(report_id: str, employee_name: str, notes: str) -> bool:
    """إرسال بحث من موظف لمدير النظام للاعتماد."""
    with get_session() as session:
        pending = ReviewStatus.PENDING_REVIEW.value
        updated = session.query(LegacyReport).filter(
            LegacyReport.id == report_id,
            LegacyReport.artifact_status == 'draft',
            LegacyReport.scan_status == ScanStatus.COMPLETED.value,
            LegacyReport.review_status.in_((pending, ReviewStatus.REJECTED.value)),
        ).update({LegacyReport.review_status: pending, LegacyReport.status: 'بانتظار الفحص الأولي',
                  LegacyReport.submitted_by: employee_name, LegacyReport.submitted_notes: notes},
                 synchronize_session=False)
        if not updated:
            return False

        from app.models.research_schema import Research
        res = session.query(Research).filter(Research.report_id == report_id).first()
        if res:
            res.review_status = pending
        return True


def update_report_latest_pdf(report_id: str, file_path: str, full_text: str, *, require_preliminary: bool = False) -> bool:
    """تحديث ملف الـ PDF النهائي للبحث المقبول مبدئياً."""
    with get_session() as session:
        rep = session.query(LegacyReport).filter(LegacyReport.id == report_id).first()
        if not rep:
            return False
        from pathlib import Path
        from app.services.integrity_service import compute_stream_sha256
        source = Path(file_path) if file_path else None
        source_hash = compute_stream_sha256(source)[0] if source and source.is_file() else None
        try:
            data = json.loads(rep.report_json)
        except (TypeError, ValueError):
            return False
        data['final_file_path'] = file_path
        data['final_full_text'] = full_text
        if source_hash:
            data['source_sha256'] = source_hash
        else:
            data.pop('source_sha256', None)

        report_query = session.query(LegacyReport).filter(
            LegacyReport.id == report_id, LegacyReport.report_json == rep.report_json,
        )
        if require_preliminary:
            report_query = report_query.filter(
                LegacyReport.artifact_status == 'draft',
                LegacyReport.review_status == ReviewStatus.PRELIMINARY_ACCEPTED.value,
            )
        return bool(report_query.update(
            {LegacyReport.file_path: file_path, LegacyReport.report_json: json.dumps(data, ensure_ascii=False)},
            synchronize_session=False,
        ))


# إدارة مهام الفحص في الخلفية
def create_scan_job(job_id: str, filename: str, title: str = '', author: str = ''):
    with get_session() as session:
        job = ScanJob(
            id=job_id,
            filename=filename,
            title=title,
            author=author,
            status='running',
            progress=10,
            stage='جاري استلام الملف وبدء الفحص...'
        )
        session.add(job)


def update_scan_job(job_id: str, status: str, progress: int, stage: str, result_dict: dict = None, error: str = ''):
    with get_session() as session:
        job = session.query(ScanJob).filter(ScanJob.id == job_id).first()
        if job:
            job.status = status
            job.progress = progress
            job.stage = stage
            if error:
                job.error = error
            if result_dict:
                job.result_json = json.dumps(result_dict, ensure_ascii=False)
                job.completed_at = datetime.utcnow()


def get_scan_job(job_id: str) -> Optional[dict]:
    with get_session() as session:
        job = session.query(ScanJob).filter(ScanJob.id == job_id).first()
        if not job:
            return None
        res = None
        if job.result_json:
            try:
                res = json.loads(job.result_json)
            except Exception:
                res = None
        return {
            'task_id': job.id,
            'status': job.status,
            'progress': job.progress,
            'stage': job.stage,
            'error': job.error,
            'result': res,
            'created_at': job.created_at.isoformat() if job.created_at else ''
        }


def get_report_summary(report_id: str) -> Optional[dict]:
    """استرجاع موجز تنفيذي خفيف وعالي الأداء للتقرير دون تحميل مصفوفات الشواهد أو النصوص الضخمة."""
    with get_session() as session:
        rep = session.query(LegacyReport).filter(LegacyReport.id == report_id).first()
        if not rep:
            return None
        try:
            full_data = json.loads(rep.report_json)
        except Exception:
            full_data = {}

        # إحصائيات الشواهد والمصادر (دعم كل من segments و matches)
        all_segments = full_data.get('segments') or full_data.get('matches') or []

        # Matched segments are those with explicit status OR source_id OR match_type
        matched_segs = [s for s in all_segments if s.get('status') in ('copied', 'paraphrased', 'cited') or s.get('source_id') is not None or s.get('match_type') in ('direct', 'paraphrase', 'exact', 'EXACT', 'PARAPHRASE')]

        sources_list = full_data.get('sources', [])
        top_sources = sources_list[:5] if sources_list else []

        overall_p = rep.overall_pct if rep.overall_pct is not None else full_data.get('overall_pct', 0.0)
        copied_p = rep.copied_pct if rep.copied_pct is not None else full_data.get('copied_pct', 0.0)
        para_p = rep.para_pct if rep.para_pct is not None else full_data.get('para_pct', 0.0)
        prob_p = full_data.get('problematic_pct', (copied_p + para_p))
        cited_p = full_data.get('cited_pct', full_data.get('excluded_similarity', 0.0))

        # If we have percentages but very few matched segments, ensure segments with status are included
        if len(matched_segs) < 5 and (overall_p > 0):
            # Recount: segments must have at least a status field to be considered evidence
            status_segs = [s for s in all_segments if s.get('status') in ('copied', 'paraphrased', 'cited')]
            if len(status_segs) > len(matched_segs):
                matched_segs = status_segs

        technical_audit_data = full_data.get('technical_audit') or {
            'detector_version': full_data.get('detector_version', '3.5.0'),
            'engine_version': full_data.get('engine_version', '2.4.0'),
            'corpus_version': full_data.get('corpus_version', '2026.09.v1'),
            'index_version': full_data.get('index_version', '1.0.0'),
            'shingle_size': full_data.get('settings_snapshot', {}).get('shingle_size', 4),
            'thresholds': {
                'direct': full_data.get('settings_snapshot', {}).get('min_similarity_threshold', 0.85),
                'paraphrase': full_data.get('settings_snapshot', {}).get('paraphrase_threshold', 0.65)
            },
            'integrity_checksum': rep.finalization_hash or full_data.get('finalization_hash', ''),
            'internal_id': rep.id
        }

        thesis_parts = full_data.get('thesis_parts') or full_data.get('part_summaries') or []

        summary = {
            'id': rep.id,
            'report_id': rep.id,
            'title': rep.title,
            'research_title': rep.title,
            'author': rep.author or 'غير محدد',
            'category': rep.category or 'عام',
            'overall_pct': overall_p,
            'overall_similarity': overall_p,
            'copied_pct': copied_p,
            'direct_pct': copied_p,
            'direct_similarity': copied_p,
            'para_pct': para_p,
            'paraphrase_pct': para_p,
            'paraphrase_similarity': para_p,
            'problematic_pct': prob_p,
            'problematic_similarity': prob_p,
            'cited_pct': cited_p,
            'excluded_similarity': cited_p,
            'total_words': full_data.get('total_words', 0),
            'eligible_words': full_data.get('eligible_words', full_data.get('coverage_denominator_tokens', 0)),
            'excluded_words': full_data.get('excluded_words', max(0, full_data.get('total_words', 0) - full_data.get('eligible_words', full_data.get('coverage_denominator_tokens', 0)))),
            'matched_eligible_words': full_data.get('matched_eligible_words', full_data.get('coverage_numerator_tokens', 0)),
            'primary_similarity_pct': full_data.get('primary_similarity_pct', overall_p),
            'copied_words': full_data.get('copied_words', 0),
            'paraphrase_words': full_data.get('paraphrased_words', full_data.get('paraphrase_words', 0)),
            'cited_words': full_data.get('cited_words', 0),
            'problematic_words': full_data.get('problematic_words', 0),
            'rejected_history_pct': full_data.get('rejected_history_pct', 0),
            'rejected_history_words': full_data.get('rejected_history_words', 0),
            'rejected_history_matches_count': full_data.get('rejected_history_matches_count', 0),
            'rejected_history_sources': full_data.get('rejected_history_sources', []),
            'total_pages': full_data.get('total_pages', 0),
            'plagiarized_words': full_data.get('plagiarized_words', 0),
            'plagiarized_pages': full_data.get('plagiarized_pages', 0),
            'status': rep.status or derive_legacy_status(rep.scan_status, rep.review_status),
            'scan_status': rep.scan_status or 'completed',
            'review_status': rep.review_status or 'pending_review',
            'scan_status_label': SCAN_STATUS_LABELS_AR.get(rep.scan_status or 'completed', rep.scan_status or 'completed'),
            'review_status_label': REVIEW_STATUS_LABELS_AR.get(rep.review_status or 'pending_review', rep.review_status or 'pending_review'),
            'file_path': rep.file_path,
            'submitted_by': rep.submitted_by,
            'submitted_notes': rep.submitted_notes,
            'date': full_data.get('date', full_data.get('scan_date', '')),
            'scan_date': full_data.get('scan_date', full_data.get('date', '')),
            'created_at': rep.created_at.strftime('%Y-%m-%d %H:%M') if rep.created_at else '',
            'matched_count': len(matched_segs),
            'evidence_total_count': len(matched_segs),
            'total_segments_count': len(all_segments),
            'sources_count': len(sources_list),
            'matched_sources_count': len(sources_list),
            'top_sources': top_sources,
            'technical_audit': technical_audit_data,
            'thesis_parts': thesis_parts,
            'cheating': full_data.get('cheating', {}),
            'page_limit_alert': full_data.get('page_limit_alert', {}),
            'ai_analysis': full_data.get('ai_analysis', {}),
            'experimental_ai_analysis': full_data.get('experimental_ai_analysis'),
            'academic_sections': full_data.get('academic_sections', []),
            'academic_exclusions': full_data.get('academic_exclusions'),
            'plagiarism_analysis': full_data.get('plagiarism_analysis', {'status': rep.scan_status or 'completed'}),
            'settings_snapshot': full_data.get('settings_snapshot', {}),
            'is_combined_thesis': full_data.get('is_combined_thesis', False),
            'thesis_id': rep.thesis_id or full_data.get('thesis_id'),
            'thesis_part_id': full_data.get('thesis_part_id'),
            'part_summaries': full_data.get('part_summaries', []),
            'file_count': full_data.get('file_count', 1),
            'file_names': full_data.get('file_names', []),
            'file_page_ranges': full_data.get('file_page_ranges', []),
            'publication_year': full_data.get('publication_year'),
            'department': full_data.get('department'),
            'ocr_mode': full_data.get('ocr_mode', 'accurate'),
            'research_id': rep.research_id,
            'scan_execution_id': rep.scan_execution_id or rep.id,
            'revision_number': rep.revision_number or 1,
            'supersedes_report_id': rep.supersedes_report_id,
            'artifact_status': rep.artifact_status or 'draft',
            'finalization_hash': rep.finalization_hash or '',
            'finalized_at': rep.finalized_at.strftime('%Y-%m-%d %H:%M') if rep.finalized_at else None,
            'finalized_by': rep.finalized_by or '',
            'void_reason': rep.void_reason or '',
            'voided_by': rep.voided_by or '',
            'voided_at': rep.voided_at.strftime('%Y-%m-%d %H:%M') if rep.voided_at else None
        }

        # جلب الرقم المرجعي للبحث المرتبط
        from app.models.research_schema import Research
        res = None
        if rep.research_id:
            res = session.query(Research).filter(Research.id == rep.research_id).first()
        if not res:
            res = session.query(Research).filter(Research.report_id == report_id).first()

        if res and res.reference_number:
            summary['reference_number'] = res.reference_number
            summary['research_reference_number'] = res.reference_number
            summary['research_id'] = res.id
        elif not summary.get('reference_number'):
            summary['reference_number'] = full_data.get('reference_number', full_data.get('research_reference_number', ''))
        if res:
            summary['batch_id'] = res.batch_id or full_data.get('batch_id')

        from app.services import snapshot_service
        summary['snapshot'] = snapshot_service.get_report_snapshot(report_id)

        return summary


def _merge_adjacent_evidence(segments: list[dict]) -> list[dict]:
    """Merge consecutive matches that belong to the same source passage.

    Detection still scores atomic segments so percentages stay mathematically
    stable.  The evidence layer presents adjacent atoms as one readable block.
    """
    merged: list[dict] = []
    for original in segments:
        current = dict(original)
        current_text = current.get('text') or current.get('suspect_text') or ''
        source_text = current.get('matched_text') or current.get('source_text') or ''
        current['member_texts'] = list(current.get('member_texts') or [current_text])
        current['source_member_texts'] = list(current.get('source_member_texts') or [source_text])
        current['evidence_segment_count'] = int(current.get('evidence_segment_count') or 1)

        previous = merged[-1] if merged else None
        current_source_key = current.get('source_id') or current.get('source_title')
        is_match = bool(current_source_key) and (
            current.get('status') in ('copied', 'paraphrased', 'cited')
            or current.get('source_id') is not None
        )
        same_block = is_match and bool(previous) and all((
            str(previous.get('source_id') or previous.get('source_title')) == str(current_source_key),
            previous.get('page_number') == current.get('page_number'),
            previous.get('source_page') == current.get('source_page'),
            previous.get('status') == current.get('status'),
            previous.get('file_index') == current.get('file_index'),
            previous.get('part_id') == current.get('part_id'),
            previous.get('source_segment_number') is None
            or current.get('source_segment_number') is None
            or current.get('source_segment_number') == previous.get('source_segment_number') + 1,
        ))
        if not same_block:
            merged.append(current)
            continue

        previous_words = max(1, len((previous.get('text') or '').split()))
        current_words = max(1, len(current_text.split()))
        total_words = previous_words + current_words
        previous_score = float(previous.get('score') or (float(previous.get('pct') or 0) / 100))
        current_score = float(current.get('score') or (float(current.get('pct') or 0) / 100))
        previous['score'] = round(
            ((previous_score * previous_words) + (current_score * current_words)) / total_words,
            4,
        )
        previous['pct'] = min(100, round(previous['score'] * 100))
        previous['text'] = ' '.join(filter(None, [previous.get('text', '').strip(), current_text.strip()]))
        previous['matched_text'] = ' '.join(filter(None, [previous.get('matched_text', '').strip(), source_text.strip()]))
        previous['member_texts'].extend(current['member_texts'])
        previous['source_member_texts'].extend(current['source_member_texts'])
        previous['evidence_segment_count'] += current['evidence_segment_count']
        previous['source_segment_number'] = current.get('source_segment_number', previous.get('source_segment_number'))

    return merged


def get_report_evidence_paginated(
    report_id: str,
    page: int = 1,
    page_size: int = 25,
    match_type: Optional[str] = None,
    source_id: Optional[int] = None,
    source_title: Optional[str] = None,
    part_id: Optional[int] = None,
    page_number: Optional[int] = None,
    min_pct: Optional[float] = None,
    query: Optional[str] = None,
    group_by_source: bool = False
) -> dict:
    """استرجاع شواهد التطابق مفلترة ومقسمة حسب الصفحة مع دعم البحث والتجميع."""
    import math
    page = max(1, int(page or 1))
    page_size = max(1, min(int(page_size or 25), 100))

    with get_session() as session:
        rep = session.query(LegacyReport).filter(LegacyReport.id == report_id).first()
        if not rep:
            return {'items': [], 'total_items': 0, 'total_count': 0, 'total_pages': 0, 'page': page, 'page_size': page_size}
        try:
            full_data = json.loads(rep.report_json)
        except Exception:
            return {'items': [], 'total_items': 0, 'total_count': 0, 'total_pages': 0, 'page': page, 'page_size': page_size}

        all_segments = full_data.get('segments') or full_data.get('matches') or []
        # استخراج الشواهد المتطابقة فقط
        evidence_blocks = _merge_adjacent_evidence(all_segments)
        matched_segs = [s for s in evidence_blocks if s.get('status') in ('copied', 'paraphrased', 'cited') or s.get('source_id') is not None or s.get('match_type') in ('direct', 'paraphrase', 'exact', 'EXACT', 'PARAPHRASE', 'excluded_quote')]

        # تطبيق الفلاتر
        filtered = []
        for s in matched_segs:
            st = s.get('status', '')
            mt = (s.get('match_type') or '').lower()

            # فلتر نوع التطابق
            if match_type and match_type != 'all':
                mt_clean = match_type.lower().strip()
                if mt_clean in ('copied', 'exact', 'direct', 'نسخ مباشر') and st not in ('copied',) and mt not in ('exact', 'direct'):
                    continue
                elif mt_clean in ('paraphrased', 'paraphrase', 'إعادة صياغة') and st not in ('paraphrased',) and mt not in ('paraphrase',):
                    continue
                elif mt_clean in ('cited', 'اقتباس موثق', 'excluded_quote') and st not in ('cited',) and not s.get('is_cited') and mt not in ('excluded_quote', 'cited'):
                    continue

            # فلتر المصدر
            if source_id is not None and str(s.get('source_id')) != str(source_id):
                continue
            if source_title and source_title.strip():
                if source_title.strip().lower() not in (s.get('source_title') or '').lower():
                    continue

            # فلتر الجزء
            if part_id is not None and s.get('part_id') != part_id and s.get('file_index') != part_id:
                continue

            # فلتر رقم الصفحة
            p_num = s.get('page_number') or s.get('suspect_page')
            if page_number is not None and p_num != page_number:
                continue

            # فلتر الحد الأدنى لنسبة التطابق
            if min_pct is not None and float(min_pct) > 0:
                pct_val = s.get('similarity', s.get('pct', 0)) or (s.get('score', 0) * 100)
                if float(pct_val) < float(min_pct):
                    continue

            # فلتر البحث النصي
            if query and query.strip():
                q_lower = query.strip().lower()
                text_match = q_lower in (s.get('text') or s.get('suspect_text') or '').lower()
                src_match = q_lower in (s.get('matched_text') or s.get('source_text') or '').lower()
                title_match = q_lower in (s.get('source_title') or '').lower()
                author_match = q_lower in (s.get('source_author') or '').lower()
                if not (text_match or src_match or title_match or author_match):
                    continue

            filtered.append(s)

        total_items = len(filtered)
        total_pages = math.ceil(total_items / page_size) if total_items > 0 else 1

        start_idx = (page - 1) * page_size
        end_idx = start_idx + page_size
        page_items = filtered[start_idx:end_idx]

        # تجميع المصادر إذا طلب العميل ذلك
        if group_by_source:
            from collections import defaultdict
            src_groups = defaultdict(list)
            for item in filtered:
                src_key = str(item.get('source_id') or item.get('source_title') or 'unknown')
                src_groups[src_key].append(item)
            
            grouped_items = []
            for k, grp_matches in src_groups.items():
                first = grp_matches[0]
                grouped_items.append({
                    'source_id': first.get('source_id'),
                    'source_report_id': first.get('source_report_id'),
                    'source_title': first.get('source_title', 'مرجع غير محدد'),
                    'source_author': first.get('source_author', 'غير محدد'),
                    'match_count': len(grp_matches),
                    'matches_count': len(grp_matches),
                    'matches': grp_matches,
                    'sample_matches': grp_matches[:3]
                })
            
            # ترقيم المجموعات
            grp_total = len(grouped_items)
            grp_pages = math.ceil(grp_total / page_size) if grp_total > 0 else 1
            grp_slice = grouped_items[start_idx:end_idx]
            
            return {
                'items': grp_slice,
                'total_items': grp_total,
                'total_count': grp_total,
                'total_pages': grp_pages,
                'page': page,
                'page_size': page_size,
                'grouped': True,
                'grouped_summary': grp_slice
            }

        return {
            'items': page_items,
            'total_items': total_items,
            'total_count': total_items,
            'total_pages': total_pages,
            'page': page,
            'page_size': page_size,
            'grouped': False,
            'grouped_summary': None
        }


def get_report_sources_paginated(
    report_id: str,
    page: int = 1,
    page_size: int = 25,
    query: Optional[str] = None
) -> dict:
    """استرجاع مصادر التقرير المرجعية مع دعم الترقيم والبحث."""
    import math
    page = max(1, int(page or 1))
    page_size = max(1, min(int(page_size or 25), 100))

    with get_session() as session:
        source_column = LegacyReport.report_json
        sqlite = session.get_bind().dialect.name == 'sqlite'
        if sqlite:
            from sqlalchemy import case
            source_column = case(
                (func.json_valid(LegacyReport.report_json) == 1,
                 func.json_extract(LegacyReport.report_json, '$.sources')),
                else_='[]',
            )
        stored = session.query(source_column).filter(LegacyReport.id == report_id).scalar()
        try:
            sources = json.loads(stored or ('[]' if sqlite else '{}'))
            if not sqlite:
                sources = sources.get('sources', [])
            if not isinstance(sources, list):
                sources = []
        except (TypeError, ValueError):
            sources = []

        for s in sources:
            if 'match_count' not in s:
                s['match_count'] = s.get('matches_count', s.get('matched_words', 1))

        if query and query.strip():
            q_lower = query.strip().lower()
            sources = [s for s in sources if q_lower in (s.get('title') or s.get('source_title') or '').lower() or q_lower in (s.get('author') or s.get('source_author') or '').lower()]

        total_items = len(sources)
        total_pages = math.ceil(total_items / page_size) if total_items > 0 else 1

        start_idx = (page - 1) * page_size
        end_idx = start_idx + page_size
        page_items = sources[start_idx:end_idx]

        return {
            'items': page_items,
            'total_items': total_items,
            'total_count': total_items,
            'total_pages': total_pages,
            'page': page,
            'page_size': page_size
        }


def get_report_page_evidence(
    report_id: str,
    page_number: int,
    part_id: Optional[int] = None
) -> dict:
    """استرجاع نصوص وشواهد صفحة محددة فقط لعارض المستند عند الطلب (Page-Scoped Rendering)."""
    with get_session() as session:
        rep = session.query(LegacyReport).filter(LegacyReport.id == report_id).first()
        if not rep:
            return {'page_number': page_number, 'segments': [], 'matches': [], 'matched_count': 0}
        try:
            full_data = json.loads(rep.report_json)
        except Exception:
            return {'page_number': page_number, 'segments': [], 'matches': [], 'matched_count': 0}

        all_segments = full_data.get('segments') or full_data.get('matches') or []
        page_segs = []
        for s in all_segments:
            p_num = s.get('page_number') or s.get('suspect_page')
            if p_num == page_number:
                if part_id is not None and s.get('part_id') != part_id and s.get('file_index') != part_id:
                    continue
                page_segs.append(s)

        page_segs = _merge_adjacent_evidence(page_segs)
        matched_count = sum(1 for s in page_segs if s.get('status') in ('copied', 'paraphrased', 'cited') or s.get('match_type') in ('direct', 'paraphrase', 'exact', 'EXACT', 'PARAPHRASE', 'excluded_quote'))
        return {
            'page_number': page_number,
            'part_id': part_id,
            'segments': page_segs,
            'matches': page_segs,
            'matched_count': matched_count
        }


