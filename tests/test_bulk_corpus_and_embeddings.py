# -*- coding: utf-8 -*-
"""
الاختبارات الشاملة لمنظومة المكتبة المرجعية للأبحاث والتضمينات الدائمة (Phase 20 - Permanent Bulk Corpus & Embeddings):
1. التحقق من التخزين التراكمي لمتجهات التضمين (Incremental Embedding Store) وعدم إعادة الحساب.
2. التحقق من محرك الاسترجاع الهجين على القرص (Disk-Backed FTS5 + Semantic Vector Dot Product + RRF).
3. التحقق من حماية استخراج حزم ZIP ضد هجمات مسار الملفات (Zip-Slip Path Traversal Protection).
4. التحقق من مرونة خدمة الاستيراد الدفعي وعزل الأخطاء واكتشاف التكرار (Batch Ingestion Resilience & Duplicate Detection).
5. التحقق من واجهات برمجة التطبيقات وصلاحيات المستخدمين (Corpus Library Routes & RBAC).
"""

import os
import io
import json
import zipfile
import pytest
import numpy as np
from datetime import datetime
from sqlalchemy import text

from app import create_app
from app.repositories import base_repo
from app.services.embedding_store_service import embedding_store_service
from app.services.bulk_import_service import bulk_import_service
from plagiarism_detector.detection.disk_retrieval_engine import DiskRetrievalEngine
from app.models.schema import Document, DocumentSegment, PassageEmbedding, BulkImportBatch, BulkImportItem


@pytest.fixture
def test_app():
    app = create_app()
    app.config['TESTING'] = True
    return app


@pytest.fixture
def auth_admin_client(test_app):
    client = test_app.test_client()
    with client.session_transaction() as sess:
        sess['user_id'] = 1
        sess['username'] = 'admin'
        sess['role'] = 'system_admin'
        sess['authenticated'] = True
        sess['runtime_id'] = test_app.config['AUTH_RUNTIME_ID']
    return client


@pytest.fixture
def auth_employee_client(test_app):
    client = test_app.test_client()
    with client.session_transaction() as sess:
        sess['user_id'] = 2
        sess['username'] = 'emp'
        sess['role'] = 'employee'
        sess['authenticated'] = True
        sess['runtime_id'] = test_app.config['AUTH_RUNTIME_ID']
    return client


def test_bulk_import_stream_sends_json_progress_and_completion(auth_admin_client, monkeypatch):
    from app.services import bulk_import_service as imports

    client = auth_admin_client
    assert client.get('/api/corpus/bulk-import/missing/stream').status_code == 404
    batch_id = imports.create_import_batch('SSE regression')
    initial = imports.get_batch_status(batch_id)
    active = {**initial, 'status': 'running', 'total_files': 1, 'current_file': 'study.pdf'}
    finished = {**active, 'status': 'completed', 'imported_count': 1, 'progress_pct': 100.0}
    updates = iter((active, finished))
    monkeypatch.setattr(imports, 'get_batch_status', lambda batch_id, *, include_items: next(updates))
    monkeypatch.setattr('app.routes.corpus_library_routes.time.sleep', lambda _: None)

    response = client.get(f'/api/corpus/bulk-import/{batch_id}/stream')
    assert response.status_code == 200
    assert response.mimetype == 'text/event-stream'
    assert 'Connection' not in response.headers
    events = [json.loads(line.removeprefix('data: ')) for line in response.text.splitlines() if line]
    assert [event['type'] for event in events] == ['progress', 'progress', 'complete']
    assert events[0]['processed'] == 0 and events[0]['current_file'] == 'study.pdf'
    assert events[1]['processed'] == events[1]['total'] == events[1]['success'] == 1
    assert events[-1]['batch']['status'] == 'completed'


# ─────────────────────────────────────────────────────────────────────────────
# 1. اختبار التخزين التراكمي لمتجهات التضمين وعدم إعادة الحساب
# ─────────────────────────────────────────────────────────────────────────────

