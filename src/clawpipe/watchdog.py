"""ClawPipe watchdog: stall detection and auto-recovery for pipeline runs."""
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Callable

import yaml


DEFAULT_STAGE_TIMEOUT = 300  # seconds


@dataclass
class StallReport:
    pipeline_id: str
    pipeline_name: str
    stage: str
    stalled_at: str  # ISO datetime
    duration_s: float

    def to_dict(self) -> dict:
        return {
            "pipeline_id": self.pipeline_id,
            "pipeline_name": self.pipeline_name,
            "stage": self.stage,
            "stalled_at": self.stalled_at,
            "duration_s": self.duration_s,
        }


def _parse_dt(dt_str: str) -> datetime:
    """Parse ISO datetime string to timezone-aware datetime."""
    if dt_str is None:
        return None
    dt = datetime.fromisoformat(dt_str)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def check_stalled(
    runs_dir: str | Path,
    stall_multiplier: float = 2.0,
) -> list[StallReport]:
    """Scan all pipeline run directories for stalled stages.

    A stage is stalled if it has status="running" and has been running for
    longer than timeout * stall_multiplier seconds.

    Args:
        runs_dir: directory containing pipeline run subdirectories
        stall_multiplier: multiplier on stage timeout (default 2.0)

    Returns:
        list of StallReport for each stalled pipeline
    """
    runs_dir = Path(runs_dir)
    reports: list[StallReport] = []

    if not runs_dir.exists():
        return reports

    now = datetime.now(tz=timezone.utc)

    for run_dir in runs_dir.iterdir():
        if not run_dir.is_dir():
            continue
        state_file = run_dir / "state.yaml"
        if not state_file.exists():
            continue

        try:
            state = yaml.safe_load(state_file.read_text())
        except Exception:
            continue

        if not isinstance(state, dict):
            continue

        # Skip pipelines that are not running
        pipeline_status = state.get("status", "")
        if pipeline_status != "running":
            continue

        pipeline_id = state.get("pipeline_id", run_dir.name)
        pipeline_name = state.get("pipeline_name", "")

        # Get default timeout from the state's defaults section
        defaults = state.get("defaults", {}) or {}
        default_timeout = defaults.get("timeout", DEFAULT_STAGE_TIMEOUT)

        stages = state.get("stages", []) or []
        for stage in stages:
            if not isinstance(stage, dict):
                continue
            if stage.get("status") != "running":
                continue

            stage_name = stage.get("name", "")
            stage_timeout = stage.get("timeout", default_timeout)
            if stage_timeout is None:
                stage_timeout = default_timeout

            started_at_str = stage.get("started_at")
            if not started_at_str:
                continue

            started_at = _parse_dt(started_at_str)
            if started_at is None:
                continue

            last_activity = started_at
            last_heartbeat = _parse_dt(stage.get("last_heartbeat"))
            if last_heartbeat is not None and last_heartbeat > last_activity:
                last_activity = last_heartbeat

            duration_s = (now - last_activity).total_seconds()
            stall_threshold = stage_timeout * stall_multiplier

            if duration_s > stall_threshold:
                stalled_at = now.isoformat()
                reports.append(StallReport(
                    pipeline_id=pipeline_id,
                    pipeline_name=pipeline_name,
                    stage=stage_name,
                    stalled_at=stalled_at,
                    duration_s=duration_s,
                ))

    return reports


def resume_pipeline(pipeline_id: str, runs_dir: str | Path) -> None:
    """Resume a stalled pipeline by transitioning its running stage to stalled.

    This is a no-op stub that can be replaced or mocked in tests.
    In production, this would call the clawpipe resume command.

    Args:
        pipeline_id: ID of the pipeline to resume
        runs_dir: directory containing pipeline run subdirectories
    """
    # Default implementation: no-op placeholder
    # Real implementation would call: python3 -m clawpipe resume <pipeline_id>
    pass


def auto_recover(
    stall_reports: list[StallReport],
    runs_dir: str | Path,
    resume_fn: Optional[Callable] = None,
) -> list[str]:
    """Find stalled pipelines and optionally resume them.

    Args:
        stall_reports: list of StallReport from check_stalled
        runs_dir: directory of pipeline runs
        resume_fn: callable(pipeline_id, runs_dir) to resume;
                   if None, calls resume_pipeline

    Returns:
        list of pipeline_ids that were recovered
    """
    recovered = []
    for report in stall_reports:
        if resume_fn is not None:
            resume_fn(report.pipeline_id)
        else:
            resume_pipeline(report.pipeline_id, runs_dir)
        recovered.append(report.pipeline_id)
    return recovered
