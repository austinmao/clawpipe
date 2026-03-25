"""Opik integration for ClawPipe — graceful degradation if opik unavailable."""

from __future__ import annotations

from typing import Any

try:
    import opik  # type: ignore[import]
except ImportError:
    opik = None  # type: ignore[assignment]


def emit_trace(
    pipeline_id: str,
    stage_name: str,
    inputs: dict[str, Any] | None = None,
    outputs: dict[str, Any] | None = None,
    tags: list[str] | None = None,
) -> Any | None:
    """Emit an Opik trace for a pipeline stage execution.

    Returns the trace object on success, or None if opik is unavailable.
    """
    if opik is None:
        return None
    try:
        client = opik.Opik()
        trace = client.trace(
            name=f"{pipeline_id}/{stage_name}",
            input=inputs or {},
            output=outputs or {},
            tags=tags or [],
        )
        return trace
    except Exception:
        return None


def emit_stage_span(
    pipeline_id: str,
    stage_name: str,
    model_used: str | None = None,
    token_count: dict[str, int | None] | None = None,
    duration_s: float | None = None,
    cost_estimate: float | None = None,
    failure_class: str | None = None,
    quality_dimensions: dict[str, float] | None = None,
) -> Any | None:
    """Create an Opik span for a single stage execution.

    Parameters:
        pipeline_id: Unique identifier of the pipeline run.
        stage_name: Name of the stage being traced.
        model_used: LLM model identifier (e.g. ``claude-sonnet-4-6``).
        token_count: Dict with ``"input"`` and ``"output"`` token counts.
        duration_s: Wall-clock seconds the stage took.
        cost_estimate: Estimated USD cost for this stage.
        failure_class: Failure classification string if the stage failed.
        quality_dimensions: Dict mapping dimension names to float scores.

    Returns the span object on success, or ``None`` if opik is unavailable
    or an error occurs.
    """
    if opik is None:
        return None
    try:
        client = opik.Opik()

        metadata: dict[str, Any] = {}
        if model_used is not None:
            metadata["model_used"] = model_used
        if token_count is not None:
            metadata["token_count"] = token_count
        if duration_s is not None:
            metadata["duration_s"] = duration_s
        if cost_estimate is not None:
            metadata["cost_estimate"] = cost_estimate
        if failure_class is not None:
            metadata["failure_class"] = failure_class
        if quality_dimensions is not None:
            metadata["quality_dimensions"] = quality_dimensions

        span = client.span(
            name=f"{pipeline_id}/{stage_name}",
            metadata=metadata,
        )
        return span
    except Exception:
        return None


def emit_pipeline_trace(
    pipeline_id: str,
    pipeline_name: str,
    stage_spans: list[dict[str, Any]],
    composite_quality_score: float | None = None,
    total_cost: float | None = None,
    stage_count: int | None = None,
) -> Any | None:
    """Create a parent trace that aggregates all stage spans.

    Parameters:
        pipeline_id: Unique identifier of the pipeline run.
        pipeline_name: Human-readable pipeline name.
        stage_spans: List of dicts describing each stage span (used as input).
        composite_quality_score: Weighted composite quality score for the run.
        total_cost: Aggregated USD cost across all stages.
        stage_count: Number of stages in the pipeline.

    Returns the trace object on success, or ``None`` if opik is unavailable
    or an error occurs.
    """
    if opik is None:
        return None
    try:
        client = opik.Opik()

        metadata: dict[str, Any] = {
            "pipeline_name": pipeline_name,
        }
        if composite_quality_score is not None:
            metadata["composite_quality_score"] = composite_quality_score
        if total_cost is not None:
            metadata["total_cost"] = total_cost
        if stage_count is not None:
            metadata["stage_count"] = stage_count

        trace = client.trace(
            name=f"{pipeline_id}/{pipeline_name}",
            input={"stage_spans": stage_spans},
            output={"composite_quality_score": composite_quality_score},
            tags=["pipeline_trace"],
            metadata=metadata,
        )
        return trace
    except Exception:
        return None


def is_opik_available() -> bool:
    """Return True if the opik module is importable and a client can be instantiated.

    Used by the runner to decide whether to attempt Opik integration.
    """
    if opik is None:
        return False
    try:
        opik.Opik()
        return True
    except Exception:
        return False
