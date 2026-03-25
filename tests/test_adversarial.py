"""Tests for clawpipe.adversarial — Adversarial Review (US4)."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from clawpipe.adversarial import (
    extract_provider,
    run_adversarial_review,
    validate_different_providers,
)
from clawpipe.models import (
    ReflectionConfig,
    ReviewerIsolation,
    StageConfig,
    StageType,
)


# ---------------------------------------------------------------------------
# extract_provider
# ---------------------------------------------------------------------------


class TestExtractProvider:
    def test_claude_maps_to_anthropic(self) -> None:
        assert extract_provider("claude-sonnet-4-6") == "anthropic"

    def test_claude_haiku_maps_to_anthropic(self) -> None:
        assert extract_provider("claude-haiku-4-5") == "anthropic"

    def test_claude_opus_maps_to_anthropic(self) -> None:
        assert extract_provider("claude-opus-4-6") == "anthropic"

    def test_gpt4_maps_to_openai(self) -> None:
        assert extract_provider("gpt-4") == "openai"

    def test_gpt4o_maps_to_openai(self) -> None:
        assert extract_provider("gpt-4o-mini") == "openai"

    def test_gemini_maps_to_google(self) -> None:
        assert extract_provider("gemini-2.5-pro") == "google"

    def test_openrouter_google_gemini(self) -> None:
        """OpenRouter-style ID: openrouter/google/gemini-2.5-pro -> google."""
        assert extract_provider("openrouter/google/gemini-2.5-pro") == "google"

    def test_openrouter_anthropic(self) -> None:
        """OpenRouter-style ID with anthropic provider."""
        assert extract_provider("openrouter/anthropic/claude-sonnet-4-6") == "anthropic"

    def test_deepseek_provider(self) -> None:
        assert extract_provider("deepseek/deepseek-v3") == "deepseek"

    def test_empty_string(self) -> None:
        assert extract_provider("") == "unknown"

    def test_unknown_model(self) -> None:
        assert extract_provider("some-random-model") == "unknown"


# ---------------------------------------------------------------------------
# validate_different_providers
# ---------------------------------------------------------------------------


class TestValidateDifferentProviders:
    def test_different_providers_returns_true(self) -> None:
        """Anthropic + Google = different providers."""
        assert validate_different_providers("claude-sonnet-4-6", "gemini-2.5-pro") is True

    def test_same_provider_returns_false(self) -> None:
        """Anthropic + Anthropic = same provider."""
        assert validate_different_providers("claude-sonnet-4-6", "claude-opus-4-6") is False

    def test_openai_vs_anthropic(self) -> None:
        assert validate_different_providers("gpt-4", "claude-sonnet-4-6") is True

    def test_openai_vs_openai(self) -> None:
        assert validate_different_providers("gpt-4", "gpt-4o-mini") is False

    def test_openrouter_different_providers(self) -> None:
        """OpenRouter-wrapped IDs still compare by underlying provider."""
        assert validate_different_providers(
            "claude-sonnet-4-6",
            "openrouter/google/gemini-2.5-pro",
        ) is True


# ---------------------------------------------------------------------------
# run_adversarial_review
# ---------------------------------------------------------------------------


@pytest.fixture
def sample_rubric_path(tmp_path: Path) -> str:
    """Create a sample rubric file for adversarial review tests."""
    rubric_yaml = tmp_path / "rubrics" / "test.yaml"
    rubric_yaml.parent.mkdir(parents=True, exist_ok=True)
    rubric_yaml.write_text(
        """name: test-rubric
version: "1.0"
criteria:
  - name: quality
    description: "Output quality"
    weight: 0.5
    threshold: 0.6
  - name: completeness
    description: "Covers all sections"
    weight: 0.5
    threshold: 0.6