def test_incremental_embedding_persistence():
    """التحقق من أن إضافة مقاطع جديدة لا تعيد حساب المقاطع السابقة إطلاقاً."""
    with base_repo.engine.connect() as conn:
        # إنشاء مرجع أول بمقطعين
        conn.execute(text("""
            INSERT INTO documents (reference_id, title, author, category, current_status, created_at, indexing_status)
            VALUES ('REF-TEST-001', 'بحث القانون الإداري والرقابة القضائية', 'د. أحمد محمود', 'قانون', 'active', CURRENT_TIMESTAMP, 'indexed')
        """))
        doc1_id = conn.execute(text("SELECT id FROM documents WHERE reference_id = 'REF-TEST-001'")).scalar()

        conn.execute(text("""
            INSERT INTO document_segments (document_id, segment_number, page_number, word_count, raw_text, normalized_text)
            VALUES
            (:doc_id, 0, 1, 15, 'تخضع القرارات الإدارية لرقابة القضاء الإداري لحماية الحقوق والحريات العامة.', 'تخضع القرارات الادارية لرقابة القضاء الاداري لحماية الحقوق والحريات العامة'),
            (:doc_id, 1, 1, 14, 'يشترط لقبول دعوى الإلغاء أن يكون القرار نهائياً ومؤثراً في المركز القانوني.', 'يشترط لقبول دعوى الالغاء ان يكون القرار نهائيا ومؤثرا في المركز القانوني')
        """), {'doc_id': doc1_id})

        seg_rows_1 = conn.execute(text("SELECT id, raw_text FROM document_segments WHERE document_id = :doc_id"), {'doc_id': doc1_id}).fetchall()
        seg_ids_1 = [r[0] for r in seg_rows_1]
        texts_1 = [r[1] for r in seg_rows_1]
        conn.commit()

    # 1. حساب وتخزين تضمينات المستند الأول
    stored_count_1 = embedding_store_service.ensure_segments_embedded(
        segments=list(zip(seg_ids_1, texts_1)),
        document_id=doc1_id
    )
    assert stored_count_1 == 2

    # التحقق من وجود التضمينات كـ BLOB في قاعدة البيانات
    with base_repo.engine.connect() as conn:
        embeddings_db_1 = conn.execute(text("""
            SELECT segment_id, embedding, embedding_hash FROM passage_embeddings WHERE document_id = :doc_id
        """), {'doc_id': doc1_id}).fetchall()
        assert len(embeddings_db_1) == 2
        blobs_before = {r[0]: (r[1], r[2]) for r in embeddings_db_1}

    # 2. إضافة مستند ثانٍ بمقطع واحد
    with base_repo.engine.connect() as conn:
        conn.execute(text("""
            INSERT INTO documents (reference_id, title, author, category, current_status, created_at, indexing_status)
            VALUES ('REF-TEST-002', 'المسؤولية الجنائية للشركات الرقمية', 'د. منى سعيد', 'قانون جنائي', 'active', CURRENT_TIMESTAMP, 'indexed')
        """))
        doc2_id = conn.execute(text("SELECT id FROM documents WHERE reference_id = 'REF-TEST-002'")).scalar()

        conn.execute(text("""
            INSERT INTO document_segments (document_id, segment_number, page_number, word_count, raw_text, normalized_text)
            VALUES (:doc_id, 0, 1, 12, 'تتحمل الشركات التجارية المسؤولية الجزائية عن الجرائم المرتكبة باسمها.', 'تتحمل الشركات التجارية المسؤولية الجزائية عن الجرائم المرتكبة باسمها')
        """), {'doc_id': doc2_id})

        seg_rows_2 = conn.execute(text("SELECT id, raw_text FROM document_segments WHERE document_id = :doc_id"), {'doc_id': doc2_id}).fetchall()
        seg_ids_2 = [r[0] for r in seg_rows_2]
        texts_2 = [r[1] for r in seg_rows_2]
        conn.commit()

    # 3. حساب وتخزين تضمينات المستند الثاني
    stored_count_2 = embedding_store_service.ensure_segments_embedded(
        segments=list(zip(seg_ids_2, texts_2)),
        document_id=doc2_id
    )
    assert stored_count_2 == 1

    # 4. التحقق القاطع: متجهات المستند الأول لم تتغير ولم تُعد كتابتها (تطابق البايتات والبصمة)
    with base_repo.engine.connect() as conn:
        embeddings_db_after = conn.execute(text("""
            SELECT segment_id, embedding, embedding_hash FROM passage_embeddings WHERE document_id = :doc_id
        """), {'doc_id': doc1_id}).fetchall()
        for r in embeddings_db_after:
            seg_id = r[0]
            blob_after = r[1]
            hash_after = r[2]
            assert seg_id in blobs_before
            assert blob_after == blobs_before[seg_id][0], "يجب أن تكون التضمينات متطابقة تماماً دون إعادة توليد"
            assert hash_after == blobs_before[seg_id][1]

    # 5. استرجاع مصفوفة المتجهات الكاملة والتحقق من احتوائها على كافة الفقرات النشطة
    matrix, metadata, shape = embedding_store_service.get_active_corpus_embeddings(force_refresh=True)
    assert matrix.shape[0] >= 3
    assert matrix.shape[1] in (384, 768)
    # التحقق من أن المتجهات طبيعية L2-normalized
    norms = np.linalg.norm(matrix[:3].astype(np.float32), axis=1)
    np.testing.assert_allclose(norms, 1.0, atol=1e-2)


