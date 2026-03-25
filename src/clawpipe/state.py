"""State machine and persistence for ClawPipe pipeline runs.

Provides:
- transition_stage: validated stage status transitions
- load_state / save_state: YAML read/write with error handling
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import yaml

# ---------------------------------------------------------------------------
# Transition allow-list
# ---------------------------------------------------------------------------

VALID_TRANSITIONS: dict[str, set[str]] = {
    "pending": {"running", "skipped"},
    "running": {"completed", "failed", "stalled", "awaiting_approval", "partial"},
    "awaiting_approval": {"running", "skipped"},
    "failed": {"running"},
    "stalled": {"running"},
    "partial": {"running"},
    # Terminal states — no outbound transitions
    "completed": set(),
    "skipped": set(),
}


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class InvalidTransitionError(Exception):
    """Raised when a requested stage status transition is not in the allow-list."""


# ---------------------------------------------------------------------------
# transition_stage
# ---------------------------------------------------------------------------


def transition_stage(stage: dict[str, Any], new_status: str) -> dict[str, Any]:
    """Validate and apply a stage status transition.

    Args:
        stage: A StageState dict (keys: name, status, attempt, …).
        new_status: The desired new status string.

    Returns:
        A new dict (copy of stage) with status updated to new_status.

    Raises:
        InvalidTransitionError: If the transition from current status to new_status
            is not permitted by the allow-list.
    """
    current = stage.get("status", "")
    allowed = VALID_TRANSITIONS.get(current, set())

    if new_status not in allowed:
        raise InvalidTransitionError(
            f"Invalid transition: {current} → {new_status} "
            f"(allowed from '{current}': {sorted(allowed) or 'none — terminal state'})"
        )

    updated = copy.copy(stage)
    updated["status"] = new_status
    return updated


# ---------------------------------------------------------------------------
# load_state / save_state
# ---------------------------------------------------------------------------


def load_state(state_path: str | Path) -> dict[str, Any]:
    """Load a RunState dict from a YAML file.

    Args:
        state_path: Path to state.yaml.

    Returns:
        Parsed state as a plain dict.

    Raises:
        FileNotFoundError: If the file does not exist.
        ValueError: If the file cannot be parsed as valid YAML.
    """
    path = Path(state_path)
    if not path.exists():
        raise FileNotFoundError(f"State file not found: {state_path}")

    try:
        with open(path) as f:
            data = yaml.safe_load(f)
    except yaml.YAMLError as exc:
        raise ValueError(f"Failed to parse state file {state_path}: {exc}") from exc

    if data is None:
        raise ValueError(f"State file is empty: {state_path}")

    if not isinstance(data, dict):
        raise ValueError(f"State file must contain a YAML mapping: {state_path}")

    return data


def save_state(state: dict[str, Any], state_path: str | Path) -> None:
    """Write a RunState dict to a YAML file atomically.

    Creates parent directories if they do not exist.

    Args:
        state: RunState dict to persist.
        state_path: Destination path for state.yaml.
    """
    path = Path(state_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    # Atomic write via temp file + rename
    tmp_path = path.with_suffix(".tmp")
    try:
        with open(tmp_path, "w") as f:
            yaml.safe_dump(state, f, default_flow_style=False, allow_unicode=True)
        tmp_path.replace(path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise
