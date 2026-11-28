# -*- coding: utf-8 -*-
"""
RAASID — Realistic Performance Benchmarking Suite (Task 6).
Measures realistic end-to-end performance under practical conditions:
  - 12-page document (exact critical incident scenario).
  - 50-page document.
  - 100-page document.
  - Combined multi-file thesis (3 parts: 5 + 10 + 10 pages = 25 pages).

Measures:
  - Total scan time.
  - Extraction and OCR time.
  - Candidate retrieval and plagiarism analysis time.
  - Semantic comparison time.
  - Peak RAM usage (MB).
  - CPU utilization (%).
  - Verification that performance scaling is strictly sub-quadratic.
"""

import os
import sys
import time
import psutil
import pytest

from plagiarism_detector.extraction.page_extractor import extract_document_pages
from plagiarism_detector.reporting.report_builder import (
    analyze_academic_document,
    get_pipeline_index,
)


DOCS_DIR = os.path.abspath("scratch/performance_benchmark_docs")
BENCHMARK_RESULTS = {}


def _run_single_document_benchmark(pdf_path: str, doc_label: str) -> dict:
    """Run an end-to-end benchmark on a document and measure time, RAM, and CPU."""
    process = psutil.Process()
    process.cpu_percent(interval=None)  # Reset CPU counter
    ram_initial = process.memory_info().rss / (1024 * 1024)
    t_start = time.perf_counter()

    # Stage 1: Extraction & OCR
    t_extract_start = time.perf_counter()
    pages = extract_document_pages(pdf_path, enable_ocr=True)
    extract_duration = time.perf_counter() - t_extract_start

    # Stage 2: Plagiarism Detection & Matching
    raw_text = "\n\n".join(p["text"] for p in pages if p.get("text"))
    t_analysis_start = time.perf_counter()
    report = analyze_academic_document(raw_text=raw_text, pages_data=pages)
    analysis_duration = time.perf_counter() - t_analysis_start

    total_duration = time.perf_counter() - t_start
    ram_peak = process.memory_info().rss / (1024 * 1024)
    cpu_percent = process.cpu_percent(interval=0.1)

    result = {
        "label": doc_label,
        "page_count": len(pages),
        "total_words": report.get("total_words", 0),
        "eligible_words": report.get("eligible_academic_words", report.get("total_words", 0)),
        "similarity_pct": report.get("overall_pct", 0.0),
        "total_time_s": round(total_duration, 2),
        "extraction_time_s": round(extract_duration, 2),
        "analysis_time_s": round(analysis_duration, 2),
        "peak_ram_mb": round(ram_peak, 1),
        "cpu_percent": round(cpu_percent, 1),
        "time_per_page_s": round(total_duration / max(1, len(pages)), 3),
    }

    BENCHMARK_RESULTS[doc_label] = result
    print(f"\n[{doc_label}] Pages={result['page_count']}, Words={result['total_words']}, "
          f"Total={result['total_time_s']}s, Extract={result['extraction_time_s']}s, "
          f"Analysis={result['analysis_time_s']}s, RAM={result['peak_ram_mb']}MB, CPU={result['cpu_percent']}%")
    return result


