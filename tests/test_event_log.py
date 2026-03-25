"""Tests for T020 — JSONL event log: emit, filter, tail, and resilience.

TDD Red Phase: these tests import from clawpipe.event_log which does not yet exist.
All tests should FAIL with ImportError until event_log.py is implemented.

13 event types per spec:
  stage_started, stage_completed, stage_failed, stage_skipped, stage_retrying,
  stage_awaiting_approval, stage_approved, stage_rejected, stage_stalled,
  stage_resumed, pipeline_started, pipeline_completed, pipeline_failed
"""

import json
from pathlib import Path

import pytest

from clawpipe.event_log import EVENT_TYPES, emit_event, filter_events, tail_events


ALL_EVENT_TYPES = [
    "stage_started",
    "stage_completed",
    "stage_failed",
    "stage_skipped",
    "stage_retrying",
    "stage_awaiting_approval",
    "stage_approved",
    "stage_rejected",
    "stage_stalled",
    "stage_resumed",
    "pipeline_started",
    "pipeline_completed",
    "pipeline_failed",
]


# ---------------------------------------------------------------------------
# Emit — all event types
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("event_type", ALL_EVENT_TYPES)
def test_emit_all_event_types(tmp_path, event_type):
    """Each of the 13 event types can be emitted without error."""
    log_file = tmp_path / "pipeline.jsonl"
    emit_event(
        log_file=log_file,
        event_type=event_type,
        pipeline_id="test-run-001",
        stage="stage-one" if "stage" in event_type else None,
    )
    assert log_file.exists()
    lines = log_file.read_text().strip().splitlines()
    assert len(lines) == 1
    event = json.loads(lines[0])
    assert event["event_type"] == event_type
    assert event["pipeline_id"] == "test-run-001"
    assert "ts" in event  # timestamp must be present


# ---------------------------------------------------------------------------
# Append behaviour
# ---------------------------------------------------------------------------


def test_append_behavior(tmp_path):
    """Multiple events append to the same file, each on its own line."""
    log_file = tmp_path / "pipeline.jsonl"

    emit_event(log_file=log_file, event_type="pipeline_started", pipeline_id="run-001")
    emit_event(log_file=log_file, event_type="stage_started", pipeline_id="run-001", stage="fetch")
    emit_event(log_file=log_file, event_type="stage_completed", pipeline_id="run-001", stage="fetch")

    lines = log_file.read_text().strip().splitlines()
    assert len(lines) == 3

    types = [json.loads(line)["event_type"] for line in lines]
    assert types == ["pipeline_started", "stage_started", "stage_completed"]


# ---------------------------------------------------------------------------
# filter_events
# ---------------------------------------------------------------------------


def test_filter_by_type(tmp_path):
    """filter_events returns only events matching the requested event_type."""
    log_file = tmp_path / "pipeline.jsonl"

    emit_event(log_file=log_file, event_type="pipeline_started", pipeline_id="run-001")
    emit_event(log_file=log_file, event_type="stage_started", pipeline_id="run-001", stage="s1")
    emit_event(log_file=log_file, event_type="stage_completed", pipeline_id="run-001", stage="s1")
    emit_event(log_file=log_file, event_type="stage_started", pipeline_id="run-001", stage="s2")
    emit_event(log_file=log_file, event_type="stage_failed", pipeline_id="run-001", stage="s2")

    started = filter_events(log_file, event_type="stage_started")
    assert len(started) == 2
    assert all(e["event_type"] == "stage_started" for e in started)

    failed = filter_events(log_file, event_type="stage_failed")
    assert len(failed) == 1
    assert failed[0]["stage"] == "s2"


# ---------------------------------------------------------------------------
# Auto-creation of log directory
# ---------------------------------------------------------------------------


