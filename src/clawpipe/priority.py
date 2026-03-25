"""Priority queue for ClawPipe event-driven pipeline triggers.

Provides scored event insertion, sorted dequeue (highest-priority-first),
time-decay reprioritization, and bounded eviction.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from clawpipe.models import PriorityEvent

# ---------------------------------------------------------------------------
# Urgency weight lookup
# ---------------------------------------------------------------------------

_URGENCY_WEIGHTS: dict[str, float] = {
    "webhook": 80.0,
    "pipeline_complete": 60.0,
    "schedule": 40.0,
    "file_change": 30.0,
}

_DEFAULT_URGENCY: float = 50.0


def score_event(event_type: str, pipeline_importance: float = 50.0) -> float:
    """Compute a priority score for an event.

    The score is the sum of the event type's urgency weight and the
    pipeline importance value.

    Args:
        event_type: One of the known trigger type strings.
        pipeline_importance: Caller-supplied importance weight (default 50).

    Returns:
        A float priority score (higher = more urgent).
    """
    urgency_weight = _URGENCY_WEIGHTS.get(event_type, _DEFAULT_URGENCY)
    return urgency_weight + pipeline_importance


# ---------------------------------------------------------------------------
# PriorityQueue
# ---------------------------------------------------------------------------


class PriorityQueue:
    """Bounded priority queue for :class:`PriorityEvent` items.

    Events are maintained in descending priority-score order.  When the
    queue is full, the lowest-priority event is evicted to make room for
    a higher-priority newcomer.

    Args:
        max_depth: Maximum number of events the queue can hold.
    """

    def __init__(self, max_depth: int = 10) -> None:
        self._max_depth = max_depth
        self._items: list[PriorityEvent] = []

    # -- public API --------------------------------------------------------

    def enqueue(self, event: PriorityEvent) -> int:
        """Insert *event* into the queue sorted by ``priority_score`` descending.

        If the queue is already at capacity the lowest-scored event is
        evicted (or the incoming event itself is dropped if it has the
        lowest score).

        Returns:
            The 1-based position of the event after insertion.
        """
        # Stamp metadata if missing
        if not event.event_id:
            event = event.model_copy(update={"event_id": uuid.uuid4().hex[:12]})
        if not event.enqueued_at:
            event = event.model_copy(
                update={"enqueued_at": datetime.now(UTC).isoformat()}
            )

        # Ensure priority_score is populated from components
        if event.priority_score == 0.0:
            event = event.model_copy(
                update={
                    "priority_score": score_event(
                        event.event_type, event.pipeline_importance
                    ),
                    "urgency_weight": _URGENCY_WEIGHTS.get(
                        event.event_type, _DEFAULT_URGENCY
                    ),
                }
            )

        if len(self._items) >= self._max_depth:
            # Evict lowest-priority item if new event outranks it
            if self._items and event.priority_score > self._items[-1].priority_score:
                self._items.pop()
            else:
                # New event is lower than everything — drop it at tail position
                return self._max_depth + 1

        # Binary-insert to maintain descending order
        pos = self._find_insert_position(event.priority_score)
        self._items.insert(pos, event)
        return pos + 1  # 1-based

    def dequeue(self) -> PriorityEvent | None:
        """Pop and return the highest-priority event, or ``None`` if empty."""
        if not self._items:
            return None
        return self._items.pop(0)

    def reprioritize(self) -> None:
        """Apply time-decay bonus and re-sort.

        Each event receives ``+1.0`` per full minute since its
        ``enqueued_at`` timestamp.
        """
        now = datetime.now(UTC)
        updated: list[PriorityEvent] = []
        for ev in self._items:
            bonus = 0.0
            if ev.enqueued_at:
                try:
                    enqueued = datetime.fromisoformat(ev.enqueued_at)
                    elapsed_minutes = (now - enqueued).total_seconds() / 60.0
                    bonus = max(0.0, elapsed_minutes)
                except (ValueError, TypeError):
                    bonus = 0.0

            base_score = score_event(ev.event_type, ev.pipeline_importance)
            new_score = base_score + bonus
            updated.append(
                ev.model_copy(
                    update={
                        "time_decay_bonus": bonus,
                        "priority_score": new_score,
                    }
                )
            )

        updated.sort(key=lambda e: e.priority_score, reverse=True)
        self._items = updated

    def size(self) -> int:
        """Return the current number of events in the queue."""
        return len(self._items)

    def peek(self) -> list[dict]:
        """Return all events as dicts for CLI display."""
        return [ev.model_dump() for ev in self._items]

    # -- internals ---------------------------------------------------------

    def _find_insert_position(self, score: float) -> int:
        """Find the index to insert at to maintain descending order."""
        for i, item in enumerate(self._items):
            if score > item.priority_score:
                return i
        return len(self._items)