"""
    )
    return str(rubric_yaml)


@pytest.fixture
def adversarial_stage(sample_rubric_path: str) -> StageConfig:
    """Create a reflection stage with adversarial review config."""
    return StageConfig(
        name="generate-content",
        command="echo 'quality: 0.9 completeness: 0.8'",
        type=StageType.REFLECTION,
        reflection=ReflectionConfig(
            rubric_path=sample_rubric_path,
            max_iterations=3,
            reviewer_isolation=ReviewerIsolation.FRESH,
        ),
        adversarial_review={"model": "gemini-2.5-pro"},
    )


@pytest.fixture
def run_dir(tmp_path: Path) -> Path:
    rd = tmp_path / "runs" / "test-adv-001"
    rd.mkdir(parents=True)
    return rd


@pytest.fixture
def log_path(run_dir: Path) -> Path:
    return run_dir / "pipeline.jsonl"


class TestRunAdversarialReview:
    def test_adversarial_review_with_mock_reflection(
        self, adversarial_stage: StageConfig, run_dir: Path, log_path: Path
    ) -> None:
        """Adversarial review calls run_reflection_loop with a critic_fn."""
        from clawpipe.reflection import ReflectionOutcome
        from clawpipe.stage import StageResult

        mock_outcome = ReflectionOutcome(
            passed=True,
            iterations=1,
            final_result=StageResult(
                name="generate-content",
                exit_code=0,
                stdout="quality: 0.9 completeness: 0.8",
                stderr="",
                duration_s=1.0,
            ),
            rubric_result=None,
            escalated=False,
        )

        with patch("clawpipe.adversarial.run_reflection_loop", return_value=mock_outcome) as mock_loop:
            outcome = run_adversarial_review(
                stage_cfg=adversarial_stage,
                run_dir=run_dir,
                log_path=log_path,
                pipeline_id="test-adv-001",
            )

            assert outcome.passed is True
            # Verify critic_fn was passed (not None)
            call_kwargs = mock_loop.call_args.kwargs
            assert call_kwargs["critic_fn"] is not None

    def test_adversarial_model_env_override(
        self, adversarial_stage: StageConfig, run_dir: Path, log_path: Path
    ) -> None:
        """The critic_fn sets CLAWPIPE_MODEL to the adversarial model during execution."""
        captured_model = {"value": None}

        from clawpipe.reflection import ReflectionOutcome
        from clawpipe.stage import StageResult

        mock_outcome = ReflectionOutcome(
            passed=True,
            iterations=1,
            final_result=StageResult(
                name="generate-content",
                exit_code=0,
                stdout="quality: 0.9 completeness: 0.8",
                stderr="",
                duration_s=1.0,
            ),
            rubric_result=None,
            escalated=False,
        )

        with patch("clawpipe.adversarial.run_reflection_loop") as mock_loop:
            def side_effect(**kwargs):
                critic_fn = kwargs.get("critic_fn")
                if critic_fn:
                    # Patch load_rubric so the critic_fn can load the rubric
                    # The critic_fn does a local import of load_rubric from clawpipe.rubric
                    from clawpipe.models import Rubric, RubricCriterion

                    mock_rubric_obj = Rubric(
                        name="test",
                        criteria=[
                            RubricCriterion(name="quality", description="q", weight=0.5, threshold=0.6),
                            RubricCriterion(name="completeness", description="c", weight=0.5, threshold=0.6),
                        ],
                    )

                    # Wrap load_rubric to capture the env var when called by the critic
                    import clawpipe.rubric as rubric_mod
                    original_load = rubric_mod.load_rubric

                    def capturing_load(path):
                        captured_model["value"] = os.environ.get("CLAWPIPE_MODEL")
                        return mock_rubric_obj

                    rubric_mod.load_rubric = capturing_load
                    try:
                        critic_fn("test output", adversarial_stage.reflection.rubric_path, 1)
                    finally:
                        rubric_mod.load_rubric = original_load

                return mock_outcome

            mock_loop.side_effect = side_effect

            # Ensure clean env
            original = os.environ.pop("CLAWPIPE_MODEL", None)
            try:
                outcome = run_adversarial_review(
                    stage_cfg=adversarial_stage,
                    run_dir=run_dir,
                    log_path=log_path,
                    pipeline_id="test-adv-001",
                )
                assert captured_model["value"] == "gemini-2.5-pro"
                # Verify env var is restored after critic call
                assert os.environ.get("CLAWPIPE_MODEL") is None
            finally:
                if original:
                    os.environ["CLAWPIPE_MODEL"] = original
                else:
                    os.environ.pop("CLAWPIPE_MODEL", None)

    def test_fallback_when_no_adversarial_model(
        self, sample_rubric_path: str, run_dir: Path, log_path: Path
    ) -> None:
        """Falls back to standard reflection when adversarial_review.model is empty."""
        stage = StageConfig(
            name="generate-content",
            command="echo 'quality: 0.9 completeness: 0.8'",
            type=StageType.REFLECTION,
            reflection=ReflectionConfig(
                rubric_path=sample_rubric_path,
                max_iterations=1,
            ),
            adversarial_review={},  # no model specified
        )

        from clawpipe.reflection import ReflectionOutcome
        from clawpipe.stage import StageResult

        mock_outcome = ReflectionOutcome(
            passed=True,
            iterations=1,
            final_result=StageResult(
                name="generate-content",
                exit_code=0,
                stdout="ok",
                stderr="",
                duration_s=0.5,
            ),
            rubric_result=None,
            escalated=False,
        )

        with patch("clawpipe.adversarial.run_reflection_loop", return_value=mock_outcome) as mock_loop:
            outcome = run_adversarial_review(
                stage_cfg=stage,
                run_dir=run_dir,
                log_path=log_path,
                pipeline_id="test-adv-002",
            )

            assert outcome.passed is True
            # Standard reflection = no critic_fn
            call_kwargs = mock_loop.call_args.kwargs
            assert call_kwargs.get("critic_fn") is None

    def test_fallback_when_no_adversarial_config(
        self, sample_rubric_path: str, run_dir: Path, log_path: Path
    ) -> None:
        """Falls back to standard reflection when adversarial_review is None."""
        stage = StageConfig(
            name="generate-content",
            command="echo 'quality: 0.9'",
            type=StageType.REFLECTION,
            reflection=ReflectionConfig(
                rubric_path=sample_rubric_path,
                max_iterations=1,
            ),
            adversarial_review=None,
        )

        from clawpipe.reflection import ReflectionOutcome
        from clawpipe.stage import StageResult

        mock_outcome = ReflectionOutcome(
            passed=True,
            iterations=1,
            final_result=StageResult(
                name="generate-content",
                exit_code=0,
                stdout="ok",
                stderr="",
                duration_s=0.5,
            ),
            rubric_result=None,
            escalated=False,
        )

        with patch("clawpipe.adversarial.run_reflection_loop", return_value=mock_outcome) as mock_loop:
            outcome = run_adversarial_review(
                stage_cfg=stage,
                run_dir=run_dir,
                log_path=log_path,
                pipeline_id="test-adv-003",
            )

            assert outcome.passed is True
            call_kwargs = mock_loop.call_args.kwargs
            assert call_kwargs.get("critic_fn") is None

    def test_adversarial_review_fallback_on_exception(
        self, adversarial_stage: StageConfig, run_dir: Path, log_path: Path
    ) -> None:
        """When adversarial critic raises, fallback to standard reflection."""
        from clawpipe.reflection import ReflectionOutcome
        from clawpipe.stage import StageResult

        mock_outcome = ReflectionOutcome(
            passed=True,
            iterations=1,
            final_result=StageResult(
                name="generate-content",
                exit_code=0,
                stdout="ok",
                stderr="",
                duration_s=0.5,
            ),
            rubric_result=None,
            escalated=False,
        )

        call_count = {"n": 0}

        def side_effect(**kwargs):
            call_count["n"] += 1
            if call_count["n"] == 1:
                raise RuntimeError("Adversarial model unavailable")
            return mock_outcome

        with patch("clawpipe.adversarial.run_reflection_loop", side_effect=side_effect):
            outcome = run_adversarial_review(
                stage_cfg=adversarial_stage,
                run_dir=run_dir,
                log_path=log_path,
                pipeline_id="test-adv-004",
            )

            assert outcome.passed is True
            # Should have been called twice: first attempt (fails) + fallback
            assert call_count["n"] == 2