def test_log_directory_auto_creation(tmp_path):
    """Emitting to a path whose parent directory does not exist creates the directory."""
    log_file = tmp_path / "deep" / "nested" / "dir" / "pipeline.jsonl"
    assert not log_file.parent.exists()

    emit_event(log_file=log_file, event_type="pipeline_started", pipeline_id="run-001")

    assert log_file.parent.exists()
    assert log_file.exists()


# ---------------------------------------------------------------------------
# Resilience — malformed lines
# ---------------------------------------------------------------------------


def test_malformed_line_handling(tmp_path):
    """A log file with a corrupt JSON line still returns valid events (skips bad lines)."""
    log_file = tmp_path / "pipeline.jsonl"

    # Write one valid event, one corrupt line, one valid event
    log_file.write_text(
        json.dumps({"event_type": "pipeline_started", "pipeline_id": "run-001", "ts": "2026-03-24T10:00:00Z"}) + "\n"
        + "{ this is not valid json }\n"
        + json.dumps({"event_type": "pipeline_completed", "pipeline_id": "run-001", "ts": "2026-03-24T10:05:00Z"}) + "\n"
    )

    events = filter_events(log_file, event_type=None)  # None = return all valid events
    assert len(events) == 2
    assert events[0]["event_type"] == "pipeline_started"
    assert events[1]["event_type"] == "pipeline_completed"


# ---------------------------------------------------------------------------
# tail_events
# ---------------------------------------------------------------------------


def test_tail_events(tmp_path):
    """tail_events returns only the last N events from the log file."""
    log_file = tmp_path / "pipeline.jsonl"

    for i in range(10):
        emit_event(
            log_file=log_file,
            event_type="stage_started",
            pipeline_id="run-001",
            stage=f"stage-{i}",
        )

    last_3 = tail_events(log_file, n=3)
    assert len(last_3) == 3
    # Last 3 should be stage-7, stage-8, stage-9
    assert last_3[-1]["stage"] == "stage-9"
    assert last_3[0]["stage"] == "stage-7"


def test_tail_events_fewer_than_n(tmp_path):
    """tail_events returns all events when log has fewer than N entries."""
    log_file = tmp_path / "pipeline.jsonl"

    emit_event(log_file=log_file, event_type="pipeline_started", pipeline_id="run-001")
    emit_event(log_file=log_file, event_type="pipeline_completed", pipeline_id="run-001")

    last_10 = tail_events(log_file, n=10)
    assert len(last_10) == 2


def test_tail_events_empty_file(tmp_path):
    """tail_events on an empty log file returns an empty list."""
    log_file = tmp_path / "pipeline.jsonl"
    log_file.write_text("")

    result = tail_events(log_file, n=5)
    assert result == []


# ---------------------------------------------------------------------------
# v0.2.0 event types (T011/T012)
# ---------------------------------------------------------------------------

V020_EVENT_TYPES = [
    "reflection_iteration",
    "reflection_passed",
    "reflection_escalated",
    "quality_scored",
    "regression_detected",
    "model_routed",
    "beads_ready",
    "beads_primed",
]


def test_new_v020_event_types_registered():
    """All 8 v0.2.0 event types are present in the EVENT_TYPES frozenset."""
    for et in V020_EVENT_TYPES:
        assert et in EVENT_TYPES, f"{et} missing from EVENT_TYPES"
    # v0.2.0 types are present (total count checked in v0.3.0 test)
    assert len(EVENT_TYPES) >= 21


def test_emit_reflection_iteration_event(tmp_path):
    """reflection_iteration event records iteration number and verdict."""
    log_file = tmp_path / "pipeline.jsonl"
    emit_event(
        log_file=log_file,
        event_type="reflection_iteration",
        pipeline_id="run-r01",
        stage="draft",
        iteration=2,
        verdict="revise",
    )

    events = filter_events(log_file, event_type="reflection_iteration")
    assert len(events) == 1
    evt = events[0]
    assert evt["event_type"] == "reflection_iteration"
    assert evt["pipeline_id"] == "run-r01"
    assert evt["stage"] == "draft"
    assert evt["iteration"] == 2
    assert evt["verdict"] == "revise"
    assert "ts" in evt


