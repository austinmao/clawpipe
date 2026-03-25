"""Input validation against JSON Schema for ClawPipe pipeline stage inputs."""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema


class ValidationError(Exception):
    """Raised when input data does not conform to the expected JSON Schema."""


def validate_input(
    input_path: str | Path,
    schema_path: str | Path,
) -> None:
    """Validate a JSON input file against a JSON Schema file.

    Args:
        input_path: Path to the JSON input file to validate.
        schema_path: Path to the JSON Schema file.

    Raises:
        FileNotFoundError: If input_path or schema_path does not exist.
        ValueError: If schema_path or input_path contains invalid JSON.
        ValidationError: If the input data does not conform to the schema.
    """
    input_path = Path(input_path)
    schema_path = Path(schema_path)

    # Check both files exist — input first, then schema
    if not input_path.exists():
        raise FileNotFoundError(f"Input file not found: {input_path}")

    if not schema_path.exists():
        raise FileNotFoundError(f"Schema file not found: {schema_path}")

    # Load schema
    try:
        with open(schema_path) as f:
            schema = json.load(f)
    except json.JSONDecodeError as e:
        raise ValueError(f"Invalid schema JSON: {e}") from e

    # Load input data
    try:
        with open(input_path) as f:
            data = json.load(f)
    except json.JSONDecodeError as e:
        raise ValueError(f"Input file is not valid JSON: {e}") from e

    # Validate against schema
    try:
        jsonschema.validate(instance=data, schema=schema)
    except jsonschema.ValidationError as e:
        raise ValidationError(str(e.message)) from e
