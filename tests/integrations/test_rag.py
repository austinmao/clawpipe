"""Tests for the RAG integration module."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from clawpipe.integrations.rag import (
    retrieve_context,
    retrieve_from_lessons,
    retrieve_from_mem0,
    update_helpfulness,
    validate_retrieval,
)
from clawpipe.models import RAGChunk

# ---------------------------------------------------------------------------
# retrieve_from_mem0
# ---------------------------------------------------------------------------


class TestRetrieveFromMem0:
    def test_returns_rag_chunks_from_mem0(self):
        """Mem0 results are converted to RAGChunk objects with source='mem0'."""
        mock_results = [
            {"id": "mem0-1", "memory": "Rate limit on stage-one", "score": 0.85},
            {"id": "mem0-2", "memory": "Timeout on stage-two", "score": 0.72},
        ]
        with patch("clawpipe.integrations.mem0.search_lessons", return_value=mock_results):
            chunks = retrieve_from_mem0("rate limit", "test-pipeline")

        assert len(chunks) == 2
        assert all(isinstance(c, RAGChunk) for c in chunks)
        assert all(c.source == "mem0" for c in chunks)
        assert chunks[0].content == "Rate limit on stage-one"
        assert chunks[0].relevance_score == 0.85

    def test_default_score_when_no_score_field(self):
        """Results without a 'score' field get default score of 0.7."""
        mock_results = [
            {"id": "mem0-1", "memory": "Some lesson without score"},
        ]
        with patch("clawpipe.integrations.mem0.search_lessons", return_value=mock_results):
            chunks = retrieve_from_mem0("query", "pipeline")

        assert len(chunks) == 1
        assert chunks[0].relevance_score == 0.7

    def test_threshold_filters_low_score_results(self):
        """Results below threshold are excluded."""
        mock_results = [
            {"id": "mem0-1", "memory": "High relevance", "score": 0.9},
            {"id": "mem0-2", "memory": "Low relevance", "score": 0.3},
        ]
        with patch("clawpipe.integrations.mem0.search_lessons", return_value=mock_results):
            chunks = retrieve_from_mem0("query", "pipeline", threshold=0.5)

        assert len(chunks) == 1
        assert chunks[0].content == "High relevance"

    def test_graceful_degradation_on_none_result(self):
        """When search_lessons returns None, return empty list."""
        with patch("clawpipe.integrations.mem0.search_lessons", return_value=None):
            chunks = retrieve_from_mem0("query", "pipeline")

        assert chunks == []

    def test_graceful_degradation_on_exception(self):
        """When search_lessons raises, return empty list."""
        with patch(
            "clawpipe.integrations.mem0.search_lessons",
            side_effect=Exception("Connection refused"),
        ):
            chunks = retrieve_from_mem0("query", "pipeline")

        assert chunks == []

    def test_metadata_excludes_memory_and_score_keys(self):
        """Metadata contains extra fields but not 'memory' or 'score'."""
        mock_results = [
            {"id": "mem0-1", "memory": "lesson", "score": 0.8, "extra_key": "value"},
        ]
        with patch("clawpipe.integrations.mem0.search_lessons", return_value=mock_results):
            chunks = retrieve_from_mem0("query", "pipeline")

        assert "extra_key" in chunks[0].metadata
        assert "memory" not in chunks[0].metadata
        assert "score" not in chunks[0].metadata


# ---------------------------------------------------------------------------
# retrieve_from_lessons
# ---------------------------------------------------------------------------


class TestRetrieveFromLessons:
    def test_reads_from_error_frequency_jsonl(self, tmp_path: Path):
        """Reads matching entries from error-frequency.jsonl."""
        freq_file = tmp_path / "error-frequency.jsonl"
        entries = [
            {"signature": "rate_limit:ext", "pipeline_type": "campaign", "ts": "2026-03-24T10:00:00Z"},
            {"signature": "rate_limit:ext", "pipeline_type": "campaign", "ts": "2026-03-24T11:00:00Z"},
            {"signature": "timeout:api", "pipeline_type": "campaign", "ts": "2026-03-24T12:00:00Z"},
            {"signature": "other_error", "pipeline_type": "other-pipeline", "ts": "2026-03-24T13:00:00Z"},
        ]
        with freq_file.open("w") as f:
            for e in entries:
                f.write(json.dumps(e) + "\n")

        chunks = retrieve_from_lessons(tmp_path, "campaign")

        assert len(chunks) == 2
        assert all(c.source == "lessons" for c in chunks)
        # rate_limit:ext has count 2 (max), timeout:api has count 1
        rate_limit_chunk = next(c for c in chunks if "rate_limit" in c.content)
        assert rate_limit_chunk.relevance_score == 1.0
        assert rate_limit_chunk.metadata["count"] == 2

    def test_returns_empty_when_no_file(self, tmp_path: Path):
        """Returns empty list when error-frequency.jsonl doesn't exist."""
        chunks = retrieve_from_lessons(tmp_path, "campaign")
        assert chunks == []

    def test_threshold_filters_low_frequency(self, tmp_path: Path):
        """Low-frequency entries are filtered out by threshold."""
        freq_file = tmp_path / "error-frequency.jsonl"
        # 10 entries for sig-a, 1 for sig-b → sig-b score = 0.1
        entries = [{"signature": "sig-a", "pipeline_type": "p", "ts": "t"}] * 10
        entries.append({"signature": "sig-b", "pipeline_type": "p", "ts": "t"})
        with freq_file.open("w") as f:
            for e in entries:
                f.write(json.dumps(e) + "\n")

        chunks = retrieve_from_lessons(tmp_path, "p", threshold=0.5)

        assert len(chunks) == 1
        assert "sig-a" in chunks[0].content


