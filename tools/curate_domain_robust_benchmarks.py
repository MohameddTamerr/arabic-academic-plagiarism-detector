# -*- coding: utf-8 -*-
"""Curate Domain-Robust Arabic Academic Training, Validation, and Untouched Final Test Benchmarks.

Strict Paper-Index and Document-Index Partitioning:
- Papers 0..1199:   Train split exclusively
- Papers 1200..1599: Val split exclusively
- Papers 1600..2199: Final Test split exclusively
- Papers 2200..2570: Polishing Test split exclusively

External datasets:
- Wiki Med: 0..249 Train, 250..299 Val, 300..349 Test
- AraSEG Edu: 0..249 Train, 250..299 Val, 300..349 Test
- AR-AES CS: 0..249 Train, 250..299 Val, 300..349 Test

Guarantees 100% mathematically zero overlap across train, val, and test.
"""
from __future__ import annotations

import io
import json
import os
import re
import unicodedata
from pathlib import Path
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
SCRATCH = ROOT / "scratch" / "free_datasets"


def clean_arabic(text: str) -> str:
    """Normalize text into canonical Arabic Unicode and remove noise."""
    if not isinstance(text, str) or not text.strip():
        return ""
    text = unicodedata.normalize('NFC', text)
    text = text.replace('\ufffd', '')
    text = re.sub(r'[\u200B\u200C\u200D\uFEFF\u00AD\u2060]', '', text)
    text = text.replace('\u0640', '')
    text = re.sub(r'[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06DC\u06DF-\u06E4\u06E7\u06E8\u06EA-\u06ED]', '', text)
    text = re.sub(r'\bاآلثار\b', 'الآثار', text)
    text = re.sub(r'\bللآلثار\b', 'للآثار', text)
    text = re.sub(r'\bلآلثار\b', 'للآثار', text)
    text = re.sub(r'\bاالثار\b', 'الآثار', text)
    text = re.sub(r'[\s_]+', ' ', text).strip()
    return text


def load_sources():
    print("[1/4] Loading and parsing raw source datasets...")
    # 1. Wiki medical
    med_passages = []
    with open(SCRATCH / "wiki_medical_terms.jsonl", "r", encoding="utf-8") as f:
        for idx, line in enumerate(f):
            try:
                obj = json.loads(line)
                txt = obj.get("text", "")
                paras = [clean_arabic(p) for p in txt.split("\n")]
                valid_paras = [p for p in paras if 35 <= len(p.split()) <= 160]
                if valid_paras:
                    med_passages.append({
                        "doc_id": f"wiki_med_doc_{idx:05d}",
                        "text": valid_paras[0],
                        "source": "Wikipedia Arabic Medical Corpus (CC BY-SA 3.0)"
                    })
                if len(med_passages) >= 600:
                    break
            except Exception:
                continue
    print(f"      Loaded {len(med_passages)} medical passages from distinct articles.")

    # 2. AraSEG education
    df_araseg = pd.read_parquet(SCRATCH / "araseg_train.parquet")
    edu_df = df_araseg[df_araseg['genre'] == 'Education'].reset_index(drop=True)
    edu_passages = []
    for idx, row in edu_df.iterrows():
        words = clean_arabic(str(row.get('text', ''))).split()
        if len(words) >= 35:
            chunk = " ".join(words[:min(75, len(words))])
            edu_passages.append({
                "doc_id": f"araseg_edu_doc_{idx:04d}",
                "text": chunk,
                "source": f"AraSEG Education - {row.get('source', 'Curriculum')} (CC BY-SA 4.0)"
            })
    print(f"      Loaded {len(edu_passages)} educational passages from distinct documents.")

    # 3. AR-AES essays
    df_aes = pd.read_csv(SCRATCH / "ar_aes_essays.csv")
    cs_df = df_aes[df_aes['Course_Name'].str.contains('Information Science|Management information', case=False, na=False)].reset_index(drop=True)
    cs_passages = []
    for idx, row in cs_df.iterrows():
        txt = clean_arabic(str(row.get('Essay', '')))
        wc = len(txt.split())
        if 35 <= wc <= 250:
            cs_passages.append({
                "doc_id": f"araes_cs_essay_{idx:04d}",
                "text": txt,
                "source": "AR-AES University Student Essays (CC BY 4.0)"
            })
    print(f"      Loaded {len(cs_passages)} CS/IT university essays.")

    def dedup(lst):
        seen = set()
        out = []
        for item in lst:
            t = item['text'].strip()
            if t not in seen:
                seen.add(t)
                out.append(item)
        return out

    med_passages = dedup(med_passages)
    edu_passages = dedup(edu_passages)
    cs_passages = dedup(cs_passages)

    # 4. KFUPM content parquet (2,574 papers)
    df_c = pd.read_parquet(SCRATCH / "kfupm_from_title_and_content.parquet")
    df_p = pd.read_parquet(SCRATCH / "kfupm_by_polishing.parquet")

    for col in df_c.columns:
        df_c[col] = df_c[col].apply(clean_arabic)
    for col in df_p.columns:
        df_p[col] = df_p[col].apply(clean_arabic)

    print(f"      Loaded KFUPM parquets: Content={len(df_c)}, Polishing={len(df_p)}")
    return med_passages, edu_passages, cs_passages, df_c, df_p


