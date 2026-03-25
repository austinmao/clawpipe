"""Rubric loader and evaluator for ClawPipe reflection loops.

Handles: YAML rubric loading, criterion-level evaluation, composite scoring.
"""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import ValidationError

from clawpipe.models import CriterionResult, Rubric, RubricResult, RubricVerdict

# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def load_rubric(path: str | Path) -> Rubric:
    """Load and validate a YAML rubric file, returning a Rubric model.

    Args:
        path: Path to the rubric YAML file.

    Raises:
        FileNotFoundError: If the rubric file does not exist.
        ValueError: If the YAML is empty, malformed, or fails validation
                    (e.g. weights don't sum to 1.0).
    """
    rubric_path = Path(path)
    if not rubric_path.exists():
        raise FileNotFoundError(f"Rubric file not found: {path}")

    with open(rubric_path) as f:
        try:
            raw = yaml.safe_load(f)
        except yaml.YAMLError as exc:
            raise ValueError(f"Invalid YAML in rubric file {path}: {exc}") from exc

    if not raw:
        raise ValueError(f"Empty rubric file: {path}")

    if not isinstance(raw, dict):
        raise ValueError(f"Invalid rubric file (expected mapping): {path}")

    try:
        rubric = Rubric(**raw)
    except ValidationError as exc:
        raise ValueError(
            f"Rubric validation failed for {path}: {exc}"
        ) from exc

    return rubric


def evaluate_rubric(rubric: Rubric, scores: dict[str, float]) -> RubricResult:
    """Evaluate criterion scores against a rubric.

    Each criterion's score is compared against its threshold. The composite
    score is the weighted sum of all criterion scores. The overall verdict
    is PASS only if every criterion meets its threshold.

    Args:
        rubric: A validated Rubric model.
        scores: Mapping of criterion name to score (0.0-1.0).

    Raises:
        ValueError: If criteria list is empty, or if any criterion
                    referenced in the rubric is missing from scores.
    """
    if not rubric.criteria:
        raise ValueError(
            f"Rubric '{rubric.name}' has no criteria to evaluate"
        )

    # Validate that all criteria have corresponding scores
    rubric_criterion_names = {c.name for c in rubric.criteria}
    missing = rubric_criterion_names - set(scores.keys())
    if missing:
        raise ValueError(
            f"Missing scores for criteria: {', '.join(sorted(missing))}"
        )

    criterion_results: list[CriterionResult] = []
    all_passed = True

    for criterion in rubric.criteria:
        score = scores[criterion.name]
        weighted_score = score * criterion.weight
        passed = score >= criterion.threshold

        if not passed:
            all_passed = False

        criterion_results.append(
            CriterionResult(
                name=criterion.name,
                score=score,
                threshold=criterion.threshold,
                weight=criterion.weight,
                weighted_score=weighted_score,
                passed=passed,
            )
        )

    composite_score = sum(cr.weighted_score for cr in criterion_results)

    return RubricResult(
        rubric_name=rubric.name,
        passed=all_passed,
        verdict=RubricVerdict.PASS if all_passed else RubricVerdict.FAIL,
        composite_score=composite_score,
        criterion_results=criterion_results,
    )
