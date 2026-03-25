"""Tests for clawpipe.quality — 5-dimension quality scoring and baseline tracking."""

import json

import pytest
import yaml

from clawpipe.models import QualityBaseline, QualityConfig, QualityScore
from clawpipe.quality import (
    check_regression,
    compute_quality_score,
    load_baseline,
    update_baseline,
)


@pytest.fixture(autouse=True)
def clean_quality_env(monkeypatch):
    """Clear quality-related env vars before each test."""
    monkeypatch.delenv("CLAWPIPE_PRIOR_FAILURES", raising=False)
    monkeypatch.delenv("CLAWPIPE_MEM0_CONTEXT", raising=False)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_stage(
    name: str,
    status: str = "completed",
    duration_s: float = 5.0,
    attempt: int = 1,
    failure_class: str | None = None,
) -> dict:
    return {
        "name": name,
        "status": status,
        "duration_s": duration_s,
        "attempt": attempt,
        "failure_class": failure_class,
    }


def _make_score(
    pipeline_id: str = "run-001",
    composite: float = 0.9,
    confidence: float = 0.9,
    cost: float = 0.9,
    completeness: float = 0.9,
    feedback: float = 0.9,
    speed: float = 0.9,
) -> QualityScore:
    return QualityScore(
        pipeline_id=pipeline_id,
        confidence=confidence,
        cost=cost,
        completeness=completeness,
        feedback=feedback,
        speed=speed,
        composite=composite,
        scored_at="2026-03-24T12:00:00+00:00",
        model_used="clawpipe-quality-v1",
    )


# ---------------------------------------------------------------------------
# compute_quality_score
# ---------------------------------------------------------------------------


class TestComputeQualityScorePerfectRun:
    """T033: All stages succeed, 0 retries -> high scores."""

    def test_all_dimensions_high(self):
        stages = [
            _make_stage("stage-1", duration_s=2.0),
            _make_stage("stage-2", duration_s=3.0),
            _make_stage("stage-3", duration_s=1.0),
        ]
        score = compute_quality_score("run-perfect", stages)

        assert score.pipeline_id == "run-perfect"
        assert score.confidence == 1.0
        assert score.cost == 1.0
        assert score.completeness == 1.0
        # No prior failures -> neutral 0.75
        assert score.feedback == 0.75
        # speed: 1.0 - (6.0 / (3 * 30)) = 1.0 - 0.0667 = 0.9333
        assert score.speed > 0.9
        assert score.composite > 0.85
        assert score.model_used == "clawpipe-quality-v1"

    def test_empty_stages(self):
        score = compute_quality_score("run-empty", [])

        assert score.confidence == 1.0
        assert score.cost == 1.0
        assert score.completeness == 1.0
        assert score.feedback == 0.75
        assert score.speed == 1.0


class TestComputeQualityScoreWithFailures:
    """T034: Some stages fail -> lower confidence/completeness."""

    def test_one_failure(self):
        stages = [
            _make_stage("stage-1"),
            _make_stage("stage-2", status="failed", failure_class="engineering"),
            _make_stage("stage-3"),
        ]
        score = compute_quality_score("run-fail-1", stages)

        # confidence: 1.0 - 0.15 = 0.85
        assert score.confidence == 0.85
        # completeness: 2/3 = 0.6667
        assert abs(score.completeness - 2.0 / 3.0) < 0.001

    def test_failures_with_retries(self):
        stages = [
            _make_stage("stage-1", attempt=3),  # 2 retries
            _make_stage("stage-2", status="failed", attempt=2, failure_class="external"),
        ]
        score = compute_quality_score("run-fail-retry", stages)

        # confidence: 1.0 - 0.15 (failure) - 2*0.05 (stage-1 retries) - 1*0.05 (stage-2 retry) = 0.70
        assert score.confidence == 0.7
        # cost: 1.0 - (3 * 0.1) = 0.7
        assert score.cost == 0.7
        # completeness: 1/2 = 0.5
        assert score.completeness == 0.5


