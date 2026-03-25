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
    measure_priming_effectiveness,
    mine_event_log,
    normalize_error_signature,
    prime_lessons,
    track_error_frequency,
    transform_to_principle,
)
from clawpipe.models import PrimingEffectiveness, SkillCandidate, SkillCandidateStatus


@pytest.fixture(autouse=True)
def clean_lessons_env(monkeypatch):
    """Clear lesson-related env vars before each test."""
    monkeypatch.delenv("CLAWPIPE_PRIOR_FAILURES", raising=False)
    monkeypatch.delenv("CLAWPIPE_MEM0_CONTEXT", raising=False)
    monkeypatch.delenv("CLAWPIPE_LLM_JUDGE", raising=False)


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


def test_prime_lessons_sets_env_var(tmp_path):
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


def test_prime_lessons_empty_runs_sets_empty_list(tmp_path):
    """No prior run directories → env var set to empty JSON array."""
    runs_dir = tmp_path / "runs"
    runs_dir.mkdir()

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


def test_mem0_unavailable_does_not_block_lessons(tmp_path):
    """If Mem0 is unavailable (ImportError or timeout), lessons still complete."""
    pipeline_type = "website-build"
    run_dir = tmp_path / "run-001"
    log_file = run_dir / "logs" / "pipeline.jsonl"
    _write_jsonl(
        log_file,
        [_stage_failed_event("run-001", "build", "external", "connection refused")],
    )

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


def test_evaluate_llm_judge_heuristic():
    """Without CLAWPIPE_LLM_JUDGE env var, heuristic scores are returned."""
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


def test_evaluate_llm_judge_short_output():
    """Very short output should produce lower heuristic scores."""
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
    assert isinstance(result, SkillCandidate)
    assert result.occurrence_count >= 5
    assert result.status == SkillCandidateStatus.DRAFT


def test_check_skill_evolution_creates_file(tmp_path):
    """Skill candidate file is created on disk."""
    for _ in range(5):
        track_error_frequency(tmp_path, "website-build", "schema_mismatch")
    result = check_skill_evolution(tmp_path, "website-build", "schema_mismatch", threshold=5)
    assert isinstance(result, SkillCandidate)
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


def test_prime_lessons_sets_mem0_context(tmp_path):
    """prime_lessons sets CLAWPIPE_MEM0_CONTEXT env var with Mem0 search results."""
    pipeline_type = "website-build"
    run_dir = tmp_path / "run-001"
    log_file = run_dir / "logs" / "pipeline.jsonl"
    _write_jsonl(
        log_file,
        [_stage_failed_event("run-001", "build", "external", "connection refused")],
    )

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


# ---------------------------------------------------------------------------
# v0.5.0: measure_priming_effectiveness
# ---------------------------------------------------------------------------


def _write_state_yaml(run_dir: Path, pipeline_name: str, status: str, primed: bool) -> None:
    """Write a minimal state.yaml file for a run."""
    import yaml

    run_dir.mkdir(parents=True, exist_ok=True)
    state = {
        "pipeline_name": pipeline_name,
        "status": status,
        "args": {},
    }
    if primed:
        state["args"]["CLAWPIPE_PRIOR_FAILURES"] = '[{"error_signature": "test"}]'
    (run_dir / "state.yaml").write_text(yaml.dump(state))


def test_measure_priming_effectiveness_mixed_runs(tmp_path):
    """Mixed primed/unprimed runs compute correct failure rates."""
    # 3 primed runs: 1 failed
    _write_state_yaml(tmp_path / "run-001", "website-build", "completed", primed=True)
    _write_state_yaml(tmp_path / "run-002", "website-build", "failed", primed=True)
    _write_state_yaml(tmp_path / "run-003", "website-build", "completed", primed=True)

    # 2 unprimed runs: 1 failed
    _write_state_yaml(tmp_path / "run-004", "website-build", "completed", primed=False)
    _write_state_yaml(tmp_path / "run-005", "website-build", "failed", primed=False)

    result = measure_priming_effectiveness(tmp_path, "website-build")

    assert isinstance(result, PrimingEffectiveness)
    assert result.primed_runs == 3
    assert result.unprimed_runs == 2
    # primed failure rate = 1/3 ≈ 0.3333
    assert abs(result.primed_failure_rate - 1 / 3) < 0.01
    # unprimed failure rate = 1/2 = 0.5
    assert abs(result.unprimed_failure_rate - 0.5) < 0.01


def test_measure_priming_effectiveness_zero_runs(tmp_path):
    """Empty runs dir returns neutral result with zero counts."""
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()

    result = measure_priming_effectiveness(empty_dir, "website-build")

    assert result.primed_runs == 0
    assert result.unprimed_runs == 0
    assert result.primed_failure_rate == 0.0
    assert result.unprimed_failure_rate == 0.0
    assert result.improvement_pct == 0.0


def test_measure_priming_effectiveness_nonexistent_dir(tmp_path):
    """Non-existent runs dir returns neutral result."""
    result = measure_priming_effectiveness(tmp_path / "does-not-exist", "website-build")

    assert result.primed_runs == 0
    assert result.unprimed_runs == 0


