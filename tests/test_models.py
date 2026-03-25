"""Tests for T012 — PipelineConfig and supporting model validation.

TDD Red Phase: these tests import from clawpipe.models which does not yet exist.
All tests should FAIL with ImportError until models.py is implemented.
"""

import pytest
from pydantic import ValidationError

from clawpipe.models import (
    Envelope,
    Lesson,
    PipelineConfig,
    RunState,
    StageConfig,
    StageState,
)


# ---------------------------------------------------------------------------
# PipelineConfig validation
# ---------------------------------------------------------------------------


def test_pipeline_config_valid():
    """Valid config with all required fields passes Pydantic validation."""
    config = PipelineConfig(
        pipeline={"name": "website-build", "version": "1.0", "description": "Build pipeline"},
        defaults={"timeout": 300, "max_retries": 2, "backoff": "exponential", "logging": True},
        stages=[
            StageConfig(name="fetch", command="scripts/fetch.sh"),
            StageConfig(name="build", command="scripts/build.sh", depends_on=["fetch"]),
        ],
        paths={"base": "runs/${pipeline_id}", "artifacts": "${base}/artifacts"},
    )
    assert config.pipeline["name"] == "website-build"
    assert len(config.stages) == 2


def test_pipeline_config_missing_required_fields():
    """Missing pipeline.name raises ValidationError."""
    with pytest.raises(ValidationError) as exc_info:
        PipelineConfig(
            pipeline={"version": "1.0"},  # name missing
            stages=[StageConfig(name="s1", command="echo hi")],
            paths={"base": "runs/${pipeline_id}"},
        )
    errors = exc_info.value.errors()
    # Should flag pipeline.name as missing
    error_locs = [str(e["loc"]) for e in errors]
    assert any("name" in loc for loc in error_locs)


def test_pipeline_config_wrong_types():
    """Stages as a string (not list) raises ValidationError."""
    with pytest.raises(ValidationError):
        PipelineConfig(
            pipeline={"name": "test", "version": "1.0"},
            stages="not-a-list",  # wrong type
            paths={"base": "runs/${pipeline_id}"},
        )


def test_pipeline_config_duplicate_stages():
    """Two stages with the same name raises ValueError."""
    with pytest.raises(ValueError, match="[Dd]uplicate"):
        PipelineConfig(
            pipeline={"name": "test", "version": "1.0"},
            stages=[
                StageConfig(name="build", command="echo 1"),
                StageConfig(name="build", command="echo 2"),  # duplicate
            ],
            paths={"base": "runs/${pipeline_id}"},
        )


def test_pipeline_config_parallel_and_approval_rejection():
    """Stage with parallel=True and type='approval' raises ValueError."""
    with pytest.raises((ValueError, ValidationError)):
        PipelineConfig(
            pipeline={"name": "test", "version": "1.0"},
            stages=[
                StageConfig(
                    name="gate",
                    type="approval",
                    parallel=True,  # approval cannot be parallel
                ),
            ],
            paths={"base": "runs/${pipeline_id}"},
        )


def test_stage_condition_forward_reference():
    """Condition referencing a stage defined AFTER current stage raises ValueError."""
    with pytest.raises((ValueError, ValidationError)):
        PipelineConfig(
            pipeline={"name": "test", "version": "1.0"},
            stages=[
                # "deploy" references "review" which comes AFTER it
                StageConfig(
                    name="deploy",
                    command="scripts/deploy.sh",
                    condition="$review.approved",  # forward reference — invalid
                ),
                StageConfig(name="review", type="approval"),
            ],
            paths={"base": "runs/${pipeline_id}"},
        )


# ---------------------------------------------------------------------------
# RunState validation
# ---------------------------------------------------------------------------


def test_run_state_valid():
    """RunState with all fields validates without error."""
    state = RunState(
        pipeline_id="web-2026-03-24",
        pipeline_name="website-build",
        config_path="pipelines/website-build.yaml",
        status="running",
        started_at="2026-03-24T10:00:00Z",
        completed_at=None,
        stages=[
            StageState(
                name="fetch",
                status="completed",
                attempt=1,
                started_at="2026-03-24T10:00:00Z",
                completed_at="2026-03-24T10:05:00Z",
                failure_class=None,
                error=None,
                approval=None,
                parallel_results=None,
            )
        ],
        args={"site_slug": "ceremonia"},
        audit=[],
    )
    assert state.pipeline_id == "web-2026-03-24"
    assert state.status == "running"
    assert len(state.stages) == 1
    assert state.stages[0].status == "completed"


# ---------------------------------------------------------------------------
# Envelope validation
# ---------------------------------------------------------------------------


def test_envelope_ok():
    """Envelope with status='ok' validates with required ok fields."""
    envelope = Envelope(
        status="ok",
        pipeline_id="web-2026-03-24",
        stages_completed=7,
        stages_remaining=0,
        duration_s=6870,
        total_retries=1,
        lessons_extracted=0,
    )
    assert envelope.status == "ok"
    assert envelope.stages_completed == 7
    assert envelope.stages_remaining == 0
    assert envelope.duration_s == 6870


def test_envelope_needs_approval():
    """Envelope with status='needs_approval' has resumeToken and preview."""
    envelope = Envelope(
        status="needs_approval",
        pipeline_id="web-2026-03-24",
        stage="review",
        resumeToken="rt_abc123",
        preview="QA passed. 7 pages built. Ready to deploy to staging.",
        options=["approve", "reject"],
    )
    assert envelope.status == "needs_approval"
    assert envelope.resumeToken == "rt_abc123"
    assert envelope.preview is not None
    assert len(envelope.preview) > 0
    assert "approve" in envelope.options
    assert "reject" in envelope.options


def test_envelope_failed():
    """Envelope with status='failed' has failure_class."""
    envelope = Envelope(
        status="failed",
        pipeline_id="web-2026-03-24",
        stage="build",
        failure_class="external",
        error="Gateway timeout after 3 attempts",
        resumable=True,
        total_retries=3,
        lessons_extracted=1,
    )
    assert envelope.status == "failed"
    assert envelope.failure_class == "external"
    assert envelope.error is not None
    assert envelope.resumable is True


def test_envelope_cancelled():
    """Envelope with status='cancelled' validates with required cancelled fields."""
    envelope = Envelope(
        status="cancelled",
        pipeline_id="web-2026-03-24",
        stage="review",
        stages_completed=3,
        stages_remaining=4,
    )
    assert envelope.status == "cancelled"
    assert envelope.stages_completed == 3
    assert envelope.stages_remaining == 4


# ---------------------------------------------------------------------------
# Lesson validation
# ---------------------------------------------------------------------------


def test_lesson_valid():
    """Lesson with all required fields validates."""
    lesson = Lesson(
        stage="build",
        failure_class="external",
        error_signature="gateway timeout after N attempts",
        attempt=2,
        pipeline="web-2026-03-24",
        pipeline_type="website-build",
        ts="2026-03-24T10:05:00Z",
        retried=True,
    )
    assert lesson.stage == "build"
    assert lesson.failure_class == "external"
    assert len(lesson.error_signature) <= 150  # max 150 chars per spec
    assert lesson.retried is True
