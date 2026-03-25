"""ReAct reasoning loop for ClawPipe stage execution.

Implements a think-act-observe cycle that retries stages with
feedback when heuristic evaluation detects errors.
"""

from __future__ import annotations

import time
from pathlib import Path

from clawpipe.event_log import emit_event
from clawpipe.models import ReActStep, StageConfig
from clawpipe.stage import StageResult, execute_stage

# ---------------------------------------------------------------------------
# Error indicator keywords
# ---------------------------------------------------------------------------

_ERROR_KEYWORDS: frozenset[str] = frozenset([
    "error",
    "fail",
    "exception",
    "timeout",
])


# ---------------------------------------------------------------------------
# Thought generation
# ---------------------------------------------------------------------------


def generate_thought(stage_cfg: StageConfig) -> str:
    """Build a reasoning thought from a stage configuration.

    The thought summarises what the stage should produce, incorporating
    the stage description (or command) and any output contract path.

    Args:
        stage_cfg: The stage configuration to reason about.

    Returns:
        A human-readable thought string.
    """
    description = stage_cfg.command or "completes successfully"
    thought = f"Stage '{stage_cfg.name}' should produce output that: {description}"

    if stage_cfg.output_contract:
        thought += f" meeting contract at {stage_cfg.output_contract}"

    return thought


# ---------------------------------------------------------------------------
# Observation evaluation
# ---------------------------------------------------------------------------


def evaluate_observation(thought: str, action_result: str) -> tuple[bool, str]:
    """Heuristic evaluation of a stage action result against a thought.

    Args:
        thought: The reasoning thought (unused for matching but kept for
                 future LLM-based evaluation).
        action_result: The combined stdout/stderr from stage execution.

    Returns:
        A ``(passed, observation)`` tuple.
    """
    if not action_result or not action_result.strip():
        return (False, "Stage produced no output")

    lowered = action_result.lower()
    for keyword in _ERROR_KEYWORDS:
        if keyword in lowered:
            return (False, "Stage output contains error indicators")

    return (True, "Stage output appears to match thought")


# ---------------------------------------------------------------------------
# ReAct loop
# ---------------------------------------------------------------------------


def run_react_loop(
    stage_cfg: StageConfig,
    run_dir: str | Path,
    log_path: str | Path,
    pipeline_id: str,
    cwd: str | None = None,
    max_iterations: int = 3,
) -> StageResult:
    """Execute a stage through a ReAct reasoning loop.

    For each iteration the loop:
    1. Generates a thought
    2. Executes the stage command (action)
    3. Evaluates the observation
    4. Emits a ``reasoning_step`` event
    5. Returns if the observation passes, else retries

    Args:
        stage_cfg: Stage configuration (must have a command).
        run_dir: Directory for run artifacts.
        log_path: Path to the JSONL event log.
        pipeline_id: Unique pipeline run identifier.
        cwd: Working directory for the stage command.
        max_iterations: Maximum think-act-observe cycles.

    Returns:
        The :class:`StageResult` from the last execution.
    """
    thought = generate_thought(stage_cfg)
    last_result: StageResult | None = None
    command = stage_cfg.command or "echo 'no command'"
    timeout = stage_cfg.timeout or 300

    for iteration in range(1, max_iterations + 1):
        start = time.monotonic()

        # Action: execute the stage
        result = execute_stage(
            name=stage_cfg.name,
            command=command,
            timeout=timeout,
            attempt=iteration,
            cwd=cwd,
        )
        last_result = result

        # Observation: evaluate output
        action_output = result.stdout + result.stderr
        passed, observation = evaluate_observation(thought, action_output)

        duration = time.monotonic() - start

        step = ReActStep(
            iteration=iteration,
            thought=thought,
            action_result=action_output,
            observation=observation,
            passed=passed,
            duration_s=round(duration, 3),
        )

        # Emit reasoning_step event
        emit_event(
            log_path,
            "reasoning_step",
            pipeline_id=pipeline_id,
            stage=stage_cfg.name,
            iteration=step.iteration,
            thought=step.thought,
            action_result=step.action_result,
            observation=step.observation,
            passed=step.passed,
            duration_s=step.duration_s,
        )

        if passed:
            return result

        # Update thought with observation feedback for next iteration
        thought = (
            f"Stage '{stage_cfg.name}' failed (iteration {iteration}): "
            f"{observation}. Retrying with adjusted expectations."
        )

    # Exhausted all iterations — return last result
    assert last_result is not None
    return last_result