# ─────────────────────────────────────────────────────────────────────────────
# 2. اختبار محرك الاسترجاع الهجين FTS5 + Semantic Dot Product
# ─────────────────────────────────────────────────────────────────────────────

def test_disk_retrieval_fts5_and_semantic():
    """التحقق من قدرة المحرك على العثور على المرشحين لفظياً ودلالياً ودمجهم عبر RRF."""
    from plagiarism_detector.detection.hybrid_retrieval import reciprocal_rank_fusion
    engine = DiskRetrievalEngine()

    # فهرسة فقرات الاختبار في جدول FTS5
    with base_repo.engine.connect() as conn:
        conn.execute(text("""
            INSERT INTO document_segments_fts (segment_id, document_id, page_number, segment_number, raw_text, normalized_text)
            VALUES
            (1001, 1, 1, 0, 'عقود التجارة الإلكترونية وحماية المستهلك في البيئة الرقمية الذكية', 'عقود التجارة الالكترونية وحماية المستهلك في البيئة الرقمية الذكية'),
            (1002, 1, 1, 1, 'التنظيم القانوني للذكاء الاصطناعي والمسؤولية المدنية عن أخطاء الخوارزميات', 'التنظيم القانوني للذكاء الاصطناعي والمسؤولية المدنية عن اخطاء الخوارزميات')
        """))
        conn.commit()

    # فحص الاسترجاع اللفظي FTS5
    lexical_hits = engine.search_lexical_candidates("التجارة الإلكترونية المستهلك", top_k=5)
    assert len(lexical_hits) >= 1
    found_ids = [h[0] for h in lexical_hits]
    assert 1001 in found_ids

    # فحص دمج المرشحين RRF
    rrf_candidates = reciprocal_rank_fusion(
        ranked_lists={'lexical': [1001, 1002], 'semantic': [1002, 1001]},
        rrf_k=60
    )
    assert len(rrf_candidates) == 2
    assert rrf_candidates[0] in (1001, 1002)
    # rrf_candidates is list of segment IDs


# ─────────────────────────────────────────────────────────────────────────────
# 3. اختبار الحماية ضد هجمات Zip-Slip في حزم الأرشيف
# ─────────────────────────────────────────────────────────────────────────────

def test_safe_zip_import_and_zip_slip_prevention(tmp_path):
    """التحقق من أن فك حزم ZIP يرفض أي ملف يحتوي على مسار اختراق نسبي Zip-Slip."""
    malicious_zip_path = tmp_path / "malicious.zip"

    # إنشاء ملف ZIP يحتوي على مسار يخرج خارج المجلد الهدف
    with zipfile.ZipFile(malicious_zip_path, 'w') as zf:
        zf.writestr('../../evil_payload.txt', 'malicious code outside sandbox')
        zf.writestr('legit_paper.txt', 'بحث أكاديمي مشروع')

    extract_dest = tmp_path / "extracted"
    extract_dest.mkdir()

    # يجب أن يتم استخراج الملف السليم وتجاهل أو رفض المسار الخبيث دون كتابته خارج extract_dest
    extracted_files = bulk_import_service._safe_extract_zip(malicious_zip_path, extract_dest)

    # التحقق من عدم وجود أي ملف خارج extract_dest
    escaped_file = tmp_path / "evil_payload.txt"
    assert not escaped_file.exists(), "ثغرة Zip-Slip: تم كتابة الملف خارج المجلد المسموح به!"


