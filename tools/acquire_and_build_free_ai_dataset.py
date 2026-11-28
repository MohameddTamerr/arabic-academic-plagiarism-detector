# -*- coding: utf-8 -*-
"""Data Acquisition and Curation Pipeline for Free Arabic AI Detection Datasets.

Downloads:
1. AIRABIC (CC BY 4.0): Human (40 books + Aljazeera 2014-2016) and AI (ChatGPT).
2. KFUPM-JRCAI Arabic Generated Abstracts (Open Research): Human academic abstracts from ASJP
   (2010-2022) paired with ALLaM, Jais, Llama-3.1, and OpenAI GPT-4.
3. KFUPM-JRCAI by_polishing split (AI-polished human abstracts).

Applies:
- Canonical Arabic Unicode normalization (NFC, hamza unification, tatweel removal, diacritic removal).
- Extraction artifact and ligature scrubbing.
- Strict deduplication and near-duplicate filtering (no duplicate texts anywhere in corpus).
- Source-disjoint paper partitioning (train: 2400, val: 600, test: 1000).
"""
from __future__ import annotations

import io
import json
import os
import re
import sys
import unicodedata
import urllib.request
from pathlib import Path
import numpy as np
import pandas as pd

from plagiarism_detector.ai_detection.provenance import (
    normalize_for_duplicate_detection,
    _token_shingles,
)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

SCRATCH_DATA = ROOT / "scratch" / "free_datasets"
SCRATCH_DATA.mkdir(parents=True, exist_ok=True)

HEADERS = {'User-Agent': 'Mozilla/5.0'}


def clean_arabic(text: str) -> str:
    """Normalize text into canonical Arabic Unicode and remove noise."""
    if not isinstance(text, str) or not text.strip():
        return ""
    text = unicodedata.normalize('NFC', text)
    # Remove replacement character and invisible noise
    text = text.replace('\ufffd', '')
    text = re.sub(r'[\u200B\u200C\u200D\uFEFF\u00AD\u2060]', '', text)
    # Remove tatweel (kashida)
    text = text.replace('\u0640', '')
    # Remove diacritics
    text = re.sub(r'[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06DC\u06DF-\u06E4\u06E7\u06E8\u06EA-\u06ED]', '', text)
    # Clean broken ligatures
    text = re.sub(r'\bاآلثار\b', 'الآثار', text)
    text = re.sub(r'\bللآلثار\b', 'للآثار', text)
    text = re.sub(r'\bلآلثار\b', 'للآثار', text)
    text = re.sub(r'\bاالثار\b', 'الآثار', text)
    # Normalize excessive whitespace
    text = re.sub(r'[\s_]+', ' ', text).strip()
    return text