class TestRealisticPerformanceBenchmarks:

    def test_01_twelve_page_benchmark(self):
        """Task 6.1: Measure 12-page document (the exact physical deployment incident scale)."""
        pdf_path = os.path.join(DOCS_DIR, "thesis_12_pages.pdf")
        assert os.path.exists(pdf_path), f"Benchmark file missing: {pdf_path}"
        res = _run_single_document_benchmark(pdf_path, "12_PAGE_DOC")

        assert res["page_count"] == 12
        assert res["total_time_s"] < 60.0, f"12-page scan too slow: {res['total_time_s']}s"
        assert res["peak_ram_mb"] < 2048.0, f"Peak RAM exceeded 2GB: {res['peak_ram_mb']}MB"

    def test_02_fifty_page_benchmark(self):
        """Task 6.2: Measure 50-page document practical academic load."""
        pdf_path = os.path.join(DOCS_DIR, "thesis_50_pages.pdf")
        assert os.path.exists(pdf_path), f"Benchmark file missing: {pdf_path}"
        res = _run_single_document_benchmark(pdf_path, "50_PAGE_DOC")

        assert res["page_count"] == 50
        assert res["total_time_s"] < 180.0, f"50-page scan too slow: {res['total_time_s']}s"
        assert res["peak_ram_mb"] < 2500.0, f"Peak RAM exceeded 2.5GB: {res['peak_ram_mb']}MB"

    def test_03_hundred_page_benchmark(self):
        """Task 6.3: Measure 100-page document large dissertation load."""
        pdf_path = os.path.join(DOCS_DIR, "thesis_100_pages.pdf")
        assert os.path.exists(pdf_path), f"Benchmark file missing: {pdf_path}"
        res = _run_single_document_benchmark(pdf_path, "100_PAGE_DOC")

        assert res["page_count"] == 100
        assert res["total_time_s"] < 360.0, f"100-page scan too slow: {res['total_time_s']}s"
        assert res["peak_ram_mb"] < 3072.0, f"Peak RAM exceeded 3GB: {res['peak_ram_mb']}MB"

    def test_04_combined_multi_file_thesis_benchmark(self):
        """Task 6.4: Measure combined multi-file thesis (3 parts: 5 + 10 + 10 = 25 pages)."""
        parts = [
            {"path": os.path.join(DOCS_DIR, "combined_part1_preliminary.pdf"), "name": "1_Cover_Intro.pdf"},
            {"path": os.path.join(DOCS_DIR, "combined_part2_chapter1.pdf"), "name": "2_Chapter1.pdf"},
            {"path": os.path.join(DOCS_DIR, "combined_part3_chapter2.pdf"), "name": "3_Chapter2.pdf"},
        ]
        for p in parts:
            assert os.path.exists(p["path"]), f"Missing part: {p['path']}"

        process = psutil.Process()
        process.cpu_percent(interval=None)
        t_start = time.perf_counter()

        all_pages = []
        page_offset = 0
        t_extract_start = time.perf_counter()

        for idx, entry in enumerate(parts):
            p_data = extract_document_pages(entry["path"], enable_ocr=True)
            for pg in p_data:
                local_p = pg.get("page_number") or 1
                pg["local_page_number"] = local_p
                pg["global_page_number"] = page_offset + local_p
                pg["page_number"] = page_offset + local_p
                pg["source_file"] = entry["name"]
                pg["file_index"] = idx
            page_offset += len(p_data)
            all_pages.extend(p_data)

        extract_duration = time.perf_counter() - t_extract_start
        raw_text = "\n\n".join(p["text"] for p in all_pages if p.get("text"))

        t_analysis_start = time.perf_counter()
        report = analyze_academic_document(raw_text=raw_text, pages_data=all_pages)
        analysis_duration = time.perf_counter() - t_analysis_start

        total_duration = time.perf_counter() - t_start
        ram_peak = process.memory_info().rss / (1024 * 1024)
        cpu_percent = process.cpu_percent(interval=0.1)

        result = {
            "label": "COMBINED_THESIS_25_PAGES",
            "part_count": len(parts),
            "page_count": len(all_pages),
            "total_words": report.get("total_words", 0),
            "similarity_pct": report.get("overall_pct", 0.0),
            "total_time_s": round(total_duration, 2),
            "extraction_time_s": round(extract_duration, 2),
            "analysis_time_s": round(analysis_duration, 2),
            "peak_ram_mb": round(ram_peak, 1),
            "cpu_percent": round(cpu_percent, 1),
        }

        BENCHMARK_RESULTS["COMBINED_THESIS"] = result
        print(f"\n[COMBINED_THESIS] Parts={result['part_count']}, Pages={result['page_count']}, "
              f"Total={result['total_time_s']}s, Extract={result['extraction_time_s']}s, "
              f"Analysis={result['analysis_time_s']}s, RAM={result['peak_ram_mb']}MB, CPU={result['cpu_percent']}%")

        assert result["page_count"] == 25
        assert result["total_time_s"] < 90.0
        assert result["peak_ram_mb"] < 2048.0

    def test_05_subquadratic_scaling_verification(self):
        """Task 6.5: Verify that performance scaling is strictly sub-quadratic."""
        r12 = BENCHMARK_RESULTS.get("12_PAGE_DOC")
        r50 = BENCHMARK_RESULTS.get("50_PAGE_DOC")
        r100 = BENCHMARK_RESULTS.get("100_PAGE_DOC")

        if not (r12 and r50 and r100):
            pytest.skip("Prerequisite benchmarks not executed in this run.")

        # Quadratic scaling would mean: T(100) / T(50) ~= (100 / 50)^2 = 4.0
        # Sub-quadratic means scaling factor is well below 4.0, ideally linear (~2.0)
        scaling_50_to_100 = r100["total_time_s"] / max(0.1, r50["total_time_s"])
        analysis_scaling_50_to_100 = r100["analysis_time_s"] / max(0.1, r50["analysis_time_s"])

        print(f"\n{'='*70}")
        print("PERFORMANCE SCALING VERIFICATION:")
        print(f"{'='*70}")
        print(f"12-page  Total Time: {r12['total_time_s']}s  ({r12['time_per_page_s']}s / page)")
        print(f"50-page  Total Time: {r50['total_time_s']}s  ({r50['time_per_page_s']}s / page)")
        print(f"100-page Total Time: {r100['total_time_s']}s  ({r100['time_per_page_s']}s / page)")
        print(f"Scaling Factor 50p -> 100p Total:    {scaling_50_to_100:.2f}x (Quadratic would be 4.0x)")
        print(f"Scaling Factor 50p -> 100p Analysis: {analysis_scaling_50_to_100:.2f}x")
        print(f"{'='*70}")

        # Strict assertion: Scaling factor must be significantly below quadratic (< 3.0)
        assert scaling_50_to_100 < 3.0, f"Scaling factor {scaling_50_to_100:.2f}x is too close to quadratic!"
        assert analysis_scaling_50_to_100 < 3.5, f"Analysis scaling {analysis_scaling_50_to_100:.2f}x is quadratic!"
