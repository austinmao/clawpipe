"""Stage: register-r2 — stamp cdn_url + own slug for tagged photos (spec-179).

Contract: specs/179-photo-ingestion/contracts/stage-register-r2.md

CLI usage:
  python3 -m clawpipe.stages.register_r2 \
      --tagged <vision-tag-output.json> --input <batch-input.json> \
      --source-id <tenant> [--run-dir <dir>]

Never re-uploads bytes. Private items get cdn_url=None (never publicly
servable). Writes ${run_dir}/photo-metadata.json in the exact shape the
EXISTING photo_gbrain_index reader consumes ({"records": [...]}).
Prints ONE JSON dict to stdout: {"metadata_path", "registered", "records"}.

Exit codes:
  0 — metadata written
  3 — input validation failed
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from clawpipe.backends.storage_backend import public_url

# ---------------------------------------------------------------------------
# Slug helpers — mirrors photo_gbrain_index._slug_part / build_slug exactly
# so this stage can generate the same deterministic photo-page key without
# importing from a sibling module (FR-015 cross-language parity).
# ---------------------------------------------------------------------------

def _slug_part(text: str) -> str:
    """Normalise a string to URL-safe lowercase slug characters."""
    stem = Path(text).stem if "." in text else text
    slug = re.sub(r"[^a-z0-9]+", "-", stem.lower()).strip("-")
    return slug or "untitled"


def build_slug(source_id: str, filename: str) -> str:
    """Return a deterministic, URL-safe slug for a photo page.

    Identical algorithm to ``photo_gbrain_index.build_slug`` — kept here so
    register_r2 can compute slugs independently (no cross-stage import).

    Args:
        source_id: Tenant/run identifier (e.g. ``"ceremonia-retreat-2024"``).
        filename:  Photo filename (e.g. ``"golden-hour.jpg"``).

    Returns:
        Slug string.  Example: ``"photo-asset/ceremonia-retreat-2024/golden-hour"``
    """
    return f"photo-asset/{_slug_part(source_id)}/{_slug_part(filename)}"


def _load_json(path_str: str, label: str):
    path = Path(path_str)
    if not path.is_file():
        print(f"register-r2: {label} not found: {path}", file=sys.stderr)
        raise SystemExit(3)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        print(f"register-r2: {label} is not valid JSON: {exc}", file=sys.stderr)
        raise SystemExit(3) from exc


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="register-r2", description=__doc__)
    parser.add_argument("--tagged", required=True, help="vision-tag output JSON path")
    parser.add_argument("--input", default=None, help="batch manifest JSON path (per-item fields)")
    parser.add_argument("--source-id", required=True, help="tenant slug")
    parser.add_argument("--bucket", default="", help="storage bucket (config passthrough)")
    parser.add_argument("--prefix", default="", help="tenant prefix (config passthrough)")
    parser.add_argument("--run-dir", default=".", help="directory for photo-metadata.json")
    args = parser.parse_args(argv)

    tagged_raw = _load_json(args.tagged, "tagged input")
    tagged = tagged_raw.get("tagged", tagged_raw) if isinstance(tagged_raw, dict) else tagged_raw
    if not isinstance(tagged, list):
        print("register-r2: tagged input must be a list", file=sys.stderr)
        raise SystemExit(3)

    # Per-item manifest fields (roleHint, isPrivate, dimensions, captureDate —
    # client-extracted at upload; this stage never touches bytes).
    manifest_by_key: dict[str, dict] = {}
    if args.input:
        manifest = _load_json(args.input, "batch manifest")
        if isinstance(manifest, list):
            manifest_by_key = {
                item["key"]: item for item in manifest if isinstance(item, dict) and "key" in item
            }

    # Keyed by slug — this stage is the single owner of slug (DX review #9b);
    # a duplicate filename UPDATES the record rather than duplicating (FR-007).
    records_by_slug: dict[str, dict] = {}
    for entry in tagged:
        key = entry["key"]
        filename = entry.get("filename") or key.rsplit("/", 1)[-1]
        slug = build_slug(args.source_id, filename)
        item = manifest_by_key.get(key, {})
        is_private = item.get("isPrivate", False) is True
        tags = list(entry.get("tags", []))
        records_by_slug[slug] = {
            "slug": slug,
            "r2_key": key,
            # Private records never carry a durable public URL (FR-012, eng #3).
            "cdn_url": None if is_private else public_url(key),
            "caption": entry.get("caption", ""),
            "tags": tags,
            # The existing photo_gbrain_index reader maps tags via "themes".
            "themes": tags,
            "filename": filename,
            "role_hint": item.get("roleHint"),
            "dimensions": item.get("dimensions"),
            "capture_date": item.get("captureDate"),
            "is_private": is_private,
            "source": "upload",
        }

    run_dir = Path(args.run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    metadata_path = run_dir / "photo-metadata.json"
    records = list(records_by_slug.values())
    metadata_path.write_text(json.dumps({"records": records}, indent=2), encoding="utf-8")

    print(
        json.dumps(
            {
                "metadata_path": str(metadata_path),
                "registered": len(records),
                "records": [
                    {"slug": r["slug"], "cdn_url": r["cdn_url"]} for r in records
                ],
            }
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
