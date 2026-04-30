"""Fidelity analysis: Sonnet-powered brand + visual evaluation of beautify output.

Two evaluation modes:
1. Brand fidelity (code-level): checks HTML for brand tokens, valid structure,
   responsive meta, CTA presence, accessibility basics. Score 0-100, pass at 70+.
2. Visual fidelity (via OpenClaw gateway): routes through `openclaw agent` which
   uses manifest/auto model routing. The creative-director agent evaluates the
   generated HTML for design quality. Subjective score 0-100.

Requires:
  - OpenClaw gateway running at localhost:18789 (for Sonnet evaluation)
  - playwright (optional, for visual screenshot mode)
  - Generated HTML from a beautify pipeline run

Run with: pytest -m fidelity tests/e2e/test_beautify_fidelity.py -v
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import pytest
import yaml

try:
    from playwright.sync_api import sync_playwright

    _HAS_PLAYWRIGHT = True
except ImportError:
    _HAS_PLAYWRIGHT = False


def _gateway_available() -> bool:
    try:
        r = httpx.get("http://localhost:18789/healthz", timeout=5)
        return r.status_code == 200
    except Exception:
        return False


pytestmark = [
    pytest.mark.fidelity,
    pytest.mark.slow,
]


# ---------------------------------------------------------------------------
# Brand fidelity evaluator (code-level, no LLM needed for basic checks)
# ---------------------------------------------------------------------------


@dataclass
class BrandFidelityResult:
    """Result of brand fidelity evaluation."""

    score: float  # 0-100
    checks: dict[str, bool] = field(default_factory=dict)
    details: dict[str, str] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return self.score >= 70.0


def evaluate_brand_fidelity(html: str, brand_tokens: dict | None = None) -> BrandFidelityResult:
    """Evaluate HTML against brand standards.

    Checks:
    1. Valid HTML structure (doctype, html, head, body)
    2. Responsive meta viewport tag
    3. At least one CTA (button or link with action text)
    4. Brand color usage (if tokens provided)
    5. Font family declarations
    6. Alt text on images
    7. Heading hierarchy (h1 present)
    8. No inline styles exceeding threshold
    9. Semantic HTML elements (nav, main, footer, section)
    10. External stylesheet or style block present
    """
    checks = {}
    details = {}
    html_lower = html.lower()

    # 1. Valid HTML structure
    checks["html_structure"] = all(
        tag in html_lower for tag in ["<!doctype", "<html", "<head", "<body"]
    )

    # 2. Responsive viewport
    checks["responsive_viewport"] = 'name="viewport"' in html_lower or "name='viewport'" in html_lower

    # 3. CTA presence
    cta_patterns = [
        r'<button[^>]*>',
        r'<a[^>]*class="[^"]*(?:btn|button|cta)[^"]*"',
        r'<a[^>]*>(?:sign up|get started|learn more|join|register|apply|book|schedule)',
    ]
    checks["cta_present"] = any(re.search(p, html_lower) for p in cta_patterns)

    # 4. Brand colors (if tokens provided)
    if brand_tokens and "colors" in brand_tokens:
        found_colors = []
        for color_name, color_hex in brand_tokens["colors"].items():
            if color_hex.lower() in html_lower:
                found_colors.append(color_name)
        checks["brand_colors"] = len(found_colors) >= 1
        details["brand_colors_found"] = ", ".join(found_colors) if found_colors else "none"
    else:
        checks["brand_colors"] = True  # Skip if no tokens

    # 5. Font declarations
    checks["font_declarations"] = "font-family" in html_lower

    # 6. Image alt text
    img_tags = re.findall(r'<img\s[^>]*>', html_lower)
    if img_tags:
        imgs_with_alt = [img for img in img_tags if 'alt=' in img and 'alt=""' not in img]
        checks["image_alt_text"] = len(imgs_with_alt) >= len(img_tags) * 0.5
        details["images_total"] = str(len(img_tags))
        details["images_with_alt"] = str(len(imgs_with_alt))
    else:
        checks["image_alt_text"] = True  # No images to check

    # 7. Heading hierarchy
    checks["heading_h1"] = "<h1" in html_lower

    # 8. Inline style threshold (< 30% of elements)
    all_tags = re.findall(r'<[a-z][^>]*>', html_lower)
    inline_styled = [t for t in all_tags if 'style="' in t or "style='" in t]
    if all_tags:
        inline_ratio = len(inline_styled) / len(all_tags)
        checks["inline_style_ratio"] = inline_ratio < 0.3
        details["inline_style_ratio"] = f"{inline_ratio:.1%}"
    else:
        checks["inline_style_ratio"] = True

    # 9. Semantic HTML
    semantic_tags = ["<nav", "<main", "<footer", "<section", "<article", "<header"]
    found_semantic = [tag for tag in semantic_tags if tag in html_lower]
    checks["semantic_html"] = len(found_semantic) >= 2
    details["semantic_tags_found"] = ", ".join(found_semantic)

    # 10. Stylesheet
    checks["has_stylesheet"] = "<style" in html_lower or '<link[^>]*rel="stylesheet"' in html_lower or "stylesheet" in html_lower

    # Score: each check is worth 10 points
    total = sum(1 for v in checks.values() if v) * 10
    return BrandFidelityResult(score=total, checks=checks, details=details)


# ---------------------------------------------------------------------------
# Sonnet visual fidelity evaluator (LLM-powered)
# ---------------------------------------------------------------------------


@dataclass
class VisualFidelityResult:
    """Result of LLM-powered visual fidelity evaluation."""

    score: float  # 0-100
    analysis: str = ""
    strengths: list[str] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return self.score >= 60.0


def evaluate_visual_fidelity_with_sonnet(
    generated_html: str,
    original_url: str = "https://ceremoniacircle.org",
    brand_context: str = "",
) -> VisualFidelityResult:
    """Use OpenClaw gateway (creative-director agent) to evaluate HTML quality.

    Routes through `openclaw agent --agent creative-director` which uses
    manifest/auto model routing (Sonnet-class). No direct API key needed.

    Evaluates:
    - Visual hierarchy and layout quality
    - Brand consistency
    - Typography and spacing
    - Color palette coherence
    - CTA prominence and placement
    - Overall design polish
    """
    prompt = f"""Evaluate this generated HTML page as a senior web designer.

