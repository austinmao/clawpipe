"""Tests for clawpipe.goals — goal registry, evaluation, webhook metrics, and trend computation."""

import httpx
import pytest
import respx

from clawpipe.goals import (
    _parse_target,
    compute_trend,
    evaluate_goals,
    fetch_webhook_metric,
    load_goals,
)
from clawpipe.models import (
    Goal,
    GoalEvaluation,
    GoalEvaluationFrequency,
    GoalTrend,
    PipelineBlock,
    PipelineConfig,
    QualityScore,
    StageConfig,
)
from clawpipe.quality import compute_quality_score

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_quality_score(
    pipeline_id: str = "run-001",
    composite: float = 0.9,
    confidence: float = 0.85,
    completeness: float = 0.95,
    cost: float = 0.8,
    feedback: float = 0.75,
    speed: float = 0.7,
) -> QualityScore:
    return QualityScore(
        pipeline_id=pipeline_id,
        composite=composite,
        confidence=confidence,
        completeness=completeness,
        cost=cost,
        feedback=feedback,
        speed=speed,
        scored_at="2026-03-24T12:00:00+00:00",
        model_used="clawpipe-quality-v1",
    )


def _make_goal(
    name: str = "quality-target",
    metric_ref: str = "quality_score.composite",
    target: str = ">= 0.8",
    alert_threshold: float | None = 0.7,
) -> Goal:
    return Goal(
        name=name,
        description=f"Test goal: {name}",
        metric_ref=metric_ref,
        target=target,
        alert_threshold=alert_threshold,
        evaluation_frequency=GoalEvaluationFrequency.PER_RUN,
    )


def _make_pipeline_config(goals: list[Goal] | None = None) -> PipelineConfig:
    return PipelineConfig(
        pipeline=PipelineBlock(name="test-pipe", version="1.0"),
        stages=[StageConfig(name="stage-1", command="echo hello")],
        paths={"base": "runs/test"},
        goals=goals,
    )


def _make_evaluation(
    goal_name: str = "quality-target",
    measured_value: float | None = 0.9,
    target_value: float = 0.8,
    passed: bool = True,
) -> GoalEvaluation:
    return GoalEvaluation(
        goal_name=goal_name,
        measured_value=measured_value,
        target_value=target_value,
        passed=passed,
        trend=GoalTrend.STABLE,
        evaluated_at="2026-03-24T12:00:00+00:00",
    )


# ---------------------------------------------------------------------------
# load_goals
# ---------------------------------------------------------------------------


class TestLoadGoals:
    """T023: Load goals from pipeline config."""

    def test_load_goals_from_config_with_goals(self):
        """Goals defined in config are returned."""
        goals = [
            _make_goal("quality-target", "quality_score.composite", ">= 0.8"),
            _make_goal("cost-budget", "opik.cost", "<= 5.0"),
        ]
        config = _make_pipeline_config(goals=goals)

        result = load_goals(config)

        assert len(result) == 2
        assert result[0].name == "quality-target"
        assert result[1].name == "cost-budget"

    def test_load_goals_returns_empty_for_no_goals(self):
        """Config without goals section returns empty list."""
        config = _make_pipeline_config(goals=None)

        result = load_goals(config)

        assert result == []

    def test_load_goals_returns_empty_for_empty_goals_list(self):
        """Config with empty goals list returns empty list."""
        config = _make_pipeline_config(goals=[])

        result = load_goals(config)

        assert result == []

    def test_load_goals_preserves_all_fields(self):
        """All Goal model fields are preserved through loading."""
        goal = Goal(
            name="full-goal",
            description="Detailed description",
            metric_ref="quality_score.confidence",
            target=">= 0.9",
            alert_threshold=0.85,
            evaluation_frequency=GoalEvaluationFrequency.DAILY,
        )
        config = _make_pipeline_config(goals=[goal])

        result = load_goals(config)

        assert result[0].name == "full-goal"
        assert result[0].description == "Detailed description"
        assert result[0].metric_ref == "quality_score.confidence"
        assert result[0].target == ">= 0.9"
        assert result[0].alert_threshold == 0.85
        assert result[0].evaluation_frequency == GoalEvaluationFrequency.DAILY


# ---------------------------------------------------------------------------
# evaluate_goals — quality_score metrics
# ---------------------------------------------------------------------------


