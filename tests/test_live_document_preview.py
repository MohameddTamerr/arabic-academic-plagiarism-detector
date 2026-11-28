# -*- coding: utf-8 -*-
"""Unit tests for live progressive document review via /api/pdf/task/<task_id>."""
import io
import json
import pytest
from pathlib import Path
import fitz
import docx

from app import create_app
from app.models.schema import JobRecord
from app.repositories import base_repo, report_repo
from app.services import job_queue_service as queue, scan_service


@pytest.fixture
def app_client(tmp_path):
    app = create_app()
    app.config.update(TESTING=True, STRICT_AUTH=False)
    with app.test_client() as client:
        yield client


@pytest.fixture
def sample_pdf(tmp_path):
    pdf_path = tmp_path / "sample_review.pdf"
    doc = fitz.open()
    for i in range(3):
        page = doc.new_page(width=595, height=842)
        page.insert_text((50, 100), f"الصفحة رقم {i + 1} من مستند الفحص التجريبي للاختبار.")
    doc.save(str(pdf_path))
    doc.close()
    return str(pdf_path)


@pytest.fixture
def sample_docx(tmp_path):
    docx_path = tmp_path / "sample_review.docx"
    doc = docx.Document()
    doc.add_paragraph("فقرة اختبارية في مستند وورد لتأكيد دعم معاينة ملفات DOCX في عارض راصد المباشر.")
    doc.save(str(docx_path))
    return str(docx_path)


def test_task_pdf_preview_endpoints(app_client, sample_pdf):
    # Enqueue a scan job
    job_id, error = queue.enqueue_job(
        'scan',
        payload={'file_path': sample_pdf, 'title': 'بحث تجريبي للمعاينة', 'author': 'باحث'},
        requested_by='owner',
        max_attempts=1
    )
    assert error is None
    report_repo.create_scan_job(job_id, 'sample_review.pdf', 'بحث تجريبي للمعاينة', 'باحث')

    # Test /api/pdf/task/<job_id>/info
    res_info = app_client.get(f'/api/pdf/task/{job_id}/info')
    assert res_info.status_code == 200
    info_data = res_info.get_json()
    assert info_data['page_count'] == 3
    assert 'coordinates_available' in info_data

    # Test /api/pdf/task/<job_id>/page?page=1
    res_page1 = app_client.get(f'/api/pdf/task/{job_id}/page?page=1')
    assert res_page1.status_code == 200
    assert res_page1.mimetype == 'image/png'
    assert len(res_page1.data) > 100

    # Test /api/pdf/task/<job_id>/page?page=2
    res_page2 = app_client.get(f'/api/pdf/task/{job_id}/page?page=2')
    assert res_page2.status_code == 200
    assert res_page2.mimetype == 'image/png'

    # Test /api/pdf/task/<job_id>/highlights while scanning (should return empty list safely)
    res_hl = app_client.get(f'/api/pdf/task/{job_id}/highlights?page=1')
    assert res_hl.status_code == 200
    assert res_hl.get_json() == {'highlights': []}

    # Clean up
    with base_repo.get_session() as session:
        session.query(JobRecord).filter_by(id=job_id).delete()
        session.commit()


def test_task_docx_preview_endpoints(app_client, sample_docx):
    job_id, error = queue.enqueue_job(
        'scan',
        payload={'file_path': sample_docx, 'title': 'بحث وورد للمعاينة', 'author': 'باحث'},
        requested_by='owner',
        max_attempts=1
    )
    assert error is None
    report_repo.create_scan_job(job_id, 'sample_review.docx', 'بحث وورد للمعاينة', 'باحث')

    res_info = app_client.get(f'/api/pdf/task/{job_id}/info')
    assert res_info.status_code == 200
    info_data = res_info.get_json()
    assert info_data['page_count'] >= 1

    res_page = app_client.get(f'/api/pdf/task/{job_id}/page?page=1')
    assert res_page.status_code == 200
    assert res_page.mimetype == 'image/png'

    with base_repo.get_session() as session:
        session.query(JobRecord).filter_by(id=job_id).delete()
        session.commit()
