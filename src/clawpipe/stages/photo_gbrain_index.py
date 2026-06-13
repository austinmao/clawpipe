"""photo-gbrain-index clawpipe stage wrapper.

Wraps ``scripts/gbrain_recall/ingest.py stage-photos`` to serialise photo
metadata records into typed gbrain pages, then optionally ingests them into
the local PGLite brain via ``gbrain ingest`` + ``gbrain sync``.

Contracts (spec-169):
  C4  — CLI: clawpipe run photo-gbrain-index --metadata <path>
            --source-id <ID> --out <pages_dir>
            [--priorities <json>] [--home <GBRAIN_HOME>] [--dry-run]
  FR-013 — source_id is a runtime input, never hardcoded
  FR-015 — deterministic slug from source_id + filename (idempotent re-ingest)
  FR-007 / SC-006 — --dry-run serialises pages but skips gbrain ingest/sync
  Constitution III — DATABASE_URL, POSTGRES_URL, GBRAIN_* stripped from
                     every subprocess environment
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

import yaml

# ---------------------------------------------------------------------------
# Slug helpers (FR-015)
# ---------------------------------------------------------------------------

def _slug_part(text: str) -> str:
    """Normalise a string to URL-safe lowercase slug characters."""
    stem = Path(text).stem if "." in text else text
    slug = re.sub(r"[^a-z0-9]+", "-", stem.lower()).strip("-")
    return slug or "untitled"


def build_slug(source_id: str, filename: str) -> str:
    """Return a deterministic, URL-safe slug for a photo page.

    Incorporates both *source_id* and *filename* so that:
    - the same photo always yields the same slug (FR-015 idempotent re-ingest)
    - photos from different sources never collide

    Args:
        source_id: Tenant/run identifier (e.g. ``"ceremonia-retreat-2024"``).
        filename:  Photo filename (e.g. ``"golden-hour.jpg"``).

    Returns:
        Lowercase, hyphen-delimited string safe for URLs and filesystem paths.
        Example: ``"photo-asset/ceremonia-retreat-2024/golden-hour"``
    """
    return f"photo-asset/{_slug_part(source_id)}/{_slug_part(filename)}"


# Expose under the name the task spec calls for (FR-015 mentions generate_slug)
generate_slug = build_slug


# ---------------------------------------------------------------------------
# Environment safety (Constitution III)
# ---------------------------------------------------------------------------

def _safe_env() -> dict[str, str]:
    """Build a subprocess environment with all remote-DB and GBRAIN_* vars stripped.

    Strips any key that:
    - contains ``DATABASE_URL`` (catches ``DATABASE_URL``, ``DATABASE_URL_UNPOOLED``,
      ``GBRAIN_DATABASE_URL``, ``GBRAIN_DIRECT_DATABASE_URL``, shadow variants)
    - starts with ``POSTGRES_URL`` (catches ``POSTGRES_URL``, ``POSTGRES_URL_POOLED``)
    - starts with ``GBRAIN_`` (catches ``GBRAIN_API_KEY``, ``GBRAIN_HOME``, etc.)

    The ``--home`` flag is passed as a CLI argument to gbrain subprocesses rather
    than via an environment variable, keeping the environment clean of all GBRAIN_*
    keys (Constitution III).
    """
    env: dict[str, str] = {}
    for key, value in os.environ.items():
        upper = key.upper()
        if "DATABASE_URL" in upper:
            continue
        if upper.startswith("POSTGRES_URL"):
            continue
        if upper.startswith("GBRAIN_"):
            continue
        env[key] = value

    return env


# ---------------------------------------------------------------------------
# Core logic — used by both run() (argparse path) and index_photos() (API path)
# ---------------------------------------------------------------------------

def _build_page_record(record: dict[str, Any], source_id: str) -> dict[str, Any]:
    """Map one metadata record to an Entity-3 photo-asset page dict.

    Carries the spec-184 LibraryPhotoHit round-trip fields that register_r2
    already emits (r2_key, tags, role_hint, dimensions, source) so the Phase-6
    gbrain reader can reconstruct a hit without a second lookup. Every emitted
    page is public by construction (private records are excluded upstream in
    :func:`_serialize_pages`); the explicit ``is_private: False`` marker lets the
    reader double-filter defensively (FR-007, spec-184 R4).
    """
    filename = record.get("filename", "")
    return {
        "page_type": "photo-asset",
        "slug": build_slug(source_id, filename),
        "source_id": source_id,
        "filename": filename,
        "r2_key": record.get("r2_key", ""),
        "cdn_url": record.get("cdn_url") or "",
        "mood": record.get("mood", ""),
        "scene": record.get("scene", ""),
        "setting": record.get("setting", ""),
        "ceremony_type": record.get("ceremony_type", ""),
        "people": record.get("people", ""),
        "themes": record.get("themes", []),
        "tags": record.get("tags", []),
        "suitable_for": record.get("suitable_for", []),
        "caption": record.get("caption", ""),
        "role_hint": record.get("role_hint"),
        "dimensions": record.get("dimensions"),
        "source": record.get("source", "upload"),
        # Only public records reach this point; marker is explicit for the reader.
        "is_private": False,
    }


def _serialize_pages(
    records: list[dict[str, Any]],
    source_id: str,
    out_dir: Path,
) -> list[dict[str, Any]]:
    """Serialise *records* into JSON page files under *out_dir*.

    Each record becomes one ``.json`` file named by its slug.  The directory
    is created if it does not exist.  Returns the list of page dicts written.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    pages: list[dict[str, Any]] = []
    for record in records:
        # FR-007 / spec-184 R4: private photos are never indexed into the shared
        # gbrain corpus — their caption/themes/mood must not be searchable by any
        # consumer. Exclude before serialization, before any gbrain ingest.
        if record.get("is_private") is True:
            continue
        page = _build_page_record(record, source_id)
        # Use the leaf of the slug as the filename to keep the flat dir tidy
        leaf = page["slug"].replace("/", "__")
        page_file = out_dir / f"{leaf}.json"
        page_file.write_text(json.dumps(page, ensure_ascii=False), encoding="utf-8")
        pages.append(page)
    return pages


