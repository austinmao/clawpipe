"""ClawPipe quality scoring: 5-dimension assessment and baseline tracking.

Provides:
- compute_quality_score: per-run quality assessment across 5 dimensions
- load_baseline: read rolling baseline from disk
- update_baseline: append score and recompute rolling averages
- check_regression: detect quality regression against baseline
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from clawpipe.models import QualityBaseline, QualityConfig, QualityScore

# ---------------------------------------------------------------------------
# Default config
# ---------------------------------------------------------------------------

_DEFAULT_CONFIG = QualityConfig()

_DEFAULT_AVG_TIMEOUT = 30.0  # seconds per stage, used when no config provided


# ---------------------------------------------------------------------------
# compute_quality_score
# ---------------------------------------------------------------------------


def compute_quality_score(
    pipeline_id: str,
    stage_results: list[dict[str, Any]],
    config: QualityConfig | None = None,
) -> QualityScore:
    """Compute a 5-dimension quality score for a pipeline run.

    Args:
        pipeline_id: Unique identifier for the pipeline run.
        stage_results: List of stage result dicts. Each must have:
            - name (str): stage name
            - status (str): "completed", "failed", etc.
            - duration_s (float): wall-clock seconds for this stage
            - attempt (int): 1-based attempt number (1 = first try, no retries)
            - failure_class (str | None): classification if failed
        config: Optional QualityConfig with custom weights. Uses defaults if None.

    Returns:
        QualityScore model with all 5 dimensions and weighted composite.
    """
    cfg = config or _DEFAULT_CONFIG
    total_stages = len(stage_results)

    if total_stages == 0:
        return QualityScore(
            pipeline_id=pipeline_id,
            confidence=1.0,
            cost=1.0,
            completeness=1.0,
            feedback=0.75,
            speed=1.0,
            composite=_weighted_composite(1.0, 1.0, 1.0, 0.75, 1.0, cfg),
            scored_at=_now_iso(),
            model_used="clawpipe-quality-v1",
        )

    # --- confidence ---
    confidence = _compute_confidence(stage_results)

    # --- cost ---
    cost = _compute_cost(stage_results)

    # --- completeness ---
    completeness = _compute_completeness(stage_results)

    # --- feedback ---
    feedback = _compute_feedback(stage_results)

    # --- speed ---
    speed = _compute_speed(stage_results)

    # --- v0.5.0: RAG hit-rate boost ---
    # If the run_state has rag_retrievals, compute hit rate and boost feedback
    rag_retrievals = _extract_rag_retrievals(stage_results)
    if rag_retrievals is not None:
        rag_hit_rate = _compute_rag_hit_rate(rag_retrievals, stage_results)
        if rag_hit_rate > 0:
            feedback = min(1.0, feedback + 0.1)

    composite = _weighted_composite(confidence, cost, completeness, feedback, speed, cfg)

    return QualityScore(
        pipeline_id=pipeline_id,
        confidence=round(confidence, 4),
        cost=round(cost, 4),
        completeness=round(completeness, 4),
        feedback=round(feedback, 4),
        speed=round(speed, 4),
        composite=round(composite, 4),
        scored_at=_now_iso(),
        model_used="clawpipe-quality-v1",
    )


# ---------------------------------------------------------------------------
# Dimension helpers
# ---------------------------------------------------------------------------


def _compute_confidence(stage_results: list[dict[str, Any]]) -> float:
    """Confidence: based on success rate and retry count.

    All pass with 0 retries -> 1.0. Each failure reduces by 0.15.
    Each retry reduces by 0.05.
    """
    score = 1.0
    for sr in stage_results:
        status = sr.get("status", "")
        attempt = sr.get("attempt", 1)
        if status == "failed":
            score -= 0.15
        # Retries = attempt - 1 (attempt 1 means no retries)
        retries = max(0, attempt - 1)
        score -= retries * 0.05
    return max(0.0, min(1.0, score))


def _compute_cost(stage_results: list[dict[str, Any]]) -> float:
    """Cost: inverse of total retries.

    Formula: 1.0 - (total_retries * 0.1), clamped to [0.0, 1.0].
    """
    total_retries = sum(max(0, sr.get("attempt", 1) - 1) for sr in stage_results)
    return max(0.0, min(1.0, 1.0 - (total_retries * 0.1)))


def _compute_completeness(stage_results: list[dict[str, Any]]) -> float:
    """Completeness: fraction of stages completed successfully."""
    total = len(stage_results)
    if total == 0:
        return 1.0
    completed = sum(1 for sr in stage_results if sr.get("status") == "completed")
    return completed / total


def _compute_feedback(stage_results: list[dict[str, Any]]) -> float:
    """Feedback: based on whether prior failures were avoided.

    Reads CLAWPIPE_PRIOR_FAILURES env var (JSON array of lesson dicts).
    - If prior failures exist and none recurred -> 1.0
    - If some recurred -> 0.5
    - If no prior failures -> 0.75 (neutral)
    """
    prior_failures_raw = os.environ.get("CLAWPIPE_PRIOR_FAILURES", "")
    if not prior_failures_raw:
        return 0.75

    try:
        prior_failures = json.loads(prior_failures_raw)
    except (json.JSONDecodeError, TypeError):
        return 0.75

    if not isinstance(prior_failures, list) or len(prior_failures) == 0:
        return 0.75

    # Extract error signatures from prior failures
    prior_signatures: set[str] = set()
    for pf in prior_failures:
        sig = pf.get("error_signature", "")
        if sig:
            prior_signatures.add(sig)

    if not prior_signatures:
        return 0.75

    # Check current run for recurrence: any failed stage whose failure_class
    # or error string matches a prior signature
    current_failures: set[str] = set()
    for sr in stage_results:
        if sr.get("status") == "failed":
            fc = sr.get("failure_class", "")
            if fc:
                current_failures.add(fc)

    # Check if any prior signature recurred in current failures
    recurred = prior_signatures & current_failures
    if len(recurred) > 0:
        return 0.5
    return 1.0


def _compute_speed(stage_results: list[dict[str, Any]]) -> float:
    """Speed: based on total duration vs expected timeout budget.

    Formula: max(0.0, 1.0 - (total_duration / (total_stages * avg_timeout)))
    capped at 1.0.
    """
    total_stages = len(stage_results)
    if total_stages == 0:
        return 1.0

    total_duration = sum(sr.get("duration_s", 0.0) for sr in stage_results)
    budget = total_stages * _DEFAULT_AVG_TIMEOUT
    if budget <= 0:
        return 1.0

    raw = 1.0 - (total_duration / budget)
    return max(0.0, min(1.0, raw))


def _extract_rag_retrievals(stage_results: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    """Extract rag_retrievals from stage results if present.

    Looks for a __run_state__ dict with rag_retrievals key in the last
    stage result, or for per-stage rag_chunks counts.
    Returns None if no RAG data is found.
    """
    # Check if any stage_result carries rag_retrievals metadata
    rag_data: list[dict[str, Any]] = []
    for sr in stage_results:
        if sr.get("rag_chunks") is not None and sr["rag_chunks"] > 0:
            rag_data.append({"stage": sr.get("name", ""), "chunks": sr["rag_chunks"]})
        elif sr.get("rag_sources"):
            rag_data.append({"stage": sr.get("name", ""), "chunks": 0})
    return rag_data if rag_data else None


def _compute_rag_hit_rate(
    rag_retrievals: list[dict[str, Any]],
    stage_results: list[dict[str, Any]],
) -> float:
    """Compute the fraction of RAG-sourced stages that returned chunks.

    rag_hit_rate = stages_with_chunks / total_stages_with_rag_sources.
    Returns 0.0 if no stages have RAG sources.
    """
    # Count stages that had RAG sources configured
    stages_with_sources = len(rag_retrievals)
    if stages_with_sources == 0:
        return 0.0
    stages_with_chunks = sum(
        1 for r in rag_retrievals if r.get("chunks", 0) > 0
    )
    return stages_with_chunks / stages_with_sources


def _weighted_composite(
    confidence: float,
    cost: float,
    completeness: float,
    feedback: float,
    speed: float,
    cfg: QualityConfig,
) -> float:
    """Compute weighted average composite score."""
    weights = cfg.weights
    composite = (
        confidence * weights.get("confidence", 0.25)
        + cost * weights.get("cost", 0.15)
        + completeness * weights.get("completeness", 0.25)
        + feedback * weights.get("feedback", 0.20)
        + speed * weights.get("speed", 0.15)
    )
    return max(0.0, min(1.0, composite))


# ---------------------------------------------------------------------------
# Baseline I/O
# ---------------------------------------------------------------------------


def load_baseline(runs_parent: Path, pipeline_name: str) -> QualityBaseline | None:
    """Load a quality baseline from disk.

    Args:
        runs_parent: Parent directory containing baselines/ subdirectory.
        pipeline_name: Pipeline name used as filename.

    Returns:
        QualityBaseline model if file exists, else None.
    """
    baseline_path = runs_parent / "baselines" / f"{pipeline_name}.yaml"
    if not baseline_path.exists():
        return None

    raw = yaml.safe_load(baseline_path.read_text())
    if not raw or not isinstance(raw, dict):
        return None

    return QualityBaseline(**raw)


def update_baseline(
    runs_parent: Path,
    pipeline_name: str,
    new_score: QualityScore,
    window_size: int = 5,
) -> QualityBaseline:
    """Append a score to the rolling baseline and recompute averages.

    Args:
        runs_parent: Parent directory containing baselines/ subdirectory.
        pipeline_name: Pipeline name used as filename.
        new_score: The new QualityScore to append.
        window_size: Maximum number of scores to retain.

    Returns:
        Updated QualityBaseline model.
    """
    existing = load_baseline(runs_parent, pipeline_name)

    if existing is None:
        existing = QualityBaseline(
            pipeline_name=pipeline_name,
            window_size=window_size,
        )

    # Append the new score, keep only last window_size
    scores = list(existing.scores) + [new_score]
    scores = scores[-window_size:]

    # Recompute averages
    n = len(scores)
    composite_average = sum(s.composite for s in scores) / n

    dimensions = ("confidence", "cost", "completeness", "feedback", "speed")
    dimension_averages = {
        dim: sum(getattr(s, dim) for s in scores) / n for dim in dimensions
    }

    updated = QualityBaseline(
        pipeline_name=pipeline_name,
        window_size=window_size,
        scores=scores,
        composite_average=round(composite_average, 4),
        dimension_averages={k: round(v, 4) for k, v in dimension_averages.items()},
        last_updated=_now_iso(),
        regression_active=existing.regression_active,
    )

    # Persist to disk
    baseline_dir = runs_parent / "baselines"
    baseline_dir.mkdir(parents=True, exist_ok=True)
    baseline_path = baseline_dir / f"{pipeline_name}.yaml"
    baseline_path.write_text(yaml.dump(updated.model_dump(), default_flow_style=False))

    return updated


# ---------------------------------------------------------------------------
# Regression detection
# ---------------------------------------------------------------------------


def check_regression(
    baseline: QualityBaseline,
    current_score: QualityScore,
    threshold: float = 0.2,
) -> bool:
    """Detect quality regression against rolling baseline.

    Returns True if current_score.composite is more than `threshold` fraction
    below baseline.composite_average.

    Formula: (baseline.composite_average - current_score.composite) / baseline.composite_average > threshold

    Returns False if baseline has fewer than 2 scores (insufficient data).
    Sets baseline.regression_active = True on first detection.

    Args:
        baseline: Rolling quality baseline.
        current_score: Current run's quality score.
        threshold: Fractional drop threshold (default 0.2 = 20%).

    Returns:
        True if regression detected, False otherwise.
    """
    if len(baseline.scores) < 2:
        return False

    if baseline.composite_average <= 0:
        return False

    drop = (baseline.composite_average - current_score.composite) / baseline.composite_average
    if drop > threshold:
        baseline.regression_active = True
        return True

    return False


# ---------------------------------------------------------------------------
# Utilities
# ---------------------------------------------------------------------------


def _now_iso() -> str:
    """Return current UTC time as ISO 8601 string."""
    return datetime.now(UTC).isoformat()
