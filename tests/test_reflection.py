"""Tests for reflection loop orchestrator (US1)."""

import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from clawpipe.models import (
    ReflectionConfig,
    ReasoningMode,
    ReviewerIsolation,
    StageConfig,
    StageType,
)
from clawpipe.reflection import ReflectionOutcome, run_reflection_loop
from clawpipe.stage import StageResult


@pytest.fixture
def sample_rubric_path(tmp_path):
    """Create a sample rubric file for tests."""
    rubric_yaml = tmp_path / "rubrics" / "test.yaml"
    rubric_yaml.parent.mkdir(parents=True, exist_ok=True)
    rubric_yaml.write_text(
        """name: test-rubric
version: "1.0"
criteria:
  - name: quality
    description: "Output quality"
    weight: 0.5
    threshold: 0.6
  - name: completeness
    description: "Covers all sections"
    weight: 0.5
    threshold: 0.6
"""
    )
    return str(rubric_yaml)


@pytest.fixture
def reflection_stage(sample_rubric_path):
    """Create a reflection stage config."""
    return StageConfig(
        name="generate-content",
        command="echo 'quality: 0.9 completeness: 0.8'",
        type=StageType.REFLECTION,
        reflection=ReflectionConfig(
            rubric_path=sample_rubric_path,
            max_iterations=3,
            reviewer_isolation=ReviewerIsolation.FRESH,
        ),
    )


@pytest.fixture
def run_dir(tmp_path):
    """Create a run directory."""
    rd = tmp_path / "runs" / "test-001"
    rd.mkdir(parents=True)
    return rd


@pytest.fixture
def log_path(run_dir):
    """Create a log path."""
    return run_dir / "pipeline.jsonl"


class TestReflectionLoopBasics:
    """Test basic reflection loop behavior."""

    def test_reflection_passes_on_first_iteration(
        self, reflection_stage, run_dir, log_path
    ):
        """When critic approves output on iteration 1, loop exits with passed=True."""

        def mock_critic(output, rubric_path, iteration):
            return {"scores": {"quality": 0.9, "completeness": 0.8}, "feedback": ""}

        outcome = run_reflection_loop(
            stage_cfg=reflection_stage,
            run_dir=run_dir,
            log_path=log_path,
            pipeline_id="test-001",
            critic_fn=mock_critic,
        )

        assert outcome.passed is True
        assert outcome.iterations == 1
        assert outcome.escalated is False
        assert outcome.rubric_result is not None
        assert outcome.rubric_result.passed is True

    def test_reflection_passes_on_iteration_2(
        self, reflection_stage, run_dir, log_path
    ):
        """When critic fails on iter 1 but approves on iter 2."""
        call_count = {"n": 0}

        def mock_critic(output, rubric_path, iteration):
            call_count["n"] += 1
            if call_count["n"] == 1:
                return {
                    "scores": {"quality": 0.3, "completeness": 0.4},
                    "feedback": "Needs more detail",
                }
            return {"scores": {"quality": 0.9, "completeness": 0.8}, "feedback": ""}

        outcome = run_reflection_loop(
            stage_cfg=reflection_stage,
            run_dir=run_dir,
            log_path=log_path,
            pipeline_id="test-001",
            critic_fn=mock_critic,
        )

        assert outcome.passed is True
        assert outcome.iterations == 2
        assert outcome.escalated is False

    def test_reflection_escalates_after_max_iterations(
        self, reflection_stage, run_dir, log_path
    ):
        """When rubric never passes, loop exhausts max_iterations and escalates."""

        def mock_critic(output, rubric_path, iteration):
            return {
                "scores": {"quality": 0.3, "completeness": 0.2},
                "feedback": "Still failing",
            }

        outcome = run_reflection_loop(
            stage_cfg=reflection_stage,
            run_dir=run_dir,
            log_path=log_path,
            pipeline_id="test-001",
            critic_fn=mock_critic,
        )

        assert outcome.passed is False
        assert outcome.iterations == 3  # max_iterations
        assert outcome.escalated is True
        assert outcome.rubric_result is not None
        assert outcome.rubric_result.passed is False


class TestReflectionProducerFailure:
    """Test behavior when the producer command itself fails."""

    def test_producer_failure_stops_loop(self, sample_rubric_path, run_dir, log_path):
        """When producer command fails, loop exits immediately without escalation."""
        stage = StageConfig(
            name="broken-stage",
            command="false",  # exits with code 1
            type=StageType.REFLECTION,
            reflection=ReflectionConfig(
                rubric_path=sample_rubric_path,
                max_iterations=3,
            ),
        )

        outcome = run_reflection_loop(
            stage_cfg=stage,
            run_dir=run_dir,
            log_path=log_path,
            pipeline_id="test-001",
        )

        assert outcome.passed is False
        assert outcome.iterations == 1
        assert outcome.escalated is False
        assert outcome.rubric_result is None