# Frontmatter keys carried onto each gbrain photo-asset page. Order is cosmetic
# (the reader parses by key); ``slug`` is the put key, not a frontmatter field.
_FRONTMATTER_KEYS = (
    "page_type", "source_id", "filename", "r2_key", "cdn_url", "caption",
    "mood", "scene", "setting", "ceremony_type", "people", "themes", "tags",
    "suitable_for", "role_hint", "dimensions", "source", "is_private",
)


def _page_to_markdown(page: dict[str, Any]) -> str:
    """Render one photo-asset page dict as YAML-frontmatter markdown for ``gbrain put``.

    The body carries the human-readable, searchable terms (caption + themes +
    tags + scene words) so gbrain's tsvector keyword search can find the page;
    the structured fields live in the frontmatter so the spec-184 reader can
    reconstruct a LibraryPhotoHit on ``gbrain get`` (R2/R4 round-trip).
    """
    frontmatter = {k: page.get(k) for k in _FRONTMATTER_KEYS if page.get(k) is not None}
    fm_yaml = yaml.safe_dump(frontmatter, sort_keys=False, allow_unicode=True).strip()

    body_terms: list[str] = []
    caption = page.get("caption")
    if caption:
        body_terms.append(str(caption))
    for key in ("themes", "tags", "suitable_for"):
        value = page.get(key)
        if isinstance(value, (list, tuple)):
            body_terms.extend(str(v) for v in value if str(v).strip())
    for key in ("mood", "scene", "setting", "ceremony_type", "people"):
        value = page.get(key)
        if value:
            body_terms.append(str(value))
    body = " ".join(body_terms)
    return f"---\n{fm_yaml}\n---\n\n{body}\n"


