"""Tests for T007/T008 — Rubric loading, validation, and evaluation.

Covers: YAML loading, weight validation, file errors, criterion-level
evaluation, composite scoring, and edge cases.
"""

import pytest
import yaml

from clawpipe.models import Rubric, RubricResult, RubricVerdict
from clawpipe.rubric import evaluate_rubric, load_rubric

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def sample_rubric_path(fixtures_dir):
    """Path to the sample rubric YAML fixture."""
    return fixtures_dir / "rubrics" / "sample.yaml"


@pytest.fixture
def sample_rubric(sample_rubric_path):
    """A loaded Rubric model from the sample fixture."""
    return load_rubric(sample_rubric_path)


@pytest.fixture
def all_passing_scores():
    """Scores that pass every criterion in the sample rubric."""
    return {
        "completeness": 0.8,  # threshold 0.6
        "accuracy": 0.9,      # threshold 0.7
        "tone": 0.7,          # threshold 0.5
    }


@pytest.fixture
def one_failing_scores():
    """Scores where accuracy fails its threshold."""
    return {
        "completeness": 0.8,  # threshold 0.6 → pass
        "accuracy": 0.5,      # threshold 0.7 → FAIL
        "tone": 0.7,          # threshold 0.5 → pass
    }


# ---------------------------------------------------------------------------
# T008-1: Load valid rubric from YAML file
# ---------------------------------------------------------------------------


def test_load_rubric_valid(sample_rubric_path):
    """load_rubric returns a valid Rubric model from a well-formed YAML file."""
    rubric = load_rubric(sample_rubric_path)
    assert isinstance(rubric, Rubric)
    assert rubric.name == "sample-rubric"
    assert rubric.version == "1.0"
    assert rubric.description == "Sample rubric for testing reflection loops"
    assert len(rubric.criteria) == 3
    assert rubric.criteria[0].name == "completeness"
    assert rubric.criteria[0].weight == 0.4
    assert rubric.criteria[0].threshold == 0.6
    assert rubric.criteria[1].name == "accuracy"
    assert rubric.criteria[2].name == "tone"


def test_load_rubric_returns_correct_criterion_details(sample_rubric_path):
    """Each criterion in the loaded rubric has the expected fields."""
    rubric = load_rubric(sample_rubric_path)
    accuracy = rubric.criteria[1]
    assert accuracy.name == "accuracy"
    assert accuracy.description == "Content is factually correct"
    assert accuracy.weight == 0.35
    assert accuracy.threshold == 0.7


# ---------------------------------------------------------------------------
# T008-2: Load rubric with invalid weights (don't sum to 1.0) → ValueError
# ---------------------------------------------------------------------------


def test_load_rubric_invalid_weights(tmp_path):
    """load_rubric raises ValueError when criteria weights do not sum to 1.0."""
    bad_rubric = {
        "name": "bad-weights",
        "criteria": [
            {"name": "a", "description": "test a", "weight": 0.5, "threshold": 0.5},
            {"name": "b", "description": "test b", "weight": 0.3, "threshold": 0.5},
            # sum = 0.8, not 1.0
        ],
    }
    rubric_path = tmp_path / "bad-weights.yaml"
    rubric_path.write_text(yaml.dump(bad_rubric))
    with pytest.raises(ValueError, match="weights must sum to 1.0"):
        load_rubric(rubric_path)


def test_load_rubric_invalid_weights_over_one(tmp_path):
    """load_rubric raises ValueError when criteria weights sum to more than 1.0."""
    bad_rubric = {
        "name": "over-weights",
        "criteria": [
            {"name": "a", "description": "test a", "weight": 0.6, "threshold": 0.5},
            {"name": "b", "description": "test b", "weight": 0.6, "threshold": 0.5},
            # sum = 1.2
        ],
    }
    rubric_path = tmp_path / "over-weights.yaml"
    rubric_path.write_text(yaml.dump(bad_rubric))
    with pytest.raises(ValueError, match="weights must sum to 1.0"):
        load_rubric(rubric_path)


# ---------------------------------------------------------------------------
# T008-3: Load non-existent file → FileNotFoundError
# ---------------------------------------------------------------------------


def test_load_rubric_file_not_found(tmp_path):
    """load_rubric raises FileNotFoundError for a non-existent path."""
    with pytest.raises(FileNotFoundError, match="Rubric file not found"):
        load_rubric(tmp_path / "nonexistent-rubric.yaml")


# ---------------------------------------------------------------------------
# T008-4: Evaluate rubric — all criteria pass → PASS verdict
# ---------------------------------------------------------------------------