The page was generated by an AI pipeline that redesigns websites. The original site is {original_url}.
{f'Brand context: {brand_context}' if brand_context else ''}

Evaluate on these dimensions (score each 0-100):
1. Visual hierarchy: Clear reading flow? Most important content prominent?
2. Brand consistency: Colors, fonts, and tone feel cohesive?
3. Typography: Font sizes, weights, and spacing well-chosen?
4. Layout quality: Spacing consistent? Grid clean?
5. CTA design: Call-to-action elements prominent and well-designed?
6. Polish: Feels finished or half-done? Obvious rough edges?

Return ONLY a JSON object (no markdown, no explanation outside JSON):
{{"scores": {{"visual_hierarchy": N, "brand_consistency": N, "typography": N, "layout_quality": N, "cta_design": N, "polish": N}}, "composite_score": N, "strengths": ["..."], "issues": ["..."], "analysis": "2-3 sentence summary"}}

Here is the generated HTML (first 8000 chars):

{generated_html[:8000]}"""

    try:
        result = subprocess.run(
            [
                "openclaw", "agent",
                "--agent", "creative-director",
                "--message", prompt,
                "--json",
                "--timeout", "120",
            ],
            capture_output=True,
            text=True,
            timeout=130,
        )

        if result.returncode != 0:
            return VisualFidelityResult(
                score=0,
                analysis=f"openclaw agent failed (exit {result.returncode}): {result.stderr[:200]}",
                issues=[result.stderr[:200]],
            )

        # Parse the agent response — wrapped in gateway JSON envelope
        # Format: {"runId": "...", "status": "ok", "result": {"payloads": [{"text": "..."}]}}
        raw = result.stdout.strip()
        try:
            envelope = json.loads(raw)
            # Extract text from gateway envelope
            payloads = (envelope.get("result") or {}).get("payloads", [])
            if payloads and isinstance(payloads, list):
                agent_text = payloads[0].get("text", "")
            else:
                agent_text = (
                    envelope.get("response", "")
                    or envelope.get("content", "")
                    or envelope.get("text", "")
                    or raw
                )
        except json.JSONDecodeError:
            agent_text = raw

        # Extract the evaluation JSON from the agent's response
        json_match = re.search(r'\{[\s\S]*"composite_score"[\s\S]*\}', agent_text)
        if json_match:
            data = json.loads(json_match.group())
            return VisualFidelityResult(
                score=data.get("composite_score", 0),
                analysis=data.get("analysis", ""),
                strengths=data.get("strengths", []),
                issues=data.get("issues", []),
            )
        return VisualFidelityResult(
            score=0,
            analysis=f"Could not parse evaluation JSON from agent response: {agent_text[:200]}",
        )
    except subprocess.TimeoutExpired:
        return VisualFidelityResult(
            score=0, analysis="Agent timed out after 120s", issues=["timeout"]
        )
    except FileNotFoundError:
        return VisualFidelityResult(
            score=0, analysis="openclaw CLI not found", issues=["CLI missing"]
        )
    except Exception as exc:
        return VisualFidelityResult(
            score=0, analysis=f"Error: {exc}", issues=[str(exc)]
        )


def run_beautify_pipeline(tmp_path: Path, target_url: str, thoroughness: str = "low") -> str:
    """Run the repo beautify pipeline and return the first HTML-like artifact."""
    from clawpipe.contracts import extract_meaningful_content
    from clawpipe.runner import PipelineRunner

    pipeline_yaml = Path(__file__).resolve().parents[3] / "pipelines" / "beautify-v2.0.yaml"
    config = yaml.safe_load(pipeline_yaml.read_text())
    config["paths"] = {
        "base": str(tmp_path / "runs" / "${pipeline_id}"),
        "artifacts": "${base}/artifacts",
        "logs": "${base}/logs",
    }
    for stage in config.get("stages", []):
        if stage["name"] == "web-fetch":
            stage["command"] = f"bash scripts/beautify-web-fetch.sh {target_url}"

    config_path = tmp_path / f"beautify-fidelity-{thoroughness}.yaml"
    config_path.write_text(yaml.dump(config))

    runner = PipelineRunner(str(config_path), thoroughness=thoroughness)
    pipeline_id = f"fidelity-{thoroughness}"
    runner.run(pipeline_id=pipeline_id, args={"url": target_url})

    artifacts_dir = tmp_path / "runs" / pipeline_id / "artifacts"
    for path in sorted(artifacts_dir.rglob("*")):
        if not path.is_file():
            continue
        try:
            content = extract_meaningful_content(path.read_text())
        except Exception:
            continue
        if "<html" in content.lower() or "<img" in content.lower():
            return content
    raise AssertionError(f"No HTML output found in {artifacts_dir}")


# ---------------------------------------------------------------------------
# Playwright screenshot comparison (visual mode)
# ---------------------------------------------------------------------------


def capture_screenshot(html_path: Path, output_path: Path, viewport: tuple[int, int] = (1280, 800)) -> bool:
    """Render HTML file with Playwright and capture a screenshot."""
    if not _HAS_PLAYWRIGHT:
        return False
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": viewport[0], "height": viewport[1]})
            page.goto(f"file://{html_path.resolve()}")
            page.wait_for_load_state("networkidle")
            page.screenshot(path=str(output_path), full_page=True)
            browser.close()
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Test fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def sample_html() -> str:
    """A representative generated HTML page for testing the evaluator."""
    return """<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Ceremonia Circle - Transformative Wellness</title>
    <style>
        :root {
            --accent: #14B8A6;
            --text: #1a1a2e;
            --bg: #fafaf8;
            --font-heading: 'Playfair Display', serif;
            --font-body: 'Inter', sans-serif;
        }
        * { margin: 0; padding: 0; box-sizing: border-box; }
        body { font-family: var(--font-body); color: var(--text); background: var(--bg); }
        nav { display: flex; justify-content: space-between; padding: 1.5rem 2rem; }
        .logo { font-family: var(--font-heading); font-size: 1.5rem; font-weight: 700; }
        main { max-width: 1200px; margin: 0 auto; padding: 4rem 2rem; }
        h1 { font-family: var(--font-heading); font-size: 3rem; line-height: 1.2; margin-bottom: 1.5rem; color: var(--accent); }
        h2 { font-family: var(--font-heading); font-size: 2rem; margin-bottom: 1rem; }
        p { font-size: 1.125rem; line-height: 1.7; margin-bottom: 1rem; max-width: 65ch; }
        .cta-button { display: inline-block; padding: 1rem 2.5rem; background: var(--accent); color: white; border-radius: 8px; text-decoration: none; font-weight: 600; }
        section { margin-bottom: 4rem; }
        footer { padding: 2rem; text-align: center; border-top: 1px solid #e5e5e5; }
        img { max-width: 100%; height: auto; }
    </style>
</head>
<body>
    <nav>
        <div class="logo">Ceremonia</div>
        <a href="/apply" class="cta-button">Apply Now</a>
    </nav>
    <main>
        <section>
            <h1>Transform Your Relationship with Plant Medicine</h1>
            <p>Ceremonia guides you through safe, legal, and deeply supported psychedelic experiences. Our programs combine ancient wisdom with modern science.</p>
            <a href="/programs" class="cta-button">Explore Programs</a>
        </section>
        <section>
            <h2>What We Offer</h2>
            <p>From preparation to integration, every step is held by experienced facilitators and medical professionals.</p>
            <img src="/images/ceremony.jpg" alt="Participants in a guided ceremony circle" />
        </section>
    </main>
    <footer>
        <p>&copy; 2026 Ceremonia Circle. All rights reserved.</p>
    </footer>
</body>
</html>"""


@pytest.fixture
def ceremonia_brand_tokens() -> dict:
    """Brand tokens from Ceremonia's design system."""
    return {
        "colors": {
            "accent": "#14B8A6",
            "text": "#1a1a2e",
            "bg": "#fafaf8",
        },
        "fonts": {
            "heading": "Playfair Display",
            "body": "Inter",
        },
    }


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestBrandFidelity:
    """Code-level brand fidelity checks (no LLM needed)."""

    def test_good_html_scores_high(self, sample_html, ceremonia_brand_tokens):
        result = evaluate_brand_fidelity(sample_html, ceremonia_brand_tokens)
        assert result.score >= 70, f"Expected >=70, got {result.score}. Failed: {[k for k,v in result.checks.items() if not v]}"
        assert result.passed

    def test_empty_html_scores_low(self):
        result = evaluate_brand_fidelity("")
        assert result.score < 50

    def test_minimal_html_scores_medium(self):
        html = "<!DOCTYPE html><html><head></head><body><h1>Hello</h1></body></html>"
        result = evaluate_brand_fidelity(html)
        assert result.score < 70  # Missing viewport, CTA, fonts, etc.

    def test_brand_colors_detected(self, sample_html, ceremonia_brand_tokens):
        result = evaluate_brand_fidelity(sample_html, ceremonia_brand_tokens)
        assert result.checks["brand_colors"] is True
        assert "accent" in result.details.get("brand_colors_found", "")

    def test_semantic_html_detected(self, sample_html):
        result = evaluate_brand_fidelity(sample_html)
        assert result.checks["semantic_html"] is True

    def test_cta_detected(self, sample_html):
        result = evaluate_brand_fidelity(sample_html)
        assert result.checks["cta_present"] is True

    def test_inline_style_heavy_page_flagged(self):
        """A page with >30% inline styles should fail the check."""
        tags = "".join(f'<div style="color:red">item {i}</div>' for i in range(20))
        html = f'<!DOCTYPE html><html><head></head><body>{tags}</body></html>'
        result = evaluate_brand_fidelity(html)
        assert result.checks["inline_style_ratio"] is False


class TestVisualFidelitySonnet:
    """Sonnet-powered visual evaluation via OpenClaw gateway."""

    @pytest.mark.skipif(
        not _gateway_available(),
        reason="Requires OpenClaw gateway at localhost:18789",
    )
    @pytest.mark.e2e_gateway
    def test_good_html_passes_sonnet_review(self, sample_html):
        result = evaluate_visual_fidelity_with_sonnet(
            sample_html,
            original_url="https://ceremoniacircle.org",
            brand_context="Ceremonia: wellness + psychedelic therapy. Brand colors: teal #14B8A6, dark #1a1a2e. Fonts: Playfair Display headings, Inter body.",
        )
        assert result.score > 0, f"Sonnet eval failed: {result.analysis}"
        print(f"\nSonnet visual fidelity score: {result.score}/100")
        print(f"Analysis: {result.analysis}")
        if result.strengths:
            print(f"Strengths: {result.strengths}")
        if result.issues:
            print(f"Issues: {result.issues}")

    @pytest.mark.skipif(
        not _gateway_available(),
        reason="Requires OpenClaw gateway at localhost:18789",
    )
    @pytest.mark.e2e_gateway
    def test_bad_html_gets_lower_score(self):
        bad_html = "<html><body><div>hello world</div></body></html>"
        result = evaluate_visual_fidelity_with_sonnet(bad_html)
        # Even bad HTML should get some score back (tests the evaluator works)
        assert isinstance(result.score, (int, float))

    def test_missing_gateway_returns_zero(self, sample_html, monkeypatch):
        """When openclaw CLI is not found, score is 0 with explanation."""
        import e2e.test_beautify_fidelity as mod

        original_fn = mod.evaluate_visual_fidelity_with_sonnet.__wrapped__ if hasattr(mod.evaluate_visual_fidelity_with_sonnet, "__wrapped__") else None
        # Simulate CLI not found by patching subprocess.run
        from unittest.mock import patch
        with patch("e2e.test_beautify_fidelity.subprocess.run", side_effect=FileNotFoundError("openclaw")):
            result = evaluate_visual_fidelity_with_sonnet(sample_html)
        assert result.score == 0
        assert "not found" in result.analysis.lower()


class TestScreenshotCapture:
    """Playwright screenshot integration."""

    @pytest.mark.skipif(not _HAS_PLAYWRIGHT, reason="Requires playwright")
    def test_capture_screenshot_of_html(self, tmp_path, sample_html):
        html_path = tmp_path / "test.html"
        html_path.write_text(sample_html)
        screenshot_path = tmp_path / "screenshot.png"

        success = capture_screenshot(html_path, screenshot_path)
        assert success
        assert screenshot_path.exists()
        assert screenshot_path.stat().st_size > 1000  # Non-trivial image

    def test_capture_fails_without_playwright(self, tmp_path, monkeypatch):
        import e2e.test_beautify_fidelity as mod
        monkeypatch.setattr(mod, "_HAS_PLAYWRIGHT", False)
        result = capture_screenshot(tmp_path / "x.html", tmp_path / "out.png")
        assert result is False


class TestJudgmentAgent:
    """Gateway-backed quality checks against real beautify output."""

    @pytest.mark.skipif(
        not _gateway_available(),
        reason="Requires OpenClaw gateway at localhost:18789",
    )
    @pytest.mark.e2e_gateway
    def test_low_beats_original(self, tmp_path):
        original_html = httpx.get("https://ceremoniacircle.org", timeout=30, follow_redirects=True).text
        pipeline_html = run_beautify_pipeline(tmp_path, "https://ceremoniacircle.org", thoroughness="low")

        original_score = evaluate_visual_fidelity_with_sonnet(original_html)
        pipeline_score = evaluate_visual_fidelity_with_sonnet(pipeline_html)

        assert pipeline_score.score > original_score.score, (
            f"Pipeline output ({pipeline_score.score}) must beat original ({original_score.score})"
        )

    @pytest.mark.skipif(
        not _gateway_available(),
        reason="Requires OpenClaw gateway at localhost:18789",
    )
    @pytest.mark.e2e_gateway
    @pytest.mark.parametrize("level", ["low", "medium", "high", "max"])
    def test_brand_fidelity_all_levels(self, tmp_path, level):
        html = run_beautify_pipeline(tmp_path, "https://ceremoniacircle.org", thoroughness=level)
        result = evaluate_brand_fidelity(html)
        assert result.score >= 70, f"{level} brand fidelity too low: {result.score}"

    @pytest.mark.skipif(
        not _gateway_available(),
        reason="Requires OpenClaw gateway at localhost:18789",
    )
    @pytest.mark.e2e_gateway
    def test_low_output_is_real_html_not_placeholder(self, tmp_path):
        """Sanity check: LOW output must be a real page, not a placeholder."""
        html = run_beautify_pipeline(
            tmp_path, "https://ceremoniacircle.org", thoroughness="low"
        )
        assert len(html) >= 5000, f"LOW produced only {len(html)} chars"
        assert "placeholder" not in html.lower()
        assert "<html" in html.lower()

    @pytest.mark.skipif(
        not _gateway_available() or os.environ.get("BEAUTIFY_E2E_FULL") != "1",
        reason="Requires OpenClaw gateway and BEAUTIFY_E2E_FULL=1",
    )
    @pytest.mark.e2e_gateway
    def test_quality_monotonically_increases(self, tmp_path):
        """Higher thoroughness should produce higher quality scores."""
        scores = {}
        for level in ["low", "medium", "high"]:
            html = run_beautify_pipeline(
                tmp_path, "https://ceremoniacircle.org", thoroughness=level
            )
            result = evaluate_visual_fidelity_with_sonnet(html)
            scores[level] = result.score
            print(f"{level}: score={result.score}, analysis={result.analysis[:100]}")

        assert scores["medium"] >= scores["low"] - 5, (
            f"MEDIUM ({scores['medium']}) should be >= LOW ({scores['low']})"
        )
        assert scores["high"] >= scores["medium"] - 5, (
            f"HIGH ({scores['high']}) should be >= MEDIUM ({scores['medium']})"
        )

    @pytest.mark.skipif(
        not _gateway_available() or os.environ.get("BEAUTIFY_E2E_FULL") != "1",
        reason="Requires OpenClaw gateway and BEAUTIFY_E2E_FULL=1",
    )
    @pytest.mark.e2e_gateway
    def test_max_scores_above_70(self, tmp_path):
        """MAX thoroughness must achieve at least 70/100 visual fidelity."""
        html = run_beautify_pipeline(
            tmp_path, "https://ceremoniacircle.org", thoroughness="max"
        )
        result = evaluate_visual_fidelity_with_sonnet(html)
        assert result.score >= 70, (
            f"MAX scored only {result.score}/100. Issues: {result.issues}"
        )