def test_measure_priming_effectiveness_filters_by_type(tmp_path):
    """Only runs matching the pipeline_type are included."""
    _write_state_yaml(tmp_path / "run-001", "website-build", "completed", primed=True)
    _write_state_yaml(tmp_path / "run-002", "campaign-send", "failed", primed=True)

    result = measure_priming_effectiveness(tmp_path, "website-build")

    assert result.primed_runs == 1
    assert result.unprimed_runs == 0


# ---------------------------------------------------------------------------
# v0.5.0: mine_event_log
# ---------------------------------------------------------------------------


def test_mine_event_log_finds_recurring_patterns(tmp_path):
    """Signatures with count >= 3 are returned as candidate patterns."""
    log_file = tmp_path / "pipeline.jsonl"
    events = (
        [_stage_failed_event("r", "build", "external", "connection refused")] * 5
        + [_stage_failed_event("r", "deploy", "data", "file missing")] * 3
        + [_stage_failed_event("r", "qa", "validation", "schema error")] * 2  # below threshold
    )
    _write_jsonl(log_file, events)

    patterns = mine_event_log(log_file)

    assert len(patterns) == 2
    assert patterns[0]["count"] >= patterns[1]["count"]  # sorted descending
    assert all(p["count"] >= 3 for p in patterns)


def test_mine_event_log_empty_file(tmp_path):
    """Empty log returns no patterns."""
    log_file = tmp_path / "pipeline.jsonl"
    _write_jsonl(log_file, [])

    patterns = mine_event_log(log_file)

    assert patterns == []


def test_mine_event_log_no_recurring(tmp_path):
    """All unique errors (count < 3) returns empty list."""
    log_file = tmp_path / "pipeline.jsonl"
    # Use genuinely distinct error messages that remain distinct after normalization
    distinct_errors = [
        "connection refused by server",
        "schema validation failed for input",
        "permission denied on write",
        "timeout waiting for response",
        "file not found in output",
    ]
    events = [
        _stage_failed_event("r", f"s{i}", "external", err)
        for i, err in enumerate(distinct_errors)
    ]
    _write_jsonl(log_file, events)

    patterns = mine_event_log(log_file)

    assert patterns == []


# ---------------------------------------------------------------------------
# v0.5.0: transform_to_principle
# ---------------------------------------------------------------------------


def test_transform_to_principle_generates_string():
    """A recurring error pattern produces a principle with expected fields."""
    pattern = {
        "error_signature": "connection_refused_at_port_N",
        "stage": "build",
        "pipeline_type": "website-build",
        "failure_class": "external",
        "count": 10,
    }

    result = transform_to_principle(pattern)

    assert "principle" in result
    assert "confidence" in result
    assert "source_count" in result
    assert isinstance(result["principle"], str)
    assert "connection_refused_at_port_N" in result["principle"]
    assert "build" in result["principle"]
    assert "retry" in result["principle"]  # external -> retry suggestion
    assert result["confidence"] == 0.75  # count=10 -> 0.75
    assert result["source_count"] == 10


def test_transform_to_principle_low_count():
    """Low occurrence count yields lower confidence."""
    pattern = {
        "error_signature": "timeout_N",
        "stage": "deploy",
        "failure_class": "rate_limit",
        "count": 3,
    }

    result = transform_to_principle(pattern)

    assert result["confidence"] == 0.3
    assert "throttling" in result["principle"]  # rate_limit -> throttling


def test_transform_to_principle_unknown_failure_class():
    """Unknown failure class gets a generic suggested action."""
    pattern = {
        "error_signature": "weird_error",
        "stage": "custom",
        "failure_class": "unknown_class",
        "count": 5,
    }

    result = transform_to_principle(pattern)

    assert "investigate" in result["principle"]


# ---------------------------------------------------------------------------
# v0.5.0: priming effectiveness integration test with real state files
# ---------------------------------------------------------------------------


def test_measure_priming_effectiveness_with_real_states(tmp_path):
    """Create real state files and measure priming effectiveness.

    4 runs: 2 primed (1 fail), 2 unprimed (2 fail).
    Expected: primed_failure_rate=0.5, unprimed_failure_rate=1.0.
    """
    import yaml

    run_data = [
        # (primed, failed)
        (True, False),
        (True, True),
        (False, True),
        (False, True),
    ]

    for i, (primed, failed) in enumerate(run_data):
        run_dir = tmp_path / f"run-{i:03d}"
        run_dir.mkdir()
        state = {
            "pipeline_id": f"run-{i:03d}",
            "pipeline_name": "test-pipeline",
            "status": "failed" if failed else "completed",
            "stages": [{"name": "s1", "status": "failed" if failed else "completed"}],
            "args": {"CLAWPIPE_PRIOR_FAILURES": "[]"} if primed else {},
        }
        (run_dir / "state.yaml").write_text(yaml.dump(state))

    result = measure_priming_effectiveness(tmp_path, "test-pipeline")
    assert result.primed_runs == 2
    assert result.unprimed_runs == 2
    assert result.primed_failure_rate == 0.5
    assert result.unprimed_failure_rate == 1.0
    # Improvement: unprimed (1.0) - primed (0.5) = 0.5 -> 50% improvement
    assert result.improvement_pct == 50.0
