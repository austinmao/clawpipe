"""Standalone state management fallback for clawpipe.

Used when monorepo's compiler.engine.pipeline_state is not available
(i.e., standalone pip install without the full OpenClaw monorepo).

~150 LOC: YAML load/save with fcntl locks, mark_stage_* functions,
transition allow-list (same as state.py).
"""
import fcntl
import json
import yaml
from pathlib import Path
from datetime import datetime, timezone
from typing import Optional


VALID_TRANSITIONS: dict[str, set] = {
    "pending": {"running", "skipped"},
    "running": {"completed", "failed", "stalled", "awaiting_approval", "partial"},
    "awaiting_approval": {"running", "skipped"},
    "stalled": {"running"},
    "failed": {"running"},
    "partial": {"running"},
    # Terminal states — no valid outgoing transitions
    "completed": set(),
    "skipped": set(),
}


class InvalidTransitionError(Exception):
    """Raised when a state transition is not in the allow-list."""
    pass


def load_state(state_path: str | Path) -> dict:
    """Load state.yaml with shared read lock.

    Raises:
        FileNotFoundError: if state_path does not exist
    """
    state_path = Path(state_path)
    if not state_path.exists():
        raise FileNotFoundError(f"State file not found: {state_path}")

    with state_path.open("r") as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_SH)
        try:
            content = f.read()
        finally:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)

    return yaml.safe_load(content)


def save_state(state: dict, state_path: str | Path) -> None:
    """Save state.yaml with exclusive write lock.

    Creates parent directories if they don't exist.
    """
    state_path = Path(state_path)
    state_path.parent.mkdir(parents=True, exist_ok=True)

    # Write via a temp approach: open for writing (creates if needed)
    # Use 'a+' to open/create, then seek to start, then truncate and write
    with state_path.open("a+") as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        try:
            f.seek(0)
            f.truncate()
            yaml.dump(state, f, default_flow_style=False, allow_unicode=True)
            f.flush()
        finally:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)


def _validate_transition(current: str, new: str) -> None:
    """Raise InvalidTransitionError if transition is not allowed."""
    allowed = VALID_TRANSITIONS.get(current, set())
    if new not in allowed:
        raise InvalidTransitionError(
            f"Invalid transition: {current!r} -> {new!r}. "
            f"Allowed from {current!r}: {sorted(allowed) if allowed else '(terminal state)'}"
        )


def _find_stage(state: dict, stage_name: str) -> dict:
    """Find a stage dict by name. Raises KeyError if not found."""
    stages = state.get("stages", []) or []
    for stage in stages:
        if isinstance(stage, dict) and stage.get("name") == stage_name:
            return stage
    raise KeyError(f"Stage not found: {stage_name!r}")


def _utcnow_iso() -> str:
    """Return current UTC time as ISO 8601 string."""
    return datetime.now(tz=timezone.utc).isoformat()


def mark_stage_running(state_path: str | Path, stage_name: str) -> dict:
    """Mark a stage as running. Validates transition, persists, returns updated state.

    Args:
        state_path: path to state.yaml
        stage_name: name of the stage to mark running

    Returns:
        Updated state dict

    Raises:
        FileNotFoundError: if state file does not exist
        KeyError: if stage_name not found in state
        InvalidTransitionError: if current stage status does not allow -> running
    """
    state = load_state(state_path)
    stage = _find_stage(state, stage_name)
    current_status = stage.get("status", "pending")

    _validate_transition(current_status, "running")

    stage["status"] = "running"
    stage["started_at"] = _utcnow_iso()
    # Increment attempt counter
    stage["attempt"] = (stage.get("attempt") or 0) + 1

    save_state(state, state_path)
    return state


def mark_stage_completed(state_path: str | Path, stage_name: str) -> dict:
    """Mark a stage as completed. Validates transition, persists, returns updated state.

    Args:
        state_path: path to state.yaml
        stage_name: name of the stage to mark completed

    Returns:
        Updated state dict

    Raises:
        FileNotFoundError: if state file does not exist
        KeyError: if stage_name not found in state
        InvalidTransitionError: if current stage status does not allow -> completed
    """
    state = load_state(state_path)
    stage = _find_stage(state, stage_name)
    current_status = stage.get("status", "pending")

    _validate_transition(current_status, "completed")

    stage["status"] = "completed"
    stage["completed_at"] = _utcnow_iso()

    save_state(state, state_path)
    return state


def mark_stage_failed(
    state_path: str | Path,
    stage_name: str,
    error: str = "",
    failure_class: str = "content",
) -> dict:
    """Mark a stage as failed. Validates transition, persists, returns updated state.

    Args:
        state_path: path to state.yaml
        stage_name: name of the stage to mark failed
        error: error message
        failure_class: failure classification (default 'content')

    Returns:
        Updated state dict

    Raises:
        FileNotFoundError: if state file does not exist
        KeyError: if stage_name not found in state
        InvalidTransitionError: if current stage status does not allow -> failed
    """
    state = load_state(state_path)
    stage = _find_stage(state, stage_name)
    current_status = stage.get("status", "pending")

    _validate_transition(current_status, "failed")

    stage["status"] = "failed"
    stage["completed_at"] = _utcnow_iso()
    stage["error"] = error
    stage["failure_class"] = failure_class

    save_state(state, state_path)
    return state
