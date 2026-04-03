"""T044 (US6): Failing tests for watchdog stall detection.

These tests are written in TDD red phase — clawpipe.watchdog does not yet exist.
All tests are expected to FAIL until Phase 8 implementation is complete.

Stall threshold: a stage is stalled when it has been running for
  timeout * stall_multiplier  seconds without completing.
Default stall_multiplier: 2.0 (from PipelineConfig.defaults).
"""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import yaml

from clawpipe.watchdog import StallReport, auto_recover, check_stalled


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _utcnow() -> datetime:
    return datetime.now(tz=timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _write_state(run_dir: Path, state: dict) -> Path:
    """Write a state.yaml into run_dir/state.yaml."""
    run_dir.mkdir(parents=True, exist_ok=True)
    state_file = run_dir / "state.yaml"
    state_file.write_text(yaml.dump(state))
    return state_file


def _make_state(
    pipeline_id: str,
    stage_name: str,
    stage_status: str,
    started_at: datetime,
    timeout: int = 60,
    stall_multiplier: float = 2.0,
) -> dict:
    """Minimal RunState dict suitable for watchdog scanning."""
    return {
        "pipeline_id": pipeline_id,
        "pipeline_name": "test-pipeline",
        "status": "running",
        "started_at": _iso(_utcnow() - timedelta(seconds=timeout * 3)),
        "completed_at": None,
        "defaults": {
            "timeout": timeout,
            "stall_multiplier": stall_multiplier,
        },
        "stages": [
            {
                "name": stage_name,
                "status": stage_status,
                "attempt": 1,
                "started_at": _iso(started_at),
                "completed_at": None,
                "failure_class": None,
                "error": None,
            }
        ],
        "args": {},
        "audit": [],
    }


# ---------------------------------------------------------------------------
# No state files
# ---------------------------------------------------------------------------


def test_no_state_files_returns_empty(tmp_path):
    """Directory with no pipelines returns an empty list of stall reports."""
    runs_dir = tmp_path / "runs"
    runs_dir.mkdir()
    # No subdirectories, no state.yaml files

    result = check_stalled(runs_dir=runs_dir, stall_multiplier=2.0)

    assert result == []


# ---------------------------------------------------------------------------
# Healthy pipeline
# ---------------------------------------------------------------------------


def test_healthy_pipeline_not_stalled(tmp_path):
    """A pipeline whose running stage just started is not considered stalled."""
    run_dir = tmp_path / "runs" / "run-healthy"
    # Stage started 5 seconds ago; timeout=60 → threshold=120s → not stalled
    started_at = _utcnow() - timedelta(seconds=5)
    state = _make_state(
        pipeline_id="run-healthy",
        stage_name="build",
        stage_status="running",
        started_at=started_at,
        timeout=60,
        stall_multiplier=2.0,
    )
    _write_state(run_dir, state)

    result = check_stalled(runs_dir=tmp_path / "runs", stall_multiplier=2.0)

    assert result == []


def test_recent_heartbeat_prevents_stall(tmp_path):
    """A long-running stage with a recent heartbeat is not considered stalled."""
    run_dir = tmp_path / "runs" / "run-heartbeat"
    started_at = _utcnow() - timedelta(seconds=300)
    state = _make_state(
        pipeline_id="run-heartbeat",
        stage_name="dispatch",
        stage_status="running",
        started_at=started_at,
        timeout=60,
        stall_multiplier=2.0,
    )
    state["stages"][0]["last_heartbeat"] = _iso(_utcnow() - timedelta(seconds=5))
    _write_state(run_dir, state)

    result = check_stalled(runs_dir=tmp_path / "runs", stall_multiplier=2.0)

    assert result == []


# ---------------------------------------------------------------------------
# Stalled pipeline detection
# ---------------------------------------------------------------------------


def test_stalled_pipeline_detected(tmp_path):
    """A stage running for 3x its timeout is detected as stalled."""
    run_dir = tmp_path / "runs" / "run-stalled"
    # Stage started 180 seconds ago; timeout=60 → stall threshold at 2x=120s → stalled
    started_at = _utcnow() - timedelta(seconds=180)
    state = _make_state(
        pipeline_id="run-stalled",
        stage_name="deploy",
        stage_status="running",
        started_at=started_at,
        timeout=60,
        stall_multiplier=2.0,
    )
    _write_state(run_dir, state)

    result = check_stalled(runs_dir=tmp_path / "runs", stall_multiplier=2.0)

    assert len(result) == 1
    report = result[0]
    assert isinstance(report, StallReport)
    assert report.pipeline_id == "run-stalled"
    assert report.stage == "deploy"


# ---------------------------------------------------------------------------
# Multiple pipelines, partial stall
# ---------------------------------------------------------------------------


def test_multiple_pipelines_partial_stall(tmp_path):
    """3 pipelines: 1 stalled, 2 healthy → only 1 in the stall report."""
    runs_dir = tmp_path / "runs"

    # Pipeline A: stalled (started 200s ago, timeout=60)
    dir_a = runs_dir / "run-a"
    state_a = _make_state(
        pipeline_id="run-a",
        stage_name="stage-x",
        stage_status="running",
        started_at=_utcnow() - timedelta(seconds=200),
        timeout=60,
        stall_multiplier=2.0,
    )
    _write_state(dir_a, state_a)

    # Pipeline B: healthy (started 10s ago)
    dir_b = runs_dir / "run-b"
    state_b = _make_state(
        pipeline_id="run-b",
        stage_name="stage-y",
        stage_status="running",
        started_at=_utcnow() - timedelta(seconds=10),
        timeout=60,
        stall_multiplier=2.0,
    )
    _write_state(dir_b, state_b)

    # Pipeline C: completed (not running)
    dir_c = runs_dir / "run-c"
    state_c = _make_state(
        pipeline_id="run-c",
        stage_name="stage-z",
        stage_status="completed",
        started_at=_utcnow() - timedelta(seconds=300),
        timeout=60,
        stall_multiplier=2.0,
    )
    state_c["status"] = "completed"
    _write_state(dir_c, state_c)

    result = check_stalled(runs_dir=runs_dir, stall_multiplier=2.0)

    assert len(result) == 1
    assert result[0].pipeline_id == "run-a"


# ---------------------------------------------------------------------------
# Auto-recover flow
# ---------------------------------------------------------------------------


def test_auto_resume_flow(tmp_path):
    """auto_recover=True triggers resume for each stalled pipeline."""
    run_dir = tmp_path / "runs" / "run-stalled"
    started_at = _utcnow() - timedelta(seconds=200)
    state = _make_state(
        pipeline_id="run-stalled",
        stage_name="deploy",
        stage_status="running",
        started_at=started_at,
        timeout=60,
        stall_multiplier=2.0,
    )
    _write_state(run_dir, state)

    stall_reports = check_stalled(runs_dir=tmp_path / "runs", stall_multiplier=2.0)
    assert len(stall_reports) == 1

    # auto_recover should mark the stage stalled and initiate resume.
    # We mock the resume call to verify it's triggered.
    with patch("clawpipe.watchdog.resume_pipeline") as mock_resume:
        auto_recover(stall_reports=stall_reports, runs_dir=tmp_path / "runs")
        mock_resume.assert_called_once()
        call_kwargs = mock_resume.call_args
        # Must be called with the pipeline_id of the stalled pipeline
        assert "run-stalled" in str(call_kwargs)


# ---------------------------------------------------------------------------
# stall_multiplier is configurable
# ---------------------------------------------------------------------------


def test_stall_multiplier_configurable(tmp_path):
    """stall_multiplier=3.0 means a stage must run for 3x timeout before stalling."""
    run_dir = tmp_path / "runs" / "run-test"
    # Stage started 130s ago; timeout=60 → at 2x=120s it's stalled, but at 3x=180s it's fine
    started_at = _utcnow() - timedelta(seconds=130)
    state = _make_state(
        pipeline_id="run-test",
        stage_name="build",
        stage_status="running",
        started_at=started_at,
        timeout=60,
        stall_multiplier=3.0,  # stored in state, but check_stalled uses the arg
    )
    _write_state(run_dir, state)

    # With multiplier=2.0: 130s > 120s → stalled
    result_2x = check_stalled(runs_dir=tmp_path / "runs", stall_multiplier=2.0)
    assert len(result_2x) == 1

    # With multiplier=3.0: 130s < 180s → not stalled
    result_3x = check_stalled(runs_dir=tmp_path / "runs", stall_multiplier=3.0)
    assert result_3x == []


# ---------------------------------------------------------------------------
# StallReport serialization
# ---------------------------------------------------------------------------


def test_json_output_format(tmp_path):
    """StallReport serializes to dict with required keys."""
    run_dir = tmp_path / "runs" / "run-serial"
    started_at = _utcnow() - timedelta(seconds=180)
    state = _make_state(
        pipeline_id="run-serial",
        stage_name="qa",
        stage_status="running",
        started_at=started_at,
        timeout=60,
        stall_multiplier=2.0,
    )
    _write_state(run_dir, state)

    result = check_stalled(runs_dir=tmp_path / "runs", stall_multiplier=2.0)
    assert len(result) == 1

    report = result[0]
    report_dict = report.to_dict() if hasattr(report, "to_dict") else vars(report)

    assert "pipeline_id" in report_dict
    assert "stage" in report_dict
    assert "stalled_at" in report_dict
    assert "duration_s" in report_dict

    assert report_dict["pipeline_id"] == "run-serial"
    assert report_dict["stage"] == "qa"
    assert isinstance(report_dict["duration_s"], (int, float))
    assert report_dict["duration_s"] >= 120  # at least stall threshold

    # Must be JSON-serialisable
    json.dumps(report_dict)