# ---------------------------------------------------------------------------
# retrieve_context
# ---------------------------------------------------------------------------


class TestRetrieveContext:
    def test_aggregates_from_multiple_sources(self, tmp_path: Path):
        """Combines results from mem0 and lessons sources."""
        # Set up lessons
        freq_file = tmp_path / "error-frequency.jsonl"
        with freq_file.open("w") as f:
            f.write(json.dumps({"signature": "lesson-sig", "pipeline_type": "test-pipe", "ts": "t"}) + "\n")

        mock_mem0_results = [
            {"memory": "mem0 lesson", "score": 0.9},
        ]
        with patch("clawpipe.integrations.mem0.search_lessons", return_value=mock_mem0_results):
            chunks = retrieve_context(
                stage_name="stage-one",
                pipeline_name="test-pipe",
                sources=["mem0", "lessons"],
                threshold=0.5,
                lessons_dir=tmp_path,
            )

        assert len(chunks) == 2
        sources = {c.source for c in chunks}
        assert sources == {"mem0", "lessons"}

    def test_returns_top_5_sorted_by_relevance(self):
        """Returns at most 5 chunks sorted by relevance_score descending."""
        mock_results = [
            {"memory": f"lesson-{i}", "score": i * 0.1} for i in range(1, 9)
        ]
        with patch("clawpipe.integrations.mem0.search_lessons", return_value=mock_results):
            chunks = retrieve_context(
                stage_name="stage",
                pipeline_name="pipe",
                sources=["mem0"],
                threshold=0.0,
            )

        assert len(chunks) == 5
        scores = [c.relevance_score for c in chunks]
        assert scores == sorted(scores, reverse=True)

    def test_unknown_source_ignored(self):
        """Unknown source names are silently ignored."""
        chunks = retrieve_context(
            stage_name="stage",
            pipeline_name="pipe",
            sources=["unknown_source"],
        )
        assert chunks == []

    def test_lessons_dir_none_skips_lessons(self):
        """When lessons_dir is None, lessons source is skipped."""
        with patch("clawpipe.integrations.mem0.search_lessons", return_value=[]):
            chunks = retrieve_context(
                stage_name="stage",
                pipeline_name="pipe",
                sources=["mem0", "lessons"],
                lessons_dir=None,
            )

        assert chunks == []


# ---------------------------------------------------------------------------
# v0.5.0: validate_retrieval
# ---------------------------------------------------------------------------