def test_evaluate_rubric_all_pass(sample_rubric, all_passing_scores):
    """evaluate_rubric returns PASS verdict when all criteria meet thresholds."""
    result = evaluate_rubric(sample_rubric, all_passing_scores)
    assert isinstance(result, RubricResult)
    assert result.passed is True
    assert result.verdict == RubricVerdict.PASS
    assert len(result.criterion_results) == 3
    assert all(cr.passed for cr in result.criterion_results)


def test_evaluate_rubric_all_pass_criterion_details(sample_rubric, all_passing_scores):
    """Each criterion result has correct score, threshold, and weighted_score."""
    result = evaluate_rubric(sample_rubric, all_passing_scores)
    completeness = result.criterion_results[0]
    assert completeness.name == "completeness"
    assert completeness.score == 0.8
    assert completeness.threshold == 0.6
    assert completeness.weight == 0.4
    assert completeness.weighted_score == pytest.approx(0.32, abs=1e-6)
    assert completeness.passed is True


# ---------------------------------------------------------------------------
# T008-5: Evaluate rubric — one criterion fails → FAIL verdict
# ---------------------------------------------------------------------------


def test_evaluate_rubric_one_fails(sample_rubric, one_failing_scores):
    """evaluate_rubric returns FAIL verdict when any criterion is below threshold."""
    result = evaluate_rubric(sample_rubric, one_failing_scores)
    assert result.passed is False
    assert result.verdict == RubricVerdict.FAIL

    # Accuracy should be the failing criterion
    accuracy_result = next(cr for cr in result.criterion_results if cr.name == "accuracy")
    assert accuracy_result.passed is False
    assert accuracy_result.score == 0.5
    assert accuracy_result.threshold == 0.7

    # The others should pass
    others = [cr for cr in result.criterion_results if cr.name != "accuracy"]
    assert all(cr.passed for cr in others)


# ---------------------------------------------------------------------------
# T008-6: Evaluate rubric — missing score for criterion → error
# ---------------------------------------------------------------------------


def test_evaluate_rubric_missing_score(sample_rubric):
    """evaluate_rubric raises ValueError when a criterion has no matching score."""
    incomplete_scores = {
        "completeness": 0.8,
        "tone": 0.7,
        # "accuracy" is missing
    }
    with pytest.raises(ValueError, match="Missing scores for criteria.*accuracy"):
        evaluate_rubric(sample_rubric, incomplete_scores)


def test_evaluate_rubric_all_scores_missing(sample_rubric):
    """evaluate_rubric raises ValueError when no scores are provided."""
    with pytest.raises(ValueError, match="Missing scores for criteria"):
        evaluate_rubric(sample_rubric, {})


# ---------------------------------------------------------------------------
# T008-7: Evaluate rubric — composite score correctly computed
# ---------------------------------------------------------------------------


def test_evaluate_rubric_composite_score_all_pass(sample_rubric, all_passing_scores):
    """Composite score is the weighted sum of all criterion scores."""
    result = evaluate_rubric(sample_rubric, all_passing_scores)
    # completeness: 0.8 * 0.4 = 0.32
    # accuracy:     0.9 * 0.35 = 0.315
    # tone:         0.7 * 0.25 = 0.175
    # total = 0.81
    expected = (0.8 * 0.4) + (0.9 * 0.35) + (0.7 * 0.25)
    assert result.composite_score == pytest.approx(expected, abs=1e-6)


def test_evaluate_rubric_composite_score_with_failure(sample_rubric, one_failing_scores):
    """Composite score is computed even when some criteria fail."""
    result = evaluate_rubric(sample_rubric, one_failing_scores)
    # completeness: 0.8 * 0.4 = 0.32
    # accuracy:     0.5 * 0.35 = 0.175
    # tone:         0.7 * 0.25 = 0.175
    # total = 0.67
    expected = (0.8 * 0.4) + (0.5 * 0.35) + (0.7 * 0.25)
    assert result.composite_score == pytest.approx(expected, abs=1e-6)


def test_evaluate_rubric_composite_score_perfect(sample_rubric):
    """Composite score is 1.0 when all scores are 1.0."""
    perfect_scores = {"completeness": 1.0, "accuracy": 1.0, "tone": 1.0}
    result = evaluate_rubric(sample_rubric, perfect_scores)
    assert result.composite_score == pytest.approx(1.0, abs=1e-6)
    assert result.passed is True


def test_evaluate_rubric_composite_score_minimum(sample_rubric):
    """Composite score is 0.0 when all scores are 0.0."""
    zero_scores = {"completeness": 0.0, "accuracy": 0.0, "tone": 0.0}
    result = evaluate_rubric(sample_rubric, zero_scores)
    assert result.composite_score == pytest.approx(0.0, abs=1e-6)
    assert result.passed is False