# ─────────────────────────────────────────────────────────────────────────────
# 4. اختبار مرونة الاستيراد الدفعي وعزل الأخطاء واكتشاف التكرار
# ─────────────────────────────────────────────────────────────────────────────

def test_bulk_import_service_resilience_and_duplicates(tmp_path):
    """التحقق من أن خدمة الاستيراد تواصل العمل حتى عند وجود ملفات معطوبة أو مكررة."""
    # 1. إنشاء ملف PDF أو نص تجريبي سليم
    file1 = tmp_path / "valid_research.docx"
    file1.write_bytes(b"PK\x03\x04" + b"\x00" * 200) # Simple binary mock

    # 2. إنشاء دفعة استيراد
    batch = bulk_import_service.create_batch(
        batch_name="اختبار الدفعة التجريبية",
        source_type="files",
        total_files=2,
        created_by="admin",
        department="القانون المقارن"
    )
    assert batch.batch_id.startswith("bib-") or len(batch.batch_id) >= 10

    # فحص التحقق من التكرار عبر البصمة
    fake_hash = "a" * 64
    assert not bulk_import_service.check_duplicate(fake_hash)

    # تسجيل عنصر فاشل والتحقق من عدم توقف الدفعة
    item_id = bulk_import_service.record_item_result(
        batch_id=batch.batch_id,
        filename="corrupted.pdf",
        status="failed",
        file_format="pdf",
        file_size=1024,
        file_hash=fake_hash,
        error_message="ملف تالف أو غير صالح للقراءة"
    )
    assert item_id > 0

    # إغلاق الدفعة والتحقق من حالتها
    completed_batch = bulk_import_service.finalize_batch(batch.batch_id)
    assert completed_batch.failed_files == 1
    assert completed_batch.status == "completed_with_errors"


# ─────────────────────────────────────────────────────────────────────────────
# 5. اختبار واجهات برمجة التطبيقات وصلاحيات RBAC للمكتبة المرجعية
# ─────────────────────────────────────────────────────────────────────────────

def test_corpus_library_api_routes(auth_admin_client, auth_employee_client):
    """التحقق من استجابة واجهات المكتبة وصلاحيات الأدوار المؤسسية."""
    # 1. استعراض المكتبة للمسؤول
    res = auth_admin_client.get('/api/corpus/library?page=1&per_page=10')
    assert res.status_code == 200
    data = res.get_json()
    assert data['success'] is True
    assert 'items' in data
    assert 'stats' in data
    assert 'total_docs' in data['stats']
    assert 'total_passages' in data['stats']
    assert 'total_embeddings' in data['stats']

    # 2. استعراض البطاقة التفصيلية لمرجع موجود
    with base_repo.engine.connect() as conn:
        doc_id = conn.execute(text("SELECT id FROM documents LIMIT 1")).scalar()

    if doc_id:
        res_detail = auth_admin_client.get(f'/api/corpus/reference/{doc_id}')
        assert res_detail.status_code == 200
        detail_data = res_detail.get_json()
        assert detail_data['success'] is True
        assert 'reference' in detail_data
        assert detail_data['reference']['id'] == doc_id
        assert 'sample_segments' in detail_data

    # 3. سجل دفعات الاستيراد
    res_batches = auth_admin_client.get('/api/corpus/import-batches')
    assert res_batches.status_code == 200
    batches_data = res_batches.get_json()
    assert batches_data['success'] is True
    assert 'batches' in batches_data

    # 4. إعادة الفهرسة تتطلب صلاحية إدارة الكوربس
    res_reindex_emp = auth_employee_client.post('/api/corpus/reindex')
    assert res_reindex_emp.status_code in (401, 403), "الموظف العادي يجب ألا يملك صلاحية إعادة الفهرسة"
