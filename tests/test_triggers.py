"""Tests for US5 — Event triggers, routing, dedup, webhooks, and queuing.

Covers: EventRouter.match_event, should_dedup, handle_webhook,
handle_pipeline_complete, evaluate_schedule, EventQueue.
"""

from datetime import datetime, timezone
from unittest.mock import patch

import pytest

from clawpipe.models import EventTrigger, TriggerType
from clawpipe.triggers import (
    EventQueue,
    EventRouter,
    evaluate_schedule,
    handle_pipeline_complete,
    handle_webhook,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def webhook_trigger():
    """A webhook trigger accepting 'order.created' and 'order.updated'."""
    return EventTrigger(
        type=TriggerType.WEBHOOK,
        config={"event_types": ["order.created", "order.updated"]},
        queue_depth=5,
        dedup_window_ms=5000,
        enabled=True,
    )


@pytest.fixture
def pipeline_complete_trigger():
    """A pipeline-complete trigger watching for 'data-pipeline'."""
    return EventTrigger(
        type=TriggerType.PIPELINE_COMPLETE,
        config={"pipeline_name": "data-pipeline"},
        enabled=True,
    )


@pytest.fixture
def disabled_trigger():
    """A disabled webhook trigger."""
    return EventTrigger(
        type=TriggerType.WEBHOOK,
        config={"event_types": ["order.created"]},
        enabled=False,
    )


@pytest.fixture
def schedule_trigger():
    """A schedule trigger with a cron expression."""
    return EventTrigger(
        type=TriggerType.SCHEDULE,
        config={"cron": "*/5 * * * *"},
        enabled=True,
    )


# ---------------------------------------------------------------------------
# EventRouter.match_event
# ---------------------------------------------------------------------------


def test_match_event_webhook_matching_type(webhook_trigger):
    """match_event returns True when event_type is in the allowed list."""
    router = EventRouter(webhook_trigger)
    assert router.match_event("order.created", {}) is True


def test_match_event_webhook_non_matching_type(webhook_trigger):
    """match_event returns False for an event_type not in the allowed list."""
    router = EventRouter(webhook_trigger)
    assert router.match_event("order.deleted", {}) is False


def test_match_event_disabled_trigger(disabled_trigger):
    """match_event returns False when the trigger is disabled."""
    router = EventRouter(disabled_trigger)
    assert router.match_event("order.created", {}) is False


def test_match_event_pipeline_complete_type(pipeline_complete_trigger):
    """match_event returns True when event_type matches the trigger type value."""
    router = EventRouter(pipeline_complete_trigger)
    assert router.match_event("pipeline_complete", {}) is True


def test_match_event_pipeline_complete_non_matching(pipeline_complete_trigger):
    """match_event returns False for a non-matching event_type."""
    router = EventRouter(pipeline_complete_trigger)
    assert router.match_event("webhook", {}) is False


# ---------------------------------------------------------------------------
# EventRouter.should_dedup
# ---------------------------------------------------------------------------


def test_should_dedup_first_seen(webhook_trigger):
    """First occurrence of an event_id is not a duplicate."""
    router = EventRouter(webhook_trigger)
    assert router.should_dedup("evt-001") is False


def test_should_dedup_second_seen_within_window(webhook_trigger):
    """Second occurrence within the dedup window is flagged as duplicate."""
    router = EventRouter(webhook_trigger)
    router.should_dedup("evt-001")
    assert router.should_dedup("evt-001") is True


def test_should_dedup_different_ids(webhook_trigger):
    """Different event IDs are not treated as duplicates."""
    router = EventRouter(webhook_trigger)
    router.should_dedup("evt-001")
    assert router.should_dedup("evt-002") is False


# ---------------------------------------------------------------------------
# handle_webhook
# ---------------------------------------------------------------------------


def test_handle_webhook_valid_event(webhook_trigger):
    """handle_webhook accepts a payload with a valid event_type."""
    result = handle_webhook(
        webhook_trigger,
        {"event_type": "order.created", "data": {"id": 42}},
    )
    assert result["accepted"] is True
    assert result["queue_position"] == 1


def test_handle_webhook_invalid_event_type(webhook_trigger):
    """handle_webhook raises ValueError for an unallowed event_type."""
    with pytest.raises(ValueError, match="not in allowed types"):
        handle_webhook(
            webhook_trigger,
            {"event_type": "order.deleted", "data": {}},
        )


def test_handle_webhook_missing_event_type(webhook_trigger):
    """handle_webhook raises ValueError when event_type is missing."""
    with pytest.raises(ValueError, match="missing required 'event_type'"):
        handle_webhook(webhook_trigger, {"data": {}})


# ---------------------------------------------------------------------------
# handle_pipeline_complete
# ---------------------------------------------------------------------------


def test_handle_pipeline_complete_match(pipeline_complete_trigger):
    """handle_pipeline_complete returns True when names match."""
    assert handle_pipeline_complete(pipeline_complete_trigger, "data-pipeline") is True


def test_handle_pipeline_complete_no_match(pipeline_complete_trigger):
    """handle_pipeline_complete returns False when names don't match."""
    assert handle_pipeline_complete(pipeline_complete_trigger, "other-pipeline") is False


# ---------------------------------------------------------------------------
# evaluate_schedule
# ---------------------------------------------------------------------------


def test_evaluate_schedule_every_5_minutes():
    """'*/5 * * * *' matches when minute is divisible by 5."""
    # Mock datetime.now to return minute=10
    fake_now = datetime(2026, 3, 24, 14, 10, 0, tzinfo=timezone.utc)
    with patch("clawpipe.triggers.datetime") as mock_dt:
        mock_dt.now.return_value = fake_now
        mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
        assert evaluate_schedule("*/5 * * * *") is True


def test_evaluate_schedule_non_matching_minute():
    """'*/5 * * * *' does not match when minute is not divisible by 5."""
    fake_now = datetime(2026, 3, 24, 14, 7, 0, tzinfo=timezone.utc)
    with patch("clawpipe.triggers.datetime") as mock_dt:
        mock_dt.now.return_value = fake_now
        mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
        assert evaluate_schedule("*/5 * * * *") is False


def test_evaluate_schedule_specific_minute_and_hour():
    """'30 14 * * *' matches at 14:30."""
    fake_now = datetime(2026, 3, 24, 14, 30, 0, tzinfo=timezone.utc)
    with patch("clawpipe.triggers.datetime") as mock_dt:
        mock_dt.now.return_value = fake_now
        mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
        assert evaluate_schedule("30 14 * * *") is True


def test_evaluate_schedule_wildcard_both():
    """'* * * * *' always matches."""
    fake_now = datetime(2026, 3, 24, 3, 47, 0, tzinfo=timezone.utc)
    with patch("clawpipe.triggers.datetime") as mock_dt:
        mock_dt.now.return_value = fake_now
        mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
        assert evaluate_schedule("* * * * *") is True


def test_evaluate_schedule_too_few_fields():
    """Cron expression with fewer than 2 fields returns False."""
    assert evaluate_schedule("*/5") is False


# ---------------------------------------------------------------------------
# EventQueue
# ---------------------------------------------------------------------------


def test_event_queue_enqueue_returns_position():
    """enqueue returns 1-based position."""
    q = EventQueue(max_depth=3)
    assert q.enqueue({"type": "a"}) == 1
    assert q.enqueue({"type": "b"}) == 2


def test_event_queue_dequeue_fifo():
    """dequeue returns events in FIFO order."""
    q = EventQueue(max_depth=3)
    q.enqueue({"type": "first"})
    q.enqueue({"type": "second"})
    assert q.dequeue() == {"type": "first"}
    assert q.dequeue() == {"type": "second"}


def test_event_queue_dequeue_empty_returns_none():
    """dequeue returns None when the queue is empty."""
    q = EventQueue(max_depth=3)
    assert q.dequeue() is None


def test_event_queue_overflow():
    """enqueue raises ValueError when the queue is full."""
    q = EventQueue(max_depth=2)
    q.enqueue({"a": 1})
    q.enqueue({"b": 2})
    with pytest.raises(ValueError, match="Event queue full"):
        q.enqueue({"c": 3})


def test_event_queue_size():
    """size reflects current queue depth."""
    q = EventQueue(max_depth=5)
    assert q.size() == 0
    q.enqueue({"a": 1})
    assert q.size() == 1
    q.dequeue()
    assert q.size() == 0
