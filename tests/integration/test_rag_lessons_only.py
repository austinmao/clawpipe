"""Spec-130: positive coverage for retrieve_context(sources=['lessons']) post-Mem0 removal."""
from __future__ import annotations
import json
from datetime import datetime, timezone
from pathlib import Path

from clawpipe.integrations.rag import retrieve_context


def test_retrieve_context_lessons_only_returns_chunks(tmp_path: Path):
    """Lessons-only source returns chunks sorted by relevance, all source='lessons'."""
    freq_file = tmp_path / "error-frequency.jsonl"
    # Spec-130 codex-gate Pass 3 fix: use fresh timestamps so stale filter doesn't drop them
    fresh_ts = datetime.now(timezone.utc).isoformat()
    entries = [
        {"signature": "high_freq", "pipeline_type": "test-pipe", "ts": fresh_ts},
        {"signature": "high_freq", "pipeline_type": "test-pipe", "ts": fresh_ts},
        {"signature": "high_freq", "pipeline_type": "test-pipe", "ts": fresh_ts},
        {"signature": "low_freq", "pipeline_type": "test-pipe", "ts": fresh_ts},
    ]
    with freq_file.open("w") as f:
        for e in entries:
            f.write(json.dumps(e) + "\n")

    chunks = retrieve_context(
        stage_name="x",
        pipeline_name="test-pipe",
        sources=["lessons"],
        threshold=0.0,
        lessons_dir=tmp_path,
        max_age_days=10000,
    )

    assert len(chunks) >= 1, "expected lessons-only retrieval to return chunks"
    assert all(c.source == "lessons" for c in chunks)
    scores = [c.relevance_score for c in chunks]
    assert scores == sorted(scores, reverse=True)
    assert "high_freq" in chunks[0].content


def test_retrieve_context_lessons_empty_when_no_lessons_dir():
    chunks = retrieve_context(
        stage_name="x", pipeline_name="test-pipe",
        sources=["lessons"], lessons_dir=None,
    )
    assert chunks == []
