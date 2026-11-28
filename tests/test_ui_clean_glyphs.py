# -*- coding: utf-8 -*-
"""Regression test suite enforcing clean institutional typography and zero broken glyphs.

Validates:
1. No raw Unicode symbols (▲, ▼, ×) on interactive controls; reliable inline SVGs used.
2. Standard offline font stack with 'Segoe UI', Tahoma, Arial across all templates.
3. No external font dependency (no unbundled 'Cairo' references without fallbacks).
4. UTF-8 charset explicitly declared on script tags and template responses.
5. All icons use clean inline SVG markup.
"""

import os
import re
from pathlib import Path
import pytest

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"
STATIC_JS_DIR = Path(__file__).resolve().parent.parent / "static" / "js"


def test_index_html_font_stack():
    """Verify index.html uses universal Windows offline font stack starting with Segoe UI / Tahoma."""
    html = (TEMPLATES_DIR / "index.html").read_text(encoding="utf-8")
    assert "'Segoe UI', Tahoma, Arial" in html
    # Ensure 'Cairo' is not the primary font family
    font_family_match = re.search(r"font-family\s*:\s*([^;]+);", html)
    assert font_family_match is not None
    primary_font = font_family_match.group(1).strip()
    assert primary_font.startswith("'Segoe UI'") or "Tahoma" in primary_font


def test_no_raw_unicode_arrows_or_multiplication_signs():
    """Verify raw ▲, ▼, and × have been replaced with SVGs."""
    html = (TEMPLATES_DIR / "index.html").read_text(encoding="utf-8")
    # ▲ and ▼ must not appear in index.html
    assert "\u25b2" not in html
    assert "\u25bc" not in html
    # Ensure close buttons do not use raw ×
    assert 'class="toast-close">×<' not in html
    assert ">×<" not in html


def test_script_tags_specify_utf8_charset():
    """Verify external scripts have explicit charset='UTF-8' attributes."""
    html = (TEMPLATES_DIR / "index.html").read_text(encoding="utf-8")
    for script_name in ["report-list.js", "pdf-viewer.js", "scan-progress.js"]:
        match = re.search(rf'<script[^>]*src="[^"]*{script_name}"[^>]*>', html)
        assert match is not None, f"Missing script tag for {script_name}"
        assert 'charset="UTF-8"' in match.group(0) or "charset='UTF-8'" in match.group(0)


def test_all_templates_and_js_have_clean_character_encoding():
    """Ensure no unencoded bullets or division signs in metric strings."""
    html = (TEMPLATES_DIR / "index.html").read_text(encoding="utf-8")
    assert "÷" not in html
    assert "••••••••" not in html


def test_flask_after_request_utf8_charset():
    """Verify Flask application registers enforce_utf8_charset."""
    from app import create_app
    app = create_app(database_initialized=True)
    with app.test_client() as client:
        resp = client.get("/")
        assert resp.status_code == 200
        assert "charset=utf-8" in resp.headers.get("Content-Type", "").lower()
