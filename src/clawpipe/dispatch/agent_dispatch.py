"""agent_dispatch — dispatch brief to a named skill and emit page-artifact.json.

CLI usage:
  python3 -m clawpipe.dispatch.agent_dispatch \\
    --skill frontend-design \\
    --brief '{"mode":"constrained","slug":"...", ...}' \\
    --output-dir /tmp/out

Exit codes:
  0 — artifact written to <output-dir>/page-artifact.json
  1 — dispatch failed
  3 — invalid arguments

Supported skills:
  frontend-design — generate a lead preview landing page from the brief.
                    mode=constrained: strict layout, token-driven colours.
                    mode=freestyle: looser layout, inferred from URL/slug.

Environment overrides:
  AGENT_DISPATCH_STUB=1 — skip real generation; write a minimal stub artifact.
"""
from __future__ import annotations

import argparse
import html as _html
import json
import os
import re
import sys
from pathlib import Path

# Safe CSS value pattern — hex colors, numbers, units, common keywords only.
_SAFE_CSS_VALUE = re.compile(r'^[a-zA-Z0-9#%., /()_\-]+$')


def _safe_url(url: str) -> str:
    """Return url only if scheme is http or https, else '#'."""
    stripped = url.strip()
    if re.match(r'^https?://', stripped, re.IGNORECASE):
        return stripped
    return "#"


# ---------------------------------------------------------------------------
# HTML generators
# ---------------------------------------------------------------------------

def _css_vars_from_dtcg(dtcg_path: str | None) -> str:
    """Extract CSS custom properties from a DTCG token file (best-effort)."""
    if not dtcg_path:
        return ""
    try:
        resolved = Path(dtcg_path).resolve()
        # Reject path traversal: resolved path must not contain ../ components
        if ".." in resolved.parts:
            print(f"[agent_dispatch] Rejected dtcg_path (traversal): {dtcg_path}", file=sys.stderr)
            return ""
        tokens = json.loads(resolved.read_text())
        if not isinstance(tokens, dict):
            return ""
        lines: list[str] = []
        for key, val in tokens.items():
            if isinstance(val, dict) and "$value" in val:
                raw_val = str(val["$value"])
                if not _SAFE_CSS_VALUE.match(raw_val):
                    continue  # skip unsafe token values silently
                prop = key.replace(".", "-").replace("/", "-").lower()
                lines.append(f"  --{prop}: {raw_val};")
        return "\n".join(lines)
    except Exception as exc:  # noqa: BLE001
        print(f"[agent_dispatch] Failed to load DTCG tokens: {exc}", file=sys.stderr)
        return ""


def _photo_gallery_html(photo_manifest: list[dict]) -> str:
    if not photo_manifest:
        return ""
    items = "".join(
        f'<img src="{_html.escape(_safe_url(p.get("cdn_url","")), quote=True)}" '
        f'alt="{_html.escape(p.get("caption",""), quote=True)}" '
        f'style="width:100%;border-radius:8px;object-fit:cover;height:220px;">'
        for p in photo_manifest[:6]
    )
    return (
        "<section style='padding:40px 24px;background:#f9fafb'>"
        "<h2 style='margin:0 0 20px;font-size:1.5rem;text-align:center'>Gallery</h2>"
        f"<div style='display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:16px'>"
        f"{items}</div></section>"
    )