class TestComputeQualityScoreCustomWeights:
    """T035: Custom QualityConfig weights."""

    def test_custom_weights_applied(self):
        config = QualityConfig(
            weights={
                "confidence": 0.50,
                "cost": 0.10,
                "completeness": 0.20,
                "feedback": 0.10,
                "speed": 0.10,
            }
        )
        stages = [
            _make_stage("stage-1"),
            _make_stage("stage-2"),
        ]
        score = compute_quality_score("run-custom", stages, config=config)

        # All dimensions should be high for a perfect run
        assert score.confidence == 1.0
        assert score.cost == 1.0
        assert score.completeness == 1.0

        # With 50% weight on confidence (1.0), composite should be high
        assert score.composite > 0.9


class TestComputeQualityScoreCompositeCalculation:
    """T036: Verify weighted average is correct."""

    def test_composite_matches_weighted_average(self):
        stages = [
            _make_stage("stage-1", status="failed", failure_class="engineering", attempt=2),
            _make_stage("stage-2", duration_s=20.0),
        ]
        score = compute_quality_score("run-composite", stages)

        # Manually compute expected values
        # confidence: 1.0 - 0.15 (failure) - 0.05 (retry) = 0.80
        # cost: 1.0 - (1 * 0.1) = 0.9
        # completeness: 1/2 = 0.5
        # feedback: 0.75 (no prior)
        # speed: 1.0 - (25.0 / (2 * 30)) = 1.0 - 0.4167 = 0.5833
        weights = _default_weights()
        expected = (
            0.80 * weights["confidence"]
            + 0.9 * weights["cost"]
            + 0.5 * weights["completeness"]
            + 0.75 * weights["feedback"]
            + score.speed * weights["speed"]  # use actual speed for precision
        )

        assert abs(score.composite - round(expected, 4)) < 0.001

    def test_feedback_with_prior_failures_avoided(self, monkeypatch):
        """Prior failures exist but none recurred -> feedback = 1.0."""
        prior = [{"error_signature": "timeout_error", "failure_class": "external"}]
        monkeypatch.setenv("CLAWPIPE_PRIOR_FAILURES", json.dumps(prior))

        stages = [
            _make_stage("stage-1"),
            _make_stage("stage-2"),
        ]
        score = compute_quality_score("run-fb-ok", stages)
        assert score.feedback == 1.0

    def test_feedback_with_prior_failures_recurred(self, monkeypatch):
        """Prior failures exist and some recurred -> feedback = 0.5."""
        prior = [{"error_signature": "external", "failure_class": "external"}]
        monkeypatch.setenv("CLAWPIPE_PRIOR_FAILURES", json.dumps(prior))

        stages = [
            _make_stage("stage-1"),
            _make_stage("stage-2", status="failed", failure_class="external"),
        ]
        score = compute_quality_score("run-fb-bad", stages)
        assert score.feedback == 0.5


# ---------------------------------------------------------------------------
# load_baseline
# ---------------------------------------------------------------------------


class TestLoadBaseline:
    """T037: Baseline loading from disk."""

    def test_not_found_returns_none(self, tmp_path):
        result = load_baseline(tmp_path, "nonexistent-pipeline")
        assert result is None

    def test_loads_existing_baseline(self, tmp_path):
        baselines_dir = tmp_path / "baselines"
        baselines_dir.mkdir()

        baseline_data = {
            "pipeline_name": "test-pipe",
            "window_size": 5,
            "scores": [],
            "composite_average": 0.85,
            "dimension_averages": {"confidence": 0.9, "cost": 0.8},
            "last_updated": "2026-03-24T12:00:00+00:00",
            "regression_active": False,
        }
        (baselines_dir / "test-pipe.yaml").write_text(yaml.dump(baseline_data))

        result = load_baseline(tmp_path, "test-pipe")
        assert result is not None
        assert result.pipeline_name == "test-pipe"
        assert result.composite_average == 0.85


# ---------------------------------------------------------------------------
# update_baseline
# ---------------------------------------------------------------------------


class TestUpdateBaselineCreatesNew:
    """T038: Creates baseline file when none exists."""

    def test_creates_new_baseline(self, tmp_path):
        score = _make_score(composite=0.9)
        baseline = update_baseline(tmp_path, "new-pipeline", score)

        assert baseline.pipeline_name == "new-pipeline"
        assert len(baseline.scores) == 1
        assert baseline.composite_average == 0.9
        assert baseline.dimension_averages["confidence"] == 0.9

        # File should exist on disk
        assert (tmp_path / "baselines" / "new-pipeline.yaml").exists()