class TestEvaluateGoalsQualityScoreComposite:
    """T023: Evaluate goals against quality_score.composite."""

    def test_composite_passes_when_above_target(self):
        """quality_score.composite >= 0.8 passes when composite=0.9."""
        goals = [_make_goal("quality", "quality_score.composite", ">= 0.8")]
        qs = _make_quality_score(composite=0.9)

        results = evaluate_goals(goals, quality_score=qs)

        assert len(results) == 1
        assert results[0].goal_name == "quality"
        assert results[0].passed is True
        assert results[0].measured_value == 0.9
        assert results[0].target_value == 0.8

    def test_composite_fails_when_below_target(self):
        """quality_score.composite >= 0.8 fails when composite=0.6."""
        goals = [_make_goal("quality", "quality_score.composite", ">= 0.8")]
        qs = _make_quality_score(composite=0.6)

        results = evaluate_goals(goals, quality_score=qs)

        assert len(results) == 1
        assert results[0].passed is False
        assert results[0].measured_value == 0.6

    def test_composite_passes_at_exact_boundary(self):
        """quality_score.composite >= 0.8 passes when composite=0.8 exactly."""
        goals = [_make_goal("quality", "quality_score.composite", ">= 0.8")]
        qs = _make_quality_score(composite=0.8)

        results = evaluate_goals(goals, quality_score=qs)

        assert results[0].passed is True

    def test_composite_fails_when_quality_score_is_none(self):
        """Missing quality_score -> measured_value=None, passed=False."""
        goals = [_make_goal("quality", "quality_score.composite", ">= 0.8")]

        results = evaluate_goals(goals, quality_score=None)

        assert results[0].passed is False
        assert results[0].measured_value is None


class TestEvaluateGoalsTargetOperators:
    """T023: Various target operators."""

    def test_less_than_or_equal_passes(self):
        """target '<= 5.0' passes when value is 3.0."""
        goals = [_make_goal("cost", "opik.cost", "<= 5.0")]
        run_state = {"total_cost": 3.0}

        results = evaluate_goals(goals, run_state=run_state)

        assert results[0].passed is True
        assert results[0].measured_value == 3.0

    def test_less_than_or_equal_fails(self):
        """target '<= 5.0' fails when value is 7.0."""
        goals = [_make_goal("cost", "opik.cost", "<= 5.0")]
        run_state = {"total_cost": 7.0}

        results = evaluate_goals(goals, run_state=run_state)

        assert results[0].passed is False

    def test_less_than_or_equal_at_boundary(self):
        """target '<= 5.0' passes when value is exactly 5.0."""
        goals = [_make_goal("cost", "opik.cost", "<= 5.0")]
        run_state = {"total_cost": 5.0}

        results = evaluate_goals(goals, run_state=run_state)

        assert results[0].passed is True

    def test_strict_greater_than(self):
        """target '> 0.5' passes when value is 0.6, fails when 0.5."""
        goals = [_make_goal("threshold", "quality_score.confidence", "> 0.5")]
        qs_pass = _make_quality_score(confidence=0.6)
        qs_fail = _make_quality_score(confidence=0.5)

        assert evaluate_goals(goals, quality_score=qs_pass)[0].passed is True
        assert evaluate_goals(goals, quality_score=qs_fail)[0].passed is False

    def test_strict_less_than(self):
        """target '< 10.0' passes when value is 3.0, fails when 10.0."""
        goals = [_make_goal("budget", "opik.cost", "< 10.0")]

        assert evaluate_goals(goals, run_state={"total_cost": 3.0})[0].passed is True
        assert evaluate_goals(goals, run_state={"total_cost": 10.0})[0].passed is False

    def test_equality(self):
        """target '== 1.0' passes when value is 1.0, fails when 0.9."""
        goals = [_make_goal("perfect", "quality_score.completeness", "== 1.0")]

        qs_pass = _make_quality_score(completeness=1.0)
        qs_fail = _make_quality_score(completeness=0.9)

        assert evaluate_goals(goals, quality_score=qs_pass)[0].passed is True
        assert evaluate_goals(goals, quality_score=qs_fail)[0].passed is False


class TestEvaluateGoalsMultipleGoals:
    """T023: Evaluate multiple goals in a single call."""

    def test_multiple_goals_mixed_results(self):
        """Two goals: one passes, one fails."""
        goals = [
            _make_goal("quality", "quality_score.composite", ">= 0.8"),
            _make_goal("cost", "opik.cost", "<= 2.0"),
        ]
        qs = _make_quality_score(composite=0.9)
        run_state = {"total_cost": 5.0}

        results = evaluate_goals(goals, quality_score=qs, run_state=run_state)

        assert len(results) == 2
        assert results[0].passed is True  # composite 0.9 >= 0.8
        assert results[1].passed is False  # cost 5.0 > 2.0

    def test_empty_goals_list(self):
        """Empty goals list returns empty evaluations."""
        results = evaluate_goals([])

        assert results == []


