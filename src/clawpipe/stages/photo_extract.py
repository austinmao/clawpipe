"""photo-extract clawpipe stage wrapper.

Wraps the two-pass image extraction scripts:
  scripts/image-extract-scan.py   (Pass 1 — HTML catalog scan)
  scripts/image-extract-download.py (Pass 2 — selective download)

C1 output contract:
  {"image_dir": str, "manifest_path": str, "image_count": int}

Empty source URL → empty manifest written, exit 0, warning logged (FR-009).
Per-image download failure → skip + continue; image_count reflects successes.
"""
from __future__ import annotations

import html as _html_module
import logging
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parents[4]
_SCAN_SCRIPT = _REPO_ROOT / "scripts" / "image-extract-scan.py"
_DOWNLOAD_SCRIPT = _REPO_ROOT / "scripts" / "image-extract-download.py"

_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".heic", ".webp", ".gif"}

try:
    import yaml as _yaml

    def _load_yaml(text: str) -> Any:
        return _yaml.safe_load(text)

    def _dump_yaml(data: Any) -> str:
        return _yaml.safe_dump(data, allow_unicode=True, sort_keys=False)

except ImportError:
    import json as _json

    def _load_yaml(text: str) -> Any:  # type: ignore[misc]
        return _json.loads(text)

    def _dump_yaml(data: Any) -> str:  # type: ignore[misc]
        return _json.dumps(data, indent=2, ensure_ascii=False)


def _resolve_catalog_urls(catalog_path: Path, base_url: str) -> None:
    """Resolve relative URLs in the catalog against base_url and unescape HTML entities.

    image-extract-scan.py emits relative paths (e.g. /_next/image?...) and
    HTML-encoded query strings (e.g. &amp; instead of &) when it reads from a
    local HTML file that has no page_url context.  This post-processing step
    converts every relative `url` field to an absolute URL so the download
    script can fetch it.
    """
    if not catalog_path.exists():
        return
    text = catalog_path.read_text(encoding="utf-8")
    data = _load_yaml(text)
    if not isinstance(data, dict):
        return
    entries = data.get("entries", [])
    if not entries:
        return
    changed = False
    for entry in entries:
        raw = entry.get("url", "")
        if not raw:
            continue
        # Unescape HTML entities first (&amp; → &, etc.)
        unescaped = _html_module.unescape(raw)
        # Resolve relative URLs against base
        resolved = urllib.parse.urljoin(base_url, unescaped)
        if resolved != raw:
            entry["url"] = resolved
            changed = True
        # Also fix srcset entries if present
        srcset = entry.get("srcset", "")
        if srcset:
            unescaped_srcset = _html_module.unescape(srcset)
            if unescaped_srcset != srcset:
                entry["srcset"] = unescaped_srcset
                changed = True
    if changed:
        catalog_path.write_text(_dump_yaml(data), encoding="utf-8")
        logger.debug("photo-extract: resolved %d catalog entries against %s", len(entries), base_url)


class PhotoExtractStage:
    """Clawpipe stage: photo-extract (C1 contract).

    Args:
        source: Source URL to extract images from.
        out_dir: Output directory; will contain image-library/ and image-library.yaml.
    """

    def __init__(self, source: str, out_dir: str) -> None:
        self._source = source
        self._out_dir = Path(out_dir)

    def run(self) -> dict[str, Any]:
        """Execute the two-pass image extraction and return the C1 output dict.

        Returns:
            {
                "image_dir": str,       # absolute path to image-library/ directory
                "manifest_path": str,   # absolute path to image-library.yaml
                "image_count": int,     # number of successfully downloaded images
            }
        """
        out_dir = self._out_dir
        out_dir.mkdir(parents=True, exist_ok=True)

        catalog = out_dir / "image-catalog.yaml"
        lib_dir = out_dir / "image-library"
        manifest = out_dir / "image-library.yaml"

        # Pass 1: scan HTML for image catalog.
        # image-extract-scan.py reads HTML from a file path or stdin; it does
        # NOT fetch URLs itself.  When source looks like a URL, fetch the HTML
        # here and write it to a temp file so the script can read it.
        scan_input: str | None = None  # temp HTML file when we fetched the URL
        scan_source_arg = self._source
        is_url = self._source.startswith(("http://", "https://"))
        if is_url:
            try:
                req = urllib.request.Request(
                    self._source,
                    headers={"User-Agent": "Mozilla/5.0 (compatible; photo-extract/1.0)"},
                )
                with urllib.request.urlopen(req, timeout=20) as resp:
                    html_bytes = resp.read()
                tmp = tempfile.NamedTemporaryFile(
                    suffix=".html", delete=False, mode="wb"
                )
                tmp.write(html_bytes)
                tmp.close()
                scan_input = tmp.name
                scan_source_arg = scan_input
            except Exception as exc:
                logger.warning("photo-extract: failed to fetch %r: %s", self._source, exc)

        scan_cmd = [
            sys.executable, str(_SCAN_SCRIPT),
            scan_source_arg,
            "--output", str(catalog),
        ]
        scan_result = subprocess.run(scan_cmd, capture_output=True, text=True)
        if scan_input:
            try:
                Path(scan_input).unlink(missing_ok=True)
            except OSError:
                pass
        if scan_result.returncode != 0:
            logger.warning(
                "image-extract-scan exit %d for source %r: %s",
                scan_result.returncode, self._source, scan_result.stderr,
            )

        # Between passes: resolve relative URLs and unescape HTML entities so
        # the download script receives absolute URLs it can actually fetch.
        if is_url and catalog.exists():
            _resolve_catalog_urls(catalog, self._source)

        # Pass 2: download selected images (only when catalog was written)
        if catalog.exists():
            dl_cmd = [
                sys.executable, str(_DOWNLOAD_SCRIPT),
                str(catalog),
                "--output-dir", str(lib_dir),
                "--manifest", str(manifest),
            ]
            dl_result = subprocess.run(dl_cmd, capture_output=True, text=True)
            if dl_result.returncode != 0:
                logger.warning(
                    "image-extract-download exit %d: %s",
                    dl_result.returncode, dl_result.stderr,
                )

        # Normalise outputs: ensure lib_dir and manifest always exist
        lib_dir.mkdir(exist_ok=True)
        if not manifest.exists():
            manifest.write_text("entries: []\n", encoding="utf-8")

        image_count = sum(
            1 for f in lib_dir.iterdir() if f.suffix.lower() in _IMAGE_EXTS
        )

        return {
            "image_dir": str(lib_dir),
            "manifest_path": str(manifest),
            "image_count": image_count,
        }
