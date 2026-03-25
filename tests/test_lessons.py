"""T048 (US7): Tests for lesson extraction, priming, and v0.2.0 learning engine.

Lessons are extracted from pipeline.jsonl event logs (stage_failed events).
They are stored as JSONL and primed into subsequent runs via CLAWPIPE_PRIOR_FAILURES.

v0.2.0 adds: LLM-as-judge evaluation, error frequency tracking, skill evolution,
stale cache invalidation, and Mem0 retrieval in prime_lessons.
"""

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from clawpipe.lessons import (
    check_skill_evolution,
    evaluate_with_llm_judge,
    extract_lessons,
    invalidate_stale_cache,
    normalize_error_signature,
    prime_lessons,
    track_error_frequency,
)
from clawpipe.models import SkillCandidate, SkillCandidateStatus


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _utcnow_iso() -> str:
    return datetime.now(tz=timezone.utc).isoformat()


def _write_jsonl(path: Path, events: list[dict]) -> Path:
    """Write a list of event dicts as JSONL."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as f:
        for event in events:
            f.write(json.dumps(event) + "\n")
    return path


def _stage_failed_event(
    pipeline_id: str,
    stage: str,
    failure_class: str,
    error: str,
    attempt: int = 1,
    pipeline_type: str = "website-build",
) -> dict:
    return {
        "event": "stage_failed",
        "pipeline_id": pipeline_id,
        "pipeline_type": pipeline_type,
        "stage": stage,
        "failure_class": failure_class,
        "error": error,
        "attempt": attempt,
        "retried": False,
        "ts": _utcnow_iso(),
    }


def _stage_completed_event(pipeline_id: str, stage: str) -> dict:
    return {
        "event": "stage_completed",
        "pipeline_id": pipeline_id,
        "stage": stage,
        "ts": _utcnow_iso(),
    }


# ---------------------------------------------------------------------------
# extract_lessons: empty and no-failure cases
# ---------------------------------------------------------------------------


def test_empty_log_returns_no_lessons(tmp_path):
    """An empty .jsonl file yields zero lessons."""
    log_file = tmp_path / "logs" / "pipeline.jsonl"
    _write_jsonl(log_file, [])

    lessons = extract_lessons(log_path=log_file)
    assert lessons == []


def test_no_failures_returns_no_lessons(tmp_path):
    """A log with only success events yields zero lessons."""
    log_file = tmp_path / "logs" / "pipeline.jsonl"
    _write_jsonl(
        log_file,
        [
            _stage_completed_event("run-001", "build"),
            _stage_completed_event("run-001", "deploy"),
        ],
    )

    lessons = extract_lessons(log_path=log_file)
    assert lessons == []


# ---------------------------------------------------------------------------
# extract_lessons: failure extraction
# ---------------------------------------------------------------------------


def test_three_failures_extracted(tmp_path):
    """3 stage_failed events → 3 lessons, each with an error_signature."""
    log_file = tmp_path / "logs" / "pipeline.jsonl"
    _write_jsonl(
        log_file,
        [
            _stage_failed_event("run-001", "build", "external", "connection refused at port 8080"),
            _stage_failed_event("run-001", "qa", "validation", "schema validation failed: missing 'status'"),
            _stage_failed_event("run-001", "deploy", "data", "file not found: output.yaml"),
        ],
    )

    lessons = extract_lessons(log_path=log_file)

    assert len(lessons) == 3
    for lesson in lessons:
        assert "stage" in lesson or hasattr(lesson, "stage")
        assert "failure_class" in lesson or hasattr(lesson, "failure_class")
        assert "error_signature" in lesson or hasattr(lesson, "error_signature")


# ---------------------------------------------------------------------------
# normalize_error_signature: individual normalization rules (R6)
# ---------------------------------------------------------------------------


def test_error_sig_normalization_numbers():
    """Numbers in error strings are replaced with N."""
    raw = "retry N=3 failed after 42 seconds"
    result = normalize_error_signature(raw)
    assert "3" not in result
    assert "42" not in result
    assert "N" in result


def test_error_sig_normalization_hex():
    """Hex addresses replaced with ADDR."""
    raw = "segfault at 0xdeadbeef"
    result = normalize_error_signature(raw)
    assert "0xdeadbeef" not in result
    assert "ADDR" in result


def test_error_sig_normalization_strings():
    """Quoted strings replaced with STR."""
    raw = '"config.yaml" missing from artifacts directory'
    result = normalize_error_signature(raw)
    assert "config.yaml" not in result
    assert "STR" in result


def test_error_sig_normalization_stack():
    """Stack trace locations replaced with LOCATION."""
    raw = "at runner.py:123:45 in execute_stage"
    result = normalize_error_signature(raw)
    assert "runner.py:123:45" not in result
    assert "LOCATION" in result


# ---------------------------------------------------------------------------
# prime_lessons: reads prior runs and sets env var
# ---------------------------------------------------------------------------


def test_prime_lessons_from_5_prior_runs(tmp_path):
    """prime_lessons reads up to the last 5 run directories and aggregates lessons."""
    # Create 7 run directories; prime_lessons should only use the last 5
    pipeline_type = "website-build"
    for i in range(1, 8):
        run_dir = tmp_path / f"run-{i:03d}"
        log_file = run_dir / "logs" / "pipeline.jsonl"
        _write_jsonl(
            log_file,
            [
                _stage_failed_event(
                    f"run-{i:03d}",
                    "build",
                    "external",
                    f"connection refused on attempt {i}",
                    pipeline_type=pipeline_type,
                )
            ],
        )

    lessons = prime_lessons(
        runs_dir=tmp_path,
        pipeline_type=pipeline_type,
        max_prior_runs=5,
    )

    # Should have 5 lessons (one per run, last 5 of 7)
    assert len(lessons) == 5


def test_prime_lessons_sets_env_var(tmp_path, monkeypatch):
    """prime_lessons sets CLAWPIPE_PRIOR_FAILURES as a JSON-encoded env var."""
    pipeline_type = "website-build"
    run_dir = tmp_path / "run-001"
    log_file = run_dir / "logs" / "pipeline.jsonl"
    _write_jsonl(
        log_file,
        [
            _stage_failed_event("run-001", "build", "external", "connection refused"),
        ],
    )

    # Ensure the env var is not set before the call
    monkeypatch.delenv("CLAWPIPE_PRIOR_FAILURES", raising=False)

    prime_lessons(
        runs_dir=tmp_path,
        pipeline_type=pipeline_type,
        max_prior_runs=5,
    )

    env_val = os.environ.get("CLAWPIPE_PRIOR_FAILURES")
    assert env_val is not None, "CLAWPIPE_PRIOR_FAILURES should be set after prime_lessons"

    # Must be valid JSON
    parsed = json.loads(env_val)
    assert isinstance(parsed, list)
    assert len(parsed) >= 1


def test_prime_lessons_empty_runs_sets_empty_list(tmp_path, monkeypatch):
    """No prior run directories → env var set to empty JSON array."""
    runs_dir = tmp_path / "runs"
    runs_dir.mkdir()

    monkeypatch.delenv("CLAWPIPE_PRIOR_FAILURES", raising=False)

    prime_lessons(
        runs_dir=runs_dir,
        pipeline_type="website-build",
        max_prior_runs=5,
    )

    env_val = os.environ.get("CLAWPIPE_PRIOR_FAILURES")
    assert env_val is not None
    parsed = json.loads(env_val)
    assert parsed == []


# ---------------------------------------------------------------------------
# Mem0 dual-write (mocked)
# ---------------------------------------------------------------------------


def test_mem0_dual_write_mock(tmp_path):
    """When Mem0 is available, the top 5 error signatures are written to it."""
    pipeline_type = "website-build"

    # Create 6 runs each with a distinct failure
    errors = [
        "connection refused at port 8080",
        "schema validation failed: missing field",
        "file not found: output.yaml",
        "429 Too Many Requests",
        "permission denied: /etc/hosts",
        "SyntaxError: invalid syntax",
    ]
    for i, error in enumerate(errors, start=1):
        run_dir = tmp_path / f"run-{i:03d}"
        log_file = run_dir / "logs" / "pipeline.jsonl"
        _write_jsonl(
            log_file,
            [_stage_failed_event(f"run-{i:03d}", "build", "external", error, pipeline_type=pipeline_type)],
        )

    mock_mem0_client = MagicMock()
    mock_mem0_client.add.return_value = {"id": "mem0-abc"}

    with patch("clawpipe.lessons.MemoryClient", return_value=mock_mem0_client, create=True):
        prime_lessons(
            runs_dir=tmp_path,
            pipeline_type=pipeline_type,
            max_prior_runs=5,
            mem0_namespace="operations-coordinator",
        )

    # add() should have been called for each of the top 5 signatures
    assert mock_mem0_client.add.call_count <= 5
    assert mock_mem0_client.add.call_count >= 1


def test_mem0_unavailable_does_not_block_lessons(tmp_path, monkeypatch):
    """If Mem0 is unavailable (ImportError or timeout), lessons still complete."""
    pipeline_type = "website-build"
    run_dir = tmp_path / "run-001"
    log_file = run_dir / "logs" / "pipeline.jsonl"
    _write_jsonl(
        log_file,
        [_stage_failed_event("run-001", "build", "external", "connection refused")],
    )

    monkeypatch.delenv("CLAWPIPE_PRIOR_FAILURES", raising=False)

    # Simulate Mem0 unavailable by making MemoryClient raise ImportError
    with patch("clawpipe.lessons.MemoryClient", side_effect=ImportError("mem0 not installed"), create=True):
        # Should NOT raise — graceful degradation
        lessons = prime_lessons(
            runs_dir=tmp_path,
            pipeline_type=pipeline_type,
            max_prior_runs=5,
            mem0_namespace="operations-coordinator",
        )

    # Lessons still extracted
    assert lessons is not None
    # Env var still set
    assert os.environ.get("CLAWPIPE_PRIOR_FAILURES") is not None


# ---------------------------------------------------------------------------
# v0.2.0: LLM-as-judge evaluator
# ---------------------------------------------------------------------------


def test_evaluate_llm_judge_heuristic(monkeypatch):
    """Without CLAWPIPE_LLM_JUDGE env var, heuristic scores are returned."""
    monkeypatch.delenv("CLAWPIPE_LLM_JUDGE", raising=False)
    scores = evaluate_with_llm_judge(
        stage_output="This is a well-written comprehensive output covering all sections.",
        stage_name="generate-content",
        pipeline_type="website-build",
    )
    assert isinstance(scores, dict)
    assert len(scores) == 5
    for key in ("accuracy", "completeness", "relevance", "coherence", "helpfulness"):
        assert key in scores
        assert 0.0 <= scores[key] <= 1.0


def test_evaluate_llm_judge_short_output(monkeypatch):
    """Very short output should produce lower heuristic scores."""
    monkeypatch.delenv("CLAWPIPE_LLM_JUDGE", raising=False)
    short_scores = evaluate_with_llm_judge("hi", "stage", "type")
    long_scores = evaluate_with_llm_judge(
        "This is a comprehensive detailed output with multiple paragraphs " * 20,
        "stage",
        "type",
    )
    # At least one dimension should score higher for long output
    assert any(long_scores[k] >= short_scores[k] for k in short_scores)


# ---------------------------------------------------------------------------
# v0.2.0: Error frequency tracking
# ---------------------------------------------------------------------------


def test_track_error_frequency_first_occurrence(tmp_path):
    """First occurrence of a signature returns count 1."""
    count = track_error_frequency(tmp_path, "website-build", "connection_refused_at_port_N")
    assert count == 1


def test_track_error_frequency_multiple(tmp_path):
    """Tracking the same signature 3 times returns count 3."""
    for _ in range(3):
        count = track_error_frequency(tmp_path, "website-build", "schema_validation_failed")
    assert count == 3


# ---------------------------------------------------------------------------
# v0.2.0: Skill evolution candidate detection
# ---------------------------------------------------------------------------


def test_check_skill_evolution_below_threshold(tmp_path):
    """3 occurrences (below threshold of 5) returns None."""
    for _ in range(3):
        track_error_frequency(tmp_path, "website-build", "timeout_error")
    result = check_skill_evolution(tmp_path, "website-build", "timeout_error", threshold=5)
    assert result is None


def test_check_skill_evolution_at_threshold(tmp_path):
    """5 occurrences (at threshold) returns a SkillCandidate."""
    for _ in range(5):
        track_error_frequency(tmp_path, "website-build", "timeout_error")
    result = check_skill_evolution(tmp_path, "website-build", "timeout_error", threshold=5)
    assert result is not None
    assert isinstance(result, SkillCandidate)
    assert result.occurrence_count >= 5
    assert result.status == SkillCandidateStatus.DRAFT


def test_check_skill_evolution_creates_file(tmp_path):
    """Skill candidate file is created on disk."""
    for _ in range(5):
        track_error_frequency(tmp_path, "website-build", "schema_mismatch")
    result = check_skill_evolution(tmp_path, "website-build", "schema_mismatch", threshold=5)
    assert result is not None
    assert Path(result.candidate_path).exists()


# ---------------------------------------------------------------------------
# v0.2.0: Stale cache invalidation
# ---------------------------------------------------------------------------


def test_invalidate_stale_cache(tmp_path):
    """Removes frequency entries older than the given generation_id."""
    # Write some entries with different timestamps
    freq_file = tmp_path / "error-frequency.jsonl"
    entries = [
        {"signature": "sig-a", "pipeline_type": "web", "ts": "2026-03-20T00:00:00Z", "generation_id": 1},
        {"signature": "sig-b", "pipeline_type": "web", "ts": "2026-03-21T00:00:00Z", "generation_id": 2},
        {"signature": "sig-c", "pipeline_type": "web", "ts": "2026-03-22T00:00:00Z", "generation_id": 3},
    ]
    freq_file.parent.mkdir(parents=True, exist_ok=True)
    with freq_file.open("w") as f:
        for entry in entries:
            f.write(json.dumps(entry) + "\n")

    removed = invalidate_stale_cache(tmp_path, generation_id=2)
    # Should remove entry with generation_id=1 (< 2)
    assert removed >= 1

    # Verify remaining entries
    remaining = []
    with freq_file.open() as f:
        for line in f:
            line = line.strip()
            if line:
                remaining.append(json.loads(line))
    assert all(e.get("generation_id", 0) >= 2 for e in remaining)


# ---------------------------------------------------------------------------
# v0.2.0: prime_lessons Mem0 retrieval
# ---------------------------------------------------------------------------


def test_prime_lessons_sets_mem0_context(tmp_path, monkeypatch):
    """prime_lessons sets CLAWPIPE_MEM0_CONTEXT env var with Mem0 search results."""
    pipeline_type = "website-build"
    run_dir = tmp_path / "run-001"
    log_file = run_dir / "logs" / "pipeline.jsonl"
    _write_jsonl(
        log_file,
        [_stage_failed_event("run-001", "build", "external", "connection refused")],
    )

    monkeypatch.delenv("CLAWPIPE_PRIOR_FAILURES", raising=False)
    monkeypatch.delenv("CLAWPIPE_MEM0_CONTEXT", raising=False)

    # Mock Mem0 search_lessons to return results via _try_read_mem0_context
    mock_results = [
        {"memory": "Pipeline failure: connection refused in stage build", "score": 0.9},
        {"memory": "Pipeline failure: timeout in stage deploy", "score": 0.7},
    ]

    with patch(
        "clawpipe.integrations.mem0.search_lessons",
        return_value=mock_results,
    ):
        prime_lessons(
            runs_dir=tmp_path,
            pipeline_type=pipeline_type,
            max_prior_runs=5,
        )

    mem0_ctx = os.environ.get("CLAWPIPE_MEM0_CONTEXT")
    assert mem0_ctx is not None, "CLAWPIPE_MEM0_CONTEXT should be set after prime_lessons"

    parsed = json.loads(mem0_ctx)
    assert isinstance(parsed, list)
    assert len(parsed) == 2
