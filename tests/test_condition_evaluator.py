"""Tests for the condition evaluator in runner.py (v0.9.0).

Tests cover:
- v0.1.0: boolean approval check ($stage.approved)
- v0.3.0: multi-option approval check ($stage.approval.value == literal)
- v0.9.0: numeric comparisons against structured output ($stage.output.field < N)
- v0.9.0: nested JSON path resolution ($stage.output.dimensions.typography)
- Edge cases: missing stage, missing output, non-numeric values, empty condition
"""

import pytest

from clawpipe.runner import _evaluate_condition, _resolve_json_path


# ---------------------------------------------------------------------------
# _resolve_json_path
# ---------------------------------------------------------------------------


class TestResolveJsonPath:
    def test_simple_key(self):
        assert _resolve_json_path({"a": 1}, "a") == 1

    def test_nested_key(self):
        assert _resolve_json_path({"a": {"b": {"c": 3}}}, "a.b.c") == 3

    def test_missing_key(self):
        assert _resolve_json_path({"a": 1}, "b") is None

    def test_missing_nested_key(self):
        assert _resolve_json_path({"a": {"b": 1}}, "a.c") is None

    def test_list_index(self):
        assert _resolve_json_path({"a": [10, 20, 30]}, "a.1") == 20

    def test_list_index_out_of_range(self):
        assert _resolve_json_path({"a": [10]}, "a.5") is None

    def test_none_data(self):
        assert _resolve_json_path(None, "a") is None

    def test_empty_path_through_none(self):
        assert _resolve_json_path({"a": None}, "a.b") is None


# ---------------------------------------------------------------------------
# _evaluate_condition — v0.1.0 boolean
# ---------------------------------------------------------------------------


class TestConditionBoolean:
    def test_empty_condition_returns_true(self):
        assert _evaluate_condition("", []) is True

    def test_none_condition_returns_true(self):
        assert _evaluate_condition(None, []) is True

    def test_approved_true(self):
        stages = [{"name": "review", "approval": {"approved": True}}]
        assert _evaluate_condition("$review.approved", stages) is True

    def test_approved_false(self):
        stages = [{"name": "review", "approval": {"approved": False}}]
        assert _evaluate_condition("$review.approved", stages) is False

    def test_missing_stage(self):
        stages = [{"name": "other", "approval": {"approved": True}}]
        assert _evaluate_condition("$review.approved", stages) is False


# ---------------------------------------------------------------------------
# _evaluate_condition — v0.3.0 approval value
# ---------------------------------------------------------------------------


class TestConditionApprovalValue:
    def test_approval_value_match(self):
        stages = [{"name": "gate", "approval": {"option_value": "deploy"}}]
        assert _evaluate_condition("$gate.approval.value == deploy", stages) is True

    def test_approval_value_mismatch(self):
        stages = [{"name": "gate", "approval": {"option_value": "skip"}}]
        assert _evaluate_condition("$gate.approval.value == deploy", stages) is False

    def test_approval_value_missing_stage(self):
        assert _evaluate_condition("$gate.approval.value == deploy", []) is False


# ---------------------------------------------------------------------------
# _evaluate_condition — v0.9.0 numeric output comparisons
# ---------------------------------------------------------------------------


class TestConditionNumericOutput:
    def _stages_with_output(self, output):
        return [{"name": "assess", "status": "completed", "output": output}]

    def test_less_than_true(self):
        stages = self._stages_with_output({"avg_score": 0.56})
        assert _evaluate_condition("$assess.output.avg_score < 0.7", stages) is True

    def test_less_than_false(self):
        stages = self._stages_with_output({"avg_score": 0.85})
        assert _evaluate_condition("$assess.output.avg_score < 0.7", stages) is False

    def test_greater_than_true(self):
        stages = self._stages_with_output({"avg_score": 0.85})
        assert _evaluate_condition("$assess.output.avg_score > 0.7", stages) is True

    def test_greater_equal_boundary(self):
        stages = self._stages_with_output({"avg_score": 0.7})
        assert _evaluate_condition("$assess.output.avg_score >= 0.7", stages) is True

    def test_less_equal_boundary(self):
        stages = self._stages_with_output({"avg_score": 0.7})
        assert _evaluate_condition("$assess.output.avg_score <= 0.7", stages) is True

    def test_equal_numeric(self):
        stages = self._stages_with_output({"count": 3})
        assert _evaluate_condition("$assess.output.count == 3", stages) is True

    def test_not_equal(self):
        stages = self._stages_with_output({"tier": "high"})
        assert _evaluate_condition("$assess.output.tier != low", stages) is True

    def test_nested_path(self):
        stages = self._stages_with_output({
            "dimensions": {"typography": 0.45, "layout_quality": 0.58}
        })
        assert _evaluate_condition(
            "$assess.output.dimensions.typography < 0.5", stages
        ) is True

    def test_nested_path_false(self):
        stages = self._stages_with_output({
            "dimensions": {"typography": 0.75}
        })
        assert _evaluate_condition(
            "$assess.output.dimensions.typography < 0.5", stages
        ) is False

    def test_missing_output_returns_false(self):
        stages = [{"name": "assess", "status": "completed"}]
        assert _evaluate_condition("$assess.output.avg_score < 0.7", stages) is False

    def test_missing_field_returns_false(self):
        stages = self._stages_with_output({"other_field": 1})
        assert _evaluate_condition("$assess.output.avg_score < 0.7", stages) is False

    def test_none_output_returns_false(self):
        stages = [{"name": "assess", "status": "completed", "output": None}]
        assert _evaluate_condition("$assess.output.avg_score < 0.7", stages) is False

    def test_string_comparison_fallback(self):
        stages = self._stages_with_output({"tier": "medium"})
        assert _evaluate_condition("$assess.output.tier == medium", stages) is True

    def test_string_not_equal(self):
        stages = self._stages_with_output({"tier": "high"})
        assert _evaluate_condition("$assess.output.tier == low", stages) is False
