"""Tests for clawpipe.model_router — dynamic model selection."""

from __future__ import annotations

import pytest

from clawpipe.model_router import (
    MODEL_TIERS,
    classify_complexity,
    resolve_model,
    route_stage,
)
from clawpipe.models import ModelRoute, ReasoningMode

# ---------------------------------------------------------------------------
# classify_complexity
# ---------------------------------------------------------------------------


class TestClassifyComplexity:
    def test_classify_complexity_simple_input(self) -> None:
        """Small input, no failures, command stage -> low score."""
        score = classify_complexity(input_size=500, failure_rate=0.0, stage_type="command")
        # 0.4*0.0 + 0.3*0.0 + 0.3*0.2 = 0.06
        assert score == pytest.approx(0.06)

    def test_classify_complexity_complex_input(self) -> None:
        """Large input, high failure rate -> high score."""
        score = classify_complexity(input_size=10_000, failure_rate=0.9, stage_type="command")
        # 0.4*1.0 + 0.3*0.9 + 0.3*0.2 = 0.4 + 0.27 + 0.06 = 0.73
        assert score == pytest.approx(0.73)

    def test_classify_complexity_reflection_stage(self) -> None:
        """Reflection type boosts score significantly."""
        score = classify_complexity(input_size=500, failure_rate=0.0, stage_type="reflection")
        # 0.4*0.0 + 0.3*0.0 + 0.3*0.8 = 0.24
        assert score == pytest.approx(0.24)

    def test_classify_complexity_medium_input(self) -> None:
        """Mid-range input lands on 0.5 input_size_score."""
        score = classify_complexity(input_size=3000, failure_rate=0.0, stage_type="command")
        # 0.4*0.5 + 0.3*0.0 + 0.3*0.2 = 0.2 + 0.0 + 0.06 = 0.26
        assert score == pytest.approx(0.26)

    def test_classify_complexity_approval_stage(self) -> None:
        """Approval type has mid-level stage_type_score."""
        score = classify_complexity(input_size=500, failure_rate=0.0, stage_type="approval")
        # 0.4*0.0 + 0.3*0.0 + 0.3*0.5 = 0.15
        assert score == pytest.approx(0.15)

    def test_classify_complexity_boundary_input_1000(self) -> None:
        """Exactly 1000 tokens -> mid bucket (0.5)."""
        score = classify_complexity(input_size=1000, failure_rate=0.0, stage_type="command")
        # 0.4*0.5 + 0.3*0.0 + 0.3*0.2 = 0.26
        assert score == pytest.approx(0.26)

    def test_classify_complexity_boundary_input_5000(self) -> None:
        """Exactly 5000 tokens -> still mid bucket (0.5)."""
        score = classify_complexity(input_size=5000, failure_rate=0.0, stage_type="command")
        # 0.4*0.5 + 0.3*0.0 + 0.3*0.2 = 0.26
        assert score == pytest.approx(0.26)

    def test_classify_complexity_unknown_stage_type(self) -> None:
        """Unknown stage type defaults to command-level score (0.2)."""
        score = classify_complexity(input_size=500, failure_rate=0.0, stage_type="unknown")
        # Same as command: 0.4*0.0 + 0.3*0.0 + 0.3*0.2 = 0.06
        assert score == pytest.approx(0.06)

    def test_classify_complexity_failure_rate_clamped(self) -> None:
        """Failure rate > 1.0 is clamped to 1.0."""
        score = classify_complexity(input_size=500, failure_rate=1.5, stage_type="command")
        # 0.4*0.0 + 0.3*1.0 + 0.3*0.2 = 0.36
        assert score == pytest.approx(0.36)


# ---------------------------------------------------------------------------
# resolve_model
# ---------------------------------------------------------------------------


