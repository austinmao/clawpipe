"""Tests for clawpipe.priority — score_event + PriorityQueue."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from clawpipe.models import PriorityEvent
from clawpipe.priority import PriorityQueue, score_event

# ---------------------------------------------------------------------------
# score_event
# ---------------------------------------------------------------------------


class TestScoreEvent:
    def test_webhook_default_importance(self) -> None:
        assert score_event("webhook") == 130.0  # 80 + 50

    def test_schedule_default_importance(self) -> None:
        assert score_event("schedule") == 90.0  # 40 + 50

    def test_pipeline_complete_default(self) -> None:
        assert score_event("pipeline_complete") == 110.0  # 60 + 50

    def test_file_change_default(self) -> None:
        assert score_event("file_change") == 80.0  # 30 + 50

    def test_unknown_type_uses_default_urgency(self) -> None:
        assert score_event("custom_event") == 100.0  # 50 + 50

    def test_custom_pipeline_importance(self) -> None:
        assert score_event("webhook", pipeline_importance=100.0) == 180.0  # 80 + 100

    def test_zero_importance(self) -> None:
        assert score_event("schedule", pipeline_importance=0.0) == 40.0  # 40 + 0


# ---------------------------------------------------------------------------
# PriorityQueue — basic operations
# ---------------------------------------------------------------------------


class TestPriorityQueueBasic:
    def test_enqueue_and_dequeue_single(self) -> None:
        q = PriorityQueue(max_depth=5)
        ev = PriorityEvent(event_type="webhook", priority_score=130.0)
        pos = q.enqueue(ev)
        assert pos == 1
        assert q.size() == 1
        result = q.dequeue()
        assert isinstance(result, PriorityEvent), "Dequeue must return a PriorityEvent"
        assert result.event_type == "webhook"
        assert result.priority_score == 130.0
        assert q.size() == 0

    def test_dequeue_empty_returns_none(self) -> None:
        q = PriorityQueue()
        assert q.dequeue() is None

    def test_enqueue_three_dequeue_in_priority_order(self) -> None:
        q = PriorityQueue(max_depth=5)
        low = PriorityEvent(event_type="file_change", priority_score=80.0)
        mid = PriorityEvent(event_type="schedule", priority_score=90.0)
        high = PriorityEvent(event_type="webhook", priority_score=130.0)

        q.enqueue(mid)
        q.enqueue(low)
        q.enqueue(high)

        first = q.dequeue()
        second = q.dequeue()
        third = q.dequeue()

        assert first is not None and first.priority_score == 130.0
        assert second is not None and second.priority_score == 90.0
        assert third is not None and third.priority_score == 80.0

    def test_size_reflects_queue_state(self) -> None:
        q = PriorityQueue(max_depth=3)
        assert q.size() == 0
        q.enqueue(PriorityEvent(event_type="webhook", priority_score=130.0))
        assert q.size() == 1
        q.enqueue(PriorityEvent(event_type="schedule", priority_score=90.0))
        assert q.size() == 2
        q.dequeue()
        assert q.size() == 1

    def test_peek_returns_all_as_dicts(self) -> None:
        q = PriorityQueue(max_depth=5)
        q.enqueue(PriorityEvent(event_type="webhook", priority_score=130.0))
        q.enqueue(PriorityEvent(event_type="schedule", priority_score=90.0))
        items = q.peek()
        assert len(items) == 2
        assert all(isinstance(item, dict) for item in items)
        assert items[0]["priority_score"] >= items[1]["priority_score"]


# ---------------------------------------------------------------------------
# PriorityQueue — overflow eviction
# ---------------------------------------------------------------------------


class TestPriorityQueueEviction:
    def test_evict_lowest_when_full(self) -> None:
        q = PriorityQueue(max_depth=2)
        q.enqueue(PriorityEvent(event_type="schedule", priority_score=90.0))
        q.enqueue(PriorityEvent(event_type="webhook", priority_score=130.0))
        assert q.size() == 2

        # New high-priority event should evict the lowest (90)
        q.enqueue(PriorityEvent(event_type="pipeline_complete", priority_score=110.0))
        assert q.size() == 2

        items = q.peek()
        scores = [item["priority_score"] for item in items]
        assert 90.0 not in scores
        assert 130.0 in scores
        assert 110.0 in scores

    def test_low_priority_dropped_when_full(self) -> None:
        q = PriorityQueue(max_depth=2)
        q.enqueue(PriorityEvent(event_type="webhook", priority_score=130.0))
        q.enqueue(PriorityEvent(event_type="pipeline_complete", priority_score=110.0))

        # Low-priority event cannot outrank anything — dropped
        pos = q.enqueue(PriorityEvent(event_type="file_change", priority_score=80.0))
        assert pos == 3  # max_depth + 1 indicates dropped
        assert q.size() == 2


# ---------------------------------------------------------------------------
# PriorityQueue — reprioritize (time decay)
# ---------------------------------------------------------------------------


class TestPriorityQueueReprioritize:
    def test_old_events_get_higher_score(self) -> None:
        q = PriorityQueue(max_depth=5)
        old_time = (datetime.now(UTC) - timedelta(minutes=10)).isoformat()

        old_ev = PriorityEvent(
            event_type="file_change",
            priority_score=80.0,
            pipeline_importance=50.0,
            enqueued_at=old_time,
        )
        new_ev = PriorityEvent(
            event_type="file_change",
            priority_score=80.0,
            pipeline_importance=50.0,
            enqueued_at=datetime.now(UTC).isoformat(),
        )

        q.enqueue(old_ev)
        q.enqueue(new_ev)
        q.reprioritize()

        items = q.peek()
        # The old event should now have a higher score due to time decay
        assert items[0]["time_decay_bonus"] > items[1]["time_decay_bonus"]
        assert items[0]["priority_score"] > items[1]["priority_score"]

    def test_reprioritize_reorders(self) -> None:
        q = PriorityQueue(max_depth=5)
        old_time = (datetime.now(UTC) - timedelta(minutes=60)).isoformat()

        # Low-urgency but old
        old_low = PriorityEvent(
            event_type="file_change",
            priority_score=80.0,
            pipeline_importance=50.0,
            enqueued_at=old_time,
        )
        # Higher urgency but fresh
        new_high = PriorityEvent(
            event_type="schedule",
            priority_score=90.0,
            pipeline_importance=50.0,
            enqueued_at=datetime.now(UTC).isoformat(),
        )

        q.enqueue(new_high)
        q.enqueue(old_low)

        # Before reprioritize: new_high (90) is first
        items_before = q.peek()
        assert items_before[0]["event_type"] == "schedule"

        q.reprioritize()

        # After reprioritize: old_low gains +60 bonus → 80+60=140 > 90
        items_after = q.peek()
        assert items_after[0]["event_type"] == "file_change"


# ---------------------------------------------------------------------------
# PriorityQueue — auto-scoring on enqueue
# ---------------------------------------------------------------------------


class TestPriorityQueueAutoScore:
    def test_auto_scores_when_priority_is_zero(self) -> None:
        q = PriorityQueue(max_depth=5)
        ev = PriorityEvent(event_type="webhook", pipeline_importance=50.0)
        q.enqueue(ev)
        items = q.peek()
        assert items[0]["priority_score"] == 130.0  # 80 + 50

    def test_auto_stamps_event_id_and_enqueued_at(self) -> None:
        q = PriorityQueue(max_depth=5)
        ev = PriorityEvent(event_type="schedule")
        q.enqueue(ev)
        items = q.peek()
        assert items[0]["event_id"] != ""
        assert items[0]["enqueued_at"] != ""
