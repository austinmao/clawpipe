import pytest
from pydantic import ValidationError

from clawpipe.models import (
    OutputFormat,
    OutputContractInline,
    RubricDimension,
    RubricScore,
    StageConfig,
    StageType,
)


class TestOutputFormat:
    def test_yaml_value(self):
        assert OutputFormat.YAML == "yaml"

    def test_json_value(self):
        assert OutputFormat.JSON == "json"

    def test_text_value(self):
        assert OutputFormat.TEXT == "text"

    def test_tsx_value(self):
        assert OutputFormat.TSX == "tsx"


class TestRubricDimension:
    def test_valid_weight(self):
        d = RubricDimension(weight=0.5, description="test")
        assert d.weight == 0.5

    def test_weight_zero_accepted(self):
        d = RubricDimension(weight=0.0, description="test")
        assert d.weight == 0.0

    def test_weight_one_accepted(self):
        d = RubricDimension(weight=1.0, description="test")
        assert d.weight == 1.0

    def test_weight_above_one_rejected(self):
        with pytest.raises(ValidationError):
            RubricDimension(weight=1.5, description="test")

    def test_weight_below_zero_rejected(self):
        with pytest.raises(ValidationError):
            RubricDimension(weight=-0.1, description="test")

    def test_frozen(self):
        d = RubricDimension(weight=0.5, description="test")
        with pytest.raises(Exception):
            d.weight = 0.9  # type: ignore[misc]


class TestOutputContractInline:
    def test_defaults(self):
        c = OutputContractInline()
        assert c.required_keys == []
        assert c.rubric == {}
        assert c.pass_score == 80.0

    def test_rubric_weights_must_sum_to_one(self):
        with pytest.raises(ValidationError, match="sum to 1.0"):
            OutputContractInline(
                rubric={
                    "a": RubricDimension(weight=0.3, description="a"),
                    "b": RubricDimension(weight=0.3, description="b"),
                }
            )

    def test_rubric_valid_weights(self):
        c = OutputContractInline(
            rubric={
                "a": RubricDimension(weight=0.6, description="a"),
                "b": RubricDimension(weight=0.4, description="b"),
            }
        )
        assert len(c.rubric) == 2

    def test_rubric_weight_sum_within_tolerance(self):
        c = OutputContractInline(
            rubric={
                "a": RubricDimension(weight=0.333, description="a"),
                "b": RubricDimension(weight=0.333, description="b"),
                "c": RubricDimension(weight=0.334, description="c"),
            }
        )
        assert len(c.rubric) == 3

    def test_empty_rubric_skips_weight_check(self):
        c = OutputContractInline(rubric={})
        assert c.rubric == {}

    def test_required_keys_stored(self):
        c = OutputContractInline(required_keys=["summary", "score"])
        assert c.required_keys == ["summary", "score"]

    def test_custom_pass_score(self):
        c = OutputContractInline(pass_score=90.0)
        assert c.pass_score == 90.0

    def test_frozen(self):
        c = OutputContractInline()
        with pytest.raises(Exception):
            c.pass_score = 50.0  # type: ignore[misc]


class TestRubricScore:
    def test_defaults(self):
        s = RubricScore()
        assert s.dimension_scores == {}
        assert s.composite == 0.0
        assert s.passed is False
        assert s.pass_score == 80.0

    def test_stores_dimension_scores(self):
        s = RubricScore(dimension_scores={"clarity": 0.9, "depth": 0.7}, composite=80.0, passed=True)
        assert s.dimension_scores["clarity"] == 0.9
        assert s.passed is True


class TestStageConfigOutputFormat:
    def test_output_format_default_is_none(self):
        s = StageConfig(name="my-stage")
        assert s.output_format is None

    def test_output_format_accepts_yaml(self):
        s = StageConfig(name="my-stage", output_format=OutputFormat.YAML)
        assert s.output_format == OutputFormat.YAML

    def test_output_format_accepts_string_coercion(self):
        s = StageConfig(name="my-stage", output_format="tsx")  # type: ignore[arg-type]
        assert s.output_format == OutputFormat.TSX
