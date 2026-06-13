"""photo-semantic-tag clawpipe stage wrapper.

Wraps scripts/media/core/photo_processor.py (and optionally semantic_rename.py)
as a clawpipe stage.  Implements the C2 output contract:

  {"metadata_path": str, "tagged_count": int, "clip_used": bool}

Auto-detects whether torch/open_clip are available and falls back to --no-clip
mode (FR-004).  Corrupt images are skipped by the underlying script and do not
abort the run.  An empty input directory logs a warning and emits zero counts.
"""
from __future__ import annotations

import json
import logging
import subprocess
import sys
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# Repo root relative to this file:
# clawpipe/src/clawpipe/stages/photo_semantic_tag.py  →  repo root is 4 parents up
_REPO_ROOT = Path(__file__).resolve().parents[4]
_PHOTO_PROCESSOR = _REPO_ROOT / "scripts" / "media" / "core" / "photo_processor.py"
_SEMANTIC_RENAME = _REPO_ROOT / "scripts" / "media" / "core" / "semantic_rename.py"


def _check_clip_available() -> bool:
    """Return True when both torch and open_clip are importable."""
    try:
        import importlib
        importlib.import_module("torch")
        importlib.import_module("open_clip")
        return True
    except ImportError:
        return False


class PhotoSemanticTagStage:
    """Clawpipe stage: photo-semantic-tag (C2 contract).

    Args:
        input_dir: Path to directory containing source images.
        output: Path where the metadata JSON file should be written.
        device: Torch device string (cpu | mps | cuda). Default: cpu.
        concepts: Optional path to a custom concepts JSON file.
        no_clip: Force-disable CLIP processing regardless of availability.
        rename: If True, also invoke semantic_rename.py after tagging.
        max_images: Optional limit on number of images processed.
    """

    def __init__(
        self,
        input_dir: str,
        output: str,
        device: str = "cpu",
        concepts: str | None = None,
        no_clip: bool = False,
        rename: bool = False,
        max_images: int | None = None,
    ) -> None:
        self._input_dir = input_dir
        self._output = output
        self._device = device
        self._concepts = concepts
        self._no_clip_explicit = no_clip
        self._rename = rename
        self._max_images = max_images

    @property
    def _has_clip(self) -> bool:
        """True when CLIP dependencies (torch + open_clip) are importable."""
        return _check_clip_available()

    def run(self) -> dict[str, Any]:
        """Execute the stage and return the C2 output dict.

        Returns:
            {
                "metadata_path": str,   # absolute path to output JSON
                "tagged_count": int,    # number of records in the JSON
                "clip_used": bool,      # whether CLIP scoring was performed
            }

        Raises:
            RuntimeError: if photo_processor exits with a non-zero return code.
        """
        input_path = Path(self._input_dir)
        output_path = Path(self._output)

        # Warn but do not fail on empty input directory
        if not input_path.exists() or not any(input_path.iterdir()):
            logger.warning(
                "photo-semantic-tag: input directory is empty or missing: %s",
                self._input_dir,
            )

        # Determine whether to use CLIP
        use_clip = not self._no_clip_explicit and self._has_clip
        clip_used = use_clip

        # Build the photo_processor command
        cmd: list[str] = [
            sys.executable,
            str(_PHOTO_PROCESSOR),
            "--input-dir", self._input_dir,
            "--output", str(output_path),
            "--device", self._device,
        ]
        if self._concepts:
            cmd += ["--concepts", self._concepts]
        if not use_clip:
            cmd.append("--no-clip")
        if self._max_images is not None:
            cmd += ["--max-images", str(self._max_images)]

        logger.debug("photo-semantic-tag: running %s", " ".join(cmd))
        result = subprocess.run(cmd, capture_output=True, text=True)

        if result.returncode != 0:
            logger.error(
                "photo_processor failed (exit %d):\n%s",
                result.returncode,
                result.stderr,
            )
            raise RuntimeError(
                f"photo_processor exited with code {result.returncode}: {result.stderr}"
            )

        if result.stderr:
            # Log skipped-image warnings from the underlying script
            logger.info("photo-semantic-tag stderr: %s", result.stderr.strip())

        # Optionally run semantic rename
        if self._rename and _SEMANTIC_RENAME.exists():
            rename_cmd: list[str] = [
                sys.executable,
                str(_SEMANTIC_RENAME),
                "--metadata", str(output_path),
                "--input-dir", self._input_dir,
            ]
            logger.debug("photo-semantic-tag: rename %s", " ".join(rename_cmd))
            rename_result = subprocess.run(rename_cmd, capture_output=True, text=True)
            if rename_result.returncode != 0:
                logger.warning(
                    "semantic_rename exited non-zero (%d): %s",
                    rename_result.returncode,
                    rename_result.stderr,
                )

        # Read the metadata file written by photo_processor to count records.
        # photo_processor writes {"images": [...], "processing_info": {...}, ...}
        # so we must look inside the images key, not treat the root as a list.
        tagged_count = 0
        model_used = None
        selections: list = []
        if output_path.exists():
            try:
                data = json.loads(output_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    images = data.get("images", [])
                    tagged_count = len(images)
                    proc_info = data.get("processing_info", {})
                    model_used = proc_info.get("model_used")
                    selections = proc_info.get("selections", [])
                elif isinstance(data, list):
                    tagged_count = len(data)
            except (json.JSONDecodeError, OSError) as exc:
                logger.warning("photo-semantic-tag: could not read metadata JSON: %s", exc)

        degraded = not clip_used

        return {
            "metadata_path": str(output_path),
            "tagged_count": tagged_count,
            "clip_used": clip_used,
            "model_used": model_used,
            "degraded": degraded,
            "selections": selections,
        }