def test_emit_quality_scored_event(tmp_path):
    """quality_scored event records score data and baseline."""
    log_file = tmp_path / "pipeline.jsonl"
    emit_event(
        log_file=log_file,
        event_type="quality_scored",
        pipeline_id="run-q01",
        stage="review",
        score=0.87,
        baseline=0.80,
        rubric="tone_check",
    )

    events = filter_events(log_file, event_type="quality_scored")
    assert len(events) == 1
    evt = events[0]
    assert evt["event_type"] == "quality_scored"
    assert evt["score"] == 0.87
    assert evt["baseline"] == 0.80
    assert evt["rubric"] == "tone_check"
    assert "ts" in evt


def test_emit_regression_detected_event(tmp_path):
    """regression_detected event captures score, baseline, and delta."""
    log_file = tmp_path / "pipeline.jsonl"
    emit_event(
        log_file=log_file,
        event_type="regression_detected",
        pipeline_id="run-reg01",
        stage="final_review",
        score=0.62,
        baseline=0.80,
        delta=-0.18,
    )

    events = filter_events(log_file, event_type="regression_detected")
    assert len(events) == 1
    evt = events[0]
    assert evt["event_type"] == "regression_detected"
    assert evt["pipeline_id"] == "run-reg01"
    assert evt["score"] == 0.62
    assert evt["baseline"] == 0.80
    assert evt["delta"] == -0.18
    assert "ts" in evt


def test_emit_model_routed_event(tmp_path):
    """model_routed event records model selection details."""
    log_file = tmp_path / "pipeline.jsonl"
    emit_event(
        log_file=log_file,
        event_type="model_routed",
        pipeline_id="run-mr01",
        stage="generate",
        model="claude-sonnet-4-6",
        reason="high_complexity",
    )

    events = filter_events(log_file, event_type="model_routed")
    assert len(events) == 1
    evt = events[0]
    assert evt["event_type"] == "model_routed"
    assert evt["model"] == "claude-sonnet-4-6"
    assert evt["reason"] == "high_complexity"
    assert evt["stage"] == "generate"
    assert "ts" in evt


def test_emit_beads_events(tmp_path):
    """beads_ready and beads_primed events are both emitted and filterable."""
    log_file = tmp_path / "pipeline.jsonl"

    emit_event(
        log_file=log_file,
        event_type="beads_ready",
        pipeline_id="run-b01",
        stage="prep",
        deps_satisfied=True,
    )
    emit_event(
        log_file=log_file,
        event_type="beads_primed",
        pipeline_id="run-b01",
        stage="prep",
        corpus_chunks=42,
    )

    ready = filter_events(log_file, event_type="beads_ready")
    assert len(ready) == 1
    assert ready[0]["deps_satisfied"] is True
    assert "ts" in ready[0]

    primed = filter_events(log_file, event_type="beads_primed")
    assert len(primed) == 1
    assert primed[0]["corpus_chunks"] == 42
    assert "ts" in primed[0]

    # Both should appear in full log
    all_events = filter_events(log_file, event_type=None)
    assert len(all_events) == 2


# ---------------------------------------------------------------------------
# v0.3.0 event types (T011/T012)
# ---------------------------------------------------------------------------

V030_EVENT_TYPES = [
    "approval_presented",
    "approval_received",
    "approval_timeout",
    "goal_evaluated",
    "goal_alert",
    "guardrail_checked",
    "guardrail_blocked",
    "trigger_fired",
    "trigger_queued",
    "factory_generated",
    "rubric_generated",
]