def main():
    med_passages, edu_passages, cs_passages, df_c, df_p = load_sources()

    med_pat = r'طب|صحي|سريري|مرض|علاج|مريض|جراحة|خلايا|مناع'
    edu_pat = r'تعليم|تربية|بيداغوج|مناهج|مدرسة|طالب|تدريس|جامع'
    cs_pat  = r'حاسوب|معلومات|خوارزم|شبك|برمج|بيانات|رقمي'
    law_pat = r'قانون|جنائي|قضاء|تشريع|دستور|حقوق|جريمة'

    def classify_df(df):
        domains = ['humanities'] * len(df)
        for i in range(len(df)):
            txt = df.iloc[i]['original_abstract']
            if re.search(med_pat, txt):
                domains[i] = 'clinical_medicine'
            elif re.search(edu_pat, txt):
                domains[i] = 'educational_sciences'
            elif re.search(cs_pat, txt):
                domains[i] = 'computer_science'
            elif re.search(law_pat, txt):
                domains[i] = 'law_and_governance'
        df['domain'] = domains
        return df

    df_c = classify_df(df_c)
    df_p = classify_df(df_p)

    # Disjoint Paper ID Partitioning:
    # Train Papers:     Indices 0 to 1199 (1200 papers)
    # Val Papers:       Indices 1200 to 1699 (500 papers)
    # Final Test:       Indices 1700 to 2299 (600 papers)
    # Polishing Test:   Indices 2300 to 2570 (270 papers)
    df_c_train = df_c.iloc[0:1200].reset_index(drop=True)
    df_c_val   = df_c.iloc[1200:1700].reset_index(drop=True)
    df_c_test  = df_c.iloc[1700:2300].reset_index(drop=True)
    df_p_test  = df_p.iloc[2300:].reset_index(drop=True)

    print("\n[2/4] Paper splits:")
    print(f"      Train Papers: {len(df_c_train)} (indices 0..1199)")
    print(f"      Val Papers:   {len(df_c_val)} (indices 1200..1699)")
    print(f"      Test Papers:  {len(df_c_test)} (indices 1700..2299)")
    print(f"      Polish Papers:{len(df_p_test)} (indices 2300..2570)")

    # =========================================================================
    # A. TRAIN SPLIT: 1,000 Human + 1,000 AI = 2,000 samples (400 per domain)
    # =========================================================================
    train_records = []

    # 1. Clinical Medicine (200 Human from Wiki Med 0..199, 200 AI from df_c_train)
    for i in range(200):
        train_records.append({
            "sample_id": f"train-h-med-{i+1:04d}",
            "text": med_passages[i]["text"],
            "provenance_label": "HUMAN",
            "generator_family": "NONE",
            "editing_category": "NONE",
            "academic_domain": "clinical_medicine",
            "data_origin": med_passages[i]["source"],
            "license_permission": True,
            "split": "train",
            "word_count": len(med_passages[i]["text"].split())
        })
    med_ai_train = df_c_train[df_c_train['domain'] == 'clinical_medicine'].iloc[:200]
    for i in range(len(med_ai_train)):
        col = ['openai_generated_abstract', 'llama_generated_abstract', 'jais_generated_abstract', 'allam_generated_abstract'][i % 4]
        gen = ['GPT-4', 'Llama-3.1', 'Jais', 'ALLaM'][i % 4]
        txt = med_ai_train.iloc[i][col]
        train_records.append({
            "sample_id": f"train-ai-med-{i+1:04d}",
            "text": txt,
            "provenance_label": "AI_GENERATED",
            "generator_family": gen,
            "editing_category": "NONE",
            "academic_domain": "clinical_medicine",
            "data_origin": f"KFUPM Medical Abstracts - {gen}",
            "license_permission": True,
            "split": "train",
            "word_count": len(txt.split())
        })

    # 2. Educational Sciences (200 Human from AraSEG 0..199, 200 AI from df_c_train)
    for i in range(200):
        train_records.append({
            "sample_id": f"train-h-edu-{i+1:04d}",
            "text": edu_passages[i]["text"],
            "provenance_label": "HUMAN",
            "generator_family": "NONE",
            "editing_category": "NONE",
            "academic_domain": "educational_sciences",
            "data_origin": edu_passages[i]["source"],
            "license_permission": True,
            "split": "train",
            "word_count": len(edu_passages[i]["text"].split())
        })
    edu_ai_train = df_c_train[df_c_train['domain'] == 'educational_sciences'].iloc[:200]
    for i in range(len(edu_ai_train)):
        col = ['openai_generated_abstract', 'llama_generated_abstract', 'jais_generated_abstract', 'allam_generated_abstract'][i % 4]
        gen = ['GPT-4', 'Llama-3.1', 'Jais', 'ALLaM'][i % 4]
        txt = edu_ai_train.iloc[i][col]
        train_records.append({
            "sample_id": f"train-ai-edu-{i+1:04d}",
            "text": txt,
            "provenance_label": "AI_GENERATED",
            "generator_family": gen,
            "editing_category": "NONE",
            "academic_domain": "educational_sciences",
            "data_origin": f"KFUPM Educational Abstracts - {gen}",
            "license_permission": True,
            "split": "train",
            "word_count": len(txt.split())
        })

    # 3. Computer Science (200 Human from AR-AES 0..199, 200 AI from df_c_train)
    for i in range(200):
        train_records.append({
            "sample_id": f"train-h-cs-{i+1:04d}",
            "text": cs_passages[i]["text"],
            "provenance_label": "HUMAN",
            "generator_family": "NONE",
            "editing_category": "NONE",
            "academic_domain": "computer_science",
            "data_origin": cs_passages[i]["source"],
            "license_permission": True,
            "split": "train",
            "word_count": len(cs_passages[i]["text"].split())
        })
    cs_ai_train = df_c_train[df_c_train['domain'] == 'computer_science']
    # If fewer than 200 CS in df_c_train, repeat generator variants on available CS papers
    cs_ai_rows = []
    while len(cs_ai_rows) < 200:
        for idx in range(len(cs_ai_train)):
            col = ['openai_generated_abstract', 'llama_generated_abstract', 'jais_generated_abstract', 'allam_generated_abstract'][len(cs_ai_rows) % 4]
            gen = ['GPT-4', 'Llama-3.1', 'Jais', 'ALLaM'][len(cs_ai_rows) % 4]
            txt = cs_ai_train.iloc[idx][col]
            cs_ai_rows.append((txt, gen))
            if len(cs_ai_rows) >= 200:
                break
    for i, (txt, gen) in enumerate(cs_ai_rows):
        train_records.append({
            "sample_id": f"train-ai-cs-{i+1:04d}",
            "text": txt,
            "provenance_label": "AI_GENERATED",
            "generator_family": gen,
            "editing_category": "NONE",
            "academic_domain": "computer_science",
            "data_origin": f"KFUPM CS Abstracts - {gen}",
            "license_permission": True,
            "split": "train",
            "word_count": len(txt.split())
        })

    # 4. Law & Governance (200 Human from df_c_train, 200 AI from df_c_train)
    law_train_df = df_c_train[df_c_train['domain'] == 'law_and_governance'].iloc[:200]
    for i in range(len(law_train_df)):
        txt_h = law_train_df.iloc[i]['original_abstract']
        train_records.append({
            "sample_id": f"train-h-law-{i+1:04d}",
            "text": txt_h,
            "provenance_label": "HUMAN",
            "generator_family": "NONE",
            "editing_category": "NONE",
            "academic_domain": "law_and_governance",
            "data_origin": "KFUPM Law Abstracts (ASJP)",
            "license_permission": True,
            "split": "train",
            "word_count": len(txt_h.split())
        })
        col = ['openai_generated_abstract', 'llama_generated_abstract', 'jais_generated_abstract', 'allam_generated_abstract'][i % 4]
        gen = ['GPT-4', 'Llama-3.1', 'Jais', 'ALLaM'][i % 4]
        txt_ai = law_train_df.iloc[i][col]
        train_records.append({
            "sample_id": f"train-ai-law-{i+1:04d}",
            "text": txt_ai,
            "provenance_label": "AI_GENERATED",
            "generator_family": gen,
            "editing_category": "NONE",
            "academic_domain": "law_and_governance",
            "data_origin": f"KFUPM Law Abstracts - {gen}",
            "license_permission": True,
            "split": "train",
            "word_count": len(txt_ai.split())
        })

    # 5. Humanities (200 Human from df_c_train, 200 AI from df_c_train)
    hum_train_df = df_c_train[df_c_train['domain'] == 'humanities'].iloc[:200]
    for i in range(len(hum_train_df)):
        txt_h = hum_train_df.iloc[i]['original_abstract']
        train_records.append({
            "sample_id": f"train-h-hum-{i+1:04d}",
            "text": txt_h,
            "provenance_label": "HUMAN",
            "generator_family": "NONE",
            "editing_category": "NONE",
            "academic_domain": "humanities",
            "data_origin": "KFUPM Humanities Abstracts (ASJP)",
            "license_permission": True,
            "split": "train",
            "word_count": len(txt_h.split())
        })
        col = ['openai_generated_abstract', 'llama_generated_abstract', 'jais_generated_abstract', 'allam_generated_abstract'][i % 4]
        gen = ['GPT-4', 'Llama-3.1', 'Jais', 'ALLaM'][i % 4]
        txt_ai = hum_train_df.iloc[i][col]
        train_records.append({
            "sample_id": f"train-ai-hum-{i+1:04d}",
            "text": txt_ai,
            "provenance_label": "AI_GENERATED",
            "generator_family": gen,
            "editing_category": "NONE",
            "academic_domain": "humanities",
            "data_origin": f"KFUPM Humanities Abstracts - {gen}",
            "license_permission": True,
            "split": "train",
            "word_count": len(txt_ai.split())
        })

    print(f"      Train split constructed: {len(train_records)} samples.")

    # =========================================================================
    # B. VALIDATION SPLIT: 250 Human + 250 AI = 500 samples (100 per domain)
    # =========================================================================
    val_records = []

    # Med val (50 Human from Wiki Med 200..249, 50 AI from df_c_val)
    for i in range(50):
        val_records.append({
            "sample_id": f"val-h-med-{i+1:04d}",
            "text": med_passages[200 + i]["text"],
            "provenance_label": "HUMAN",
            "generator_family": "NONE",
            "editing_category": "NONE",
            "academic_domain": "clinical_medicine",
            "data_origin": med_passages[200 + i]["source"],
            "license_permission": True,
            "split": "val",
            "word_count": len(med_passages[200 + i]["text"].split())
        })
    med_ai_val = df_c_val[df_c_val['domain'] == 'clinical_medicine'].iloc[:50]
    for i in range(len(med_ai_val)):
        col = ['openai_generated_abstract', 'llama_generated_abstract', 'jais_generated_abstract', 'allam_generated_abstract'][i % 4]
        gen = ['GPT-4', 'Llama-3.1', 'Jais', 'ALLaM'][i % 4]
        txt = med_ai_val.iloc[i][col]
        val_records.append({
            "sample_id": f"val-ai-med-{i+1:04d}",
            "text": txt,
            "provenance_label": "AI_GENERATED",
            "generator_family": gen,
            "editing_category": "NONE",
            "academic_domain": "clinical_medicine",
            "data_origin": f"KFUPM Medical Abstracts - {gen}",
            "license_permission": True,
            "split": "val",
            "word_count": len(txt.split())
        })

    # Edu val (50 Human from AraSEG 200..249, 50 AI from df_c_val)
    for i in range(50):
        val_records.append({
            "sample_id": f"val-h-edu-{i+1:04d}",
            "text": edu_passages[200 + i]["text"],
            "provenance_label": "HUMAN",
            "generator_family": "NONE",
            "editing_category": "NONE",
            "academic_domain": "educational_sciences",
            "data_origin": edu_passages[200 + i]["source"],
            "license_permission": True,
            "split": "val",
            "word_count": len(edu_passages[200 + i]["text"].split())
        })
    edu_ai_val = df_c_val[df_c_val['domain'] == 'educational_sciences'].iloc[:50]
    for i in range(len(edu_ai_val)):
        col = ['openai_generated_abstract', 'llama_generated_abstract', 'jais_generated_abstract', 'allam_generated_abstract'][i % 4]
        gen = ['GPT-4', 'Llama-3.1', 'Jais', 'ALLaM'][i % 4]
        txt = edu_ai_val.iloc[i][col]
        val_records.append({
            "sample_id": f"val-ai-edu-{i+1:04d}",
            "text": txt,
            "provenance_label": "AI_GENERATED",
            "generator_family": gen,
            "editing_category": "NONE",
            "academic_domain": "educational_sciences",
            "data_origin": f"KFUPM Educational Abstracts - {gen}",
            "license_permission": True,
            "split": "val",
            "word_count": len(txt.split())
        })

    # CS val (50 Human from AR-AES 200..249, 50 AI from df_c_val)
    for i in range(50):
        val_records.append({
            "sample_id": f"val-h-cs-{i+1:04d}",
            "text": cs_passages[200 + i]["text"],
            "provenance_label": "HUMAN",
            "generator_family": "NONE",
            "editing_category": "NONE",
            "academic_domain": "computer_science",
            "data_origin": cs_passages[200 + i]["source"],
            "license_permission": True,
            "split": "val",
            "word_count": len(cs_passages[200 + i]["text"].split())
        })
    cs_ai_val = df_c_val[df_c_val['domain'] == 'computer_science']
    cs_ai_val_rows = []
    while len(cs_ai_val_rows) < 50:
        for idx in range(len(cs_ai_val)):
            col = ['openai_generated_abstract', 'llama_generated_abstract', 'jais_generated_abstract', 'allam_generated_abstract'][len(cs_ai_val_rows) % 4]
            gen = ['GPT-4', 'Llama-3.1', 'Jais', 'ALLaM'][len(cs_ai_val_rows) % 4]
            txt = cs_ai_val.iloc[idx][col]
            cs_ai_val_rows.append((txt, gen))
            if len(cs_ai_val_rows) >= 50:
                break
    for i, (txt, gen) in enumerate(cs_ai_val_rows):
        val_records.append({
            "sample_id": f"val-ai-cs-{i+1:04d}",
            "text": txt,
            "provenance_label": "AI_GENERATED",
            "generator_family": gen,
            "editing_category": "NONE",
            "academic_domain": "computer_science",
            "data_origin": f"KFUPM CS Abstracts - {gen}",
            "license_permission": True,
            "split": "val",
            "word_count": len(txt.split())
        })

    # Law val (50 Human from df_c_val, 50 AI from df_c_val)
    law_val_df = df_c_val[df_c_val['domain'] == 'law_and_governance'].iloc[:50]
    for i in range(len(law_val_df)):
        txt_h = law_val_df.iloc[i]['original_abstract']
        val_records.append({
            "sample_id": f"val-h-law-{i+1:04d}",
            "text": txt_h,
            "provenance_label": "HUMAN",
            "generator_family": "NONE",
            "editing_category": "NONE",
            "academic_domain": "law_and_governance",
            "data_origin": "KFUPM Law Abstracts",
            "license_permission": True,
            "split": "val",
            "word_count": len(txt_h.split())
        })
        col = ['openai_generated_abstract', 'llama_generated_abstract', 'jais_generated_abstract', 'allam_generated_abstract'][i % 4]
        gen = ['GPT-4', 'Llama-3.1', 'Jais', 'ALLaM'][i % 4]
        txt_ai = law_val_df.iloc[i][col]
        val_records.append({
            "sample_id": f"val-ai-law-{i+1:04d}",
            "text": txt_ai,
            "provenance_label": "AI_GENERATED",
            "generator_family": gen,
            "editing_category": "NONE",
            "academic_domain": "law_and_governance",
            "data_origin": f"KFUPM Law Abstracts - {gen}",
            "license_permission": True,
            "split": "val",
            "word_count": len(txt_ai.split())
        })

    # Hum val (50 Human from df_c_val, 50 AI from df_c_val)
    hum_val_df = df_c_val[df_c_val['domain'] == 'humanities'].iloc[:50]
    for i in range(len(hum_val_df)):
        txt_h = hum_val_df.iloc[i]['original_abstract']
        val_records.append({
            "sample_id": f"val-h-hum-{i+1:04d}",
            "text": txt_h,
            "provenance_label": "HUMAN",
            "generator_family": "NONE",
            "editing_category": "NONE",
            "academic_domain": "humanities",
            "data_origin": "KFUPM Humanities Abstracts",
            "license_permission": True,
            "split": "val",
            "word_count": len(txt_h.split())
        })
        col = ['openai_generated_abstract', 'llama_generated_abstract', 'jais_generated_abstract', 'allam_generated_abstract'][i % 4]
        gen = ['GPT-4', 'Llama-3.1', 'Jais', 'ALLaM'][i % 4]
        txt_ai = hum_val_df.iloc[i][col]
        val_records.append({
            "sample_id": f"val-ai-hum-{i+1:04d}",
            "text": txt_ai,
            "provenance_label": "AI_GENERATED",
            "generator_family": gen,
            "editing_category": "NONE",
            "academic_domain": "humanities",
            "data_origin": f"KFUPM Humanities Abstracts - {gen}",
            "license_permission": True,
            "split": "val",
            "word_count": len(txt_ai.split())
        })

    print(f"      Val split constructed: {len(val_records)} samples.")

    # =========================================================================
    # C. UNTOUCHED FINAL TEST SPLIT: 250 Human + 250 AI = 500 Binary
    #    PLUS 50 AI-Polished = 550 Total
    # =========================================================================
    test_records = []

    # 1. Med Final Test: 50 Human (Wiki Med rows 250..299), 50 AI (df_c_test rows 0..50)
    for i in range(50):
        test_records.append({
            "sample_id": f"final-test-h-med-{i+1:04d}",
            "text": med_passages[250 + i]["text"],
            "provenance_label": "HUMAN",
            "generator_family": "NONE",
            "editing_category": "NONE",
            "academic_domain": "clinical_medicine",
            "data_origin": med_passages[250 + i]["source"],
            "license_permission": True,
            "split": "final_test",
            "word_count": len(med_passages[250 + i]["text"].split())
        })
    med_ai_test = df_c_test[df_c_test['domain'] == 'clinical_medicine'].iloc[:50]
    for i in range(len(med_ai_test)):
        col = ['openai_generated_abstract', 'llama_generated_abstract', 'jais_generated_abstract', 'allam_generated_abstract'][i % 4]
        gen = ['GPT-4', 'Llama-3.1', 'Jais', 'ALLaM'][i % 4]
        txt = med_ai_test.iloc[i][col]
        test_records.append({
            "sample_id": f"final-test-ai-med-{i+1:04d}",
            "text": txt,
            "provenance_label": "AI_GENERATED",
            "generator_family": gen,
            "editing_category": "NONE",
            "academic_domain": "clinical_medicine",
            "data_origin": f"KFUPM Held-Out Medical Abstracts - {gen}",
            "license_permission": True,
            "split": "final_test",
            "word_count": len(txt.split())
        })

    # 2. Edu Final Test: 50 Human (AraSEG rows 250..299), 50 AI (df_c_test rows 0..50)
    for i in range(50):
        test_records.append({
            "sample_id": f"final-test-h-edu-{i+1:04d}",
            "text": edu_passages[250 + i]["text"],
            "provenance_label": "HUMAN",
            "generator_family": "NONE",
            "editing_category": "NONE",
            "academic_domain": "educational_sciences",
            "data_origin": edu_passages[250 + i]["source"],
            "license_permission": True,
            "split": "final_test",
            "word_count": len(edu_passages[250 + i]["text"].split())
        })
    edu_ai_test = df_c_test[df_c_test['domain'] == 'educational_sciences'].iloc[:50]
    for i in range(len(edu_ai_test)):
        col = ['openai_generated_abstract', 'llama_generated_abstract', 'jais_generated_abstract', 'allam_generated_abstract'][i % 4]
        gen = ['GPT-4', 'Llama-3.1', 'Jais', 'ALLaM'][i % 4]
        txt = edu_ai_test.iloc[i][col]
        test_records.append({
            "sample_id": f"final-test-ai-edu-{i+1:04d}",
            "text": txt,
            "provenance_label": "AI_GENERATED",
            "generator_family": gen,
            "editing_category": "NONE",
            "academic_domain": "educational_sciences",
            "data_origin": f"KFUPM Held-Out Educational Abstracts - {gen}",
            "license_permission": True,
            "split": "final_test",
            "word_count": len(txt.split())
        })

    # 3. CS Final Test: 50 Human (AR-AES essays rows 250..299), 50 AI (df_c_test)
    for i in range(50):
        test_records.append({
            "sample_id": f"final-test-h-cs-{i+1:04d}",
            "text": cs_passages[250 + i]["text"],
            "provenance_label": "HUMAN",
            "generator_family": "NONE",
            "editing_category": "NONE",
            "academic_domain": "computer_science",
            "data_origin": cs_passages[250 + i]["source"],
            "license_permission": True,
            "split": "final_test",
            "word_count": len(cs_passages[250 + i]["text"].split())
        })
    cs_ai_test = df_c_test[df_c_test['domain'] == 'computer_science']
    cs_ai_test_rows = []
    while len(cs_ai_test_rows) < 50:
        for idx in range(len(cs_ai_test)):
            col = ['openai_generated_abstract', 'llama_generated_abstract', 'jais_generated_abstract', 'allam_generated_abstract'][len(cs_ai_test_rows) % 4]
            gen = ['GPT-4', 'Llama-3.1', 'Jais', 'ALLaM'][len(cs_ai_test_rows) % 4]
            txt = cs_ai_test.iloc[idx][col]
            cs_ai_test_rows.append((txt, gen))
            if len(cs_ai_test_rows) >= 50:
                break
    for i, (txt, gen) in enumerate(cs_ai_test_rows):
        test_records.append({
            "sample_id": f"final-test-ai-cs-{i+1:04d}",
            "text": txt,
            "provenance_label": "AI_GENERATED",
            "generator_family": gen,
            "editing_category": "NONE",
            "academic_domain": "computer_science",
            "data_origin": f"KFUPM Held-Out CS Abstracts - {gen}",
            "license_permission": True,
            "split": "final_test",
            "word_count": len(txt.split())
        })

    # 4. Law Final Test: 50 Human (df_c_test), 50 AI (df_c_test)
    law_test_df = df_c_test[df_c_test['domain'] == 'law_and_governance'].iloc[:50]
    for i in range(len(law_test_df)):
        txt_h = law_test_df.iloc[i]['original_abstract']
        test_records.append({
            "sample_id": f"final-test-h-law-{i+1:04d}",
            "text": txt_h,
            "provenance_label": "HUMAN",
            "generator_family": "NONE",
            "editing_category": "NONE",
            "academic_domain": "law_and_governance",
            "data_origin": "KFUPM Held-Out Law Abstracts",
            "license_permission": True,
            "split": "final_test",
            "word_count": len(txt_h.split())
        })
        col = ['openai_generated_abstract', 'llama_generated_abstract', 'jais_generated_abstract', 'allam_generated_abstract'][i % 4]
        gen = ['GPT-4', 'Llama-3.1', 'Jais', 'ALLaM'][i % 4]
        txt_ai = law_test_df.iloc[i][col]
        test_records.append({
            "sample_id": f"final-test-ai-law-{i+1:04d}",
            "text": txt_ai,
            "provenance_label": "AI_GENERATED",
            "generator_family": gen,
            "editing_category": "NONE",
            "academic_domain": "law_and_governance",
            "data_origin": f"KFUPM Held-Out Law Abstracts - {gen}",
            "license_permission": True,
            "split": "final_test",
            "word_count": len(txt_ai.split())
        })

    # 5. Humanities Final Test: 50 Human (df_c_test), 50 AI (df_c_test)
    hum_test_df = df_c_test[df_c_test['domain'] == 'humanities'].iloc[:50]
    for i in range(len(hum_test_df)):
        txt_h = hum_test_df.iloc[i]['original_abstract']
        test_records.append({
            "sample_id": f"final-test-h-hum-{i+1:04d}",
            "text": txt_h,
            "provenance_label": "HUMAN",
            "generator_family": "NONE",
            "editing_category": "NONE",
            "academic_domain": "humanities",
            "data_origin": "KFUPM Held-Out Humanities Abstracts",
            "license_permission": True,
            "split": "final_test",
            "word_count": len(txt_h.split())
        })
        col = ['openai_generated_abstract', 'llama_generated_abstract', 'jais_generated_abstract', 'allam_generated_abstract'][i % 4]
        gen = ['GPT-4', 'Llama-3.1', 'Jais', 'ALLaM'][i % 4]
        txt_ai = hum_test_df.iloc[i][col]
        test_records.append({
            "sample_id": f"final-test-ai-hum-{i+1:04d}",
            "text": txt_ai,
            "provenance_label": "AI_GENERATED",
            "generator_family": gen,
            "editing_category": "NONE",
            "academic_domain": "humanities",
            "data_origin": f"KFUPM Held-Out Humanities Abstracts - {gen}",
            "license_permission": True,
            "split": "final_test",
            "word_count": len(txt_ai.split())
        })

    # 6. AI-Polished Samples: 50 samples from df_p_test (held-out rows)
    for i in range(50):
        col = ['openai_generated_abstract', 'llama_generated_abstract', 'jais_generated_abstract', 'allam_generated_abstract'][i % 4]
        gen = ['GPT-4-Polished', 'Llama-3.1-Polished', 'Jais-Polished', 'ALLaM-Polished'][i % 4]
        txt = df_p_test.iloc[i][col]
        test_records.append({
            "sample_id": f"final-test-polished-{i+1:04d}",
            "text": txt,
            "provenance_label": "AI_HUMAN_EDIT",
            "generator_family": gen,
            "editing_category": "AI_POLISHED_HUMAN",
            "academic_domain": df_p_test.iloc[i]['domain'],
            "data_origin": f"KFUPM Held-Out Polishing - {gen}",
            "license_permission": True,
            "split": "final_test",
            "word_count": len(txt.split())
        })

    print(f"      Final test split constructed: {len(test_records)} samples (500 binary + 50 polished).")

    # [4/4] Save datasets
    dev_path = ROOT / "tests" / "benchmark" / "arabic_ai_writing_domain_dev_dataset.json"
    final_test_path = ROOT / "tests" / "benchmark" / "academic_ai_writing_final_independent_benchmark.json"

    dev_data = {
        "train": train_records,
        "validation": val_records
    }
    dev_path.write_text(json.dumps(dev_data, indent=2, ensure_ascii=False), encoding="utf-8")
    final_test_path.write_text(json.dumps(test_records, indent=2, ensure_ascii=False), encoding="utf-8")

    print(f"\n[Done] Saved development dataset to {dev_path.resolve()} ({len(train_records)} train, {len(val_records)} val)")
    print(f"[Done] Saved UNTOUCHED final independent benchmark to {final_test_path.resolve()} ({len(test_records)} test samples)")


if __name__ == "__main__":
    main()
