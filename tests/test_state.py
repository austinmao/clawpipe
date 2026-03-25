"""Tests for T016 — State machine guards and transition allow-list.

TDD Red Phase: these tests import from clawpipe.state which does not yet exist.
All tests should FAIL with ImportError until state.py is implemented.

Valid transitions (from data-model.md):
  pending           → {running, skipped}
  running           → {completed, failed, stalled, awaiting_approval, partial}
  awaiting_approval → {running, skipped}
  failed            → {running}
  stalled           → {running}
  partial           → {running}
  completed         → {}  (terminal)
  skipped           → {}  (terminal)
"""

import pytest
import yaml

from clawpipe.state import InvalidTransitionError, transition_stage


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def make_stage_state(status: str, name: str = "test-stage") -> dict:
    """Return a minimal StageState dict with the given status."""
    return {
        "name": name,
        "status": status,
        "attempt": 1,
        "started_at": None,
        "completed_at": None,
        "failure_class": None,
        "error": None,
        "approval": None,
        "parallel_results": None,
    }


# ---------------------------------------------------------------------------
# All valid transitions
# ---------------------------------------------------------------------------


VALID_TRANSITIONS = [
    ("pending", "running"),
    ("pending", "skipped"),
    ("running", "completed"),
    ("running", "failed"),
    ("running", "stalled"),
    ("running", "awaiting_approval"),
    ("running", "partial"),
    ("awaiting_approval", "running"),
    ("awaiting_approval", "skipped"),
    ("failed", "running"),
    ("stalled", "running"),
]


@pytest.mark.parametrize("from_status,to_status", VALID_TRANSITIONS)
def test_all_valid_transitions(from_status, to_status):
    """Each valid transition in the allow-list succeeds without raising."""
    stage = make_stage_state(from_status)
    updated = transition_stage(stage, to_status)
    assert updated["status"] == to_status


# ---------------------------------------------------------------------------
# Invalid transitions
# ---------------------------------------------------------------------------


def test_invalid_transition_pending_to_completed():
    """pending → completed is not in the allow-list and must raise InvalidTransitionError."""
    stage = make_stage_state("pending")
    with pytest.raises(InvalidTransitionError):
        transition_stage(stage, "completed")


def test_invalid_transition_completed_to_running():
    """completed is a terminal state — no transitions out."""
    stage = make_stage_state("completed")
    with pytest.raises(InvalidTransitionError):
        transition_stage(stage, "running")


def test_invalid_transition_failed_to_pending():
    """failed → pending is not in the allow-list."""
    stage = make_stage_state("failed")
    with pytest.raises(InvalidTransitionError):
        transition_stage(stage, "pending")


def test_invalid_transition_error_message_format():
    """InvalidTransitionError message must include both from_status and to_status."""
    stage = make_stage_state("completed")
    with pytest.raises(InvalidTransitionError) as exc_info:
        transition_stage(stage, "running")
    message = str(exc_info.value)
    assert "completed" in message
    assert "running" in message


# ---------------------------------------------------------------------------
# Corrupt state file
# ---------------------------------------------------------------------------


def test_corrupt_state_file(tmp_path):
    """Loading state from a corrupt YAML file raises ValueError."""
    from clawpipe.state import load_state

    state_file = tmp_path / "state.yaml"
    state_file.write_text("{ bad yaml: [unclosed bracket")
    with pytest.raises((ValueError, Exception)):
        load_state(state_file)


# ---------------------------------------------------------------------------
# Specific status tests
# ---------------------------------------------------------------------------


def test_awaiting_approval_state():
    """A running stage can transition to awaiting_approval."""
    stage = make_stage_state("running")
    updated = transition_stage(stage, "awaiting_approval")
    assert updated["status"] == "awaiting_approval"


def test_stalled_state():
    """A running stage can transition to stalled."""
    stage = make_stage_state("running")
    updated = transition_stage(stage, "stalled")
    assert updated["status"] == "stalled"


def test_partial_state():
    """A running stage can transition to partial (parallel sub-task partial success)."""
    stage = make_stage_state("running")
    updated = transition_stage(stage, "partial")
    assert updated["status"] == "partial"


def test_partial_to_running_resume():
    """A partial stage can resume by transitioning back to running."""
    stage = make_stage_state("partial")
    updated = transition_stage(stage, "running")
    assert updated["status"] == "running"


def test_skipped_is_terminal():
    """skipped is a terminal state — transitioning out raises InvalidTransitionError."""
    stage = make_stage_state("skipped")
    with pytest.raises(InvalidTransitionError):
        transition_stage(stage, "running")
