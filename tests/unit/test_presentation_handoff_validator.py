from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from clawpipe_presentation_handoff import (  # noqa: E402
    HandoffValidationError,
    validate_handoff,
)


def _manifest(root: Path, *, run_id: str = "run-123") -> dict[str, str]:
    handoff = root / "handoff.yaml"
    preview = root / "preview.html"
    handoff.write_text("ok: true\n", encoding="utf-8")
    preview.write_text("<html></html>", encoding="utf-8")
    return {
        "presentation_slug": "demo",
        "run_id": run_id,
        "handoff_path": str(handoff),
        "preview_artifact": str(preview),
    }


def test_valid_handoff_returns_minimal_campaign_safe_payload(tmp_path: Path) -> None:
    result = validate_handoff(
        _manifest(tmp_path),
        expected_run_id="run-123",
        artifact_root=tmp_path,
    )
    assert result == {
        "validated": True,
        "presentation_slug": "demo",
        "run_id": "run-123",
        "handoff_path": "handoff.yaml",
    }


def test_rejects_wrong_run_id(tmp_path: Path) -> None:
    with pytest.raises(HandoffValidationError, match="run_id"):
        validate_handoff(_manifest(tmp_path, run_id="other"), expected_run_id="run-123", artifact_root=tmp_path)


def test_rejects_path_traversal(tmp_path: Path) -> None:
    outside = tmp_path.parent / "outside-preview.html"
    outside.write_text("bad", encoding="utf-8")
    manifest = _manifest(tmp_path)
    manifest["preview_artifact"] = str(outside)
    with pytest.raises(HandoffValidationError, match="escapes artifact root"):
        validate_handoff(manifest, expected_run_id="run-123", artifact_root=tmp_path)


def test_rejects_missing_artifact(tmp_path: Path) -> None:
    manifest = _manifest(tmp_path)
    Path(manifest["preview_artifact"]).unlink()
    with pytest.raises(HandoffValidationError, match="does not exist"):
        validate_handoff(manifest, expected_run_id="run-123", artifact_root=tmp_path)


def test_rejects_forbidden_campaign_authority_fields(tmp_path: Path) -> None:
    manifest = _manifest(tmp_path)
    manifest["campaign_id"] = "123"
    manifest["publish_status"] = "approved"
    with pytest.raises(HandoffValidationError, match="forbidden campaign authority"):
        validate_handoff(manifest, expected_run_id="run-123", artifact_root=tmp_path)