class GbrainIngestError(RuntimeError):
    """Raised when a ``gbrain put``/``sync`` subprocess fails during ingest.

    Surfaced so a partial ingest (one bad page or a CLI outage) cannot masquerade
    as success — the caller learns the corpus is incompletely indexed (codex-gate
    M4).
    """


# Bounded wall-clock for every gbrain subprocess. `put`/`restore` contend on the
# single-writer PGLite lock (or a flaky daemon); without a cap a stuck command
# hangs the whole ingest indefinitely instead of surfacing a recorded failure.
_GBRAIN_TIMEOUT_S = 120


def _restore_succeeded(returncode: int, stdout: str | None) -> bool:
    """True if ``gbrain restore`` cleared the tombstone or was a benign no-op.

    Exit 0 == restored. A non-zero exit is treated as success ONLY for the
    documented idempotent no-op where the page was never soft-deleted, which
    gbrain reports as structured JSON ``{"status": "already_active"}`` on stdout.
    We parse the JSON and require that exact status rather than scanning for the
    substring, so a hard failure whose diagnostics merely mention the token can
    never false-pass and leave a stuck tombstone reported as success. Malformed
    output or any other status is a real failure.
    """
    if returncode == 0:
        return True
    try:
        payload = json.loads(stdout or "")
    except (ValueError, TypeError):
        return False
    return isinstance(payload, dict) and payload.get("status") == "already_active"


def _run_gbrain_ingest(pages: list[dict[str, Any]], home: str | None) -> None:
    """Write *pages* into the brain via ``gbrain put`` (one per page).

    gbrain 0.41 has no ``ingest`` subcommand — each page is upserted by its slug
    with ``gbrain put <slug>`` (markdown-with-frontmatter on stdin), which persists
    the page AND updates the keyword (tsvector) search index inline, so the page is
    immediately findable with no separate ``sync`` step. ``sync`` only reconciles
    git-backed sources (it errors with "no local_path" for a non-repo brain) and is
    irrelevant to direct page puts, so it is intentionally not run here. The
    ``--home`` flag is passed as a CLI argument rather than via ``GBRAIN_HOME`` in
    the environment (Constitution III — no GBRAIN_* in env). Idempotent: ``put`` is
    an upsert keyed on the deterministic slug, so re-ingest updates, never duplicates.

    Fails loud: every ``put`` exit code is checked; on any non-zero ``put`` a
    :class:`GbrainIngestError` is raised so a partial ingest is never reported as
    success (codex-gate M4).
    """
    env = _safe_env()
    failures: list[str] = []
    for page in pages:
        slug = page.get("slug")
        if not slug:
            continue
        put_cmd = ["gbrain", "put", slug]
        if home:
            put_cmd.extend(["--home", home])
        try:
            proc = subprocess.run(
                put_cmd, input=_page_to_markdown(page), env=env,
                capture_output=True, text=True, check=False,
                timeout=_GBRAIN_TIMEOUT_S,
            )
        except subprocess.TimeoutExpired:
            failures.append(f"{slug} (put timeout after {_GBRAIN_TIMEOUT_S}s)")
            continue
        if proc.returncode != 0:
            failures.append(f"{slug} (exit {proc.returncode}: {(proc.stderr or '').strip()[:160]})")
            continue
        # Resurrect a previously soft-deleted slug. `gbrain put` updates a
        # soft-deleted row's content but does NOT clear its `deleted_at`, so the
        # page stays hidden from search/get and a re-ingest of a previously
        # removed photo silently no-ops. `gbrain restore` clears the tombstone; it
        # is idempotent — the benign "already_active" no-op for a never-deleted page
        # is accepted (see _restore_succeeded). A real restore failure leaves the
        # row tombstoned, so it IS recorded — never silently masked (codex-gate M4,
        # no silent partial ingest). NOTE: put→restore is two non-atomic commands;
        # a crash/SIGKILL between them can leave content hidden until the next
        # idempotent re-ingest re-runs restore. A single atomic gbrain upsert that
        # clears deleted_at would close that window — tracked as a gbrain follow-up.
        restore_cmd = ["gbrain", "restore", slug]
        if home:
            restore_cmd.extend(["--home", home])
        try:
            restore = subprocess.run(
                restore_cmd, env=env, capture_output=True, text=True, check=False,
                timeout=_GBRAIN_TIMEOUT_S,
            )
        except subprocess.TimeoutExpired:
            failures.append(f"{slug} (restore timeout after {_GBRAIN_TIMEOUT_S}s)")
            continue
        if not _restore_succeeded(restore.returncode, restore.stdout):
            failures.append(
                f"{slug} (restore exit {restore.returncode}: "
                f"{(restore.stderr or restore.stdout or '').strip()[:160]})"
            )

    if failures:
        raise GbrainIngestError(
            f"gbrain put failed for {len(failures)} page(s) — partial ingest: "
            + "; ".join(failures)
        )


