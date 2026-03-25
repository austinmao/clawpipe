"""Auto-rubric generation for ClawPipe stages.

Handles: contract-to-criteria mapping, description-to-criteria extraction,
confidence scoring, rubric candidate assembly, and YAML staging.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import yaml

from clawpipe.models import RubricCandidate, RubricCandidateSource

# ---------------------------------------------------------------------------
# Contract → criteria mapping
# ---------------------------------------------------------------------------

# Assertion type → default criterion template
_CONTRACT_CRITERION_MAP: dict[str, dict] = {
    "file_exists": {
        "name": "output-file-produced",
        "description": "Required output file exists",
        "weight": 0.3,
        "threshold": 0.9,
    },
    "contains": {
        "name": "required-content-present",
        "description": "Required content is present in output",
        "weight": 0.35,
        "threshold": 0.8,
    },
    "word_count_min": {
        "name": "length-appropriate",
        "description": "Output meets minimum length requirement",
        "weight": 0.35,
        "threshold": 0.7,
    },
}

# Description keyword → criterion template
_DESCRIPTION_KEYWORD_MAP: dict[str, dict] = {
    "quality": {
        "name": "quality-standard",
        "description": "Output meets quality standards",
        "weight": 0.3,
        "threshold": 0.7,
    },
    "brand": {
        "name": "brand-compliance",
        "description": "Output complies with brand guidelines",
        "weight": 0.25,
        "threshold": 0.8,
    },
    "complete": {
        "name": "completeness",
        "description": "Output is complete and covers all required elements",
        "weight": 0.25,
        "threshold": 0.7,
    },
    "accurate": {
        "name": "accuracy",
        "description": "Output is factually accurate",
        "weight": 0.2,
        "threshold": 0.8,
    },
}


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def map_contract_to_criteria(contract_path: str | Path) -> list[dict]:
    """Load a contract YAML file and map its assertions to rubric criteria.

    Each assertion in the contract's top-level ``assertions`` list is mapped
    to a criterion template based on its ``type`` field.

    Args:
        contract_path: Path to a YAML contract file.

    Returns:
        A list of criterion dicts, each with ``name``, ``description``,
        ``weight``, and ``threshold`` keys.

    Raises:
        FileNotFoundError: If the contract file does not exist.
        ValueError: If the YAML is empty or malformed.
    """
    path = Path(contract_path)
    if not path.exists():
        raise FileNotFoundError(f"Contract file not found: {contract_path}")

    with open(path) as f:
        raw = yaml.safe_load(f)

    if not raw or not isinstance(raw, dict):
        raise ValueError(f"Invalid contract file: {contract_path}")

    assertions = raw.get("assertions", [])
    criteria: list[dict] = []
    seen_names: set[str] = set()

    for assertion in assertions:
        atype = assertion.get("type", "")
        template = _CONTRACT_CRITERION_MAP.get(atype)
        if template is None:
            continue

        criterion = dict(template)
        # Disambiguate names if the same assertion type appears multiple times
        if criterion["name"] in seen_names:
            idx = 2
            while f"{criterion['name']}-{idx}" in seen_names:
                idx += 1
            criterion["name"] = f"{criterion['name']}-{idx}"
        seen_names.add(criterion["name"])
        criteria.append(criterion)

    return criteria


def map_description_to_criteria(description: str) -> list[dict]:
    """Extract rubric criteria from a free-text stage description.

    Scans the description for known keywords and returns matching criteria
    with a lower confidence weight (0.5 base).

    Args:
        description: The stage description text.

    Returns:
        A list of criterion dicts.
    """
    lower_desc = description.lower()
    criteria: list[dict] = []
    seen_names: set[str] = set()

    for keyword, template in _DESCRIPTION_KEYWORD_MAP.items():
        if keyword in lower_desc:
            criterion = dict(template)
            if criterion["name"] not in seen_names:
                seen_names.add(criterion["name"])
                criteria.append(criterion)

    return criteria


def score_confidence(criterion: dict, source: str) -> float:
    """Score the confidence of a criterion based on its derivation source.

    Args:
        criterion: The criterion dict (unused currently but available for
                   future source-specific scoring).
        source: One of ``"contract"``, ``"description"``, or ``"hybrid"``.

    Returns:
        A float confidence score between 0.0 and 1.0.
    """
    confidence_map = {
        "contract": 0.85,
        "description": 0.5,
        "hybrid": 0.7,
    }
    return confidence_map.get(source, 0.5)


def generate_rubric_candidate(
    pipeline_name: str,
    stage_name: str,
    contract_path: str | Path | None = None,
    description: str | None = None,
) -> RubricCandidate:
    """Generate a rubric candidate by combining contract and description criteria.

    If both sources are provided, the source type is ``hybrid`` and criteria
    are merged. Weights are normalized to sum to 1.0.

    Args:
        pipeline_name: The pipeline this rubric belongs to.
        stage_name: The stage within the pipeline.
        contract_path: Optional path to a contract YAML file.
        description: Optional free-text stage description.

    Returns:
        A populated RubricCandidate model.

    Raises:
        ValueError: If neither contract_path nor description is provided.
    """
    if contract_path is None and description is None:
        raise ValueError(
            "At least one of contract_path or description must be provided"
        )

    contract_criteria: list[dict] = []
    description_criteria: list[dict] = []

    if contract_path is not None:
        contract_criteria = map_contract_to_criteria(contract_path)
    if description is not None:
        description_criteria = map_description_to_criteria(description)

    # Determine source type
    has_contract = len(contract_criteria) > 0
    has_description = len(description_criteria) > 0

    if has_contract and has_description:
        source_type = RubricCandidateSource.HYBRID
    elif has_contract:
        source_type = RubricCandidateSource.CONTRACT
    else:
        source_type = RubricCandidateSource.DESCRIPTION

    # Merge criteria (contract first, then description — skip duplicates)
    all_criteria: list[dict] = list(contract_criteria)
    seen_names = {c["name"] for c in all_criteria}
    for c in description_criteria:
        if c["name"] not in seen_names:
            seen_names.add(c["name"])
            all_criteria.append(c)

    # Normalize weights to sum to 1.0
    _normalize_weights(all_criteria)

    # Score confidence per criterion
    confidence_per_criterion: dict[str, float] = {}
    for c in all_criteria:
        # Determine per-criterion source
        c_name = c["name"]
        in_contract = any(cc["name"] == c_name for cc in contract_criteria)
        in_description = any(dc["name"] == c_name for dc in description_criteria)
        if in_contract and in_description:
            c_source = "hybrid"
        elif in_contract:
            c_source = "contract"
        else:
            c_source = "description"
        confidence_per_criterion[c_name] = score_confidence(c, c_source)

    # Overall confidence = mean of per-criterion confidences
    overall_confidence = (
        sum(confidence_per_criterion.values()) / len(confidence_per_criterion)
        if confidence_per_criterion
        else 0.0
    )

    return RubricCandidate(
        source_type=source_type,
        pipeline_name=pipeline_name,
        stage_name=stage_name,
        criteria=all_criteria,
        confidence_per_criterion=confidence_per_criterion,
        overall_confidence=overall_confidence,
        generated_at=datetime.now(tz=timezone.utc).isoformat(),
    )


def stage_rubric(candidate: RubricCandidate, staging_dir: str | Path) -> str:
    """Write a rubric candidate to a YAML file in the staging directory.

    The file is named ``{pipeline_name}-{stage_name}.yaml``.

    Args:
        candidate: The rubric candidate to stage.
        staging_dir: Directory to write the YAML file into.

    Returns:
        The string path of the written file.
    """
    staging = Path(staging_dir)
    staging.mkdir(parents=True, exist_ok=True)

    filename = f"{candidate.pipeline_name}-{candidate.stage_name}.yaml"
    filepath = staging / filename

    output = {
        "source_type": candidate.source_type.value,
        "pipeline_name": candidate.pipeline_name,
        "stage_name": candidate.stage_name,
        "criteria": candidate.criteria,
        "confidence_per_criterion": candidate.confidence_per_criterion,
        "overall_confidence": candidate.overall_confidence,
        "status": candidate.status.value,
        "generated_at": candidate.generated_at,
    }

    with open(filepath, "w") as f:
        yaml.dump(output, f, default_flow_style=False, sort_keys=False)

    return str(filepath)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _normalize_weights(criteria: list[dict]) -> None:
    """Normalize criterion weights in-place so they sum to 1.0."""
    if not criteria:
        return

    total = sum(c["weight"] for c in criteria)
    if total == 0:
        # Distribute equally
        equal_weight = 1.0 / len(criteria)
        for c in criteria:
            c["weight"] = equal_weight
        return

    for c in criteria:
        c["weight"] = c["weight"] / total
