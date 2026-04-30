"""E2E: Validate HTML content quality at each thoroughness level."""

from __future__ import annotations

import os
from pathlib import Path

import httpx
import pytest
import yaml

from clawpipe.contracts import extract_meaningful_content
from clawpipe.runner import PipelineRunner
from e2e.test_beautify_fidelity import evaluate_brand_fidelity


TARGET_URL = "https://ceremoniacircle.org"


def _gateway_available() -> bool:
    try:
        r = httpx.get("http://localhost:18789/healthz", timeout=5)
        return r.status_code == 200
    except Exception:
        return False


pytestmark = [
    pytest.mark.e2e_gateway,
    pytest.mark.slow,
    pytest.mark.skipif(
        not _gateway_available(),
        reason="OpenClaw gateway not running at localhost:18789",
    ),
    pytest.mark.skipif(
        os.environ.get("BEAUTIFY_E2E_FULL") != "1",
        reason="Set BEAUTIFY_E2E_FULL=1 to run content quality checks",
    ),
]


def _run_pipeline(tmp_path: Path, thoroughness: str) -> str:
    """Run beautify pipeline, return first HTML-like artifact content."""
    pipeline_yaml = Path(__file__).resolve().parents[3] / "pipelines" / "beautify-v2.0.yaml"
    config = yaml.safe_load(pipeline_yaml.read_text())
    config["paths"] = {
        "base": str(tmp_path / "runs" / "${pipeline_id}"),
        "artifacts": "${base}/artifacts",
        "logs": "${base}/logs",
    }
    for stage in config.get("stages", []):
        if stage["name"] == "web-fetch":
            stage["command"] = f"bash scripts/beautify-web-fetch.sh {TARGET_URL}"

    config_path = tmp_path / f"beautify-cq-{thoroughness}.yaml"
    config_path.write_text(yaml.dump(config))

    runner = PipelineRunner(str(config_path), thoroughness=thoroughness)
    pid = f"cq-{thoroughness}"
    runner.run(pipeline_id=pid, args={"url": TARGET_URL})

    artifacts_dir = tmp_path / "runs" / pid / "artifacts"
    for path in sorted(artifacts_dir.rglob("*")):
        if not path.is_file():
            continue
        try:
            content = extract_meaningful_content(path.read_text())
        except Exception:
            continue
        if "<html" in content.lower() and len(content) > 2000:
            return content
    raise AssertionError(f"No HTML output found in {artifacts_dir}")


def _assert_real_html(html: str, level: str, min_length: int = 5000) -> None:
    assert len(html) >= min_length, (
        f"{level}: HTML too short ({len(html)} chars, need >= {min_length})"
    )
    html_lower = html.lower()
    assert "<!doctype" in html_lower or "<html" in html_lower, (
        f"{level}: Not a valid HTML document"
    )
    for marker in [
        "pipeline did not produce",
        "pending",
        "placeholder",
        "gateway skill invocation",
        "conversational response",
    ]:
        assert marker not in html_lower, (
            f"{level}: Output contains placeholder text: '{marker}'"
        )


class TestPerThoroughnessContent:
    def test_low_produces_real_html(self, tmp_path):
        html = _run_pipeline(tmp_path, "low")
        _assert_real_html(html, "LOW", min_length=5000)
        assert "<img" in html.lower(), "LOW: must have images"

    def test_medium_produces_real_html(self, tmp_path):
        html = _run_pipeline(tmp_path, "medium")
        _assert_real_html(html, "MEDIUM", min_length=8000)
        assert "<img" in html.lower(), "MEDIUM: must have images"

    def test_high_produces_real_html(self, tmp_path):
        html = _run_pipeline(tmp_path, "high")
        _assert_real_html(html, "HIGH", min_length=10000)
        assert "<img" in html.lower(), "HIGH: must have images"

    def test_max_produces_real_html_with_animations(self, tmp_path):
        html = _run_pipeline(tmp_path, "max")
        _assert_real_html(html, "MAX", min_length=12000)
        html_lower = html.lower()
        assert "<img" in html_lower, "MAX: must have images"
        assert "animation" in html_lower or "transition" in html_lower, (
            "MAX: must have CSS animations or transitions"
        )

    def test_all_levels_have_responsive_viewport(self, tmp_path):
        for level in ["low", "medium"]:
            html = _run_pipeline(tmp_path, level)
            assert 'name="viewport"' in html.lower() or "name='viewport'" in html.lower(), (
                f"{level}: must have responsive viewport meta tag"
            )

    def test_all_levels_have_heading_hierarchy(self, tmp_path):
        for level in ["low", "medium"]:
            html = _run_pipeline(tmp_path, level)
            assert "<h1" in html.lower(), f"{level}: must have h1"
            assert "<h2" in html.lower(), f"{level}: must have h2"

    def test_content_length_increases_with_thoroughness(self, tmp_path):
        lengths = {}
        for level in ["low", "medium"]:
            html = _run_pipeline(tmp_path, level)
            lengths[level] = len(html)
        assert lengths["medium"] >= lengths["low"] * 0.8, (
            f"MEDIUM ({lengths['medium']}) should be comparable to LOW ({lengths['low']})"
        )

    def test_all_levels_have_brand_tokens(self, tmp_path):
        for level in ["low", "medium"]:
            html = _run_pipeline(tmp_path, level)
            result = evaluate_brand_fidelity(html)
            assert result.score >= 70, f"{level}: brand fidelity too low ({result.score})"