# ---------------------------------------------------------------------------
# Public Python API (used by idempotency tests)
# ---------------------------------------------------------------------------

def index_photos(
    *,
    metadata: list[dict[str, Any]],
    source_id: str,
    out_dir: Path,
    dry_run: bool = True,
    priorities: list[str] | None = None,
    home: str | None = None,
) -> dict[str, Any]:
    """Index photo metadata records into gbrain pages.

    This is the pure-Python API surface used by tests and programmatic callers.
    For the CLI entry point see :func:`run`.

    Args:
        metadata:  List of photo metadata dicts (Entity-2 shape).
        source_id: Photo-asset source identifier (FR-013).
        out_dir:   Directory to write serialised page ``.json`` files into.
        dry_run:   When ``True`` serialise pages but skip ``gbrain ingest``
                   and ``gbrain sync`` (SC-006).
        priorities: Optional list of filenames to mark as priority (unused in
                    serialisation, reserved for future filtering).
        home:      Path to local PGLite brain.  Forwarded as ``GBRAIN_HOME``
                   in subprocess environments.

    Returns:
        ``{"pages_out": str, "page_count": int, "pages": [...]}``.
    """
    pages = _serialize_pages(metadata, source_id, Path(out_dir))

    if not dry_run:
        _run_gbrain_ingest(pages, home)

    return {
        "pages_out": str(out_dir),
        "page_count": len(pages),
        "pages": pages,
    }


# ---------------------------------------------------------------------------
# CLI entry point — called by clawpipe via argparse Namespace
# ---------------------------------------------------------------------------

def run(args: Any) -> dict[str, Any]:
    """Execute the photo-gbrain-index stage from an argparse Namespace.

    Expected attributes on *args* (mirrors C4 CLI contract):
      ``args.metadata``   — path to tagged metadata JSON
      ``args.source_id``  — photo-asset source identifier
      ``args.out``        — output directory for serialised pages
      ``args.dry_run``    — bool; skip gbrain writes when True (SC-006)
      ``args.priorities`` — optional priorities JSON string (may be None)
      ``args.home``       — optional GBRAIN_HOME path (may be None)

    Returns the C4 output contract dict: ``{"pages_out": ..., "page_count": N}``.
    """
    metadata_path = Path(args.metadata)
    raw = json.loads(metadata_path.read_text(encoding="utf-8"))

    # Accept either a list of records or a dict with a records key
    if isinstance(raw, list):
        records: list[dict[str, Any]] = raw
    elif isinstance(raw, dict):
        records = raw.get("records", raw.get("photos", list(raw.values())))
    else:
        records = []

    out_dir = Path(args.out)
    home: str | None = getattr(args, "home", None)
    dry_run: bool = bool(getattr(args, "dry_run", True))
    priorities: list[str] | None = None
    raw_priorities = getattr(args, "priorities", None)
    if raw_priorities:
        try:
            priorities = json.loads(raw_priorities)
        except (json.JSONDecodeError, TypeError):
            priorities = None

    return index_photos(
        metadata=records,
        source_id=args.source_id,
        out_dir=out_dir,
        dry_run=dry_run,
        priorities=priorities,
        home=home,
    )