def test_new_v030_event_types_registered():
    """All 11 v0.3.0 event types are present in the EVENT_TYPES frozenset."""
    for et in V030_EVENT_TYPES:
        assert et in EVENT_TYPES, f"{et} missing from EVENT_TYPES"
    # Total should now be >= 32 (13 v0.1.0 + 8 v0.2.0 + 11 v0.3.0 + 9 v0.4.0)
    assert len(EVENT_TYPES) >= 32


@pytest.mark.parametrize("event_type", V030_EVENT_TYPES)
def test_emit_v030_event_types(tmp_path, event_type):
    """Each of the 11 v0.3.0 event types can be emitted and filtered back."""
    log_file = tmp_path / "pipeline.jsonl"
    emit_event(
        log_file=log_file,
        event_type=event_type,
        pipeline_id="run-v030",
        stage="test-stage",
    )

    events = filter_events(log_file, event_type=event_type)
    assert len(events) == 1
    evt = events[0]
    assert evt["event_type"] == event_type
    assert evt["pipeline_id"] == "run-v030"
    assert "ts" in evt


def test_emit_approval_presented_event(tmp_path):
    """approval_presented event records options and timeout."""
    log_file = tmp_path / "pipeline.jsonl"
    emit_event(
        log_file=log_file,
        event_type="approval_presented",
        pipeline_id="run-ap01",
        stage="review",
        options=["send_now", "schedule", "revise"],
        timeout="4h",
    )

    events = filter_events(log_file, event_type="approval_presented")
    assert len(events) == 1
    evt = events[0]
    assert evt["options"] == ["send_now", "schedule", "revise"]
    assert evt["timeout"] == "4h"
    assert "ts" in evt


def test_emit_approval_received_event(tmp_path):
    """approval_received event records the selected option and operator."""
    log_file = tmp_path / "pipeline.jsonl"
    emit_event(
        log_file=log_file,
        event_type="approval_received",
        pipeline_id="run-ar01",
        stage="review",
        option_value="send_now",
        operator_id="austin",
    )

    events = filter_events(log_file, event_type="approval_received")
    assert len(events) == 1
    evt = events[0]
    assert evt["option_value"] == "send_now"
    assert evt["operator_id"] == "austin"


def test_emit_goal_evaluated_event(tmp_path):
    """goal_evaluated event records measured vs target."""
    log_file = tmp_path / "pipeline.jsonl"
    emit_event(
        log_file=log_file,
        event_type="goal_evaluated",
        pipeline_id="run-ge01",
        goal_name="quality-target",
        measured_value=0.85,
        target=">= 0.8",
        passed=True,
    )

    events = filter_events(log_file, event_type="goal_evaluated")
    assert len(events) == 1
    evt = events[0]
    assert evt["goal_name"] == "quality-target"
    assert evt["measured_value"] == 0.85
    assert evt["passed"] is True


def test_emit_guardrail_blocked_event(tmp_path):
    """guardrail_blocked event records the check that failed."""
    log_file = tmp_path / "pipeline.jsonl"
    emit_event(
        log_file=log_file,
        event_type="guardrail_blocked",
        pipeline_id="run-gb01",
        guardrail_name="contact-limit",
        check="contact_count <= 10000",
        severity="critical",
    )

    events = filter_events(log_file, event_type="guardrail_blocked")
    assert len(events) == 1
    evt = events[0]
    assert evt["guardrail_name"] == "contact-limit"
    assert evt["severity"] == "critical"


def test_emit_trigger_fired_event(tmp_path):
    """trigger_fired event records trigger type and config."""
    log_file = tmp_path / "pipeline.jsonl"
    emit_event(
        log_file=log_file,
        event_type="trigger_fired",
        pipeline_id="run-tf01",
        trigger_type="webhook",
        source_ip="10.0.0.1",
    )

    events = filter_events(log_file, event_type="trigger_fired")
    assert len(events) == 1
    evt = events[0]
    assert evt["trigger_type"] == "webhook"
    assert evt["source_ip"] == "10.0.0.1"
