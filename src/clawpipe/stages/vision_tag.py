"""Stage: vision-tag — describe R2 photos with a hosted vision model (spec-179).

Contract: specs/179-photo-ingestion/contracts/stage-vision-tag.md

CLI usage:
  python3 -m clawpipe.stages.vision_tag \
      --input <batch-input.json> --source-id <tenant> [--backend manifest|fake]
  python3 -m clawpipe.stages.vision_tag \
      --keys <k1,k2> --source-id <tenant> --backend fake   # ad-hoc CLI

Prints ONE JSON dict to stdout: {"tagged": [...], "failed": [...], "count": N}.
Per-chunk progress checkpoints append to <run-dir>/progress.jsonl so a 500-photo
batch shows continuous progress (SC-002).

Exit codes:
  0 — stage completed (per-item failures land in failed[], never abort)
  2 — argparse usage error (e.g. --input with --keys)
  3 — input validation failed (missing/unreadable manifest)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from clawpipe.backends import get_tagging_backend
from clawpipe.stages.register_r2 import build_slug


def _resolve_backend(name: str):
    """Seam for tests — resolve a TaggingBackend by registry name."""
    return get_tagging_backend(name)


def _load_items(args: argparse.Namespace) -> list[dict]:
    if args.input:
        path = Path(args.input)
        if not path.is_file():
            print(f"vision-tag: manifest not found: {path}", file=sys.stderr)
            raise SystemExit(3)
        try:
            items = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            print(f"vision-tag: manifest is not valid JSON: {exc}", file=sys.stderr)
            raise SystemExit(3) from exc
        if not isinstance(items, list):
            print("vision-tag: manifest must be a JSON array of items", file=sys.stderr)
            raise SystemExit(3)
        return items
    # Ad-hoc CLI mode: comma-separated keys, filename derived from the key.
    keys = [k.strip() for k in (args.keys or "").split(",") if k.strip()]
    return [
        {"key": key, "filename": key.rsplit("/", 1)[-1], "isPrivate": False}
        for key in keys
    ]


def _chunks(items: list[dict], size: int) -> list[list[dict]]:
    return [items[i : i + size] for i in range(0, len(items), size)]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="vision-tag", description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--input", help="path to batch manifest JSON (primary interface)")
    source.add_argument("--keys", help="comma-separated R2 keys (ad-hoc CLI only)")
    parser.add_argument("--source-id", required=True, help="tenant slug (namespacing)")
    parser.add_argument("--bucket", default="", help="storage bucket (config passthrough)")
    parser.add_argument("--prefix", default="", help="tenant prefix (config passthrough)")
    parser.add_argument("--backend", default="manifest", help="tagging backend: manifest|fake")
    parser.add_argument("--detail", default="low", help="vision detail level (cost lever)")
    parser.add_argument("--width", type=int, default=512, help="resize width (cost lever)")
    parser.add_argument("--concurrency", type=int, default=4, help="in-flight vision calls")
    parser.add_argument("--chunk-size", type=int, default=25, help="items per checkpoint chunk")
    parser.add_argument("--model", default=None, help="override model id (default: auto)")
    parser.add_argument(
        "--run-dir",
        default=os.environ.get("CLAWPIPE_RUN_DIR", "."),
        help="directory for progress.jsonl checkpoints",
    )
    args = parser.parse_args(argv)

    items = _load_items(args)
    backend = _resolve_backend(args.backend)
    if args.model:
        os.environ["MANIFEST_VISION_MODEL"] = args.model

    run_dir = Path(args.run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    progress_path = run_dir / "progress.jsonl"

    tagged: list[dict] = []
    failed: list[dict] = []

    for index, chunk in enumerate(_chunks(items, max(1, args.chunk_size))):
        result = backend.describe(
            chunk,
            detail=args.detail,
            width=args.width,
            concurrency=args.concurrency,
        )
        chunk_tagged = []
        for entry in result.get("tagged", []):
            filename = entry.get("filename") or entry["key"].rsplit("/", 1)[-1]
            chunk_tagged.append(
                {
                    **entry,
                    # Echo only — register-r2 is the single owner of slug.
                    "slug": build_slug(args.source_id, filename),
                }
            )
        chunk_failed = list(result.get("failed", []))
        tagged.extend(chunk_tagged)
        failed.extend(chunk_failed)

        with progress_path.open("a", encoding="utf-8") as fh:
            fh.write(
                json.dumps(
                    {
                        "chunk": index,
                        "tagged": len(chunk_tagged),
                        "failed": len(chunk_failed),
                        "total_done": len(tagged) + len(failed),
                        "total": len(items),
                    }
                )
                + "\n"
            )

    # File handoff for register-r2 (--tagged) — stdout stays the contract payload.
    tagged_path = run_dir / "vision-tagged.json"
    tagged_path.write_text(
        json.dumps({"tagged": tagged, "failed": failed}), encoding="utf-8"
    )

    print(
        json.dumps(
            {
                "tagged": tagged,
                "failed": failed,
                "count": len(tagged),
                "tagged_path": str(tagged_path),
            }
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
