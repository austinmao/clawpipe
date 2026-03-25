"""Event-driven pipeline trigger subsystem for ClawPipe.

Handles: webhook events, pipeline-complete chaining, cron schedule matching,
event routing, dedup, and bounded event queuing.
"""

from __future__ import annotations

import time
from collections import deque
from datetime import datetime, timezone

from clawpipe.models import EventTrigger, TriggerType


# ---------------------------------------------------------------------------
# EventRouter — matches incoming events against a trigger config
# ---------------------------------------------------------------------------


class EventRouter:
    """Routes incoming events against a single EventTrigger configuration.

    Attributes:
        trigger: The trigger configuration to match events against.
    """

    def __init__(self, trigger: EventTrigger) -> None:
        self._trigger = trigger
        # dedup state: maps event_id → timestamp (epoch ms)
        self._seen_events: dict[str, float] = {}

    @property
    def trigger(self) -> EventTrigger:
        return self._trigger

    def match_event(self, event_type: str, payload: dict) -> bool:
        """Check if an event matches this trigger's configuration.

        For webhook triggers, the event_type must appear in the trigger's
        ``config.event_types`` list.  For other trigger types, the event_type
        must equal the trigger type's value.

        Args:
            event_type: The type string of the incoming event.
            payload: The event payload (unused for matching but kept for
                     future extensions).

        Returns:
            True if the event matches; False otherwise.
        """
        if not self._trigger.enabled:
            return False

        if self._trigger.type == TriggerType.WEBHOOK:
            allowed = self._trigger.config.get("event_types", [])
            return event_type in allowed

        return event_type == self._trigger.type.value

    def should_dedup(self, event_id: str) -> bool:
        """Check whether *event_id* was already seen within the dedup window.

        Returns True if the event is a **duplicate** (i.e. should be dropped).
        """
        now_ms = time.time() * 1000
        window = self._trigger.dedup_window_ms

        # Prune expired entries
        expired = [
            eid
            for eid, ts in self._seen_events.items()
            if (now_ms - ts) > window
        ]
        for eid in expired:
            del self._seen_events[eid]

        if event_id in self._seen_events:
            return True

        self._seen_events[event_id] = now_ms
        return False


# ---------------------------------------------------------------------------
# Webhook handler
# ---------------------------------------------------------------------------


def handle_webhook(trigger: EventTrigger, payload: dict) -> dict:
    """Validate and accept a webhook payload against trigger config.

    Args:
        trigger: An EventTrigger with type == WEBHOOK.
        payload: Must contain an ``event_type`` key whose value appears in
                 ``trigger.config["event_types"]``.

    Returns:
        ``{"accepted": True, "queue_position": int}`` on success.

    Raises:
        ValueError: If the payload's event_type is missing or not in the
                    allowed list.
    """
    event_type = payload.get("event_type")
    if event_type is None:
        raise ValueError("Payload missing required 'event_type' field")

    allowed = trigger.config.get("event_types", [])
    if event_type not in allowed:
        raise ValueError(
            f"Event type '{event_type}' not in allowed types: {allowed}"
        )

    queue = EventQueue(max_depth=trigger.queue_depth)
    position = queue.enqueue(payload)
    return {"accepted": True, "queue_position": position}


# ---------------------------------------------------------------------------
# Pipeline-complete handler
# ---------------------------------------------------------------------------


def handle_pipeline_complete(trigger: EventTrigger, completed_pipeline: str) -> bool:
    """Check whether a completed pipeline should fire this trigger.

    Args:
        trigger: An EventTrigger with type == PIPELINE_COMPLETE.
        completed_pipeline: The name of the pipeline that just finished.

    Returns:
        True if the trigger should fire.
    """
    expected = trigger.config.get("pipeline_name", "")
    return completed_pipeline == expected


# ---------------------------------------------------------------------------
# Schedule evaluator
# ---------------------------------------------------------------------------


def evaluate_schedule(cron_expr: str) -> bool:
    """Evaluate a simplified cron expression against the current time.

    Supported format: ``"minute hour * * *"`` (only minute and hour fields
    are evaluated; day/month/weekday fields are ignored when set to ``*``).

    Special forms:
    - ``*/N`` in the minute field: matches when ``now.minute % N == 0``.
    - ``*/N`` in the hour field: matches when ``now.hour % N == 0``.
    - Literal integer: matches when the field equals the value.
    - ``*``: always matches.

    Args:
        cron_expr: A cron-like expression string.

    Returns:
        True if the current time satisfies the expression.
    """
    parts = cron_expr.strip().split()
    if len(parts) < 2:
        return False

    now = datetime.now(tz=timezone.utc)

    minute_field = parts[0]
    hour_field = parts[1]

    if not _match_cron_field(minute_field, now.minute):
        return False
    if not _match_cron_field(hour_field, now.hour):
        return False

    return True


def _match_cron_field(field: str, value: int) -> bool:
    """Match a single cron field against a time component."""
    if field == "*":
        return True

    if field.startswith("*/"):
        try:
            divisor = int(field[2:])
        except ValueError:
            return False
        if divisor <= 0:
            return False
        return value % divisor == 0

    try:
        return int(field) == value
    except ValueError:
        return False


# ---------------------------------------------------------------------------
# EventQueue — bounded FIFO event buffer
# ---------------------------------------------------------------------------


class EventQueue:
    """Bounded FIFO queue for incoming events.

    Args:
        max_depth: Maximum number of events the queue can hold.
    """

    def __init__(self, max_depth: int = 10) -> None:
        self._max_depth = max_depth
        self._queue: deque[dict] = deque()

    def enqueue(self, event: dict) -> int:
        """Add an event to the queue.

        Args:
            event: The event payload to enqueue.

        Returns:
            The 1-based queue position of the newly added event.

        Raises:
            ValueError: If the queue is already at maximum depth.
        """
        if len(self._queue) >= self._max_depth:
            raise ValueError(
                f"Event queue full (max_depth={self._max_depth})"
            )
        self._queue.append(event)
        return len(self._queue)

    def dequeue(self) -> dict | None:
        """Remove and return the oldest event, or None if empty."""
        if not self._queue:
            return None
        return self._queue.popleft()

    def size(self) -> int:
        """Return the current number of events in the queue."""
        return len(self._queue)