class TestValidateRetrieval:
    def test_filters_stale_chunks(self):
        """Chunks with ts older than max_age_days are removed."""
        now = datetime.now(tz=timezone.utc)
        old_ts = (now - timedelta(days=60)).isoformat()
        fresh_ts = (now - timedelta(days=5)).isoformat()

        chunks = [
            RAGChunk(source="mem0", content="old chunk", relevance_score=0.9,
                     metadata={"ts": old_ts}),
            RAGChunk(source="lessons", content="fresh chunk", relevance_score=0.8,
                     metadata={"ts": fresh_ts}),
        ]

        result = validate_retrieval(chunks, max_age_days=30)

        assert len(result) == 1
        assert result[0].content == "fresh chunk"

    def test_keeps_chunks_without_ts(self):
        """Chunks without a ts metadata field are always kept."""
        chunks = [
            RAGChunk(source="mem0", content="no ts", relevance_score=0.7,
                     metadata={"other": "data"}),
            RAGChunk(source="lessons", content="empty ts", relevance_score=0.6,
                     metadata={"ts": ""}),
        ]

        result = validate_retrieval(chunks, max_age_days=30)

        assert len(result) == 2

    def test_keeps_all_fresh_chunks(self):
        """All fresh chunks pass validation unchanged."""
        now = datetime.now(tz=timezone.utc)
        chunks = [
            RAGChunk(source="mem0", content=f"chunk-{i}", relevance_score=0.8,
                     metadata={"ts": (now - timedelta(days=i)).isoformat()})
            for i in range(5)
        ]

        result = validate_retrieval(chunks, max_age_days=30)

        assert len(result) == 5

    def test_unparseable_ts_kept(self):
        """Chunks with an unparseable ts are kept (not silently dropped)."""
        chunks = [
            RAGChunk(source="mem0", content="bad ts", relevance_score=0.9,
                     metadata={"ts": "not-a-date"}),
        ]

        result = validate_retrieval(chunks, max_age_days=30)

        assert len(result) == 1


# ---------------------------------------------------------------------------
# v0.5.0: update_helpfulness
# ---------------------------------------------------------------------------


class TestUpdateHelpfulness:
    def test_creates_new_entry(self, tmp_path: Path):
        """First call for a chunk_id creates an entry with usage_count=1."""
        update_helpfulness("chunk-001", helpful=True, store_path=tmp_path)

        helpfulness_file = tmp_path / "helpfulness.jsonl"
        assert helpfulness_file.exists()

        entries = []
        with helpfulness_file.open() as f:
            for line in f:
                entries.append(json.loads(line.strip()))

        assert len(entries) == 1
        assert entries[0]["chunk_id"] == "chunk-001"
        assert entries[0]["usage_count"] == 1
        assert entries[0]["helpful_count"] == 1

    def test_increments_existing_entry(self, tmp_path: Path):
        """Calling twice increments usage_count and helpful_count correctly."""
        update_helpfulness("chunk-002", helpful=True, store_path=tmp_path)
        update_helpfulness("chunk-002", helpful=False, store_path=tmp_path)

        helpfulness_file = tmp_path / "helpfulness.jsonl"
        entries = []
        with helpfulness_file.open() as f:
            for line in f:
                entries.append(json.loads(line.strip()))

        assert len(entries) == 1
        assert entries[0]["chunk_id"] == "chunk-002"
        assert entries[0]["usage_count"] == 2
        assert entries[0]["helpful_count"] == 1  # only first was helpful

    def test_tracks_multiple_chunks(self, tmp_path: Path):
        """Multiple chunk_ids are tracked independently."""
        update_helpfulness("a", helpful=True, store_path=tmp_path)
        update_helpfulness("b", helpful=False, store_path=tmp_path)
        update_helpfulness("a", helpful=True, store_path=tmp_path)

        helpfulness_file = tmp_path / "helpfulness.jsonl"
        entries = {}
        with helpfulness_file.open() as f:
            for line in f:
                rec = json.loads(line.strip())
                entries[rec["chunk_id"]] = rec

        assert entries["a"]["usage_count"] == 2
        assert entries["a"]["helpful_count"] == 2
        assert entries["b"]["usage_count"] == 1
        assert entries["b"]["helpful_count"] == 0


# ---------------------------------------------------------------------------
# US7: retrieve_context with max_age_days
# ---------------------------------------------------------------------------


