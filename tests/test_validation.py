"""T031 (US3): Failing tests for input validation against JSON Schema.

These tests are written in TDD red phase — clawpipe.validation does not yet exist.
All tests are expected to FAIL until Phase 5 implementation is complete.

Schema fixture: tests/fixtures/schemas/sample-input.json
  Required fields: site_slug (string), pipeline_id (string)
  Optional: dry_run (boolean, default false)
  additionalProperties: false
"""

import json
from pathlib import Path

import pytest

from clawpipe.validation import validate_input

# Resolve the fixtures directory relative to this test file
FIXTURES_DIR = Path(__file__).parent / "fixtures"
SAMPLE_SCHEMA = FIXTURES_DIR / "schemas" / "sample-input.json"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _write_json(path: Path, data: dict) -> Path:
    """Write dict as JSON to path, return path."""
    path.write_text(json.dumps(data))
    return path


# ---------------------------------------------------------------------------
# Happy-path validation
# ---------------------------------------------------------------------------


class TestValidateValidInput:
    def test_validate_valid_input_against_schema(self, tmp_path):
        """A conformant input dict passes without raising."""
        input_file = tmp_path / "input.json"
        _write_json(
            input_file,
            {"site_slug": "ceremonia", "pipeline_id": "run-001"},
        )
        # Should NOT raise
        validate_input(input_path=input_file, schema_path=SAMPLE_SCHEMA)

    def test_validate_valid_input_with_optional_field(self, tmp_path):
        """Optional dry_run field is accepted."""
        input_file = tmp_path / "input.json"
        _write_json(
            input_file,
            {"site_slug": "lumina", "pipeline_id": "run-002", "dry_run": True},
        )
        validate_input(input_path=input_file, schema_path=SAMPLE_SCHEMA)


# ---------------------------------------------------------------------------
# Invalid input
# ---------------------------------------------------------------------------


class TestValidateInvalidInput:
    def test_validate_invalid_input_missing_required(self, tmp_path):
        """Input missing required 'site_slug' raises ValidationError."""
        from clawpipe.validation import ValidationError

        input_file = tmp_path / "input.json"
        _write_json(input_file, {"pipeline_id": "run-001"})  # site_slug missing

        with pytest.raises(ValidationError) as exc_info:
            validate_input(input_path=input_file, schema_path=SAMPLE_SCHEMA)

        # Error message should name the missing field
        assert "site_slug" in str(exc_info.value).lower() or "required" in str(exc_info.value).lower()

    def test_validate_invalid_input_wrong_type(self, tmp_path):
        """site_slug must be a string — integer raises ValidationError."""
        from clawpipe.validation import ValidationError

        input_file = tmp_path / "input.json"
        _write_json(input_file, {"site_slug": 42, "pipeline_id": "run-001"})

        with pytest.raises(ValidationError):
            validate_input(input_path=input_file, schema_path=SAMPLE_SCHEMA)

    def test_validate_additional_properties_rejected(self, tmp_path):
        """additionalProperties: false — extra keys raise ValidationError."""
        from clawpipe.validation import ValidationError

        input_file = tmp_path / "input.json"
        _write_json(
            input_file,
            {
                "site_slug": "ceremonia",
                "pipeline_id": "run-001",
                "unexpected_field": "should_be_rejected",
            },
        )

        with pytest.raises(ValidationError):
            validate_input(input_path=input_file, schema_path=SAMPLE_SCHEMA)

    def test_validate_pattern_mismatch(self, tmp_path):
        """site_slug pattern ^[a-zA-Z0-9_-]+$ — spaces raise ValidationError."""
        from clawpipe.validation import ValidationError

        input_file = tmp_path / "input.json"
        _write_json(input_file, {"site_slug": "invalid slug!", "pipeline_id": "run-001"})

        with pytest.raises(ValidationError):
            validate_input(input_path=input_file, schema_path=SAMPLE_SCHEMA)


# ---------------------------------------------------------------------------
# File / schema path errors
# ---------------------------------------------------------------------------


class TestValidateFileErrors:
    def test_validate_non_existent_schema_file(self, tmp_path):
        """Schema file path doesn't exist → FileNotFoundError."""
        input_file = tmp_path / "input.json"
        _write_json(input_file, {"site_slug": "x", "pipeline_id": "y"})

        missing_schema = tmp_path / "nonexistent-schema.json"

        with pytest.raises(FileNotFoundError):
            validate_input(input_path=input_file, schema_path=missing_schema)

    def test_validate_non_existent_input_file(self, tmp_path):
        """Input file path doesn't exist → FileNotFoundError."""
        missing_input = tmp_path / "nonexistent-input.json"

        with pytest.raises(FileNotFoundError):
            validate_input(input_path=missing_input, schema_path=SAMPLE_SCHEMA)

    def test_validate_malformed_schema(self, tmp_path):
        """Schema file contains invalid JSON → ValueError."""
        bad_schema = tmp_path / "bad-schema.json"
        bad_schema.write_text("{ this is not valid JSON !!!")

        input_file = tmp_path / "input.json"
        _write_json(input_file, {"site_slug": "x", "pipeline_id": "y"})

        with pytest.raises(ValueError):
            validate_input(input_path=input_file, schema_path=bad_schema)

    def test_validate_input_not_json_parseable(self, tmp_path):
        """Input file is not valid JSON → ValueError."""
        input_file = tmp_path / "input.txt"
        input_file.write_text("not json at all: {broken")

        with pytest.raises(ValueError):
            validate_input(input_path=input_file, schema_path=SAMPLE_SCHEMA)


# ---------------------------------------------------------------------------
# Edge cases
# ---------------------------------------------------------------------------


class TestValidateEdgeCases:
    def test_validate_empty_object_missing_required(self, tmp_path):
        """Empty JSON object {} is missing both required fields."""
        from clawpipe.validation import ValidationError

        input_file = tmp_path / "input.json"
        _write_json(input_file, {})

        with pytest.raises(ValidationError):
            validate_input(input_path=input_file, schema_path=SAMPLE_SCHEMA)

    def test_validate_returns_none_on_success(self, tmp_path):
        """validate_input returns None (or passes silently) on valid input."""
        input_file = tmp_path / "input.json"
        _write_json(input_file, {"site_slug": "test-site", "pipeline_id": "run-999"})

        result = validate_input(input_path=input_file, schema_path=SAMPLE_SCHEMA)
        # Either returns None or a truthy result — must not raise
        assert result is None or result

    def test_validate_accepts_path_strings_as_well_as_path_objects(self, tmp_path):
        """validate_input works with string paths as well as Path objects."""
        input_file = tmp_path / "input.json"
        _write_json(input_file, {"site_slug": "site", "pipeline_id": "run-007"})

        # Pass as strings, not Path objects
        validate_input(input_path=str(input_file), schema_path=str(SAMPLE_SCHEMA))