# ---------------------------------------------------------------------------
# T008-8: Evaluate with empty criteria → error
# ---------------------------------------------------------------------------


def test_evaluate_rubric_empty_criteria():
    """evaluate_rubric raises ValueError when the rubric has no criteria."""
    # Build a Rubric with empty criteria by bypassing the weights validator
    # (empty criteria trivially sums to 0.0, but 0.0 != 1.0 so we need to
    # use model_construct to skip validation for this edge case test)
    rubric = Rubric.model_construct(
        name="empty-rubric",
        version=None,
        description=None,
        criteria=[],
    )
    with pytest.raises(ValueError, match="no criteria"):
        evaluate_rubric(rubric, {})


# ---------------------------------------------------------------------------
# Additional edge cases: YAML parse errors and malformed files
# ---------------------------------------------------------------------------


def test_load_rubric_invalid_yaml(tmp_path):
    """load_rubric raises ValueError for malformed YAML content."""
    bad_yaml_path = tmp_path / "bad.yaml"
    bad_yaml_path.write_text(":\n  - :\n  invalid: [unclosed")
    with pytest.raises(ValueError, match="Invalid YAML"):
        load_rubric(bad_yaml_path)


def test_load_rubric_empty_file(tmp_path):
    """load_rubric raises ValueError for an empty file."""
    empty_path = tmp_path / "empty.yaml"
    empty_path.write_text("")
    with pytest.raises(ValueError, match="Empty rubric file"):
        load_rubric(empty_path)


def test_load_rubric_non_mapping(tmp_path):
    """load_rubric raises ValueError when YAML content is not a mapping."""
    list_path = tmp_path / "list.yaml"
    list_path.write_text("- item1\n- item2\n")
    with pytest.raises(ValueError, match="expected mapping"):
        load_rubric(list_path)


def test_load_rubric_missing_required_fields(tmp_path):
    """load_rubric raises ValueError when required fields are missing."""
    incomplete = {"name": "no-criteria"}
    rubric_path = tmp_path / "incomplete.yaml"
    rubric_path.write_text(yaml.dump(incomplete))
    with pytest.raises(ValueError, match="validation failed"):
        load_rubric(rubric_path)


def test_evaluate_rubric_extra_scores_ignored(sample_rubric, all_passing_scores):
    """Extra scores not referenced by the rubric are silently ignored."""
    scores_with_extra = {**all_passing_scores, "unused_criterion": 0.99}
    result = evaluate_rubric(sample_rubric, scores_with_extra)
    assert result.passed is True
    assert len(result.criterion_results) == 3


def test_evaluate_rubric_boundary_scores(sample_rubric):
    """Scores exactly at the threshold pass the criterion."""
    boundary_scores = {
        "completeness": 0.6,  # exactly at threshold 0.6
        "accuracy": 0.7,      # exactly at threshold 0.7
        "tone": 0.5,          # exactly at threshold 0.5
    }
    result = evaluate_rubric(sample_rubric, boundary_scores)
    assert result.passed is True
    assert result.verdict == RubricVerdict.PASS
    assert all(cr.passed for cr in result.criterion_results)


def test_evaluate_rubric_just_below_threshold(sample_rubric):
    """A score just below the threshold fails that criterion."""
    just_below = {
        "completeness": 0.59,  # threshold 0.6 → fail
        "accuracy": 0.9,
        "tone": 0.7,
    }
    result = evaluate_rubric(sample_rubric, just_below)
    assert result.passed is False
    assert result.verdict == RubricVerdict.FAIL
    completeness = next(cr for cr in result.criterion_results if cr.name == "completeness")
    assert completeness.passed is False


def test_load_rubric_weights_near_tolerance(tmp_path):
    """Weights summing to 0.995 (within 0.01 tolerance) are accepted."""
    near_rubric = {
        "name": "near-tolerance",
        "criteria": [
            {"name": "a", "description": "test", "weight": 0.50, "threshold": 0.5},
            {"name": "b", "description": "test", "weight": 0.495, "threshold": 0.5},
        ],
    }
    rubric_path = tmp_path / "near.yaml"
    rubric_path.write_text(yaml.dump(near_rubric))
    rubric = load_rubric(rubric_path)
    assert rubric.name == "near-tolerance"
    assert len(rubric.criteria) == 2


def test_rubric_result_rubric_name(sample_rubric, all_passing_scores):
    """RubricResult includes the rubric name."""
    result = evaluate_rubric(sample_rubric, all_passing_scores)
    assert result.rubric_name == "sample-rubric"
