"""Reflection loop orchestrator — produce-critique-revise cycles with rubric evaluation.

Implements US1: iterative quality improvement through fresh-reviewer isolation
and configurable rubric-based evaluation.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from clawpipe.event_log import emit_event
from clawpipe.models import (
    ReflectionConfig,
    RubricResult,
    RubricVerdict,
    StageConfig,
)
from clawpipe.rubric import evaluate_rubric, load_rubric
from clawpipe.stage import StageResult, execute_stage


@dataclass
class ReflectionOutcome:
    """Result of a complete reflection loop."""

    passed: bool
    iterations: int
    final_result: StageResult
    rubric_result: Optional[RubricResult]
    escalated: bool


def run_reflection_loop(
    stage_cfg: StageConfig,
    run_dir: Path,
    log_path: Path,
    pipeline_id: str,
    cwd: Optional[str] = None,
    critic_fn: Optional[object] = None,
) -> ReflectionOutcome:
    """Execute a produce-critique-revise loop for a reflection stage.

    Args:
        stage_cfg: Stage configuration with type=reflection and reflection config.
        run_dir: Run directory for artifacts.
        log_path: Path to pipeline event log.
        pipeline_id: Current pipeline run ID.
        cwd: Working directory for stage command execution.
        critic_fn: Optional callable(output: str, rubric_path: str, iteration: int) -> dict
                   that returns {"scores": {criterion_name: float}, "feedback": str}.
                   If None, uses a default mock critic that always passes.

    Returns:
        ReflectionOutcome with pass/fail status, iteration count, and final output.
    """
    reflection: ReflectionConfig = stage_cfg.reflection  # type: ignore[assignment]
    max_iterations = reflection.max_iterations

    # Load rubric
    rubric = load_rubric(reflection.rubric_path)

    last_result: Optional[StageResult] = None
    last_rubric_result: Optional[RubricResult] = None
    feedback_context = ""

    for iteration in range(1, max_iterations + 1):
        # Set feedback context for producer re-runs (T018)
        env_overrides = {}
        if feedback_context:
            env_overrides["CLAWPIPE_CRITIC_FEEDBACK"] = feedback_context

        # Execute producer stage
        result = execute_stage(
            name=stage_cfg.name,
            command=stage_cfg.command or "",
            timeout=stage_cfg.timeout or 300,
            attempt=iteration,
            cwd=cwd,
            env=env_overrides if env_overrides else None,
        )
        last_result = result

        if not result.success:
            # Producer failed — not a reflection issue, propagate failure
            emit_event(
                log_path,
                "reflection_iteration",
                stage=stage_cfg.name,
                iteration=iteration,
                producer_success=False,
                pipeline_id=pipeline_id,
            )
            return ReflectionOutcome(
                passed=False,
                iterations=iteration,
                final_result=result,
                rubric_result=None,
                escalated=False,
            )

        # Get critic evaluation
        if critic_fn is not None:
            critic_response = critic_fn(result.stdout, reflection.rubric_path, iteration)
            scores = critic_response.get("scores", {})
            feedback_context = critic_response.get("feedback", "")
        else:
            # Default: use rubric evaluation with scores from environment or pass-through
            scores = _extract_scores_from_output(result.stdout, rubric)
            feedback_context = ""

        # Evaluate against rubric
        rubric_result = evaluate_rubric(rubric, scores)
        last_rubric_result = rubric_result

        emit_event(
            log_path,
            "reflection_iteration",
            stage=stage_cfg.name,
            iteration=iteration,
            verdict=rubric_result.verdict.value,
            composite_score=rubric_result.composite_score,
            pipeline_id=pipeline_id,
        )

        if rubric_result.passed:
            emit_event(
                log_path,
                "reflection_passed",
                stage=stage_cfg.name,
                iteration=iteration,
                composite_score=rubric_result.composite_score,
                pipeline_id=pipeline_id,
            )
            return ReflectionOutcome(
                passed=True,
                iterations=iteration,
                final_result=result,
                rubric_result=rubric_result,
                escalated=False,
            )

        # Build feedback for next iteration
        failed_criteria = [
            cr for cr in rubric_result.criterion_results if not cr.passed
        ]
        feedback_parts = [
            f"- {cr.name}: scored {cr.score:.2f}, needs {cr.threshold:.2f}"
            for cr in failed_criteria
        ]
        feedback_context = "Rubric feedback:\n" + "\n".join(feedback_parts)

    # Exhausted all iterations — escalate
    emit_event(
        log_path,
        "reflection_escalated",
        stage=stage_cfg.name,
        iterations=max_iterations,
        pipeline_id=pipeline_id,
    )

    return ReflectionOutcome(
        passed=False,
        iterations=max_iterations,
        final_result=last_result,  # type: ignore[arg-type]
        rubric_result=last_rubric_result,
        escalated=True,
    )


def _extract_scores_from_output(
    stdout: str, rubric: object
) -> dict[str, float]:
    """Extract criterion scores from stage output.

    For v0.2.0, this is a simple heuristic: if the output contains
    `criterion_name: score` patterns, parse them. Otherwise, assign
    a default score of 0.8 to all criteria (optimistic default for
    non-LLM-evaluated content).

    In production, this would be replaced by an LLM-as-judge call.
    """
    from clawpipe.models import Rubric

    scores: dict[str, float] = {}
    if not isinstance(rubric, Rubric):
        return scores

    for criterion in rubric.criteria:
        # Try to find "criterion_name: 0.X" in output
        import re

        pattern = rf"{re.escape(criterion.name)}:\s*([\d.]+)"
        match = re.search(pattern, stdout, re.IGNORECASE)
        if match:
            try:
                scores[criterion.name] = float(match.group(1))
            except ValueError:
                scores[criterion.name] = 0.8
        else:
            scores[criterion.name] = 0.8

    return scores