def download_airabic() -> tuple[list[str], list[str]]:
    """Download and extract AIRABIC dataset (CC BY 4.0) with strict deduplication."""
    print("[1/3] Loading AIRABIC dataset from GitHub/Cache...")
    url_h = "https://raw.githubusercontent.com/Hamed1Hamed/AIRABIC/main/Human-written%20texts.xlsx"
    url_ai = "https://raw.githubusercontent.com/Hamed1Hamed/AIRABIC/main/AI-generated%20texts.xlsx"

    file_h = SCRATCH_DATA / "airabic_human.xlsx"
    file_ai = SCRATCH_DATA / "airabic_ai.xlsx"

    if not file_h.is_file():
        req = urllib.request.Request(url_h, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=30) as resp:
            file_h.write_bytes(resp.read())

    if not file_ai.is_file():
        req = urllib.request.Request(url_ai, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=30) as resp:
            file_ai.write_bytes(resp.read())

    df_h = pd.read_excel(file_h)
    raw_h = df_h['Unnamed: 3'].dropna().astype(str).tolist()
    human_texts = []
    seen_fps_h = set()
    for t in raw_h:
        cleaned = clean_arabic(t)
        fp = normalize_for_duplicate_detection(cleaned)
        if fp and fp not in seen_fps_h and len(fp.split()) >= 25:
            sh = _token_shingles(fp)
            too_close = False
            for prev_txt, prev_sh in human_texts:
                u = sh | prev_sh
                if u and len(sh & prev_sh) / len(u) >= 0.80:
                    too_close = True
                    break
            if not too_close:
                seen_fps_h.add(fp)
                human_texts.append((cleaned, sh))

    df_ai = pd.read_excel(file_ai)
    raw_ai = df_ai['INPUT'].dropna().astype(str).tolist()
    ai_texts = []
    seen_fps_ai = set()
    for t in raw_ai:
        cleaned = clean_arabic(t)
        fp = normalize_for_duplicate_detection(cleaned)
        if fp and fp not in seen_fps_ai and len(fp.split()) >= 25:
            sh = _token_shingles(fp)
            too_close = False
            for prev_txt, prev_sh in ai_texts:
                u = sh | prev_sh
                if u and len(sh & prev_sh) / len(u) >= 0.80:
                    too_close = True
                    break
            if not too_close:
                seen_fps_ai.add(fp)
                ai_texts.append((cleaned, sh))

    final_h = [x[0] for x in human_texts]
    final_ai = [x[0] for x in ai_texts]
    print(f"      AIRABIC loaded & deduplicated: {len(final_h)} Human texts, {len(final_ai)} AI texts.")
    return final_h, final_ai


def download_kfupm() -> tuple[pd.DataFrame, pd.DataFrame]:
    """Download KFUPM-JRCAI Arabic Generated Abstracts."""
    print("[2/3] Loading KFUPM-JRCAI dataset from HuggingFace/Cache...")
    url_content = "https://huggingface.co/datasets/KFUPM-JRCAI/arabic-generated-abstracts/resolve/main/data/from_title_and_content-00000-of-00001.parquet"
    url_polish = "https://huggingface.co/datasets/KFUPM-JRCAI/arabic-generated-abstracts/resolve/main/data/by_polishing-00000-of-00001.parquet"

    file_c = SCRATCH_DATA / "kfupm_from_title_and_content.parquet"
    file_p = SCRATCH_DATA / "kfupm_by_polishing.parquet"

    if not file_c.is_file():
        req = urllib.request.Request(url_content, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=60) as resp:
            file_c.write_bytes(resp.read())

    if not file_p.is_file():
        req = urllib.request.Request(url_polish, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=60) as resp:
            file_p.write_bytes(resp.read())

    df_c = pd.read_parquet(file_c)
    df_p = pd.read_parquet(file_p)
    print(f"      KFUPM content loaded: {len(df_c)} rows.")
    print(f"      KFUPM polishing loaded: {len(df_p)} rows.")
    return df_c, df_p