class TestEvaluateGoalsMetricResolution:
    """T023: Metric resolution for various quality_score dimensions."""

    def test_resolve_confidence(self):
        goals = [_make_goal("conf", "quality_score.confidence", ">= 0.8")]
        qs = _make_quality_score(confidence=0.85)

        results = evaluate_goals(goals, quality_score=qs)
        assert results[0].measured_value == 0.85
        assert results[0].passed is True

    def test_resolve_completeness(self):
        goals = [_make_goal("comp", "quality_score.completeness", ">= 0.9")]
        qs = _make_quality_score(completeness=0.95)

        results = evaluate_goals(goals, quality_score=qs)
        assert results[0].measured_value == 0.95
        assert results[0].passed is True

    def test_resolve_opik_cost_default_zero(self):
        """opik.cost with empty run_state defaults to 0.0."""
        goals = [_make_goal("cost", "opik.cost", "<= 5.0")]

        results = evaluate_goals(goals, run_state={})
        assert results[0].measured_value == 0.0
        assert results[0].passed is True

    def test_resolve_opik_cost_none_run_state(self):
        """opik.cost with None run_state yields None measured_value."""
        goals = [_make_goal("cost", "opik.cost", "<= 5.0")]

        results = evaluate_goals(goals, run_state=None)
        assert results[0].measured_value is None
        assert results[0].passed is False

    def test_unknown_metric_ref_yields_none(self):
        """Unknown metric_ref results in measured_value=None, passed=False."""
        goals = [_make_goal("mystery", "unknown.metric", ">= 0.5")]

        results = evaluate_goals(goals)
        assert results[0].measured_value is None
        assert results[0].passed is False


# ---------------------------------------------------------------------------
# _parse_target
# ---------------------------------------------------------------------------


class TestParseTarget:
    """T023: Target expression parsing."""

    def test_invalid_target_raises(self):
        with pytest.raises(ValueError, match="Invalid target expression"):
            _parse_target("approximately 0.8")

    def test_empty_target_raises(self):
        with pytest.raises(ValueError, match="Invalid target expression"):
            _parse_target("")

    def test_missing_operator_raises(self):
        with pytest.raises(ValueError, match="Invalid target expression"):
            _parse_target("0.8")


# ---------------------------------------------------------------------------
# fetch_webhook_metric
# ---------------------------------------------------------------------------


class TestFetchWebhookMetric:
    """T024: External metric fetching via webhook."""

    def test_successful_fetch(self):
        """Successful HTTP GET returns the value from JSON response."""
        with respx.mock:
            respx.get("http://example.com/metric").mock(
                return_value=httpx.Response(200, json={"value": 0.95})
            )
            result = fetch_webhook_metric("http://example.com/metric")

        assert result == 0.95

    def test_fetch_integer_value(self):
        """Integer value is converted to float."""
        with respx.mock:
            respx.get("http://example.com/metric").mock(
                return_value=httpx.Response(200, json={"value": 42})
            )
            result = fetch_webhook_metric("http://example.com/metric")

        assert result == 42.0
        assert isinstance(result, float)

    def test_fetch_timeout_returns_none(self):
        """Timeout returns None."""
        with respx.mock:
            respx.get("http://example.com/metric").mock(
                side_effect=httpx.TimeoutException("timed out")
            )
            result = fetch_webhook_metric("http://example.com/metric", timeout=1.0)

        assert result is None

    def test_fetch_http_error_returns_none(self):
        """HTTP 500 returns None."""
        with respx.mock:
            respx.get("http://example.com/metric").mock(
                return_value=httpx.Response(500, json={"error": "server error"})
            )
            result = fetch_webhook_metric("http://example.com/metric")

        assert result is None

    def test_fetch_invalid_json_returns_none(self):
        """Non-JSON response returns None."""
        with respx.mock:
            respx.get("http://example.com/metric").mock(
                return_value=httpx.Response(200, text="not json")
            )
            result = fetch_webhook_metric("http://example.com/metric")

        assert result is None

    def test_fetch_missing_value_key_returns_none(self):
        """JSON without 'value' key returns None."""
        with respx.mock:
            respx.get("http://example.com/metric").mock(
                return_value=httpx.Response(200, json={"metric": 0.5})
            )
            result = fetch_webhook_metric("http://example.com/metric")

        assert result is None

    def test_fetch_connection_error_returns_none(self):
        """Connection error returns None."""
        with respx.mock:
            respx.get("http://example.com/metric").mock(
                side_effect=httpx.ConnectError("connection refused")
            )
            result = fetch_webhook_metric("http://example.com/metric")

        assert result is None


# ---------------------------------------------------------------------------
# compute_trend
# ---------------------------------------------------------------------------


