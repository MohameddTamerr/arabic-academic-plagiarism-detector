from pathlib import Path

import fitz
from flask import Flask

from app.routes import pdf_routes
from app.services import document_preview_service


def _make_text_pdf(path: Path) -> None:
    document = fitz.open()
    page = document.new_page(width=300, height=400)
    page.insert_text((40, 80), "unique evidence text", fontsize=12)
    document.save(path)
    document.close()


def test_highlight_payload_exposes_pdf_coordinate_space(tmp_path, monkeypatch):
    pdf_path = tmp_path / "source.pdf"
    _make_text_pdf(pdf_path)
    segment = {
        "status": "copied",
        "text": "unique evidence text",
        "page_number": 1,
    }
    monkeypatch.setattr(
        pdf_routes.report_repo,
        "get_report_page_evidence",
        lambda **_kwargs: {"segments": [segment]},
    )

    app = Flask(__name__)
    with app.test_request_context("/"):
        with fitz.open(pdf_path) as document:
            payload = pdf_routes._get_page_highlights(
                "report", "report-1", 1, document[0], 1
            ).get_json()

    assert len(payload["highlights"]) == 1
    highlight = payload["highlights"][0]
    assert highlight["page_width"] == 300
    assert highlight["page_height"] == 400


def test_original_segment_with_match_type_is_not_highlighted(tmp_path, monkeypatch):
    pdf_path = tmp_path / "original.pdf"
    _make_text_pdf(pdf_path)
    segment = {
        "status": "original",
        "match_type": "ORIGINAL",
        "text": "unique evidence text",
        "pct": 0,
        "page_number": 1,
    }
    monkeypatch.setattr(
        pdf_routes.report_repo,
        "get_report_page_evidence",
        lambda **_kwargs: {"segments": [segment]},
    )

    app = Flask(__name__)
    with app.test_request_context("/"):
        with fitz.open(pdf_path) as document:
            payload = pdf_routes._get_page_highlights(
                "report", "report-1", 1, document[0], 1
            ).get_json()

    assert payload["highlights"] == []


def test_highlight_export_reads_document_evidence_and_filters_file(tmp_path, monkeypatch):
    pdf_path = tmp_path / "source.pdf"
    _make_text_pdf(pdf_path)
    segments = [
        {
            "status": "copied",
            "text": "unique evidence text",
            "page_number": "1",
            "file_index": 0,
        },
        {
            "status": "cited",
            "text": "unique evidence text",
            "page_number": 1,
            "file_index": 1,
        },
    ]
    monkeypatch.setattr(
        pdf_routes.report_repo,
        "get_report",
        lambda _report_id: {"segments": segments},
    )

    app = Flask(__name__)
    with app.test_request_context("/?file_index=0"):
        response = pdf_routes._export_highlighted_pdf(
            "report", "report-1", pdf_path
        )
        response.direct_passthrough = False
        exported_bytes = response.get_data()

    exported = fitz.open(stream=exported_bytes, filetype="pdf")
    try:
        annotations = list(exported[0].annots() or [])
    finally:
        exported.close()

    assert len(annotations) == 1


def test_pdfium_fallback_serves_info_and_page_for_valid_pdf(tmp_path):
    pdf_path = tmp_path / "source.pdf"
    _make_text_pdf(pdf_path)
    app = Flask(__name__)

    with app.test_request_context("/?page=1"):
        info = pdf_routes._serve_pdf_with_pdfium(pdf_path, "info").get_json()
        page_response = pdf_routes._serve_pdf_with_pdfium(pdf_path, "page")

    assert info == {"coordinates_available": False, "page_count": 1}
    assert page_response.mimetype == "image/png"
    assert page_response.get_data().startswith(b"\x89PNG\r\n\x1a\n")


