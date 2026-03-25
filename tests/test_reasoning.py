"""Tests for clawpipe.reasoning — generate_thought, evaluate_observation, run_react_loop."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from clawpipe.event_log import filter_events
from clawpipe.models import StageConfig
from clawpipe.reasoning import evaluate_observation, generate_thought, run_react_loop
from clawpipe.stage import StageResult

# ---------------------------------------------------------------------------
# generate_thought
# ---------------------------------------------------------------------------


class TestGenerateThought:
    def test_basic_stage(self) -> None:
        cfg = StageConfig(name="build", command="make build")
        thought = generate_thought(cfg)
        assert "Stage 'build'" in thought
        assert "make build" in thought

    def test_stage_with_contract(self) -> None:
        cfg = StageConfig(
            name="validate",
            command="python validate.py",
            output_contract="contracts/output.yaml",
        )
        thought = generate_thought(cfg)
        assert "meeting contract at contracts/output.yaml" in thought

    def test_stage_without_command(self) -> None:
        cfg = StageConfig(name="approval", type="approval")
        thought = generate_thought(cfg)
        assert "completes successfully" in thought

    def test_stage_without_contract(self) -> None:
        cfg = StageConfig(name="deploy", command="deploy.sh")
        thought = generate_thought(cfg)
        assert "contract" not in thought.lower()


# ---------------------------------------------------------------------------
# evaluate_observation
# ---------------------------------------------------------------------------


class TestEvaluateObservation:
    def test_success_output(self) -> None:
        passed, obs = evaluate_observation("thought", "Build completed successfully in 2.3s")
        assert passed is True
        assert "appears to match" in obs

    def test_error_output(self) -> None:
        passed, obs = evaluate_observation("thought", "Build failed with error code 1")
        assert passed is False
        assert "error indicators" in obs

    def test_exception_output(self) -> None:
        passed, obs = evaluate_observation("thought", "Traceback: Exception occurred")
        assert passed is False
        assert "error indicators" in obs

    def test_timeout_output(self) -> None:
        passed, obs = evaluate_observation("thought", "Process timeout after 300s")
        assert passed is False
        assert "error indicators" in obs

    def test_fail_output(self) -> None:
        passed, obs = evaluate_observation("thought", "Tests: 3 fail, 7 pass")
        assert passed is False
        assert "error indicators" in obs

    def test_empty_output(self) -> None:
        passed, obs = evaluate_observation("thought", "")
        assert passed is False
        assert "no output" in obs

    def test_whitespace_only_output(self) -> None:
        passed, obs = evaluate_observation("thought", "   \n  ")
        assert passed is False
        assert "no output" in obs


# ---------------------------------------------------------------------------
# run_react_loop
# ---------------------------------------------------------------------------


def _make_stage_result(
    name: str = "test-stage",
    exit_code: int = 0,
    stdout: str = "ok",
    stderr: str = "",
    attempt: int = 1,
) -> StageResult:
    return StageResult(
        name=name,
        exit_code=exit_code,
        stdout=stdout,
        stderr=stderr,
        duration_s=0.1,
        attempt=attempt,
    )


class TestRunReactLoop:
    def test_passes_on_first_iteration(self, tmp_path: Path) -> None:
        log_path = tmp_path / "events.jsonl"
        cfg = StageConfig(name="build", command="echo ok")

        success_result = _make_stage_result(stdout="Build completed\n")

        with patch("clawpipe.reasoning.execute_stage", return_value=success_result):
            result = run_react_loop(
                cfg,
                run_dir=str(tmp_path),
                log_path=str(log_path),
                pipeline_id="pipe-001",
                max_iterations=3,
            )

        assert result.success
        events = filter_events(log_path, "reasoning_step")
        assert len(events) == 1
        assert events[0]["passed"] is True

    def test_fails_then_passes_on_iteration_2(self, tmp_path: Path) -> None:
        log_path = tmp_path / "events.jsonl"
        cfg = StageConfig(name="build", command="make build")

        fail_result = _make_stage_result(stdout="Build error: missing dep\n", exit_code=1)
        ok_result = _make_stage_result(stdout="Build completed\n", exit_code=0, attempt=2)

        with patch(
            "clawpipe.reasoning.execute_stage",
            side_effect=[fail_result, ok_result],
        ):
            result = run_react_loop(
                cfg,
                run_dir=str(tmp_path),
                log_path=str(log_path),
                pipeline_id="pipe-002",
                max_iterations=3,
            )

        assert result.success
        events = filter_events(log_path, "reasoning_step")
        assert len(events) == 2
        assert events[0]["passed"] is False
        assert events[1]["passed"] is True

    def test_exhausts_max_iterations(self, tmp_path: Path) -> None:
        log_path = tmp_path / "events.jsonl"
        cfg = StageConfig(name="flaky", command="flaky.sh")

        fail_result = _make_stage_result(
            stdout="error: flaky failure\n", exit_code=1
        )

        with patch("clawpipe.reasoning.execute_stage", return_value=fail_result):
            result = run_react_loop(
                cfg,
                run_dir=str(tmp_path),
                log_path=str(log_path),
                pipeline_id="pipe-003",
                max_iterations=3,
            )

        assert not result.success
        events = filter_events(log_path, "reasoning_step")
        assert len(events) == 3
        assert all(ev["passed"] is False for ev in events)

    def test_reasoning_step_events_have_required_fields(self, tmp_path: Path) -> None:
        log_path = tmp_path / "events.jsonl"
        cfg = StageConfig(name="check", command="check.sh")

        ok_result = _make_stage_result(stdout="All checks passed\n")

        with patch("clawpipe.reasoning.execute_stage", return_value=ok_result):
            run_react_loop(
                cfg,
                run_dir=str(tmp_path),
                log_path=str(log_path),
                pipeline_id="pipe-004",
                max_iterations=1,
            )

        events = filter_events(log_path, "reasoning_step")
        assert len(events) == 1
        ev = events[0]
        assert "thought" in ev
        assert "action_result" in ev
        assert "observation" in ev
        assert "passed" in ev
        assert "iteration" in ev
        assert ev["pipeline_id"] == "pipe-004"
        assert ev["stage"] == "check"

    def test_thought_updates_between_iterations(self, tmp_path: Path) -> None:
        log_path = tmp_path / "events.jsonl"
        cfg = StageConfig(name="retry", command="retry.sh")

        fail_result = _make_stage_result(stdout="error: transient\n", exit_code=1)
        ok_result = _make_stage_result(stdout="success\n", exit_code=0, attempt=2)

        with patch(
            "clawpipe.reasoning.execute_stage",
            side_effect=[fail_result, ok_result],
        ):
            run_react_loop(
                cfg,
                run_dir=str(tmp_path),
                log_path=str(log_path),
                pipeline_id="pipe-005",
                max_iterations=3,
            )

        events = filter_events(log_path, "reasoning_step")
        # Second thought should reference the failure
        assert "failed" in events[1]["thought"].lower()