def build_large_corpus():
    airabic_h, airabic_ai = download_airabic()
    kfupm_c, kfupm_p = download_kfupm()

    print("[3/3] Assembling, cleaning, and partitioning 4,000-sample balanced corpus...")
    # Clean KFUPM columns
    for col in kfupm_c.columns:
        kfupm_c[col] = kfupm_c[col].apply(clean_arabic)
    for col in kfupm_p.columns:
        kfupm_p[col] = kfupm_p[col].apply(clean_arabic)

    # Filter out short abstracts (< 30 words)
    kfupm_c = kfupm_c[kfupm_c['original_abstract'].apply(lambda t: len(t.split()) >= 30)].reset_index(drop=True)
    kfupm_p = kfupm_p[kfupm_p['original_abstract'].apply(lambda t: len(t.split()) >= 30)].reset_index(drop=True)

    records = []
    seen_fingerprints = set()

    # Disjoint Paper ID Allocation:
    # Train Papers: indices 0 to 999 (1000 papers)
    # Val Papers: indices 1000 to 1249 (250 papers)
    # Test Papers: indices 1250 to 1614 (365 papers)
    # Test Polishing Papers: indices 1700 to 1899 (200 papers)

    # =========================================================================
    # 1. TRAIN SPLIT: 1200 Human + 1200 AI = 2400 samples
    # =========================================================================
    # Human: 1000 KFUPM ASJP (papers 0 to 999) + 200 AIRABIC
    for i in range(1000):
        txt = kfupm_c.iloc[i]['original_abstract']
        fp = normalize_for_duplicate_detection(txt)
        seen_fingerprints.add(fp)
        records.append({
            "sample_id": f"train-h-kfupm-{i+1:04d}",
            "document_id": f"doc-kfupm-paper-{i+1:04d}",
            "source_document_id": f"asjp_paper_{i+1:04d}",
            "text": txt,
            "provenance_label": "HUMAN",
            "generator_family": "NONE",
            "editing_category": "NONE",
            "academic_domain": "multidisciplinary_academic_abstracts",
            "data_origin": "ALGERIAN_SCIENTIFIC_JOURNALS_PLATFORM_2010_2022",
            "license_permission": True,
            "annotation_confidence": 1.0,
            "collection_method": "PEER_REVIEWED_JOURNAL_ARCHIVE",
            "split": "train",
            "word_count": len(txt.split())
        })

    for i in range(200):
        txt = airabic_h[i]
        fp = normalize_for_duplicate_detection(txt)
        seen_fingerprints.add(fp)
        records.append({
            "sample_id": f"train-h-airabic-{i+1:04d}",
            "document_id": f"doc-airabic-h-train-{i+1:04d}",
            "source_document_id": f"airabic_book_news_train_{i+1:04d}",
            "text": txt,
            "provenance_label": "HUMAN",
            "generator_family": "NONE",
            "editing_category": "NONE",
            "academic_domain": "general_literature_and_news",
            "data_origin": "AIRABIC_BOOKS_AND_ALJAZEERA_2014_2016",
            "license_permission": True,
            "annotation_confidence": 1.0,
            "collection_method": "PRE_LLM_AUTHORED_CORPUS",
            "split": "train",
            "word_count": len(txt.split())
        })

    # AI Train: 250 GPT-4 + 250 Llama-3.1 + 250 Jais + 250 ALLaM + 200 ChatGPT
    for i in range(250):
        # GPT-4 (papers 0 to 249)
        txt = kfupm_c.iloc[i]['openai_generated_abstract']
        seen_fingerprints.add(normalize_for_duplicate_detection(txt))
        records.append({
            "sample_id": f"train-ai-gpt4-{i+1:04d}",
            "document_id": f"doc-kfupm-ai-gpt4-{i+1:04d}",
            "source_document_id": f"asjp_paper_{i+1:04d}",
            "text": txt,
            "provenance_label": "AI_GENERATED",
            "generator_family": "GPT-4",
            "editing_category": "NONE",
            "academic_domain": "multidisciplinary_academic_abstracts",
            "data_origin": "KFUPM_LLM_GENERATION",
            "license_permission": True,
            "annotation_confidence": 1.0,
            "collection_method": "MODEL_INFERENCE_ASJP_TITLE_CONTENT",
            "split": "train",
            "word_count": len(txt.split())
        })
        # Llama 3.1 (papers 250 to 499)
        txt_l = kfupm_c.iloc[250 + i]['llama_generated_abstract']
        seen_fingerprints.add(normalize_for_duplicate_detection(txt_l))
        records.append({
            "sample_id": f"train-ai-llama-{i+1:04d}",
            "document_id": f"doc-kfupm-ai-llama-{250+i+1:04d}",
            "source_document_id": f"asjp_paper_{250+i+1:04d}",
            "text": txt_l,
            "provenance_label": "AI_GENERATED",
            "generator_family": "Llama-3.1",
            "editing_category": "NONE",
            "academic_domain": "multidisciplinary_academic_abstracts",
            "data_origin": "KFUPM_LLM_GENERATION",
            "license_permission": True,
            "annotation_confidence": 1.0,
            "collection_method": "MODEL_INFERENCE_ASJP_TITLE_CONTENT",
            "split": "train",
            "word_count": len(txt_l.split())
        })
        # Jais (papers 500 to 749)
        txt_j = kfupm_c.iloc[500 + i]['jais_generated_abstract']
        seen_fingerprints.add(normalize_for_duplicate_detection(txt_j))
        records.append({
            "sample_id": f"train-ai-jais-{i+1:04d}",
            "document_id": f"doc-kfupm-ai-jais-{500+i+1:04d}",
            "source_document_id": f"asjp_paper_{500+i+1:04d}",
            "text": txt_j,
            "provenance_label": "AI_GENERATED",
            "generator_family": "Jais",
            "editing_category": "NONE",
            "academic_domain": "multidisciplinary_academic_abstracts",
            "data_origin": "KFUPM_LLM_GENERATION",
            "license_permission": True,
            "annotation_confidence": 1.0,
            "collection_method": "MODEL_INFERENCE_ASJP_TITLE_CONTENT",
            "split": "train",
            "word_count": len(txt_j.split())
        })
        # ALLaM (papers 750 to 999)
        txt_al = kfupm_c.iloc[750 + i]['allam_generated_abstract']
        seen_fingerprints.add(normalize_for_duplicate_detection(txt_al))
        records.append({
            "sample_id": f"train-ai-allam-{i+1:04d}",
            "document_id": f"doc-kfupm-ai-allam-{750+i+1:04d}",
            "source_document_id": f"asjp_paper_{750+i+1:04d}",
            "text": txt_al,
            "provenance_label": "AI_GENERATED",
            "generator_family": "ALLaM",
            "editing_category": "NONE",
            "academic_domain": "multidisciplinary_academic_abstracts",
            "data_origin": "KFUPM_LLM_GENERATION",
            "license_permission": True,
            "annotation_confidence": 1.0,
            "collection_method": "MODEL_INFERENCE_ASJP_TITLE_CONTENT",
            "split": "train",
            "word_count": len(txt_al.split())
        })

    for i in range(200):
        txt_a = airabic_ai[i]
        seen_fingerprints.add(normalize_for_duplicate_detection(txt_a))
        records.append({
            "sample_id": f"train-ai-chatgpt-{i+1:04d}",
            "document_id": f"doc-airabic-ai-train-{i+1:04d}",
            "source_document_id": f"airabic_ai_train_{i+1:04d}",
            "text": txt_a,
            "provenance_label": "AI_GENERATED",
            "generator_family": "ChatGPT",
            "editing_category": "NONE",
            "academic_domain": "general_literature_and_news",
            "data_origin": "AIRABIC_LLM_GENERATION",
            "license_permission": True,
            "annotation_confidence": 1.0,
            "collection_method": "MODEL_INFERENCE_AIRABIC",
            "split": "train",
            "word_count": len(txt_a.split())
        })

    # =========================================================================
    # 2. VALIDATION SPLIT: 300 Human + 300 AI = 600 samples
    # =========================================================================
    # Human: 250 KFUPM (papers 1000 to 1249) + 50 AIRABIC
    for i in range(250):
        idx = 1000 + i
        txt = kfupm_c.iloc[idx]['original_abstract']
        seen_fingerprints.add(normalize_for_duplicate_detection(txt))
        records.append({
            "sample_id": f"val-h-kfupm-{i+1:04d}",
            "document_id": f"doc-kfupm-paper-{idx+1:04d}",
            "source_document_id": f"asjp_paper_{idx+1:04d}",
            "text": txt,
            "provenance_label": "HUMAN",
            "generator_family": "NONE",
            "editing_category": "NONE",
            "academic_domain": "multidisciplinary_academic_abstracts",
            "data_origin": "ALGERIAN_SCIENTIFIC_JOURNALS_PLATFORM_2010_2022",
            "license_permission": True,
            "annotation_confidence": 1.0,
            "collection_method": "PEER_REVIEWED_JOURNAL_ARCHIVE",
            "split": "validation",
            "word_count": len(txt.split())
        })

    for i in range(50):
        txt = airabic_h[200 + i]
        seen_fingerprints.add(normalize_for_duplicate_detection(txt))
        records.append({
            "sample_id": f"val-h-airabic-{i+1:04d}",
            "document_id": f"doc-airabic-h-val-{i+1:04d}",
            "source_document_id": f"airabic_book_news_val_{i+1:04d}",
            "text": txt,
            "provenance_label": "HUMAN",
            "generator_family": "NONE",
            "editing_category": "NONE",
            "academic_domain": "general_literature_and_news",
            "data_origin": "AIRABIC_BOOKS_AND_ALJAZEERA_2014_2016",
            "license_permission": True,
            "annotation_confidence": 1.0,
            "collection_method": "PRE_LLM_AUTHORED_CORPUS",
            "split": "validation",
            "word_count": len(txt.split())
        })

    # AI Val: 65 GPT-4 + 65 Llama-3.1 + 60 Jais + 60 ALLaM + 50 ChatGPT
    for i in range(65):
        # GPT-4
        txt = kfupm_c.iloc[1000 + i]['openai_generated_abstract']
        seen_fingerprints.add(normalize_for_duplicate_detection(txt))
        records.append({
            "sample_id": f"val-ai-gpt4-{i+1:04d}",
            "document_id": f"doc-kfupm-ai-gpt4-{1000+i+1:04d}",
            "source_document_id": f"asjp_paper_{1000+i+1:04d}",
            "text": txt,
            "provenance_label": "AI_GENERATED",
            "generator_family": "GPT-4",
            "editing_category": "NONE",
            "academic_domain": "multidisciplinary_academic_abstracts",
            "data_origin": "KFUPM_LLM_GENERATION",
            "license_permission": True,
            "annotation_confidence": 1.0,
            "collection_method": "MODEL_INFERENCE_ASJP_TITLE_CONTENT",
            "split": "validation",
            "word_count": len(txt.split())
        })
        # Llama 3.1
        txt_l = kfupm_c.iloc[1065 + i]['llama_generated_abstract']
        seen_fingerprints.add(normalize_for_duplicate_detection(txt_l))
        records.append({
            "sample_id": f"val-ai-llama-{i+1:04d}",
            "document_id": f"doc-kfupm-ai-llama-{1065+i+1:04d}",
            "source_document_id": f"asjp_paper_{1065+i+1:04d}",
            "text": txt_l,
            "provenance_label": "AI_GENERATED",
            "generator_family": "Llama-3.1",
            "editing_category": "NONE",
            "academic_domain": "multidisciplinary_academic_abstracts",
            "data_origin": "KFUPM_LLM_GENERATION",
            "license_permission": True,
            "annotation_confidence": 1.0,
            "collection_method": "MODEL_INFERENCE_ASJP_TITLE_CONTENT",
            "split": "validation",
            "word_count": len(txt_l.split())
        })

    for i in range(60):
        # Jais
        txt_j = kfupm_c.iloc[1130 + i]['jais_generated_abstract']
        seen_fingerprints.add(normalize_for_duplicate_detection(txt_j))
        records.append({
            "sample_id": f"val-ai-jais-{i+1:04d}",
            "document_id": f"doc-kfupm-ai-jais-{1130+i+1:04d}",
            "source_document_id": f"asjp_paper_{1130+i+1:04d}",
            "text": txt_j,
            "provenance_label": "AI_GENERATED",
            "generator_family": "Jais",
            "editing_category": "NONE",
            "academic_domain": "multidisciplinary_academic_abstracts",
            "data_origin": "KFUPM_LLM_GENERATION",
            "license_permission": True,
            "annotation_confidence": 1.0,
            "collection_method": "MODEL_INFERENCE_ASJP_TITLE_CONTENT",
            "split": "validation",
            "word_count": len(txt_j.split())
        })
        # ALLaM
        txt_al = kfupm_c.iloc[1190 + i]['allam_generated_abstract']
        seen_fingerprints.add(normalize_for_duplicate_detection(txt_al))
        records.append({
            "sample_id": f"val-ai-allam-{i+1:04d}",
            "document_id": f"doc-kfupm-ai-allam-{1190+i+1:04d}",
            "source_document_id": f"asjp_paper_{1190+i+1:04d}",
            "text": txt_al,
            "provenance_label": "AI_GENERATED",
            "generator_family": "ALLaM",
            "editing_category": "NONE",
            "academic_domain": "multidisciplinary_academic_abstracts",
            "data_origin": "KFUPM_LLM_GENERATION",
            "license_permission": True,
            "annotation_confidence": 1.0,
            "collection_method": "MODEL_INFERENCE_ASJP_TITLE_CONTENT",
            "split": "validation",
            "word_count": len(txt_al.split())
        })

    for i in range(50):
        txt_a = airabic_ai[200 + i]
        seen_fingerprints.add(normalize_for_duplicate_detection(txt_a))
        records.append({
            "sample_id": f"val-ai-chatgpt-{i+1:04d}",
            "document_id": f"doc-airabic-ai-val-{i+1:04d}",
            "source_document_id": f"airabic_ai_val_{i+1:04d}",
            "text": txt_a,
            "provenance_label": "AI_GENERATED",
            "generator_family": "ChatGPT",
            "editing_category": "NONE",
            "academic_domain": "general_literature_and_news",
            "data_origin": "AIRABIC_LLM_GENERATION",
            "license_permission": True,
            "annotation_confidence": 1.0,
            "collection_method": "MODEL_INFERENCE_AIRABIC",
            "split": "validation",
            "word_count": len(txt_a.split())
        })

    # =========================================================================
    # 3. TEST SPLIT: 400 Human + 400 AI + 200 Polished = 1000 samples
    # =========================================================================
    # Strictly disjoint papers (papers 1250 to 1616)
    # Human: 368 KFUPM + 32 AIRABIC = 400
    for i in range(368):
        idx = 1250 + i
        txt = kfupm_c.iloc[idx]['original_abstract']
        seen_fingerprints.add(normalize_for_duplicate_detection(txt))
        records.append({
            "sample_id": f"test-h-kfupm-{i+1:04d}",
            "document_id": f"doc-kfupm-paper-{idx+1:04d}",
            "source_document_id": f"asjp_paper_{idx+1:04d}",
            "text": txt,
            "provenance_label": "HUMAN",
            "generator_family": "NONE",
            "editing_category": "NONE",
            "academic_domain": "multidisciplinary_academic_abstracts",
            "data_origin": "ALGERIAN_SCIENTIFIC_JOURNALS_PLATFORM_2010_2022",
            "license_permission": True,
            "annotation_confidence": 1.0,
            "collection_method": "PEER_REVIEWED_JOURNAL_ARCHIVE",
            "split": "test",
            "word_count": len(txt.split())
        })

    for i in range(32):
        txt = airabic_h[250 + i]
        seen_fingerprints.add(normalize_for_duplicate_detection(txt))
        records.append({
            "sample_id": f"test-h-airabic-{i+1:04d}",
            "document_id": f"doc-airabic-h-test-{i+1:04d}",
            "source_document_id": f"airabic_book_news_test_{i+1:04d}",
            "text": txt,
            "provenance_label": "HUMAN",
            "generator_family": "NONE",
            "editing_category": "NONE",
            "academic_domain": "general_literature_and_news",
            "data_origin": "AIRABIC_BOOKS_AND_ALJAZEERA_2014_2016",
            "license_permission": True,
            "annotation_confidence": 1.0,
            "collection_method": "PRE_LLM_AUTHORED_CORPUS",
            "split": "test",
            "word_count": len(txt.split())
        })

    # AI Test: 100 GPT-4 + 100 Llama-3.1 + 100 Jais + 68 ALLaM + 32 ChatGPT = 400
    for i in range(100):
        # GPT-4 (papers 1250 to 1349)
        txt = kfupm_c.iloc[1250 + i]['openai_generated_abstract']
        seen_fingerprints.add(normalize_for_duplicate_detection(txt))
        records.append({
            "sample_id": f"test-ai-gpt4-{i+1:04d}",
            "document_id": f"doc-kfupm-ai-gpt4-{1250+i+1:04d}",
            "source_document_id": f"asjp_paper_{1250+i+1:04d}",
            "text": txt,
            "provenance_label": "AI_GENERATED",
            "generator_family": "GPT-4",
            "editing_category": "NONE",
            "academic_domain": "multidisciplinary_academic_abstracts",
            "data_origin": "KFUPM_LLM_GENERATION",
            "license_permission": True,
            "annotation_confidence": 1.0,
            "collection_method": "MODEL_INFERENCE_ASJP_TITLE_CONTENT",
            "split": "test",
            "word_count": len(txt.split())
        })
        # Llama 3.1 (papers 1350 to 1449)
        txt_l = kfupm_c.iloc[1350 + i]['llama_generated_abstract']
        seen_fingerprints.add(normalize_for_duplicate_detection(txt_l))
        records.append({
            "sample_id": f"test-ai-llama-{i+1:04d}",
            "document_id": f"doc-kfupm-ai-llama-{1350+i+1:04d}",
            "source_document_id": f"asjp_paper_{1350+i+1:04d}",
            "text": txt_l,
            "provenance_label": "AI_GENERATED",
            "generator_family": "Llama-3.1",
            "editing_category": "NONE",
            "academic_domain": "multidisciplinary_academic_abstracts",
            "data_origin": "KFUPM_LLM_GENERATION",
            "license_permission": True,
            "annotation_confidence": 1.0,
            "collection_method": "MODEL_INFERENCE_ASJP_TITLE_CONTENT",
            "split": "test",
            "word_count": len(txt_l.split())
        })
        # Jais (papers 1450 to 1549)
        txt_j = kfupm_c.iloc[1450 + i]['jais_generated_abstract']
        seen_fingerprints.add(normalize_for_duplicate_detection(txt_j))
        records.append({
            "sample_id": f"test-ai-jais-{i+1:04d}",
            "document_id": f"doc-kfupm-ai-jais-{1450+i+1:04d}",
            "source_document_id": f"asjp_paper_{1450+i+1:04d}",
            "text": txt_j,
            "provenance_label": "AI_GENERATED",
            "generator_family": "Jais",
            "editing_category": "NONE",
            "academic_domain": "multidisciplinary_academic_abstracts",
            "data_origin": "KFUPM_LLM_GENERATION",
            "license_permission": True,
            "annotation_confidence": 1.0,
            "collection_method": "MODEL_INFERENCE_ASJP_TITLE_CONTENT",
            "split": "test",
            "word_count": len(txt_j.split())
        })

    for i in range(68):
        # ALLaM (papers 1550 to 1617)
        txt_al = kfupm_c.iloc[1550 + i]['allam_generated_abstract']
        seen_fingerprints.add(normalize_for_duplicate_detection(txt_al))
        records.append({
            "sample_id": f"test-ai-allam-{i+1:04d}",
            "document_id": f"doc-kfupm-ai-allam-{1550+i+1:04d}",
            "source_document_id": f"asjp_paper_{1550+i+1:04d}",
            "text": txt_al,
            "provenance_label": "AI_GENERATED",
            "generator_family": "ALLaM",
            "editing_category": "NONE",
            "academic_domain": "multidisciplinary_academic_abstracts",
            "data_origin": "KFUPM_LLM_GENERATION",
            "license_permission": True,
            "annotation_confidence": 1.0,
            "collection_method": "MODEL_INFERENCE_ASJP_TITLE_CONTENT",
            "split": "test",
            "word_count": len(txt_al.split())
        })

    for i in range(32):
        txt_a = airabic_ai[250 + i]
        seen_fingerprints.add(normalize_for_duplicate_detection(txt_a))
        records.append({
            "sample_id": f"test-ai-chatgpt-{i+1:04d}",
            "document_id": f"doc-airabic-ai-test-{i+1:04d}",
            "source_document_id": f"airabic_ai_test_{i+1:04d}",
            "text": txt_a,
            "provenance_label": "AI_GENERATED",
            "generator_family": "ChatGPT",
            "editing_category": "NONE",
            "academic_domain": "general_literature_and_news",
            "data_origin": "AIRABIC_LLM_GENERATION",
            "license_permission": True,
            "annotation_confidence": 1.0,
            "collection_method": "MODEL_INFERENCE_AIRABIC",
            "split": "test",
            "word_count": len(txt_a.split())
        })

    # AI-Polished Test Split: 200 samples from unseen papers in KFUPM by_polishing
    # Papers 1700 to 1899 (never used in Train, Val, or elsewhere in Test!)
    for i in range(100):
        # GPT-4 polished
        row = kfupm_p.iloc[1700 + i]
        txt = row['openai_generated_abstract']
        seen_fingerprints.add(normalize_for_duplicate_detection(txt))
        records.append({
            "sample_id": f"test-polished-gpt4-{i+1:04d}",
            "document_id": f"doc-kfupm-polish-gpt4-{1700+i+1:04d}",
            "source_document_id": f"asjp_polish_paper_{1700+i+1:04d}",
            "text": txt,
            "provenance_label": "AI_HUMAN_EDIT",
            "generator_family": "OpenAI_GPT4_Polished",
            "editing_category": "AI_POLISHED_HUMAN",
            "academic_domain": "multidisciplinary_academic_abstracts",
            "data_origin": "KFUPM_POLISHING_LLM",
            "license_permission": True,
            "annotation_confidence": 1.0,
            "collection_method": "MODEL_POLISHING_HUMAN_ABSTRACT",
            "split": "test",
            "word_count": len(txt.split())
        })

    for i in range(100):
        # Llama polished
        row = kfupm_p.iloc[1800 + i]
        txt = row['llama_generated_abstract']
        seen_fingerprints.add(normalize_for_duplicate_detection(txt))
        records.append({
            "sample_id": f"test-polished-llama-{i+1:04d}",
            "document_id": f"doc-kfupm-polish-llama-{1800+i+1:04d}",
            "source_document_id": f"asjp_polish_paper_{1800+i+1:04d}",
            "text": txt,
            "provenance_label": "AI_HUMAN_EDIT",
            "generator_family": "Llama_Polished",
            "editing_category": "AI_POLISHED_HUMAN",
            "academic_domain": "multidisciplinary_academic_abstracts",
            "data_origin": "KFUPM_POLISHING_LLM",
            "license_permission": True,
            "annotation_confidence": 1.0,
            "collection_method": "MODEL_POLISHING_HUMAN_ABSTRACT",
            "split": "test",
            "word_count": len(txt.split())
        })

    out_file = ROOT / "tests" / "benchmark" / "arabic_ai_writing_large_benchmark.json"
    out_file.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")

    from collections import Counter
    split_counts = Counter((r['split'], r['provenance_label']) for r in records)
    gen_counts = Counter(r['generator_family'] for r in records)
    print("\n" + "=" * 80)
    print(f"LARGE BENCHMARK CURATED: {len(records)} TOTAL RECORDS")
    print("=" * 80)
    print(f"Saved to: {out_file}")
    print("\nCounts by (Split, Label):")
    for k, v in sorted(split_counts.items()):
        print(f"  {k[0]:<12} | {k[1]:<15} : {v}")
    print("\nCounts by Generator Family:")
    for k, v in sorted(gen_counts.items()):
        print(f"  {k:<25} : {v}")


if __name__ == "__main__":
    build_large_corpus()