class TestUpdateBaselineWindowSize:
    """T039: Keeps only last N scores."""

    def test_window_size_respected(self, tmp_path):
        window = 3
        # Add more scores than window
        for i in range(5):
            score = _make_score(
                pipeline_id=f"run-{i:03d}",
                composite=0.7 + i * 0.05,
                confidence=0.7 + i * 0.05,
                cost=0.7 + i * 0.05,
                completeness=0.7 + i * 0.05,
                feedback=0.7 + i * 0.05,
                speed=0.7 + i * 0.05,
            )
            baseline = update_baseline(tmp_path, "windowed", score, window_size=window)

        # Only last 3 scores retained
        assert len(baseline.scores) == window
        assert baseline.scores[0].pipeline_id == "run-002"
        assert baseline.scores[1].pipeline_id == "run-003"
        assert baseline.scores[2].pipeline_id == "run-004"

        # Average should reflect last 3: 0.80, 0.85, 0.90
        expected_avg = round((0.80 + 0.85 + 0.90) / 3, 4)
        assert abs(baseline.composite_average - expected_avg) < 0.001

    def test_persisted_baseline_reloadable(self, tmp_path):
        score = _make_score(composite=0.88)
        update_baseline(tmp_path, "reload-test", score)

        reloaded = load_baseline(tmp_path, "reload-test")
        assert reloaded is not None
        assert len(reloaded.scores) == 1
        assert reloaded.composite_average == 0.88


# ---------------------------------------------------------------------------
# check_regression
# ---------------------------------------------------------------------------


class TestCheckRegressionNoRegression:
    """T040a: Score within threshold -> False."""

    def test_no_regression(self):
        baseline = QualityBaseline(
            pipeline_name="test",
            scores=[_make_score(composite=0.85), _make_score(composite=0.90)],
            composite_average=0.875,
        )
        current = _make_score(composite=0.80)

        # Drop = (0.875 - 0.80) / 0.875 = 0.0857 < 0.2
        assert check_regression(baseline, current) is False

    def test_just_under_threshold(self):
        baseline = QualityBaseline(
            pipeline_name="test",
            scores=[_make_score(composite=1.0), _make_score(composite=1.0)],
            composite_average=1.0,
        )
        # Drop = (1.0 - 0.81) / 1.0 = 0.19 < 0.2 -> no regression
        current = _make_score(composite=0.81)
        assert check_regression(baseline, current) is False


class TestCheckRegressionDetected:
    """T040b: Score >20% below baseline -> True."""

    def test_regression_detected(self):
        baseline = QualityBaseline(
            pipeline_name="test",
            scores=[_make_score(composite=0.90), _make_score(composite=0.90)],
            composite_average=0.90,
        )
        # Drop = (0.90 - 0.50) / 0.90 = 0.444 > 0.2
        current = _make_score(composite=0.50)

        assert check_regression(baseline, current) is True
        assert baseline.regression_active is True

    def test_custom_threshold(self):
        baseline = QualityBaseline(
            pipeline_name="test",
            scores=[_make_score(composite=0.80), _make_score(composite=0.80)],
            composite_average=0.80,
        )
        # Drop = (0.80 - 0.70) / 0.80 = 0.125
        current = _make_score(composite=0.70)

        # threshold=0.10 -> 0.125 > 0.10 -> True
        assert check_regression(baseline, current, threshold=0.10) is True


class TestCheckRegressionInsufficientData:
    """T040c: Fewer than 2 baseline scores -> False."""

    def test_zero_scores(self):
        baseline = QualityBaseline(pipeline_name="test", scores=[])
        current = _make_score(composite=0.10)
        assert check_regression(baseline, current) is False

    def test_one_score(self):
        baseline = QualityBaseline(
            pipeline_name="test",
            scores=[_make_score(composite=0.90)],
            composite_average=0.90,
        )
        current = _make_score(composite=0.10)
        assert check_regression(baseline, current) is False


# ---------------------------------------------------------------------------
# Utilities
# ---------------------------------------------------------------------------


def _default_weights() -> dict[str, float]:
    return {
        "confidence": 0.25,
        "cost": 0.15,
        "completeness": 0.25,
        "feedback": 0.20,
        "speed": 0.15,
    }
