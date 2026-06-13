"""photo-r2-upload clawpipe stage wrapper.

Wraps scripts/media/r2_upload_wrapper.py as a clawpipe stage.

C3 output contract:
  {"metadata_path": str, "uploaded_count": int, "skipped_count": int}

Security:
  - CLOUDFLARE_API_TOKEN and R2_PUBLIC_URL must be present in env (FR-014).
  - Error messages name only the missing env var key, never its value.
  - bucket and prefix are runtime args — no hardcoded tenant literals (FR-013).

Idempotency:
  - Records whose cdn_url is already non-empty are counted as skipped (FR-015).
  - Dry-run: subprocess called with --dry-run flag; uploaded_count always 0 (SC-006).

Source-aware upload guard (spec-181 C3, T043):
  - A record with storageMode == "hotlink-only" must NEVER have bytes pushed
    to R2 (license terms forbid re-hosting). Such assets are rejected loudly,
    skipped, and recorded in the stage output ("hotlink_violations"); the
    stage continues for the remaining assets.
  - storageMode ABSENT or "r2-self-host" ⇒ upload normally (legacy compat,
    Eng-review #5 — the unmodified photo-asset-pipeline behaves identically).
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parents[4]
_WRAPPER_SCRIPT = _REPO_ROOT / "scripts" / "media" / "r2_upload_wrapper.py"

_REQUIRED_ENV = ("CLOUDFLARE_API_TOKEN", "R2_PUBLIC_URL")

STORAGE_MODE_HOTLINK_ONLY = "hotlink-only"
STORAGE_MODE_R2_SELF_HOST = "r2-self-host"


def infer_storage_mode(record: Any) -> str:
    """Return the storage mode for a single metadata record.

    Checks ``storageMode`` (camelCase, spec-181 manifest entries), then
    ``storage_mode`` (snake_case, source envelopes), then the nested
    ``provenance`` dict. An ABSENT field defaults to "r2-self-host"
    (legacy semantics, Eng-review #5).
    """
    if not isinstance(record, dict):
        return STORAGE_MODE_R2_SELF_HOST
    mode = record.get("storageMode") or record.get("storage_mode")
    if not mode:
        provenance = record.get("provenance")
        if isinstance(provenance, dict):
            mode = provenance.get("storage_mode") or provenance.get("storageMode")
    return mode if isinstance(mode, str) and mode else STORAGE_MODE_R2_SELF_HOST


def _record_label(record: Any) -> str:
    """Best-effort identifier for a metadata record (for violation logs)."""
    if isinstance(record, dict):
        for key in ("filename", "file", "id", "cdnPath", "cdn_url"):
            value = record.get(key)
            if value:
                return str(value)
    return "<unknown-asset>"


class PhotoR2UploadStage:
    """Clawpipe stage: photo-r2-upload (C3 contract).

    Args:
        metadata: Path to photo_metadata.json (cdn_url values updated by subprocess).
        source: Directory containing source images.
        bucket: R2 bucket name (no hardcoded default — caller must supply).
        prefix: R2 object key prefix (no hardcoded default — caller must supply).
        dry_run: When True, pass --dry-run to subprocess; uploaded_count will be 0.
    """

    def __init__(
        self,
        metadata: str,
        source: str,
        bucket: str,
        prefix: str,
        dry_run: bool = False,
    ) -> None:
        self._metadata = metadata
        self._source = source
        self._bucket = bucket
        self._prefix = prefix
        self._dry_run = dry_run

    def _validate_env(self) -> None:
        missing = [k for k in _REQUIRED_ENV if not os.environ.get(k)]
        if missing:
            raise EnvironmentError(
                f"Missing required env var(s): {', '.join(missing)}"
            )

    def _count_already_hosted(self, records: list[dict]) -> int:
        return sum(1 for r in records if r.get("cdn_url"))

    def _partition_by_storage_mode(
        self, records: list[dict]
    ) -> tuple[list[dict], list[dict]]:
        """Split records into (uploadable, hotlink-only rejected)."""
        allowed: list[dict] = []
        rejected: list[dict] = []
        for record in records:
            if infer_storage_mode(record) == STORAGE_MODE_HOTLINK_ONLY:
                rejected.append(record)
            else:
                allowed.append(record)
        return allowed, rejected

    def _record_violations(self, rejected: list[dict]) -> list[dict]:
        """Log a loud per-asset error and return structured violation records."""
        violations: list[dict] = []
        for record in rejected:
            label = _record_label(record)
            logger.error(
                "C3 source-aware upload guard: REJECTED asset %s — "
                "storageMode=hotlink-only assets must never be uploaded to R2 "
                "(spec-181 C3); asset skipped, stage continues.",
                label,
            )
            violations.append(
                {
                    "asset": label,
                    "storageMode": STORAGE_MODE_HOTLINK_ONLY,
                    "reason": (
                        "hotlink-only assets must not be re-hosted on R2 (C3)"
                    ),
                }
            )
        return violations

    def _effective_source_dir(self, rejected: list[dict]) -> str:
        """Source dir handed to the subprocess.

        When hotlink-only violations exist, stage a filtered directory of
        symlinks excluding the rejected filenames so the wrapper can never
        push their bytes to R2. With zero violations the original directory
        is passed through untouched (legacy behavior, Eng-review #5).
        """
        source_dir = Path(self._source).expanduser()
        if not rejected or not source_dir.is_dir():
            return self._source
        excluded = {
            Path(_record_label(r)).name for r in rejected if _record_label(r)
        }
        staged = Path(tempfile.mkdtemp(prefix="r2-upload-allowed-"))
        for entry in source_dir.iterdir():
            if entry.is_file() and entry.name not in excluded:
                os.symlink(entry.resolve(), staged / entry.name)
        return str(staged)

    def _build_cmd(self, metadata_path: Path, source: str) -> list[str]:
        cmd = [
            sys.executable, str(_WRAPPER_SCRIPT),
            "--metadata", str(metadata_path),
            "--source", source,
            "--bucket", self._bucket,
            "--prefix", self._prefix,
        ]
        if self._dry_run:
            cmd.append("--dry-run")
        return cmd

    def run(self) -> dict[str, Any]:
        """Execute the R2 upload and return the C3 output dict.

        Returns:
            {
                "metadata_path": str,        # absolute path to photo_metadata.json
                "uploaded_count": int,       # files newly uploaded this run
                "skipped_count": int,        # files already hosted (cdn_url non-empty)
                "rejected_count": int,       # hotlink-only assets rejected (C3 guard)
                "hotlink_violations": list,  # structured per-asset violation records
            }
        """
        self._validate_env()

        metadata_path = Path(self._metadata).expanduser().resolve()

        records: list[dict] = []
        if metadata_path.exists():
            with metadata_path.open(encoding="utf-8") as fh:
                raw = json.load(fh)
            # photo_processor writes {"images": [...], ...} — unwrap if needed
            if isinstance(raw, list):
                records = raw
            elif isinstance(raw, dict):
                for key in ("images", "records", "photos", "metadata"):
                    if isinstance(raw.get(key), list):
                        records = raw[key]
                        break

        already_hosted = self._count_already_hosted(records)

        # Source-aware upload guard (spec-181 C3, T043): hotlink-only assets
        # are rejected per-asset; the stage continues for everything else.
        allowed_records, rejected_records = self._partition_by_storage_mode(records)
        violations = self._record_violations(rejected_records)
        effective_source = self._effective_source_dir(rejected_records)

        cmd = self._build_cmd(metadata_path, effective_source)
        result = subprocess.run(cmd, capture_output=True, text=True)

        if self._dry_run:
            if result.returncode != 0:
                logger.warning(
                    "r2_upload_wrapper dry-run exit %d: %s",
                    result.returncode, result.stderr,
                )
            return {
                "metadata_path": str(metadata_path),
                "uploaded_count": 0,
                "skipped_count": already_hosted,
                "rejected_count": len(violations),
                "hotlink_violations": violations,
            }

        if result.returncode != 0:
            logger.warning(
                "r2_upload_wrapper exit %d: %s",
                result.returncode, result.stderr,
            )
            return {
                "metadata_path": str(metadata_path),
                "uploaded_count": 0,
                "skipped_count": already_hosted,
                "rejected_count": len(violations),
                "hotlink_violations": violations,
            }

        # Live run: only allowed records without an existing cdn_url upload
        to_upload = [r for r in allowed_records if not r.get("cdn_url")]
        return {
            "metadata_path": str(metadata_path),
            "uploaded_count": len(to_upload),
            "skipped_count": already_hosted,
            "rejected_count": len(violations),
            "hotlink_violations": violations,
        }