class TestRetrieveContextMaxAge:
    def test_max_age_days_filters_stale_chunks(self, tmp_path: Path):
        """retrieve_context with max_age_days filters chunks older than threshold."""
        now = datetime.now(tz=timezone.utc)
        old_ts = (now - timedelta(days=60)).isoformat()
        fresh_ts = (now - timedelta(days=5)).isoformat()

        freq_file = tmp_path / "error-frequency.jsonl"
        entries = [
            {"signature": "old-sig", "pipeline_type": "test-pipe", "ts": old_ts},
            {"signature": "fresh-sig", "pipeline_type": "test-pipe", "ts": fresh_ts},
        ]
        with freq_file.open("w") as f:
            for e in entries:
                f.write(json.dumps(e) + "\n")

        chunks = retrieve_context(
            stage_name="stage",
            pipeline_name="test-pipe",
            sources=["lessons"],
            threshold=0.0,
            lessons_dir=tmp_path,
            max_age_days=30,
        )

        # Only the fresh chunk should remain
        assert len(chunks) == 1
        assert "fresh-sig" in chunks[0].content

    def test_max_age_days_default_keeps_recent(self, tmp_path: Path):
        """Default max_age_days=30 keeps chunks from the last 30 days."""
        now = datetime.now(tz=timezone.utc)
        recent_ts = (now - timedelta(days=10)).isoformat()

        freq_file = tmp_path / "error-frequency.jsonl"
        with freq_file.open("w") as f:
            f.write(json.dumps({"signature": "recent", "pipeline_type": "p", "ts": recent_ts}) + "\n")

        chunks = retrieve_context(
            stage_name="s",
            pipeline_name="p",
            sources=["lessons"],
            threshold=0.0,
            lessons_dir=tmp_path,
        )

        assert len(chunks) == 1


# ---------------------------------------------------------------------------
# US7: retrieve_from_lessons with lesson_types filter
# ---------------------------------------------------------------------------


class TestRetrieveFromLessonsTyped:
    def test_lesson_types_filter(self, tmp_path: Path):
        """Only entries matching specified lesson_types are returned."""
        freq_file = tmp_path / "error-frequency.jsonl"
        entries = [
            {"signature": "timeout-sig", "pipeline_type": "p", "ts": "t", "lesson_type": "performance"},
            {"signature": "perm-sig", "pipeline_type": "p", "ts": "t", "lesson_type": "constraint"},
            {"signature": "other-sig", "pipeline_type": "p", "ts": "t", "lesson_type": "error"},
        ]
        with freq_file.open("w") as f:
            for e in entries:
                f.write(json.dumps(e) + "\n")

        chunks = retrieve_from_lessons(tmp_path, "p", threshold=0.0, lesson_types=["performance"])

        assert len(chunks) == 1
        assert "timeout-sig" in chunks[0].content

    def test_lesson_types_none_returns_all(self, tmp_path: Path):
        """When lesson_types is None, all entries are returned."""
        freq_file = tmp_path / "error-frequency.jsonl"
        entries = [
            {"signature": "sig-a", "pipeline_type": "p", "ts": "t", "lesson_type": "performance"},
            {"signature": "sig-b", "pipeline_type": "p", "ts": "t", "lesson_type": "error"},
        ]
        with freq_file.open("w") as f:
            for e in entries:
                f.write(json.dumps(e) + "\n")

        chunks = retrieve_from_lessons(tmp_path, "p", threshold=0.0, lesson_types=None)

        assert len(chunks) == 2

    def test_lesson_types_multiple_values(self, tmp_path: Path):
        """Multiple lesson_types filter to matching entries."""
        freq_file = tmp_path / "error-frequency.jsonl"
        entries = [
            {"signature": "s1", "pipeline_type": "p", "ts": "t", "lesson_type": "performance"},
            {"signature": "s2", "pipeline_type": "p", "ts": "t", "lesson_type": "constraint"},
            {"signature": "s3", "pipeline_type": "p", "ts": "t", "lesson_type": "error"},
        ]
        with freq_file.open("w") as f:
            for e in entries:
                f.write(json.dumps(e) + "\n")

        chunks = retrieve_from_lessons(
            tmp_path, "p", threshold=0.0, lesson_types=["performance", "constraint"]
        )

        assert len(chunks) == 2
        contents = " ".join(c.content for c in chunks)
        assert "s1" in contents
        assert "s2" in contents