def _page_html_constrained(brief: dict) -> str:
    """Constrained mode: design-token-driven, professional layout."""
    slug = brief.get("slug", "")
    lead_url = _safe_url(brief.get("lead_url", ""))
    dtcg_path = brief.get("dtcg_path")
    photo_manifest = brief.get("photo_manifest") or []
    css_vars = _css_vars_from_dtcg(dtcg_path)

    # Strip trailing .com domain suffix only, not mid-word "com" substrings
    raw_title = re.sub(r'\bcom$', '', slug.replace("-", " ")).strip().title() or "Welcome"
    title = _html.escape(raw_title)
    lead_url_esc = _html.escape(lead_url, quote=True)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{title}</title>
  <style>
    :root {{
      --color-primary: #0f766e;
      --color-bg: #ffffff;
      --color-text: #1f2937;
      --color-muted: #6b7280;
      --font-heading: system-ui, sans-serif;
{css_vars}
    }}
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{ font-family: var(--font-heading); color: var(--color-text); background: var(--color-bg); }}
    .hero {{
      padding: 80px 24px;
      text-align: center;
      background: linear-gradient(135deg, var(--color-primary) 0%, #134e4a 100%);
      color: #fff;
    }}
    .hero h1 {{ font-size: clamp(2rem, 5vw, 3.5rem); font-weight: 700; margin-bottom: 16px; }}
    .hero p {{ font-size: 1.2rem; opacity: 0.9; max-width: 560px; margin: 0 auto 32px; }}
    .cta {{
      display: inline-block;
      padding: 14px 32px;
      background: #fff;
      color: var(--color-primary);
      font-weight: 600;
      border-radius: 8px;
      text-decoration: none;
    }}
    .section {{ padding: 60px 24px; max-width: 960px; margin: 0 auto; }}
    .source-note {{
      font-size: 0.75rem;
      color: var(--color-muted);
      text-align: center;
      padding: 16px;
      border-top: 1px solid #e5e7eb;
    }}
  </style>
</head>
<body>
  <div class="hero">
    <h1>{title}</h1>
    <p>Discover what makes {title} exceptional — curated just for you.</p>
    <a class="cta" href="{lead_url_esc}" target="_blank" rel="noopener">Visit Website</a>
  </div>
  {_photo_gallery_html(photo_manifest)}
  <div class="section">
    <p style="color:var(--color-muted);text-align:center">
      This preview was generated from <a href="{lead_url_esc}">{lead_url_esc}</a>.
    </p>
  </div>
  <p class="source-note">Preview generated by Lumina · {_html.escape(slug)}</p>
</body>
</html>"""


def _page_html_freestyle(brief: dict) -> str:
    """Freestyle mode: looser layout, bolder typography, inferred palette."""
    slug = brief.get("slug", "")
    lead_url = _safe_url(brief.get("lead_url", ""))
    photo_manifest = brief.get("photo_manifest") or []
    raw_title = re.sub(r'\bcom$', '', slug.replace("-", " ")).strip().title() or "Welcome"
    title = _html.escape(raw_title)
    lead_url_esc = _html.escape(lead_url, quote=True)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{title}</title>
  <style>
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{ font-family: Georgia, serif; background: #fafaf8; color: #1a1a1a; }}
    .hero {{
      min-height: 70vh;
      display: flex;
      flex-direction: column;
      justify-content: center;
      align-items: center;
      text-align: center;
      padding: 60px 24px;
      background: #1a1a1a;
      color: #f5f0e8;
    }}
    .hero h1 {{
      font-size: clamp(2.5rem, 8vw, 5rem);
      font-weight: 400;
      letter-spacing: -0.02em;
      margin-bottom: 24px;
      line-height: 1.1;
    }}
    .hero .sub {{
      font-size: 1.1rem;
      opacity: 0.7;
      max-width: 480px;
      margin-bottom: 40px;
    }}
    .cta {{
      padding: 12px 36px;
      border: 1px solid #f5f0e8;
      color: #f5f0e8;
      text-decoration: none;
      letter-spacing: 0.06em;
      font-size: 0.85rem;
      text-transform: uppercase;
    }}
    .source-note {{
      font-size: 0.7rem;
      color: #999;
      text-align: center;
      padding: 16px;
    }}
  </style>
</head>
<body>
  <div class="hero">
    <h1>{title}</h1>
    <p class="sub">An intimate look at what {title} has to offer.</p>
    <a class="cta" href="{lead_url_esc}" target="_blank" rel="noopener">Explore</a>
  </div>
  {_photo_gallery_html(photo_manifest)}
  <p class="source-note">Lumina preview · {lead_url_esc}</p>
</body>
</html>"""


# ---------------------------------------------------------------------------
# Dispatch router
# ---------------------------------------------------------------------------

SKILL_HANDLERS: dict[str, dict] = {
    "frontend-design": {
        "constrained": _page_html_constrained,
        "freestyle": _page_html_freestyle,
    },
}


def dispatch(skill: str, brief: dict, output_dir: str) -> int:
    handlers = SKILL_HANDLERS.get(skill)
    if not handlers:
        print(f"[agent_dispatch] Unknown skill: {skill!r}", file=sys.stderr)
        return 1

    mode = brief.get("mode", "constrained")
    if mode not in handlers:
        print(f"[agent_dispatch] Unknown mode {mode!r}, falling back to 'constrained'", file=sys.stderr)
    handler = handlers.get(mode, handlers.get("constrained"))

    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    if os.environ.get("AGENT_DISPATCH_STUB") == "1":
        site_html = f"<p>STUB:{skill}:{mode}</p>"
    else:
        try:
            site_html = handler(brief)
        except Exception as exc:  # noqa: BLE001
            print(f"[agent_dispatch] Generation failed: {exc}", file=sys.stderr)
            return 1

    artifact = {
        "siteHtml": site_html,
        "draft": brief.get("draft", True),
        "generator": f"frontend-design/{mode}",
        "slug": brief.get("slug", ""),
    }
    (out_dir / "page-artifact.json").write_text(json.dumps(artifact, indent=2))
    print(json.dumps({"exit_code": 0, "skill": skill, "mode": mode,
                      "artifact": str(out_dir / "page-artifact.json")}))
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Dispatch brief to skill, emit page-artifact.json")
    parser.add_argument("--skill", required=True, help="Skill name (e.g. frontend-design)")
    parser.add_argument("--brief", required=True, help="JSON brief string")
    parser.add_argument("--output-dir", required=True, help="Directory for page-artifact.json")
    args = parser.parse_args()

    try:
        brief = json.loads(args.brief)
    except json.JSONDecodeError as exc:
        print(f"[agent_dispatch] Invalid brief JSON: {exc}", file=sys.stderr)
        sys.exit(3)

    sys.exit(dispatch(args.skill, brief, args.output_dir))


if __name__ == "__main__":
    main()
