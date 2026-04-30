"""Dynamic model selection for ClawPipe stages.

Provides complexity classification and model routing so each pipeline
stage can run on the cheapest model that meets its reasoning demands.

Model tier mapping:
  simple   -> claude-haiku-4-5
  standard -> claude-sonnet-4-6
  extended -> claude-opus-4-6
"""

from __future__ import annotations

from clawpipe.models import CognitionConfig, ModelRoute, ReasoningMode

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

MODEL_TIERS: dict[str, str] = {
    "simple": "claude-haiku-4-5",
    "standard": "claude-sonnet-4-6",
    "extended": "claude-opus-4-6",
}

_STAGE_TYPE_SCORES: dict[str, float] = {
    "command": 0.2,
    "approval": 0.5,
    "reflection": 0.8,
    "agent_dispatch": 0.6,
}


# ---------------------------------------------------------------------------
# classify_complexity
# ---------------------------------------------------------------------------


def classify_complexity(
    input_size: int,
    failure_rate: float,
    stage_type: str,
) -> float:
    """Return a complexity score in [0.0, 1.0].

    Formula: 0.4 * input_size_score + 0.3 * failure_rate_score + 0.3 * stage_type_score

    Parameters
    ----------
    input_size:
        Approximate token count for the stage input.
    failure_rate:
        Historical failure rate 0.0-1.0 (0 = never fails, 1 = always fails).
    stage_type:
        One of "command", "approval", "reflection".
    """
    # Input size score
    if input_size < 1000:
        input_size_score = 0.0
    elif input_size <= 5000:
        input_size_score = 0.5
    else:
        input_size_score = 1.0

    # Failure rate score — direct value, clamped to [0.0, 1.0]
    failure_rate_score = max(0.0, min(1.0, failure_rate))

    # Stage type score — default to "command" for unknown types
    stage_type_score = _STAGE_TYPE_SCORES.get(stage_type, 0.2)

    return 0.4 * input_size_score + 0.3 * failure_rate_score + 0.3 * stage_type_score


# ---------------------------------------------------------------------------
# resolve_model
# ---------------------------------------------------------------------------


def resolve_model(
    reasoning_mode: ReasoningMode,
    complexity_score: float | None = None,
) -> str:
    """Resolve a concrete model identifier from a reasoning mode.

    For explicit modes the mapping is deterministic.  For ``auto`` mode the
    *complexity_score* is required and used to pick the cheapest adequate tier.

    Raises
    ------
    ValueError
        If *reasoning_mode* is ``auto`` and *complexity_score* is ``None``.
    """
    if reasoning_mode == ReasoningMode.SIMPLE:
        return MODEL_TIERS["simple"]
    if reasoning_mode == ReasoningMode.STANDARD:
        return MODEL_TIERS["standard"]
    if reasoning_mode == ReasoningMode.EXTENDED:
        return MODEL_TIERS["extended"]

    # auto mode — requires complexity_score
    if complexity_score is None:
        raise ValueError(
            "complexity_score is required when reasoning_mode is 'auto'"
        )

    if complexity_score < 0.3:
        return MODEL_TIERS["simple"]
    if complexity_score <= 0.7:
        return MODEL_TIERS["standard"]
    return MODEL_TIERS["extended"]


# ---------------------------------------------------------------------------
# route_stage
# ---------------------------------------------------------------------------


def route_stage(
    stage_name: str,
    reasoning_mode: ReasoningMode,
    input_size: int = 0,
    failure_rate: float = 0.0,
    stage_type: str = "command",
) -> ModelRoute:
    """Build a :class:`ModelRoute` for a single pipeline stage.

    When *reasoning_mode* is ``auto`` the complexity score is computed from
    the supplied telemetry parameters and used to pick the model.  For
    explicit modes the telemetry is still recorded but does not influence
    model selection.
    """
    complexity = classify_complexity(input_size, failure_rate, stage_type)

    if reasoning_mode == ReasoningMode.AUTO:
        resolved = resolve_model(reasoning_mode, complexity_score=complexity)
    else:
        resolved = resolve_model(reasoning_mode)

    return ModelRoute(
        stage_name=stage_name,
        reasoning_mode=reasoning_mode,
        complexity_score=complexity,
        resolved_model=resolved,
    )


# ---------------------------------------------------------------------------
# resolve_cognition
# ---------------------------------------------------------------------------


def resolve_cognition(
    stage_cognition: CognitionConfig | None,
    phase_cognition: CognitionConfig | None,
    pipeline_default: CognitionConfig | None,
    cognition_registry: dict[str, dict[str, str]] | None = None,
) -> dict[str, str] | None:
    """Determine effective cognition config for a stage.

    Resolution order: stage > phase > pipeline default.
    If cognition_registry is provided, resolve the profile to concrete
    model settings. Otherwise preserve profile for runtime fallback.

    Returns:
        Dict with "model" and optionally "reasoning_effort" keys,
        or None if no cognition config applies.
    """
    effective = stage_cognition or phase_cognition or pipeline_default
    if effective is None:
        return None

    if cognition_registry is not None and effective.profile in cognition_registry:
        return cognition_registry[effective.profile]

    return {"profile": effective.profile, "reasoning_effort": effective.reasoning_effort.value}
