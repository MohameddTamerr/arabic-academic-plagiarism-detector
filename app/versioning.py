# -*- coding: utf-8 -*-
"""
السجل المركزي لنسخ ومكونات محرك الفحص الأكاديمي (Central Version Registry):
- يوفر معرفات إصدارات صريحة ومقروءة للمنظومة، والمحرك، ونماذج التطبيع، والاستشهادات، ومخطط التقارير.
- يمنع تناثر الأرقام النصية في الملفات البرمجية.
"""

import json
import sys
from functools import lru_cache
from pathlib import Path


APPLICATION_VERSION = "1.0.0"
APP_VERSION = APPLICATION_VERSION
ENGINE_VERSION = "1.3.0"
REPORT_SCHEMA_VERSION = "1.0"
NORMALIZATION_VERSION = "arabic-normalizer-1.0"
DETECTOR_VERSION = "shingle-jaccard-tfidf-dual-1.3"
CITATION_ENGINE_VERSION = "citation-detector-refined-1.3"
COMMON_TEXT_HANDLING_VERSION = "common-phrases-frontmatter-1.4"
DATABASE_SCHEMA_VERSION = "1.0.0"


@lru_cache(maxsize=1)
def get_release_version() -> str:
    bundle_dir = getattr(sys, '_MEIPASS', None)
    if bundle_dir is not None:
        try:
            manifest = json.loads((Path(bundle_dir) / 'release_manifest.json').read_text(encoding='utf-8'))
            if isinstance(manifest, dict) and manifest.get('application_version') == APPLICATION_VERSION:
                version = manifest.get('release_version')
                if isinstance(version, str) and version:
                    return version
        except (OSError, ValueError):
            pass
    return APPLICATION_VERSION
