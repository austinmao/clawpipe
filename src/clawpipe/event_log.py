"""JSONL event log for ClawPipe pipeline runs.

Provides:
- emit_event: append an event to the JSONL log
- filter_events: read and filter events by type
- tail_events: return the last N events
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

# ---------------------------------------------------------------------------
# Known event types
# ---------------------------------------------------------------------------

EVENT_TYPES: frozenset[str] = frozenset([
    # v0.1.0 — pipeline & stage lifecycle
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
    # v0.2.0 — reflection, quality, model routing, BEADS
    "reflection_iteration",
    "reflection_passed",
    "reflection_escalated",
    "quality_scored",
    "regression_detected",
    "model_routed",
    "beads_ready",
    "beads_primed",
    # v0.3.0 — approval, goals, guardrails, triggers, factory, rubric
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
    # v0.4.0 — reasoning, RAG, messages, observability, waves, priority
    "reasoning_step",
    "rag_retrieved",
    "rag_empty",
    "message_published",
    "message_received",
    "opik_unavailable",
    "guardrail_evaluated",
    "wave_dispatched",
    "priority_dequeued",
    # v0.5.0 — agent dispatch, RAG validation, learning, exploration
    "agent_dispatched",
    "agent_completed",
    "agent_timeout",
    "rag_validated",
    "rag_stale_filtered",
    "helpfulness_updated",
    "priming_measured",
    "principle_extracted",
    "discovery_trigger",
    "exploration_finding",
    # v0.6.0 — native agent dispatch protocol
    "agent_dispatch_requested",
    "agent_dispatch_completed",
    "agent_dispatch_failed",
    "agent_fallback_triggered",
    "quality_gate_rejected",
    "quality_gate_passed",
    "replan_requested",
    "compensation_requested",
    "compensation_completed",
    "dispatch_cost_recorded",
    "heartbeat_received",
    "thoroughness_auto_resolved",
])


# ---------------------------------------------------------------------------
# emit_event
# ---------------------------------------------------------------------------


def emit_event(
    log_file: str | Path,
    event_type: str,
    **kwargs: object,
) -> None:
    """Append a JSONL event record to the log file.

    Creates parent directories automatically.

    Args:
        log_file: Path to the .jsonl log file.
        event_type: One of the 21 recognised event type strings.
        **kwargs: Additional fields to include in the event record (e.g. pipeline_id, stage).
    """
    path = Path(log_file)
    path.parent.mkdir(parents=True, exist_ok=True)

    event: dict[str, object] = {
        "event_type": event_type,
        "ts": datetime.now(timezone.utc).isoformat(),
    }
    # Merge extra kwargs; None values are still included (caller decides)
    event.update(kwargs)

    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(event) + "\n")


# ---------------------------------------------------------------------------
# filter_events
# ---------------------------------------------------------------------------


def filter_events(
    log_path: str | Path,
    event_type: Optional[str],
) -> list[dict]:
    """Read all valid JSON lines from the log and optionally filter by event_type.

    Corrupt / non-JSON lines are silently skipped.

    Args:
        log_path: Path to the .jsonl log file.
        event_type: If provided, only return events where event["event_type"] == event_type.
                    If None, return all valid events.

    Returns:
        List of event dicts in file order.
    """
    path = Path(log_path)
    if not path.exists():
        return []

    results: list[dict] = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                # Skip corrupt lines
                continue
            if event_type is None or event.get("event_type") == event_type:
                results.append(event)

    return results


# ---------------------------------------------------------------------------
# tail_events
# ---------------------------------------------------------------------------


def tail_events(log_path: str | Path, n: int) -> list[dict]:
    """Return the last N valid events from the log file.

    Corrupt / non-JSON lines are silently skipped.

    Args:
        log_path: Path to the .jsonl log file.
        n: Maximum number of events to return.

    Returns:
        The last N events in chronological order (oldest first within the slice).
    """
    all_events = filter_events(log_path, event_type=None)
    return all_events[-n:] if n > 0 else []