class TestReflectionFeedbackInjection:
    """Test that critic feedback is injected for producer re-runs (T018)."""

    def test_feedback_env_var_set_on_retry(
        self, reflection_stage, run_dir, log_path
    ):
        """CLAWPIPE_CRITIC_FEEDBACK should be set when retrying after failure."""
        feedback_received = {"values": []}

        original_execute = None

        def mock_critic(output, rubric_path, iteration):
            if iteration == 1:
                return {
                    "scores": {"quality": 0.3, "completeness": 0.3},
                    "feedback": "Missing introduction section",
                }
            return {"scores": {"quality": 0.9, "completeness": 0.9}, "feedback": ""}

        with patch("clawpipe.reflection.execute_stage") as mock_exec:
            mock_exec.return_value = StageResult(
                name="generate-content",
                exit_code=0,
                stdout="quality: 0.9 completeness: 0.9",
                stderr="",
                duration_s=1.0,
            )

            outcome = run_reflection_loop(
                stage_cfg=reflection_stage,
                run_dir=run_dir,
                log_path=log_path,
                pipeline_id="test-001",
                critic_fn=mock_critic,
            )

            # Second call should have env with CLAWPIPE_CRITIC_FEEDBACK
            assert mock_exec.call_count == 2
            second_call_kwargs = mock_exec.call_args_list[1]
            env = second_call_kwargs.kwargs.get("env") or {}
            assert "CLAWPIPE_CRITIC_FEEDBACK" in env


    def test_feedback_env_var_real_script(
        self, sample_rubric_path, run_dir, log_path, tmp_path
    ):
        """Real script writes CLAWPIPE_CRITIC_FEEDBACK to a marker file on retry."""
        # Create a bash script that writes the env var to a marker file
        script = tmp_path / "check-feedback.sh"
        marker = tmp_path / "feedback-received.txt"
        script.write_text(
            f"""#!/bin/bash
echo "quality: 0.9 completeness: 0.8"
if [ -n "$CLAWPIPE_CRITIC_FEEDBACK" ]; then
    echo "$CLAWPIPE_CRITIC_FEEDBACK" > {marker}
fi
"""
        )
        script.chmod(0o755)

        stage = StageConfig(
            name="generate-content",
            command=f"bash {script}",
            type=StageType.REFLECTION,
            reflection=ReflectionConfig(
                rubric_path=sample_rubric_path,
                max_iterations=3,
                reviewer_isolation=ReviewerIsolation.FRESH,
            ),
        )

        call_count = {"n": 0}

        def critic_fn(output, rubric_path, iteration):
            call_count["n"] += 1
            if call_count["n"] == 1:
                return {
                    "scores": {"quality": 0.3, "completeness": 0.3},
                    "feedback": "Missing introduction section",
                }
            return {"scores": {"quality": 0.9, "completeness": 0.9}, "feedback": ""}

        outcome = run_reflection_loop(
            stage_cfg=stage,
            run_dir=run_dir,
            log_path=log_path,
            pipeline_id="test-001",
            critic_fn=critic_fn,
        )

        assert outcome.passed is True
        assert outcome.iterations == 2
        # The marker file should have been written on iteration 2
        assert marker.exists(), "Marker file was not created — feedback env var not set"
        feedback_text = marker.read_text().strip()
        assert "quality" in feedback_text.lower()
        assert "completeness" in feedback_text.lower()


class TestReflectionEventEmission:
    """Test that reflection events are emitted correctly (T019)."""

    def test_events_emitted_on_pass(self, reflection_stage, run_dir, log_path):
        """reflection_iteration and reflection_passed events emitted on success."""

        def mock_critic(output, rubric_path, iteration):
            return {"scores": {"quality": 0.9, "completeness": 0.8}, "feedback": ""}

        run_reflection_loop(
            stage_cfg=reflection_stage,
            run_dir=run_dir,
            log_path=log_path,
            pipeline_id="test-001",
            critic_fn=mock_critic,
        )

        from clawpipe.event_log import filter_events

        events = filter_events(log_path, None)
        event_types = [e["event_type"] for e in events]
        assert "reflection_iteration" in event_types
        assert "reflection_passed" in event_types

    def test_events_emitted_on_escalation(
        self, reflection_stage, run_dir, log_path
    ):
        """reflection_escalated event emitted when max iterations exhausted."""

        def mock_critic(output, rubric_path, iteration):
            return {
                "scores": {"quality": 0.2, "completeness": 0.1},
                "feedback": "Bad",
            }

        run_reflection_loop(
            stage_cfg=reflection_stage,
            run_dir=run_dir,
            log_path=log_path,
            pipeline_id="test-001",
            critic_fn=mock_critic,
        )

        from clawpipe.event_log import filter_events

        events = filter_events(log_path, None)
        event_types = [e["event_type"] for e in events]
        assert "reflection_escalated" in event_types
        iteration_events = [
            e for e in events if e["event_type"] == "reflection_iteration"
        ]
        assert len(iteration_events) == 3  # max_iterations


class TestReflectionDefaultCritic:
    """Test reflection loop with default score extraction (no critic_fn)."""

    def test_default_score_extraction_from_output(
        self, reflection_stage, run_dir, log_path
    ):
        """When no critic_fn provided, scores extracted from stdout."""
        # The command outputs "quality: 0.9 completeness: 0.8" which should parse
        outcome = run_reflection_loop(
            stage_cfg=reflection_stage,
            run_dir=run_dir,
            log_path=log_path,
            pipeline_id="test-001",
        )

        assert outcome.passed is True
        assert outcome.iterations == 1
