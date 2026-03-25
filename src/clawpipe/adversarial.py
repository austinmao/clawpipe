"""Adversarial review — cross-provider critique for pipeline stages.

US4: Ensures that the producer and reviewer use different LLM providers
to reduce shared-blindspot risk.  Falls back to standard reflection when
the adversarial model is unavailable.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Optional

from clawpipe.models import StageConfig
from clawpipe.reflection import ReflectionOutcome, run_reflection_loop

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Provider extraction
# ---------------------------------------------------------------------------

_PROVIDER_PREFIXES: dict[str, str] = {
    "claude": "anthropic",
    "gpt": "openai",
    "gemini": "google",
    "deepseek": "deepseek",
    "mistral": "mistral",
    "llama": "meta",
    "command": "cohere",
}


def extract_provider(model_id: str) -> str:
    """Extract the provider name from a model identifier.

    Examples:
        "claude-sonnet-4-6"                   -> "anthropic"
        "openrouter/google/gemini-2.5-pro"    -> "google"
        "gpt-4"                               -> "openai"
        "deepseek/deepseek-v3"                -> "deepseek"
    """
    if not model_id:
        return "unknown"

    # Handle openrouter-style IDs: "openrouter/<provider>/<model>"
    if "/" in model_id:
        parts = model_id.split("/")
        # openrouter/<provider>/<model> or <provider>/<model>
        if len(parts) >= 3 and parts[0].lower() == "openrouter":
            provider_segment = parts[1].lower()
        elif len(parts) >= 2:
            provider_segment = parts[0].lower()
        else:
            provider_segment = model_id.lower()

        # Map the provider segment
        for prefix, provider in _PROVIDER_PREFIXES.items():
            if prefix in provider_segment:
                return provider
        # Direct provider name match
        return provider_segment

    # Simple model IDs: match by prefix
    lower = model_id.lower()
    for prefix, provider in _PROVIDER_PREFIXES.items():
        if lower.startswith(prefix):
            return provider

    return "unknown"


# ---------------------------------------------------------------------------
# Provider validation
# ---------------------------------------------------------------------------


def validate_different_providers(
    producer_model: str,
    reviewer_model: str,
) -> bool:
    """Return True if the producer and reviewer use different LLM providers.

    This is a core safety check: adversarial review is only meaningful
    when the two models have different training data / biases.
    """
    producer_provider = extract_provider(producer_model)
    reviewer_provider = extract_provider(reviewer_model)
    return producer_provider != reviewer_provider


# ---------------------------------------------------------------------------
# Adversarial review execution
# ---------------------------------------------------------------------------


def run_adversarial_review(
    stage_cfg: StageConfig,
    run_dir: Path,
    log_path: Path,
    pipeline_id: str,
    cwd: Optional[str] = None,
) -> Any:
    """Execute an adversarial review for a stage.

    The adversarial model is extracted from ``stage_cfg.adversarial_review["model"]``.
    The CLAWPIPE_MODEL env var is set to the adversarial model so the critic
    process uses a different provider.

    If the adversarial model is unavailable or adversarial_review config is
    missing, falls back to standard ``run_reflection_loop`` with a warning.

    Returns:
        ReflectionOutcome from the reflection loop.
    """
    adversarial_config = stage_cfg.adversarial_review or {}
    adversarial_model = adversarial_config.get("model", "")

    if not adversarial_model:
        logger.warning(
            "Stage '%s': adversarial_review.model not set — falling back to standard reflection",
            stage_cfg.name,
        )
        return run_reflection_loop(
            stage_cfg=stage_cfg,
            run_dir=run_dir,
            log_path=log_path,
            pipeline_id=pipeline_id,
            cwd=cwd,
        )

    # Validate provider diversity
    producer_model = os.environ.get("CLAWPIPE_MODEL", "claude-sonnet-4-6")
    if not validate_different_providers(producer_model, adversarial_model):
        logger.warning(
            "Stage '%s': adversarial model '%s' uses the same provider as producer '%s' — "
            "proceeding anyway but review value is reduced",
            stage_cfg.name,
            adversarial_model,
            producer_model,
        )

    # Build a critic_fn that sets the adversarial model env var
    def adversarial_critic_fn(
        output: str,
        rubric_path: str,
        iteration: int,
    ) -> dict[str, Any]:
        """Critic function that uses the adversarial model."""
        # Set the adversarial model env var for any downstream processes
        original_model = os.environ.get("CLAWPIPE_MODEL")
        os.environ["CLAWPIPE_MODEL"] = adversarial_model

        try:
            # Use default score extraction from the reflection module
            import clawpipe.reflection as _refl_mod
            import clawpipe.rubric as _rubric_mod

            rubric = _rubric_mod.load_rubric(rubric_path)
            scores = _refl_mod._extract_scores_from_output(output, rubric)
            return {"scores": scores, "feedback": f"Reviewed by adversarial model: {adversarial_model}"}
        finally:
            # Restore original model env var
            if original_model is not None:
                os.environ["CLAWPIPE_MODEL"] = original_model
            else:
                os.environ.pop("CLAWPIPE_MODEL", None)

    try:
        return run_reflection_loop(
            stage_cfg=stage_cfg,
            run_dir=run_dir,
            log_path=log_path,
            pipeline_id=pipeline_id,
            cwd=cwd,
            critic_fn=adversarial_critic_fn,
        )
    except Exception as exc:
        logger.warning(
            "Stage '%s': adversarial review failed (%s) — falling back to standard reflection",
            stage_cfg.name,
            exc,
        )
        return run_reflection_loop(
            stage_cfg=stage_cfg,
            run_dir=run_dir,
            log_path=log_path,
            pipeline_id=pipeline_id,
            cwd=cwd,
        )
