"""ClawPipe goal registry: measurable pipeline objectives with KPI tracking.

Provides:
- load_goals: extract Goal objects from PipelineConfig
- evaluate_goals: resolve metric_ref values, compare against targets
- fetch_webhook_metric: retrieve external metric values via HTTP
- compute_trend: compute improving/declining/stable from evaluation history
"""

from __future__ import annotations

import operator
import re
from datetime import UTC, datetime
from typing import Any

import httpx

from clawpipe.models import (
    Goal,
    GoalEvaluation,
    GoalTrend,
    PipelineConfig,
    QualityScore,
)

# ---------------------------------------------------------------------------
# Target expression parsing
# ---------------------------------------------------------------------------

# Matches operator + numeric value, e.g. ">= 0.8", "< 5.0", "== 1.0"
_TARGET_RE = re.compile(r"^\s*(>=|<=|>|<|==)\s*([0-9]+(?:\.[0-9]+)?)\s*$")

_OPERATOR_MAP: dict[str, Any] = {
    ">=": operator.ge,
    "<=": operator.le,
    ">": operator.gt,
    "<": operator.lt,
    "==": operator.eq,
}


def _parse_target(target: str) -> tuple[Any, float]:
    """Parse a target expression like '>= 0.8' into (operator_fn, threshold).

    Raises:
        ValueError: If the target expression is malformed.
    """
    match = _TARGET_RE.match(target)
    if not match:
        raise ValueError(
            f"Invalid target expression: {target!r}. "
            "Expected format: '<op> <number>' where op is >=, <=, >, <, or =="
        )
    op_str = match.group(1)
    value = float(match.group(2))
    return _OPERATOR_MAP[op_str], value


# ---------------------------------------------------------------------------
# Metric resolution
# ---------------------------------------------------------------------------


def _resolve_metric(
    metric_ref: str,
    quality_score: QualityScore | None = None,
    run_state: dict[str, Any] | None = None,
) -> float | None:
    """Resolve a metric_ref string to its actual numeric value.

    Supported metric_ref values:
    - "quality_score.composite" -> quality_score.composite
    - "quality_score.confidence" -> quality_score.confidence
    - "quality_score.completeness" -> quality_score.completeness
    - "quality_score.cost" -> quality_score.cost
    - "quality_score.feedback" -> quality_score.feedback
    - "quality_score.speed" -> quality_score.speed
    - "opik.cost" -> run_state.get("total_cost", 0.0)

    Returns None if the value cannot be resolved.
    """
    if metric_ref.startswith("quality_score."):
        if quality_score is None:
            return None
        attr = metric_ref.split(".", 1)[1]
        return getattr(quality_score, attr, None)

    if metric_ref == "opik.cost":
        if run_state is None:
            return None
        return float(run_state.get("total_cost", 0.0))

    return None


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def load_goals(config: PipelineConfig) -> list[Goal]:
    """Extract goals from a PipelineConfig.

    Returns an empty list if the config has no goals defined.
    """
    if config.goals is None:
        return []
    return list(config.goals)


def evaluate_goals(
    goals: list[Goal],
    quality_score: QualityScore | None = None,
    run_state: dict[str, Any] | None = None,
) -> list[GoalEvaluation]:
    """Evaluate each goal against actual metric values.

    For each goal:
    1. Resolve metric_ref to an actual numeric value.
    2. Parse target expression (e.g., ">= 0.8") into operator + threshold.
    3. Compare measured value against target.
    4. Produce GoalEvaluation with passed=True/False.

    Args:
        goals: List of Goal objects to evaluate.
        quality_score: Optional QualityScore from the pipeline run.
        run_state: Optional dict with run-level data (e.g., total_cost).

    Returns:
        List of GoalEvaluation results, one per goal.
    """
    evaluations: list[GoalEvaluation] = []

    for goal in goals:
        measured = _resolve_metric(goal.metric_ref, quality_score, run_state)
        op_fn, target_value = _parse_target(goal.target)

        passed = False
        if measured is not None:
            passed = bool(op_fn(measured, target_value))

        evaluations.append(
            GoalEvaluation(
                goal_name=goal.name,
                measured_value=measured,
                target_value=target_value,
                passed=passed,
                trend=GoalTrend.STABLE,
                evaluated_at=_now_iso(),
            )
        )

    return evaluations


def fetch_webhook_metric(url: str, timeout: float = 5.0) -> float | None:
    """Fetch an external metric value via HTTP GET.

    Expects a JSON response with a "value" field containing a numeric value.

    Args:
        url: The webhook URL to query.
        timeout: Request timeout in seconds (default 5.0).

    Returns:
        The numeric value from the response, or None on any failure.
    """
    try:
        response = httpx.get(url, timeout=timeout)
        response.raise_for_status()
        data = response.json()
        raw_value = data.get("value")
        if raw_value is not None:
            return float(raw_value)
        return None
    except (httpx.HTTPError, httpx.TimeoutException, ValueError, KeyError, TypeError):
        return None


def compute_trend(evaluations: list[GoalEvaluation], window: int = 5) -> GoalTrend:
    """Compute a trend from a list of goal evaluations.

    If fewer than 2 evaluations: STABLE.
    Otherwise, split the window into first half and last half,
    compare averages. Improving if last > first by 5%+,
    declining if last < first by 5%+, else stable.

    Args:
        evaluations: Historical GoalEvaluation objects (most recent last).
        window: Maximum number of evaluations to consider.

    Returns:
        GoalTrend (IMPROVING, DECLINING, or STABLE).
    """
    # Filter to evaluations that have measured values
    valid = [e for e in evaluations if e.measured_value is not None]

    # Take only the last `window` evaluations
    valid = valid[-window:]

    if len(valid) < 2:
        return GoalTrend.STABLE

    mid = len(valid) // 2
    first_half = valid[:mid]
    last_half = valid[mid:]

    first_avg = sum(e.measured_value for e in first_half) / len(first_half)  # type: ignore[arg-type]
    last_avg = sum(e.measured_value for e in last_half) / len(last_half)  # type: ignore[arg-type]

    if first_avg == 0.0:
        # Avoid division by zero; if first was 0 and last is positive, improving
        if last_avg > 0:
            return GoalTrend.IMPROVING
        return GoalTrend.STABLE

    change_ratio = (last_avg - first_avg) / abs(first_avg)

    if change_ratio >= 0.05:
        return GoalTrend.IMPROVING
    if change_ratio <= -0.05:
        return GoalTrend.DECLINING
    return GoalTrend.STABLE


# ---------------------------------------------------------------------------
# Utilities
# ---------------------------------------------------------------------------


def _now_iso() -> str:
    """Return current UTC time as ISO 8601 string."""
    return datetime.now(UTC).isoformat()