def test_pdf_page_preview_cache_reuses_render_and_invalidates_changed_source(tmp_path, monkeypatch):
    source = tmp_path / 'large-source.pdf'
    source.write_bytes(b'first-version')
    cache_dir = tmp_path / 'page-cache'
    monkeypatch.setattr(pdf_routes.config, 'PDF_PREVIEW_CACHE_DIR', cache_dir)
    renders = []

    def render():
        renders.append(len(renders) + 1)
        return b'\x89PNG\r\n\x1a\n' + bytes([len(renders)])

    first, first_etag = pdf_routes._cached_page_png(source, 7, 'test-renderer', render)
    second, second_etag = pdf_routes._cached_page_png(source, 7, 'test-renderer', render)
    assert first == second
    assert first_etag == second_etag
    assert renders == [1]

    source.write_bytes(b'second-version-is-different')
    third, third_etag = pdf_routes._cached_page_png(source, 7, 'test-renderer', render)
    assert third != first
    assert third_etag != first_etag
    assert renders == [1, 2]


def test_grouped_evidence_highlights_every_member_and_exposes_source_link_data(tmp_path, monkeypatch):
    pdf_path = tmp_path / "grouped.pdf"
    document = fitz.open()
    page = document.new_page(width=300, height=400)
    page.insert_text((40, 80), "first connected sentence", fontsize=12)
    page.insert_text((40, 110), "second connected sentence", fontsize=12)
    document.save(pdf_path)
    document.close()
    segment = {
        "status": "paraphrased",
        "text": "first connected sentence second connected sentence",
        "member_texts": ["first connected sentence", "second connected sentence"],
        "source_id": 17,
        "source_page": 9,
        "matched_text": "source passage",
        "page_number": 1,
    }
    monkeypatch.setattr(
        pdf_routes.report_repo,
        "get_report_page_evidence",
        lambda **_kwargs: {"segments": [segment]},
    )

    app = Flask(__name__)
    with app.test_request_context("/"):
        with fitz.open(pdf_path) as source:
            payload = pdf_routes._get_page_highlights(
                "report", "report-1", 1, source[0], 1
            ).get_json()

    assert len(payload["highlights"]) == 2
    assert {item["source_id"] for item in payload["highlights"]} == {17}
    assert {item["source_page"] for item in payload["highlights"]} == {9}


def test_source_viewer_contains_new_tab_evidence_workflow():
    template = Path("templates/source_viewer.html").read_text(encoding="utf-8")
    viewer_js = Path("static/js/pdf-viewer.js").read_text(encoding="utf-8")

    assert "الرسالة/الجزء المصدر" in template
    assert "/locate?page=${page}" in template
    assert "source-highlight-overlay" in template
    assert "function openSourceEvidence" in viewer_js
    assert "window.open(url, '_blank'" in viewer_js


