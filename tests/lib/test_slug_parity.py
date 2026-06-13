"""Cross-language slug parity tests — spec 179 T010.

Loads the golden vectors from specs/179-photo-ingestion/golden-slug-vectors.json
and asserts that register_r2.build_slug produces the expected output for every
vector.  The same vectors are tested by the TypeScript counterpart in
web/tests/lib/slug-parity.test.ts.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from clawpipe.stages.register_r2 import build_slug

# Path is relative to this file: tests/lib/ → ../../../../specs/179-photo-ingestion/
VECTORS_PATH = (
    Path(__file__).parent.parent.parent.parent
    / "specs"
    / "179-photo-ingestion"
    / "golden-slug-vectors.json"
)


def load_vectors() -> list[dict]:
    with VECTORS_PATH.open(encoding="utf-8") as fh:
        return json.load(fh)


@pytest.mark.parametrize(
    "vector",
    load_vectors(),
    ids=[v["_comment"] for v in load_vectors()],
)
def test_build_slug_matches_golden_vector(vector: dict) -> None:
    result = build_slug(vector["source_id"], vector["filename"])
    assert result == vector["expected_slug"], (
        f"slug mismatch for source_id={vector['source_id']!r} "
        f"filename={vector['filename']!r}\n"
        f"  expected: {vector['expected_slug']!r}\n"
        f"  got:      {result!r}"
    )
