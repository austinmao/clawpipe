"""Backend: tagging_backend — Abstract tagging interface and FakeTaggingBackend (spec-179-photo-ingestion).

Implementations:
  - FakeTaggingBackend: deterministic synthetic backend for tests/offline dev, keyed by filename.
  - ManifestVisionBackend: production backend via Manifest router (lazy-imported via registry).

Fixture path resolution for FakeTaggingBackend:
  FAKE_CAPTIONS_FIXTURE env var -> explicit path
  else Path(__file__).parents[3] / "tests/fixtures/fake-captions.json"
  (parents[3] = clawpipe/ project root)
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Abstract base
# ---------------------------------------------------------------------------

class TaggingBackend:
    """Abstract base for vision-tagging operations.

    Subclasses implement :meth:`describe` which processes a list of photo
    items and returns tagged results, failures, and token-usage metadata.
    """

    def describe(
        self,
        items: list[dict],
        *,
        detail: str = "low",
        width: int = 512,
        concurrency: int = 4,
    ) -> dict:
        """Describe a batch of photo items via vision.

        Args:
            items: List of item dicts, each containing at minimum ``key``
                (the R2 object key) and optionally ``filename`` (basename
                used by FakeTaggingBackend for fixture lookup).
            detail: Vision detail level passed to the model (``"low"`` /
                ``"high"``).  Affects cost and accuracy.
            width: Maximum pixel width for edge-resize (public path) or local
                resize (private path) before the image is sent to the model.
            concurrency: Maximum number of in-flight vision calls.

        Returns:
            A dict with three keys::

                {
                    "tagged": [
                        {"key": "...", "caption": "...", "tags": [...], ...},
                        ...
                    ],
                    "failed": [
                        {"key": "...", "error": "vision_unavailable", "retryable": True},
                        ...
                    ],
                    "usage": {"prompt_tokens": <int>, ...},
                }

            Every input item appears in exactly one of ``tagged`` or
            ``failed``; the batch NEVER raises on a per-item error.
        """
        raise NotImplementedError("TaggingBackend.describe must be overridden by a subclass")


# ---------------------------------------------------------------------------
# Fake / test backend
# ---------------------------------------------------------------------------

_FAKE_CAPTIONS_DEFAULT = Path(__file__).parents[3] / "tests" / "fixtures" / "fake-captions.json"

# Error codes that are considered non-retryable per the failure taxonomy.
_NON_RETRYABLE_ERRORS: frozenset[str] = frozenset({"vision_refused"})


class FakeTaggingBackend(TaggingBackend):
    """Deterministic tagging backend for tests and offline development.

    Captions and tags are loaded from a JSON fixture keyed by filename
    (basename of the object key).  Entries with an ``"error"`` field
    simulate the failure taxonomy from the stage-vision-tag contract.

    Unknown filenames receive a deterministic synthetic caption derived
    from the filename stem so that tests with arbitrary keys are stable
    without expanding the fixture.

    Fixture path resolution:
        1. ``FAKE_CAPTIONS_FIXTURE`` environment variable (absolute or
           relative to cwd).
        2. ``clawpipe/tests/fixtures/fake-captions.json`` relative to the
           module (``Path(__file__).parents[3] / ...``).
    """

    def __init__(self) -> None:
        fixture_path_str = os.environ.get("FAKE_CAPTIONS_FIXTURE", "")
        if fixture_path_str:
            fixture_path = Path(fixture_path_str)
        else:
            fixture_path = _FAKE_CAPTIONS_DEFAULT

        with fixture_path.open(encoding="utf-8") as fh:
            self._captions: dict[str, Any] = json.load(fh)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _entry_for(self, filename: str) -> dict:
        """Return the fixture entry for *filename*, generating one if absent."""
        if filename in self._captions:
            return self._captions[filename]
        # Unknown filename: synthesise a deterministic result.
        stem = Path(filename).stem
        return {
            "caption": f"synthetic caption for {stem}",
            "tags": [stem, "synthetic"],
        }

    # ------------------------------------------------------------------
    # TaggingBackend interface
    # ------------------------------------------------------------------

    def describe(
        self,
        items: list[dict],
        *,
        detail: str = "low",
        width: int = 512,
        concurrency: int = 4,
    ) -> dict:
        """Return deterministic tagged/failed results from fixture data.

        Per-item failure behaviour mirrors the real backend:
        - Items whose fixture entry has ``"error"`` land in ``failed[]``.
        - All other items land in ``tagged[]``.
        - The batch never raises; each failure maps to a named error code.
        """
        tagged: list[dict] = []
        failed: list[dict] = []
        prompt_tokens_total = 0

        for item in items:
            key: str = item.get("key", "")
            # Derive filename: explicit field, else basename of key.
            filename: str = item.get("filename") or Path(key).name

            entry = self._entry_for(filename)

            if "error" in entry:
                error_code: str = entry["error"]
                retryable: bool = error_code not in _NON_RETRYABLE_ERRORS
                failed.append({"key": key, "error": error_code, "retryable": retryable})
            else:
                result: dict = {
                    "key": key,
                    "caption": entry["caption"],
                    "tags": list(entry["tags"]),
                }
                # Forward any extra fields from the item (e.g. slug, roleHint).
                for extra_key in ("slug",):
                    if extra_key in item:
                        result[extra_key] = item[extra_key]
                tagged.append(result)
                # Fake usage: 2850 tokens per successfully tagged item.
                prompt_tokens_total += 2850

        return {
            "tagged": tagged,
            "failed": failed,
            "usage": {"prompt_tokens": prompt_tokens_total},
        }
