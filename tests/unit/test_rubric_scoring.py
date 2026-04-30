import pytest
from clawpipe.contracts import score_rubric
from clawpipe.models import RubricDimension, RubricScore


class TestScoreRubric:
    def test_all_dimensions_present(self):
        rubric = {
            "brand_voice": RubricDimension(weight=0.4, description="voice"),
            "clarity": RubricDimension(weight=0.3, description="clarity"),
            "humanizer": RubricDimension(weight=0.3, description="human"),
        }
        result = score_rubric(
            {"brand_voice": 90, "clarity": 80, "humanizer": 85},
            rubric,
            pass_score=85,
        )
        # 0.4*90 + 0.3*80 + 0.3*85 = 36 + 24 + 25.5 = 85.5
        assert result.composite == 85.5
        assert result.passed is True

    def test_below_threshold(self):
        rubric = {
            "brand_voice": RubricDimension(weight=0.4, description="voice"),
            "clarity": RubricDimension(weight=0.3, description="clarity"),
            "humanizer": RubricDimension(weight=0.3, description="human"),
        }
        result = score_rubric(
            {"brand_voice": 70, "clarity": 80, "humanizer": 85},
            rubric,
            pass_score=85,
        )
        # 0.4*70 + 0.3*80 + 0.3*85 = 28 + 24 + 25.5 = 77.5
        assert result.composite == 77.5
        assert result.passed is False

    def test_missing_dimension_scores_zero(self):
        rubric = {
            "a": RubricDimension(weight=0.5, description="a"),
            "b": RubricDimension(weight=0.5, description="b"),
        }
        result = score_rubric({"a": 100}, rubric)
        # 0.5*100 + 0.5*0 = 50
        assert result.composite == 50.0
        assert result.passed is False

    def test_extra_dimensions_ignored(self):
        rubric = {"a": RubricDimension(weight=1.0, description="a")}
        result = score_rubric({"a": 90, "extra": 100}, rubric)
        assert result.composite == 90.0
        assert result.dimension_scores == {"a": 90.0}

    def test_perfect_score(self):
        rubric = {"a": RubricDimension(weight=1.0, description="a")}
        result = score_rubric({"a": 100}, rubric, pass_score=100)
        assert result.passed is True

    def test_zero_scores(self):
        rubric = {"a": RubricDimension(weight=1.0, description="a")}
        result = score_rubric({"a": 0}, rubric)
        assert result.composite == 0.0
        assert result.passed is False

    def test_default_pass_score(self):
        rubric = {"a": RubricDimension(weight=1.0, description="a")}
        result = score_rubric({"a": 80}, rubric)
        assert result.pass_score == 80.0
        assert result.passed is True

    def test_exact_threshold(self):
        rubric = {"a": RubricDimension(weight=1.0, description="a")}
        result = score_rubric({"a": 85}, rubric, pass_score=85)
        assert result.passed is True  # >= threshold

    def test_returns_rubric_score_instance(self):
        rubric = {"a": RubricDimension(weight=1.0, description="a")}
        result = score_rubric({"a": 75}, rubric, pass_score=80)
        assert isinstance(result, RubricScore)
        assert result.pass_score == 80.0

    def test_all_dimensions_missing_from_evaluator_output(self):
        rubric = {
            "x": RubricDimension(weight=0.6, description="x"),
            "y": RubricDimension(weight=0.4, description="y"),
        }
        result = score_rubric({}, rubric)
        # 0.6*0 + 0.4*0 = 0
        assert result.composite == 0.0
        assert result.passed is False
        assert result.dimension_scores == {"x": 0.0, "y": 0.0}
