"""Tests for US7 — Auto-rubric generation from contracts and descriptions.

Covers: map_contract_to_criteria, map_description_to_criteria,
score_confidence, generate_rubric_candidate, stage_rubric,
weight normalization, and edge cases.
"""

import pytest
import yaml

from clawpipe.models import RubricCandidate, RubricCandidateSource, RubricCandidateStatus
from clawpipe.rubric_gen import (
    generate_rubric_candidate,
    map_contract_to_criteria,
    map_description_to_criteria,
    score_confidence,
    stage_rubric,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def contract_yaml(tmp_path):
    """A contract YAML file with file_exists, contains, and word_count_min."""
    contract = {
        "assertions": [
            {"type": "file_exists", "path": "output.md"},
            {"type": "contains", "pattern": "## Summary"},
            {"type": "word_count_min", "min": 500},
        ],
    }
    path = tmp_path / "contract.yaml"
    path.write_text(yaml.dump(contract))
    return path


@pytest.fixture
def minimal_contract_yaml(tmp_path):
    """A contract YAML file with a single file_exists assertion."""
    contract = {
        "assertions": [
            {"type": "file_exists", "path": "report.pdf"},
        ],
    }
    path = tmp_path / "minimal-contract.yaml"
    path.write_text(yaml.dump(contract))
    return path


# ---------------------------------------------------------------------------
# map_contract_to_criteria
# ---------------------------------------------------------------------------


def test_map_contract_to_criteria_file_exists(contract_yaml):
    """file_exists assertion maps to 'output-file-produced' criterion."""
    criteria = map_contract_to_criteria(contract_yaml)
    names = [c["name"] for c in criteria]
    assert "output-file-produced" in names

    file_c = next(c for c in criteria if c["name"] == "output-file-produced")
    assert file_c["description"] == "Required output file exists"
    assert file_c["threshold"] == 0.9


def test_map_contract_to_criteria_contains(contract_yaml):
    """contains assertion maps to 'required-content-present' criterion."""
    criteria = map_contract_to_criteria(contract_yaml)
    names = [c["name"] for c in criteria]
    assert "required-content-present" in names


def test_map_contract_to_criteria_word_count(contract_yaml):
    """word_count_min assertion maps to 'length-appropriate' criterion."""
    criteria = map_contract_to_criteria(contract_yaml)
    names = [c["name"] for c in criteria]
    assert "length-appropriate" in names


def test_map_contract_to_criteria_all_three(contract_yaml):
    """All three assertion types produce three criteria."""
    criteria = map_contract_to_criteria(contract_yaml)
    assert len(criteria) == 3


def test_map_contract_to_criteria_file_not_found(tmp_path):
    """Raises FileNotFoundError for a non-existent contract."""
    with pytest.raises(FileNotFoundError, match="Contract file not found"):
        map_contract_to_criteria(tmp_path / "missing.yaml")


def test_map_contract_to_criteria_unknown_assertion_type(tmp_path):
    """Unknown assertion types are silently skipped."""
    contract = {"assertions": [{"type": "unknown_check", "value": 42}]}
    path = tmp_path / "unknown.yaml"
    path.write_text(yaml.dump(contract))
    criteria = map_contract_to_criteria(path)
    assert criteria == []


# ---------------------------------------------------------------------------
# map_description_to_criteria
# ---------------------------------------------------------------------------


def test_map_description_quality_keyword():
    """'quality' keyword produces a quality-standard criterion."""
    criteria = map_description_to_criteria("Ensure output quality is high")
    names = [c["name"] for c in criteria]
    assert "quality-standard" in names


def test_map_description_brand_keyword():
    """'brand' keyword produces a brand-compliance criterion."""
    criteria = map_description_to_criteria("Must match brand voice and tone")
    names = [c["name"] for c in criteria]
    assert "brand-compliance" in names


def test_map_description_complete_keyword():
    """'complete' keyword produces a completeness criterion."""
    criteria = map_description_to_criteria("The output must be complete and thorough")
    names = [c["name"] for c in criteria]
    assert "completeness" in names


def test_map_description_no_keywords():
    """No matching keywords returns an empty list."""
    criteria = map_description_to_criteria("Just do the thing")
    assert criteria == []


def test_map_description_multiple_keywords():
    """Multiple keywords produce multiple criteria."""
    criteria = map_description_to_criteria(
        "Ensure quality and brand compliance with complete coverage"
    )
    assert len(criteria) >= 3


# ---------------------------------------------------------------------------
# score_confidence
# ---------------------------------------------------------------------------


def test_score_confidence_contract():
    """Contract-derived criteria get 0.85 confidence."""
    assert score_confidence({}, "contract") == 0.85


def test_score_confidence_description():
    """Description-derived criteria get 0.5 confidence."""
    assert score_confidence({}, "description") == 0.5


def test_score_confidence_hybrid():
    """Hybrid criteria get 0.7 confidence."""
    assert score_confidence({}, "hybrid") == 0.7


def test_score_confidence_unknown_source():
    """Unknown source falls back to 0.5."""
    assert score_confidence({}, "magic") == 0.5


# ---------------------------------------------------------------------------
# generate_rubric_candidate
# ---------------------------------------------------------------------------


def test_generate_rubric_candidate_from_contract(contract_yaml):
    """Contract-only candidate has source_type CONTRACT."""
    candidate = generate_rubric_candidate(
        "my-pipeline", "stage-1", contract_path=contract_yaml
    )
    assert isinstance(candidate, RubricCandidate)
    assert candidate.source_type == RubricCandidateSource.CONTRACT
    assert candidate.pipeline_name == "my-pipeline"
    assert candidate.stage_name == "stage-1"
    assert len(candidate.criteria) == 3
    assert candidate.status == RubricCandidateStatus.DRAFT


def test_generate_rubric_candidate_from_description():
    """Description-only candidate has source_type DESCRIPTION."""
    candidate = generate_rubric_candidate(
        "my-pipeline", "stage-1", description="Ensure quality output"
    )
    assert candidate.source_type == RubricCandidateSource.DESCRIPTION
    assert len(candidate.criteria) >= 1


def test_generate_rubric_candidate_hybrid(contract_yaml):
    """Both sources produce a HYBRID candidate."""
    candidate = generate_rubric_candidate(
        "my-pipeline",
        "stage-1",
        contract_path=contract_yaml,
        description="Ensure quality and brand compliance",
    )
    assert candidate.source_type == RubricCandidateSource.HYBRID
    # Contract criteria + description-only criteria (no duplicates)
    assert len(candidate.criteria) >= 3


def test_generate_rubric_candidate_weights_normalized(contract_yaml):
    """Criteria weights sum to 1.0 after normalization."""
    candidate = generate_rubric_candidate(
        "my-pipeline", "stage-1", contract_path=contract_yaml
    )
    total_weight = sum(c["weight"] for c in candidate.criteria)
    assert total_weight == pytest.approx(1.0, abs=0.01)


def test_generate_rubric_candidate_confidence_per_criterion(contract_yaml):
    """Each criterion has a confidence score in the mapping."""
    candidate = generate_rubric_candidate(
        "my-pipeline", "stage-1", contract_path=contract_yaml
    )
    for c in candidate.criteria:
        assert c["name"] in candidate.confidence_per_criterion
        assert 0.0 <= candidate.confidence_per_criterion[c["name"]] <= 1.0


def test_generate_rubric_candidate_overall_confidence(contract_yaml):
    """Overall confidence is the mean of per-criterion confidences."""
    candidate = generate_rubric_candidate(
        "my-pipeline", "stage-1", contract_path=contract_yaml
    )
    expected = sum(candidate.confidence_per_criterion.values()) / len(
        candidate.confidence_per_criterion
    )
    assert candidate.overall_confidence == pytest.approx(expected, abs=0.01)


def test_generate_rubric_candidate_no_sources():
    """Raises ValueError when neither contract nor description is given."""
    with pytest.raises(ValueError, match="At least one of"):
        generate_rubric_candidate("p", "s")


# ---------------------------------------------------------------------------
# stage_rubric
# ---------------------------------------------------------------------------


def test_stage_rubric_writes_file(tmp_path, contract_yaml):
    """stage_rubric writes a YAML file to the staging directory."""
    candidate = generate_rubric_candidate(
        "demo-pipeline", "copy-stage", contract_path=contract_yaml
    )
    staging_dir = tmp_path / "staging"
    path = stage_rubric(candidate, staging_dir)

    assert path.endswith("demo-pipeline-copy-stage.yaml")

    with open(path) as f:
        data = yaml.safe_load(f)

    assert data["pipeline_name"] == "demo-pipeline"
    assert data["stage_name"] == "copy-stage"
    assert data["source_type"] == "contract"
    assert data["status"] == "draft"
    assert isinstance(data["criteria"], list)


def test_stage_rubric_creates_directory(tmp_path, contract_yaml):
    """stage_rubric creates the staging directory if it doesn't exist."""
    candidate = generate_rubric_candidate(
        "pipe", "stage", contract_path=contract_yaml
    )
    deep_dir = tmp_path / "a" / "b" / "c"
    path = stage_rubric(candidate, deep_dir)
    assert deep_dir.exists()
    assert path.endswith("pipe-stage.yaml")