class TestResolveModel:
    def test_resolve_model_explicit_simple(self) -> None:
        """simple -> haiku."""
        assert resolve_model(ReasoningMode.SIMPLE) == "claude-haiku-4-5"

    def test_resolve_model_explicit_standard(self) -> None:
        """standard -> sonnet."""
        assert resolve_model(ReasoningMode.STANDARD) == "claude-sonnet-4-6"

    def test_resolve_model_explicit_extended(self) -> None:
        """extended -> opus."""
        assert resolve_model(ReasoningMode.EXTENDED) == "claude-opus-4-6"

    def test_resolve_model_auto_low_complexity(self) -> None:
        """auto + low score (<0.3) -> haiku."""
        assert resolve_model(ReasoningMode.AUTO, complexity_score=0.1) == "claude-haiku-4-5"

    def test_resolve_model_auto_mid_complexity(self) -> None:
        """auto + mid score (0.3-0.7) -> sonnet."""
        assert resolve_model(ReasoningMode.AUTO, complexity_score=0.5) == "claude-sonnet-4-6"

    def test_resolve_model_auto_high_complexity(self) -> None:
        """auto + high score (>0.7) -> opus."""
        assert resolve_model(ReasoningMode.AUTO, complexity_score=0.9) == "claude-opus-4-6"

    def test_resolve_model_auto_no_score(self) -> None:
        """auto without complexity_score -> ValueError."""
        with pytest.raises(ValueError, match="complexity_score is required"):
            resolve_model(ReasoningMode.AUTO)

    def test_resolve_model_auto_boundary_0_3(self) -> None:
        """Exactly 0.3 -> sonnet (inclusive lower bound)."""
        assert resolve_model(ReasoningMode.AUTO, complexity_score=0.3) == "claude-sonnet-4-6"

    def test_resolve_model_auto_boundary_0_7(self) -> None:
        """Exactly 0.7 -> sonnet (inclusive upper bound)."""
        assert resolve_model(ReasoningMode.AUTO, complexity_score=0.7) == "claude-sonnet-4-6"

    def test_resolve_model_auto_just_above_0_7(self) -> None:
        """Just above 0.7 -> opus."""
        assert resolve_model(ReasoningMode.AUTO, complexity_score=0.71) == "claude-opus-4-6"

    def test_resolve_model_explicit_ignores_complexity(self) -> None:
        """Explicit modes ignore complexity_score even if provided."""
        assert resolve_model(ReasoningMode.SIMPLE, complexity_score=0.99) == "claude-haiku-4-5"


# ---------------------------------------------------------------------------
# route_stage
# ---------------------------------------------------------------------------


class TestRouteStage:
    def test_route_stage_with_auto(self) -> None:
        """Full route_stage with auto mode computes complexity and picks model."""
        route = route_stage(
            stage_name="generate-copy",
            reasoning_mode=ReasoningMode.AUTO,
            input_size=10_000,
            failure_rate=0.9,
            stage_type="reflection",
        )
        assert isinstance(route, ModelRoute)
        assert route.stage_name == "generate-copy"
        assert route.reasoning_mode == ReasoningMode.AUTO
        # complexity: 0.4*1.0 + 0.3*0.9 + 0.3*0.8 = 0.4 + 0.27 + 0.24 = 0.91
        assert route.complexity_score == pytest.approx(0.91)
        assert route.resolved_model == "claude-opus-4-6"

    def test_route_stage_explicit_override(self) -> None:
        """Explicit mode takes precedence — simple stays haiku even with high-complexity inputs."""
        route = route_stage(
            stage_name="format-output",
            reasoning_mode=ReasoningMode.SIMPLE,
            input_size=10_000,
            failure_rate=0.9,
            stage_type="reflection",
        )
        assert route.resolved_model == "claude-haiku-4-5"
        assert route.reasoning_mode == ReasoningMode.SIMPLE
        # Complexity still computed for telemetry
        assert route.complexity_score is not None
        assert route.complexity_score > 0.7

    def test_route_stage_defaults(self) -> None:
        """Default parameters (input_size=0, failure_rate=0, stage_type=command)."""
        route = route_stage(
            stage_name="simple-stage",
            reasoning_mode=ReasoningMode.AUTO,
        )
        # complexity: 0.4*0.0 + 0.3*0.0 + 0.3*0.2 = 0.06
        assert route.complexity_score == pytest.approx(0.06)
        assert route.resolved_model == "claude-haiku-4-5"

    def test_route_stage_auto_mid_range(self) -> None:
        """Auto mode with mid-range inputs -> sonnet."""
        route = route_stage(
            stage_name="review-draft",
            reasoning_mode=ReasoningMode.AUTO,
            input_size=3000,
            failure_rate=0.4,
            stage_type="approval",
        )
        # complexity: 0.4*0.5 + 0.3*0.4 + 0.3*0.5 = 0.2 + 0.12 + 0.15 = 0.47
        assert route.complexity_score == pytest.approx(0.47)
        assert route.resolved_model == "claude-sonnet-4-6"


# ---------------------------------------------------------------------------
# MODEL_TIERS constant
# ---------------------------------------------------------------------------


class TestModelTiers:
    def test_model_tiers_has_all_keys(self) -> None:
        assert set(MODEL_TIERS.keys()) == {"simple", "standard", "extended"}

    def test_model_tiers_values(self) -> None:
        assert MODEL_TIERS["simple"] == "claude-haiku-4-5"
        assert MODEL_TIERS["standard"] == "claude-sonnet-4-6"
        assert MODEL_TIERS["extended"] == "claude-opus-4-6"
