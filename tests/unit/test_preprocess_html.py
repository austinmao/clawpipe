from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "beautify-preprocess-html.py"


class TestPreprocessHTML:
    def test_basic_extraction(self, tmp_path):
        html = """<!DOCTYPE html>
<html><head><meta name="description" content="Test site"></head>
<body>
<section><h1>Welcome</h1><p>Hello world</p></section>
<section><h2>About</h2><p>We do things</p><img src="hero.jpg" alt="Hero"></section>
</body></html>"""
        raw = tmp_path / "raw.html"
        out = tmp_path / "output.json"
        raw.write_text(html)

        result = subprocess.run(
            [sys.executable, str(SCRIPT), str(raw), str(out)],
            capture_output=True,
            text=True,
            check=False,
        )

        assert result.returncode == 0, result.stderr
        data = json.loads(out.read_text())
        assert data["heading_count"] == 2
        assert data["image_count"] == 1
        assert data["section_count"] >= 2
        assert "Welcome" in data["headings"][0]["text"]
        assert data["images"][0]["src"] == "hero.jpg"

    def test_large_html_under_50kb(self, tmp_path):
        sections = "".join(
            f"<section><h2>Section {i}</h2><p>{'x' * 500}</p></section>"
            for i in range(200)
        )
        html = f"<!DOCTYPE html><html><body>{sections}</body></html>"
        raw = tmp_path / "raw.html"
        out = tmp_path / "output.json"
        raw.write_text(html)

        subprocess.run([sys.executable, str(SCRIPT), str(raw), str(out)], check=True)

        assert out.stat().st_size < 50_000

    def test_scripts_and_styles_excluded(self, tmp_path):
        html = """<!DOCTYPE html><html><body>
<script>var secret = "password123";</script>
<style>body { color: #333; }</style>
<p>Visible text</p>
</body></html>"""
        raw = tmp_path / "raw.html"
        out = tmp_path / "output.json"
        raw.write_text(html)

        subprocess.run([sys.executable, str(SCRIPT), str(raw), str(out)], check=True)
        data = json.loads(out.read_text())
        assert "password123" not in data["visible_text_preview"]
        assert "Visible text" in data["visible_text_preview"]

    def test_css_signals_extracted(self, tmp_path):
        html = """<!DOCTYPE html><html><head>
<style>
:root { --brand-primary: #14B8A6; --brand-dark: #0D1117; }
body { font-family: 'Montserrat', sans-serif; color: rgb(51, 51, 51); }
</style></head><body><p>Test</p></body></html>"""
        raw = tmp_path / "raw.html"
        out = tmp_path / "output.json"
        raw.write_text(html)

        subprocess.run([sys.executable, str(SCRIPT), str(raw), str(out)], check=True)
        data = json.loads(out.read_text())
        props = {p["name"] for p in data["css_signals"]["custom_properties"]}
        assert "--brand-primary" in props
        assert "#14B8A6" in data["css_signals"]["colors"]
        assert any("Montserrat" in font for font in data["css_signals"]["fonts"])