def test_docx_preview_is_converted_once_and_reused(tmp_path, monkeypatch):
    source = tmp_path / "research.docx"
    source.write_bytes(b"PK\x03\x04-test-docx")
    cache_dir = tmp_path / "previews"
    conversions = []

    monkeypatch.setattr(document_preview_service, "_preview_cache_dir", lambda: cache_dir)

    def fake_word_conversion(_source, destination):
        conversions.append(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        _make_text_pdf(destination)

    monkeypatch.setattr(document_preview_service, "_convert_isolated", fake_word_conversion)

    first = document_preview_service.ensure_pdf_preview(source)
    second = document_preview_service.ensure_pdf_preview(source)

    assert first == second
    assert first.suffix == ".pdf"
    assert first.is_file()
    assert len(conversions) == 1


def test_docx_preview_falls_back_to_libreoffice(tmp_path, monkeypatch):
    # Test the helper's converter selection independently of process transport.
    monkeypatch.setattr(document_preview_service, '_convert_isolated', document_preview_service._convert_local)
    source = tmp_path / "research.docx"
    source.write_bytes(b"PK\x03\x04-test-docx")
    cache_dir = tmp_path / "previews"
    fallbacks = []

    monkeypatch.setattr(document_preview_service, "_preview_cache_dir", lambda: cache_dir)
    monkeypatch.setattr(
        document_preview_service,
        "_convert_with_word",
        lambda *_args: (_ for _ in ()).throw(document_preview_service.DocumentPreviewError("Word unavailable")),
    )

    def fake_libreoffice_conversion(_source, destination):
        fallbacks.append(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        _make_text_pdf(destination)

    monkeypatch.setattr(document_preview_service, "_convert_with_libreoffice", fake_libreoffice_conversion)

    preview = document_preview_service.ensure_pdf_preview(source)

    assert preview.is_file()
    assert len(fallbacks) == 1


def test_evidence_index_returns_ordered_in_scope_matches(monkeypatch):
    monkeypatch.setattr(
        pdf_routes.report_repo,
        "get_report",
        lambda _report_id: {
            "segments": [
                {"status": "copied", "page_number": 4, "text": "second", "file_index": 0},
                {"status": "original", "page_number": 2, "text": "ignore", "file_index": 0},
                {"status": "paraphrased", "page_number": 2, "text": "first", "file_index": 0},
                {"status": "cited", "page_number": 1, "text": "other file", "file_index": 1},
            ]
        },
    )
    app = Flask(__name__)

    pdf_path = Path(__file__).parent / "_unused.pdf"
    document = fitz.open()
    for _ in range(5):
        document.new_page()
    with app.test_request_context("/?file_index=0"):
        payload = pdf_routes._get_evidence_index("report", "report-1", document).get_json()
    document.close()

    assert payload["total"] == 2
    assert [item["page"] for item in payload["items"]] == [2, 4]
    assert [item["text"] for item in payload["items"]] == ["first", "second"]


def test_legacy_unpaged_evidence_is_inferred_and_highlighted(tmp_path, monkeypatch):
    pdf_path = tmp_path / "legacy-docx-preview.pdf"
    _make_text_pdf(pdf_path)
    legacy_segment = {
        "status": "copied",
        "match_type": "DIRECT COPY",
        "page_number": None,
        "text": "unique evidence text",
        "source_title": "legacy source",
    }
    monkeypatch.setattr(pdf_routes.report_repo, "get_report", lambda _report_id: {"segments": [legacy_segment]})
    monkeypatch.setattr(
        pdf_routes.report_repo,
        "get_report_page_evidence",
        lambda **_kwargs: {"segments": []},
    )
    app = Flask(__name__)

    with app.test_request_context("/"):
        with fitz.open(pdf_path) as document:
            index_payload = pdf_routes._get_evidence_index("report", "legacy", document).get_json()
            highlight_payload = pdf_routes._get_page_highlights(
                "report", "legacy", 1, document[0], len(document)
            ).get_json()

    assert index_payload["total"] == 1
    assert index_payload["items"][0]["page"] == 1
    assert index_payload["items"][0]["page_inferred"] is True
    assert len(highlight_payload["highlights"]) == 1


def test_pdf_viewer_has_direct_evidence_navigation_controls():
    template = Path("templates/index.html").read_text(encoding="utf-8")
    viewer_js = Path("static/js/pdf-viewer.js").read_text(encoding="utf-8")

    assert "اذهب لأول تطابق" in template
    assert 'id="inline-evidence-prev"' in template
    assert 'id="inline-evidence-next"' in template
    assert "async function jumpToEvidence" in viewer_js
    assert "'/evidence-index'" in viewer_js


def test_inline_pdf_viewer_retries_and_cancels_stale_page_requests():
    template = Path('templates/index.html').read_text(encoding='utf-8')
    viewer_js = Path('static/js/pdf-viewer.js').read_text(encoding='utf-8')

    assert 'id="inline-pdf-page-state"' in template
    assert 'id="inline-pdf-page-retry"' in template
    assert 'cancelPdfImage(image)' in viewer_js
    assert 'new AbortController()' in viewer_js
    assert 'if (attempt === 2) throw error' in viewer_js
    assert "setInlinePdfPageState('error'" in viewer_js
    assert 'pdfCacheBytes > maxPdfCacheBytes' in viewer_js


def test_arabic_presentation_forms_and_ligatures_highlighted(tmp_path, monkeypatch):
    pdf_path = tmp_path / "arabic.pdf"
    _make_text_pdf(pdf_path)

    # Arabic Presentation Forms-B and font ligatures extracted from page words:
    # ﺳ (Seen initial), ﺮ (Reh), ﻟ (Lam initial), etc.
    arabic_words = [
        (50.0, 100.0, 120.0, 118.0, 'ﺳﺮﻟات', 0, 0, 0),
        (125.0, 100.0, 180.0, 118.0, 'الطيران', 0, 0, 1),
        (185.0, 100.0, 210.0, 118.0, 'فى', 0, 0, 2),
        (215.0, 100.0, 260.0, 118.0, 'منطقة', 0, 0, 3),
        (265.0, 100.0, 320.0, 118.0, 'الشرق', 0, 0, 4),
        (325.0, 100.0, 390.0, 118.0, 'الأوسط', 0, 0, 5),
    ]

    segment = {
        "status": "copied",
        "match_type": "DIRECT COPY",
        "page_number": 1,
        "text": "شركات الطيران في منطقه الشرق الاوسط",
        "source_title": "رسالة اختبارية",
    }
    monkeypatch.setattr(
        pdf_routes.report_repo,
        "get_report_page_evidence",
        lambda **_kwargs: {"segments": [segment]},
    )
    monkeypatch.setattr(
        pdf_routes.report_repo,
        "get_report",
        lambda _id: {"segments": [segment]},
    )

    app = Flask(__name__)
    with app.test_request_context("/"):
        with fitz.open(pdf_path) as doc:
            page = doc[0]
            monkeypatch.setattr(page, "get_text", lambda kind="text", **kwargs: arabic_words if kind == "words" else "")
            payload = pdf_routes._get_page_highlights("report", "r-1", 1, page, 1).get_json()

    assert len(payload["highlights"]) >= 1
    assert payload["highlights"][0]["status"] == "copied"
    assert payload["highlights"][0]["source_title"] == "رسالة اختبارية"
    assert payload["highlights"][0]["rect"] == [50.0, 100.0, 390.0, 118.0]


def test_get_report_populates_sources_and_matched_counts(monkeypatch):
    dummy_payload = {
        "id": "rep-test",
        "title": "بحث اختباري",
        "sources": [{"title": "مرجع 1"}],
        "segments": [
            {"status": "copied", "page_number": 1},
            {"status": "paraphrased", "page_number": 2},
            {"status": "original", "page_number": 3},
        ],
    }
    import json
    class DummyReport:
        id = "rep-test"
        title = "بحث اختباري"
        author = "مؤلف"
        category = "عام"
        overall_pct = 50.0
        copied_pct = 30.0
        para_pct = 20.0
        status = "completed"
        scan_status = "completed"
        review_status = "accepted"
        file_path = "test.pdf"
        submitted_by = "admin"
        submitted_notes = ""
        created_at = None
        research_id = None
        scan_execution_id = "rep-test"
        revision_number = 1
        supersedes_report_id = None
        artifact_status = "draft"
        finalization_hash = ""
        finalized_at = None
        finalized_by = ""
        void_reason = ""
        voided_by = ""
        voided_at = None
        reference_number = "REF-2026-TEST"
        batch_id = None
        report_json = json.dumps(dummy_payload)

    class DummySession:
        def query(self, model, *args, **kwargs):
            from app.models.research_schema import Research
            if model is Research:
                class EmptyQuery:
                    def filter(self, *a, **k): return self
                    def first(self): return None
                return EmptyQuery()
            return self

        def filter(self, *args, **kwargs):
            return self

        def first(self):
            return DummyReport()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    monkeypatch.setattr(pdf_routes.report_repo, "get_session", lambda: DummySession())
    monkeypatch.setattr("app.services.snapshot_service.get_report_snapshot", lambda _id: None)

    rep = pdf_routes.report_repo.get_report("rep-test")
    assert rep["sources_count"] == 1
    assert rep["matched_sources_count"] == 1
    assert rep["matched_count"] == 2
    assert rep["evidence_total_count"] == 2
    assert len(rep["top_sources"]) == 1
