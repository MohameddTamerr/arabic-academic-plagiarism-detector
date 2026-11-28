"""Isolated offline synthetic-file benchmark; never opens the user's database.

Usage: python tools/measure_incremental_processing.py --baseline-ref <pre-change SHA>
Requires existing development dependencies (PyMuPDF, python-docx, psutil).
DOCX sizes are 250 words/page equivalents, not Word-rendered page counts.
"""
import argparse
import ast
import gc
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--baseline-ref', default='HEAD')
    parser.add_argument('--output', default=str(ROOT / 'output/incremental-processing-measurements.json'))
    args = parser.parse_args()
    original_source = subprocess.run(['git', 'show', f'{args.baseline_ref}:plagiarism_detector/reporting/report_builder.py'],
                                     cwd=ROOT, check=True, capture_output=True, encoding='utf-8').stdout
    function = next(node for node in ast.parse(original_source).body if isinstance(node, ast.FunctionDef) and node.name == 'analyze_academic_document')
    if any(arg.arg == 'event_callback' for arg in function.args.args):
        raise SystemExit('Choose a pre-SSE baseline revision.')
    with tempfile.TemporaryDirectory(prefix='incremental-scan-benchmark-') as temporary:
        work = Path(temporary)
        os.environ.update(TESTING='1', APPDATA_OVERRIDE=str(work / 'appdata'),
                          DATABASE_URL=f"sqlite:///{(work / 'test.db').as_posix()}",
                          STORAGE_ROOT=str(work / 'storage'), TEMP_UPLOAD_DIR=str(work / 'uploads'),
                          BACKUP_DIR=str(work / 'backups'), HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1')
        for folder in ('appdata', 'storage', 'uploads', 'backups'):
            (work / folder).mkdir()
        import fitz
        import docx
        import psutil
        import config
        from app.repositories import base_repo, document_repo
        from app.services import job_queue_service as queue, scan_stream_service as stream
        from plagiarism_detector.extraction.page_extractor import extract_document_pages
        from plagiarism_detector.preprocessing.segmenter import segment_pages
        from plagiarism_detector.reporting import report_builder as engine
        base_repo.init_database()
        config.PDF_EXTRACTION_CACHE_ENABLED = False
        config.OCR_CACHE_ENABLED = False
        def no_network(*args, **kwargs):
            raise AssertionError('Benchmark attempted network access')
        socket.socket.connect = no_network
        arabic = 'تسهم إدارة المياه في تقليل آثار الجفاف وحماية المجتمعات الزراعية وتطوير أساليب الري الحديثة.'
        english = 'Academic research evaluates local water management and sustainable agriculture with reliable evidence from independent studies.'
        reference_pages = [{'page_number': 1, 'text': arabic + '\n\n' + english}]
        document_repo.add_document('Benchmark reference', file_hash='incremental-benchmark-reference',
                                   pages_data=reference_pages, segments_data=segment_pages(reference_pages))
        engine.build_pipeline_index()
        namespace = dict(vars(engine))
        exec(compile(ast.Module(body=[function], type_ignores=[]), '<pre-SSE engine>', 'exec'), namespace)
        baseline = namespace['analyze_academic_document']
        settings = {'enable_semantic_model': False, 'enable_experimental_ai_writing_analysis': True}
        process = psutil.Process()
        results = []
        # Verify mixed Arabic copy/original/bibliography and empty fixtures first.
        fixtures = [reference_pages, [{'page_number': 1, 'text': arabic},
                    {'page_number': 2, 'text': 'قائمة المراجع والمصادر:\nعلي محمد، إدارة المياه، دار المعرفة، 2020.'}],
                    [{'page_number': None, 'text': 'نص مستقل خاص بتقييم التقنيات الحديثة في حماية التراث الوطني.'}], []]
        for pages in fixtures:
            raw = '\n\n'.join(p['text'] for p in pages)
            expected = baseline(raw, pages or None, settings)
            actual = engine.analyze_academic_document(raw, pages or None, settings, event_callback=lambda event: None)
            assert actual == expected, 'Pre-change report mismatch'
        for kind in ('pdf', 'docx'):
            for size in (10, 50, 100):
                path = work / f'{size}.{kind}'
                if kind == 'pdf':
                    pdf = fitz.open()
                    for number in range(size):
                        page = pdf.new_page()
                        page.insert_textbox(fitz.Rect(40, 40, 550, 800),
                                            '\n\n'.join([english] * 15), fontsize=10)
                    pdf.save(path)
                    pdf.close()
                else:
                    document = docx.Document()
                    for number in range(size):
                        for _ in range(17):
                            document.add_paragraph(arabic)
                        if number + 1 < size:
                            document.add_page_break()
                    document.save(path)
                extraction_start = time.perf_counter()
                pages = extract_document_pages(str(path), enable_ocr=False)
                extraction_seconds = time.perf_counter() - extraction_start
                if kind == 'pdf':
                    assert len(pages) == size
                raw = '\n\n'.join(p['text'] for p in pages)
                gc.collect()
                start = time.perf_counter()
                expected = baseline(raw, pages, settings)
                baseline_seconds = time.perf_counter() - start
                job_id, error = queue.enqueue_job('scan', max_attempts=1)
                assert error is None
                job = queue.claim_next_job()
                assert job['id'] == job_id
                callback = stream.pipeline_callback(job_id)
                rss_before = process.memory_info().rss
                peak = [rss_before]
                finished = threading.Event()
                def sample_memory():
                    while not finished.wait(.02):
                        peak[0] = max(peak[0], process.memory_info().rss)
                sampler = threading.Thread(target=sample_memory, daemon=True)
                sampler.start()
                start = time.perf_counter()
                try:
                    actual = engine.analyze_academic_document(raw, pages, settings, event_callback=callback)
                finally:
                    elapsed = time.perf_counter() - start
                    peak[0] = max(peak[0], process.memory_info().rss)
                    finished.set()
                    sampler.join()
                assert actual == expected, f'Pre-change mismatch: {kind} {size}'
                queue.complete_job(job_id)
                row = dict(format=kind, pages_or_equivalents=size, words=len(raw.split()),
                           paragraphs=len(actual['segments']), extraction_seconds=round(extraction_seconds, 4),
                           baseline_analysis_seconds=round(baseline_seconds, 4),
                           incremental_analysis_seconds=round(elapsed, 4),
                           rss_before_mib=round(rss_before / 2**20, 2),
                           rss_peak_sampled_mib=round(peak[0] / 2**20, 2),
                           rss_after_mib=round(process.memory_info().rss / 2**20, 2),
                           overall_pct=actual['overall_pct'], exact_full_report_equality=True)
                results.append(row)
                print(json.dumps(row), flush=True)
                del actual, expected, pages, raw
                gc.collect()
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(dict(baseline_ref=args.baseline_ref, baseline_commit=subprocess.run(['git', 'rev-parse', args.baseline_ref], cwd=ROOT, check=True, capture_output=True, text=True).stdout.strip(), fixture_comparisons=4,
            notes=['Synthetic native-text PDFs; OCR disabled; CPU only; one small local reference corpus.',
                   'DOCX counts are word-count equivalents, not verified rendered pagination; existing local-office preview/fallback behavior is unchanged.',
                   'RSS sampled every 20ms during analysis in one warm process; rss_after includes job completion. This is not a leak or sustained-load proof.',
                   'Full-report equality includes all percentages, segment evidence, sources and AI fail-closed state.',
                   'Baseline runs before incremental for each case; timings are order-dependent single samples.'],
            results=results), ensure_ascii=False, indent=2), encoding='utf-8')
        base_repo.engine.dispose()
        print(f'Measurements: {output}', flush=True)


if __name__ == '__main__':
    main()
