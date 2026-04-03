"""Tests for pipeline thoroughness controls (v0.10.0)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from clawpipe.config import load_config
from clawpipe.event_log import filter_events
from clawpipe.models import StageConfig, ThoroughnessLevel, ThoroughnessLevelConfig
from clawpipe.runner import (
    PipelineRunner,
    _THOROUGHNESS_ORDER,
    _resolve_auto_thoroughness,
)
from clawpipe.state import load_state


FIXTURES = Path(__file__).parent / "fixtures"


def _write_pipeline(tmp_path: Path, *, stages: list[dict], thoroughness: dict | None = None) -> Path:
    config = {
        "pipeline": {"name": "thoroughness-test", "version": "1.0"},
        "defaults": {"timeout": 10, "max_retries": 0, "backoff": "none"},
        "stages": stages,
        "paths": {
            "base": str(tmp_path / "runs" / "${pipeline_id}"),
            "artifacts": "${base}/artifacts",
            "logs": "${base}/logs",
        },
    }
    if thoroughness is not None:
        config["thoroughness"] = thoroughness
    path = tmp_path / "pipeline.yaml"
    path.write_text(yaml.dump(config))
    return path


def _pass_command() -> str:
    return f"bash {FIXTURES}/scripts/stage-pass.sh"


def test_thoroughness_level_ordering():
    """LOW < MEDIUM < HIGH < MAX for runner comparisons."""
    assert _THOROUGHNESS_ORDER[ThoroughnessLevel.LOW] < _THOROUGHNESS_ORDER[ThoroughnessLevel.MEDIUM]
    assert _THOROUGHNESS_ORDER[ThoroughnessLevel.MEDIUM] < _THOROUGHNESS_ORDER[ThoroughnessLevel.HIGH]
    assert _THOROUGHNESS_ORDER[ThoroughnessLevel.HIGH] < _THOROUGHNESS_ORDER[ThoroughnessLevel.MAX]


def test_stage_skipped_when_thoroughness_too_low(tmp_path: Path):
    """A stage requiring HIGH thoroughness is skipped when the run is LOW."""
    config_path = _write_pipeline(
        tmp_path,
        stages=[
            {"name": "prepare", "command": _pass_command()},
            {
                "name": "deep-review",
                "command": _pass_command(),
                "depends_on": ["prepare"],
                "thoroughness_min": "high",
            },
        ],
    )

    runner = PipelineRunner(str(config_path), thoroughness="low")
    envelope = runner.run(pipeline_id="thorough-low", args={})

    assert envelope.status.value == "ok"
    state = load_state(tmp_path / "runs" / "thorough-low" / "state.yaml")
    stage = next(s for s in state["stages"] if s["name"] == "deep-review")
    assert stage["status"] == "skipped"
    assert stage["skip_reason"] == "thoroughness"


def test_stage_runs_when_thoroughness_sufficient(tmp_path: Path):
    """A LOW-minimum stage still runs when current thoroughness is MEDIUM."""
    config_path = _write_pipeline(
        tmp_path,
        stages=[
            {"name": "prepare", "command": _pass_command()},
            {
                "name": "review",
                "command": _pass_command(),
                "depends_on": ["prepare"],
                "thoroughness_min": "low",
            },
        ],
    )

    runner = PipelineRunner(str(config_path), thoroughness="medium")
    runner.run(pipeline_id="thorough-medium", args={})

    state = load_state(tmp_path / "runs" / "thorough-medium" / "state.yaml")
    stage = next(s for s in state["stages"] if s["name"] == "review")
    assert stage["status"] == "completed"


def test_stage_runs_when_no_thoroughness_min(tmp_path: Path):
    """Stages without a minimum always run."""
    config_path = _write_pipeline(
        tmp_path,
        stages=[{"name": "always-run", "command": _pass_command()}],
    )

    runner = PipelineRunner(str(config_path), thoroughness="low")
    runner.run(pipeline_id="thorough-none", args={})

    state = load_state(tmp_path / "runs" / "thorough-none" / "state.yaml")
    stage = next(s for s in state["stages"] if s["name"] == "always-run")
    assert stage["status"] == "completed"


def test_auto_resolves_to_low_for_high_score():
    """AUTO maps avg_score 0.8 to LOW."""
    stages = [{"name": "assess", "status": "completed", "output": {"avg_score": 0.8}}]
    assert _resolve_auto_thoroughness(stages) == ThoroughnessLevel.LOW


def test_auto_resolves_to_max_for_low_score():
    """AUTO maps avg_score 0.2 to MAX."""
    stages = [{"name": "assess", "status": "completed", "output": {"avg_score": 0.2}}]
    assert _resolve_auto_thoroughness(stages) == ThoroughnessLevel.MAX


def test_auto_defaults_to_medium_without_assessment():
    """AUTO falls back to MEDIUM when no avg_score output is available."""
    stages = [{"name": "draft", "status": "completed", "output": {"foo": "bar"}}]
    assert _resolve_auto_thoroughness(stages) == ThoroughnessLevel.MEDIUM


def test_thoroughness_config_parsed_from_yaml(tmp_path: Path):
    """Pipeline YAML parses the top-level thoroughness block."""
    config_path = _write_pipeline(
        tmp_path,
        stages=[{"name": "always-run", "command": _pass_command()}],
        thoroughness={
            "default": "high",
            "low": {"max_iterations": 1, "quality_threshold": 0.25, "tournament_variants": 0},
            "high": {"max_iterations": 3, "quality_threshold": 0.7, "tournament_variants": 2},
        },
    )

    config = load_config(config_path, pipeline_id="cfg-001")
    assert config.thoroughness is not None
    assert config.thoroughness.default == ThoroughnessLevel.HIGH
    assert isinstance(config.thoroughness.high, ThoroughnessLevelConfig)
    assert config.thoroughness.high.max_iterations == 3


def test_thoroughness_min_validated_on_stage():
    """Invalid thoroughness values raise a validation error."""
    with pytest.raises(ValidationError):
        StageConfig(name="bad-stage", command="echo hi", thoroughness_min="extreme")


def test_skip_logging_includes_reason(tmp_path: Path):
    """Skipped-stage events include the thoroughness reason and levels."""
    config_path = _write_pipeline(
        tmp_path,
        stages=[
            {"name": "prepare", "command": _pass_command()},
            {
                "name": "deep-review",
                "command": _pass_command(),
                "depends_on": ["prepare"],
                "thoroughness_min": "high",
            },
        ],
    )

    runner = PipelineRunner(str(config_path), thoroughness="low")
    runner.run(pipeline_id="thorough-log", args={})

    log_path = tmp_path / "runs" / "thorough-log" / "pipeline.jsonl"
    events = filter_events(log_path, "stage_skipped")
    assert events
    event = next(e for e in events if e["stage"] == "deep-review")
    assert event["reason"] == "thoroughness"
    assert event["thoroughness_min"] == "high"
    assert event["current"] == "low"