class TestComputeTrend:
    """T023: Goal trend computation."""

    def test_fewer_than_two_evaluations_is_stable(self):
        """Single evaluation -> STABLE."""
        evals = [_make_evaluation(measured_value=0.9)]
        assert compute_trend(evals) == GoalTrend.STABLE

    def test_empty_evaluations_is_stable(self):
        """No evaluations -> STABLE."""
        assert compute_trend([]) == GoalTrend.STABLE

    def test_improving_trend(self):
        """Scores increasing by >5% -> IMPROVING."""
        evals = [
            _make_evaluation(measured_value=0.5),
            _make_evaluation(measured_value=0.55),
            _make_evaluation(measured_value=0.7),
            _make_evaluation(measured_value=0.85),
        ]
        assert compute_trend(evals) == GoalTrend.IMPROVING

    def test_declining_trend(self):
        """Scores decreasing by >5% -> DECLINING."""
        evals = [
            _make_evaluation(measured_value=0.9),
            _make_evaluation(measured_value=0.85),
            _make_evaluation(measured_value=0.6),
            _make_evaluation(measured_value=0.5),
        ]
        assert compute_trend(evals) == GoalTrend.DECLINING

    def test_stable_trend(self):
        """Scores varying within 5% -> STABLE."""
        evals = [
            _make_evaluation(measured_value=0.80),
            _make_evaluation(measured_value=0.81),
            _make_evaluation(measured_value=0.79),
            _make_evaluation(measured_value=0.80),
        ]
        assert compute_trend(evals) == GoalTrend.STABLE

    def test_trend_respects_window_size(self):
        """Only last N evaluations within window are considered."""
        # Old evals are very low, recent evals are high
        evals = [
            _make_evaluation(measured_value=0.1),
            _make_evaluation(measured_value=0.1),
            _make_evaluation(measured_value=0.1),
            # Within window=3:
            _make_evaluation(measured_value=0.5),
            _make_evaluation(measured_value=0.7),
            _make_evaluation(measured_value=0.9),
        ]
        # Window=3: [0.5, 0.7, 0.9] -> first_half=[0.5], last_half=[0.7, 0.9]
        # first_avg=0.5, last_avg=0.8, change=60% -> improving
        assert compute_trend(evals, window=3) == GoalTrend.IMPROVING

    def test_trend_skips_none_measured_values(self):
        """Evaluations with measured_value=None are filtered out."""
        evals = [
            _make_evaluation(measured_value=0.5),
            _make_evaluation(measured_value=None),
            _make_evaluation(measured_value=0.9),
        ]
        # Only [0.5, 0.9] valid -> first=[0.5], last=[0.9] -> improving
        assert compute_trend(evals) == GoalTrend.IMPROVING

    def test_trend_all_none_is_stable(self):
        """All evaluations with None measured_value -> STABLE."""
        evals = [
            _make_evaluation(measured_value=None),
            _make_evaluation(measured_value=None),
        ]
        assert compute_trend(evals) == GoalTrend.STABLE


# ---------------------------------------------------------------------------
# Integration: quality scoring + goal evaluation
# ---------------------------------------------------------------------------


class TestGoalEvaluationIntegration:
    """Integration test: compute quality score, then evaluate goals."""

    def test_quality_score_feeds_goal_evaluation(self, monkeypatch):
        """After compute_quality_score, goals evaluate correctly against real scores."""
        monkeypatch.delenv("CLAWPIPE_PRIOR_FAILURES", raising=False)

        stages = [
            {"name": "stage-1", "status": "completed", "duration_s": 2.0, "attempt": 1, "failure_class": None},
            {"name": "stage-2", "status": "completed", "duration_s": 3.0, "attempt": 1, "failure_class": None},
        ]
        qs = compute_quality_score("run-integration", stages)

        # All stages completed, no retries -> high scores
        goals = [
            _make_goal("quality", "quality_score.composite", ">= 0.8"),
            _make_goal("completion", "quality_score.completeness", "== 1.0"),
            _make_goal("confidence", "quality_score.confidence", ">= 0.9"),
        ]
        results = evaluate_goals(goals, quality_score=qs)

        # Composite should be high for a perfect run
        assert results[0].passed is True
        # Completeness should be 1.0 for all-completed
        assert results[1].passed is True
        # Confidence should be 1.0 with no failures
        assert results[2].passed is True

    def test_failed_stages_affect_goal_evaluation(self, monkeypatch):
        """Quality score with failures causes goal to fail."""
        monkeypatch.delenv("CLAWPIPE_PRIOR_FAILURES", raising=False)

        stages = [
            {"name": "stage-1", "status": "completed", "duration_s": 2.0, "attempt": 1, "failure_class": None},
            {"name": "stage-2", "status": "failed", "duration_s": 1.0, "attempt": 3, "failure_class": "engineering"},
        ]
        qs = compute_quality_score("run-failure", stages)

        goals = [
            _make_goal("quality", "quality_score.composite", ">= 0.95"),
            _make_goal("completion", "quality_score.completeness", "== 1.0"),
        ]
        results = evaluate_goals(goals, quality_score=qs)

        # Composite will be lower due to failures and retries
        assert results[0].passed is False
        # Completeness = 1/2 = 0.5, not 1.0
        assert results[1].passed is False
