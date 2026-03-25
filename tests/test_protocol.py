"""Tests for the typed message protocol module."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from clawpipe.agent_card import build_cross_pipeline_envelope, get_agent_card
from clawpipe.models import StageMessage
from clawpipe.protocol import (
    MessageBus,
    create_isolated_bus,
    inject_subscribed_messages,
    serialize_messages,
    validate_message,
)

# ---------------------------------------------------------------------------
# MessageBus — publish and get
# ---------------------------------------------------------------------------


class TestMessageBusPublish:
    def test_publish_and_get_by_type(self):
        """Published messages are retrievable by type."""
        bus = MessageBus()
        msg = StageMessage(type="artifact_ready", data={"path": "/tmp/out.txt"}, publisher="stage-one")
        bus.publish(msg)

        result = bus.get_messages("artifact_ready")
        assert len(result) == 1
        assert result[0].data["path"] == "/tmp/out.txt"

    def test_get_messages_returns_empty_for_unknown_type(self):
        """Querying an unregistered type returns empty list."""
        bus = MessageBus()
        assert bus.get_messages("nonexistent") == []

    def test_all_messages_returns_all(self):
        """all_messages() returns messages across all types."""
        bus = MessageBus()
        bus.publish(StageMessage(type="type_a", data={"key": "a"}, publisher="s1"))
        bus.publish(StageMessage(type="type_b", data={"key": "b"}, publisher="s2"))
        bus.publish(StageMessage(type="type_a", data={"key": "c"}, publisher="s3"))

        all_msgs = bus.all_messages()
        assert len(all_msgs) == 3

    def test_multiple_messages_same_type(self):
        """Multiple messages of the same type are all stored."""
        bus = MessageBus()
        bus.publish(StageMessage(type="metrics", data={"value": 1}, publisher="s1"))
        bus.publish(StageMessage(type="metrics", data={"value": 2}, publisher="s2"))

        result = bus.get_messages("metrics")
        assert len(result) == 2
        assert result[0].data["value"] == 1
        assert result[1].data["value"] == 2

    def test_publish_emits_to_jsonl_log(self, tmp_path: Path):
        """When log_path is set, publish appends to JSONL file."""
        log_file = tmp_path / "messages.jsonl"
        bus = MessageBus(log_path=log_file)
        bus.publish(StageMessage(type="test", data={"x": 1}, publisher="s1"))
        bus.publish(StageMessage(type="test", data={"x": 2}, publisher="s2"))

        assert log_file.exists()
        lines = log_file.read_text().strip().split("\n")
        assert len(lines) == 2
        record = json.loads(lines[0])
        assert record["type"] == "test"
        assert record["data"]["x"] == 1


# ---------------------------------------------------------------------------
# serialize_messages
# ---------------------------------------------------------------------------


class TestSerializeMessages:
    def test_writes_jsonl_file(self, tmp_path: Path):
        """serialize_messages writes all messages as JSONL."""
        log_file = tmp_path / "logs" / "messages.jsonl"
        messages = [
            StageMessage(type="a", data={"k": "v1"}, publisher="s1"),
            StageMessage(type="b", data={"k": "v2"}, publisher="s2"),
        ]

        serialize_messages(messages, log_file)

        assert log_file.exists()
        lines = log_file.read_text().strip().split("\n")
        assert len(lines) == 2
        assert json.loads(lines[0])["type"] == "a"
        assert json.loads(lines[1])["type"] == "b"

    def test_appends_to_existing_file(self, tmp_path: Path):
        """serialize_messages appends, does not overwrite."""
        log_file = tmp_path / "messages.jsonl"
        first_batch = [StageMessage(type="first", data={}, publisher="s1")]
        second_batch = [StageMessage(type="second", data={}, publisher="s2")]

        serialize_messages(first_batch, log_file)
        serialize_messages(second_batch, log_file)

        lines = log_file.read_text().strip().split("\n")
        assert len(lines) == 2

    def test_creates_parent_directories(self, tmp_path: Path):
        """serialize_messages creates parent dirs if they don't exist."""
        log_file = tmp_path / "deep" / "nested" / "messages.jsonl"
        serialize_messages([StageMessage(type="t", data={}, publisher="p")], log_file)
        assert log_file.exists()


# ---------------------------------------------------------------------------
# inject_subscribed_messages
# ---------------------------------------------------------------------------


class TestInjectSubscribedMessages:
    def test_builds_env_vars_for_subscribed_types(self):
        """Creates CLAWPIPE_MSG_{TYPE} env vars for each subscription."""
        bus = MessageBus()
        bus.publish(StageMessage(type="artifact_ready", data={"path": "/out.txt"}, publisher="s1"))
        bus.publish(StageMessage(type="metrics", data={"value": 42}, publisher="s2"))

        env_vars = inject_subscribed_messages(bus, ["artifact_ready", "metrics"])

        assert "CLAWPIPE_MSG_ARTIFACT_READY" in env_vars
        assert "CLAWPIPE_MSG_METRICS" in env_vars
        parsed = json.loads(env_vars["CLAWPIPE_MSG_ARTIFACT_READY"])
        assert len(parsed) == 1
        assert parsed[0]["path"] == "/out.txt"

    def test_empty_subscription_returns_empty(self):
        """No subscriptions returns empty dict."""
        bus = MessageBus()
        env_vars = inject_subscribed_messages(bus, [])
        assert env_vars == {}

    def test_unmatched_subscription_omitted(self):
        """Subscription types with no messages are not in result."""
        bus = MessageBus()
        bus.publish(StageMessage(type="existing", data={"k": "v"}, publisher="s1"))

        env_vars = inject_subscribed_messages(bus, ["nonexistent"])
        assert env_vars == {}

    def test_multiple_messages_per_type(self):
        """Multiple messages of same type are serialized as JSON array."""
        bus = MessageBus()
        bus.publish(StageMessage(type="data", data={"v": 1}, publisher="s1"))
        bus.publish(StageMessage(type="data", data={"v": 2}, publisher="s2"))

        env_vars = inject_subscribed_messages(bus, ["data"])
        parsed = json.loads(env_vars["CLAWPIPE_MSG_DATA"])
        assert len(parsed) == 2
        assert parsed[0]["v"] == 1
        assert parsed[1]["v"] == 2


# ---------------------------------------------------------------------------
# validate_message — US8
# ---------------------------------------------------------------------------


class TestValidateMessage:
    def test_none_schema_returns_true(self):
        """When schema is None, validation always passes."""
        msg = StageMessage(type="test", data={"anything": "goes"}, publisher="s1")
        assert validate_message(msg) is True

    def test_valid_data_passes(self):
        """Data conforming to schema returns True."""
        schema = {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        }
        msg = StageMessage(type="test", data={"name": "hello"}, publisher="s1")
        assert validate_message(msg, schema=schema) is True

    def test_invalid_data_raises_value_error(self):
        """Data violating schema raises ValueError."""
        schema = {
            "type": "object",
            "properties": {"count": {"type": "integer"}},
            "required": ["count"],
        }
        msg = StageMessage(type="test", data={"count": "not-a-number"}, publisher="s1")
        with pytest.raises(ValueError, match="Message validation failed"):
            validate_message(msg, schema=schema)

    def test_missing_required_field_raises(self):
        """Missing required field raises ValueError."""
        schema = {
            "type": "object",
            "properties": {"required_field": {"type": "string"}},
            "required": ["required_field"],
        }
        msg = StageMessage(type="test", data={}, publisher="s1")
        with pytest.raises(ValueError):
            validate_message(msg, schema=schema)


# ---------------------------------------------------------------------------
# create_isolated_bus — US8 adversarial isolation
# ---------------------------------------------------------------------------


class TestCreateIsolatedBus:
    def test_returns_empty_bus(self):
        """Isolated bus starts with no messages."""
        bus = create_isolated_bus()
        assert bus.all_messages() == []

    def test_shares_no_state_with_other_bus(self):
        """Two isolated buses are completely independent."""
        bus_a = create_isolated_bus()
        bus_b = create_isolated_bus()

        bus_a.publish(StageMessage(type="private", data={"secret": True}, publisher="a"))

        assert len(bus_a.all_messages()) == 1
        assert len(bus_b.all_messages()) == 0

    def test_isolated_bus_accepts_log_path(self, tmp_path: Path):
        """Isolated bus can optionally log to a JSONL file."""
        log_file = tmp_path / "isolated.jsonl"
        bus = create_isolated_bus(log_path=log_file)
        bus.publish(StageMessage(type="test", data={"x": 1}, publisher="s"))
        assert log_file.exists()


# ---------------------------------------------------------------------------
# get_agent_card — US8
# ---------------------------------------------------------------------------


class TestGetAgentCard:
    def test_has_required_fields(self):
        """Agent card includes name, version, and skills."""
        card = get_agent_card()
        assert card["name"] == "ClawPipe"
        assert "version" in card
        assert isinstance(card["skills"], list)
        assert len(card["skills"]) >= 5

    def test_version_matches_package(self):
        """Card version matches __version__."""
        from clawpipe import __version__
        card = get_agent_card()
        assert card["version"] == __version__

    def test_skills_have_id_and_name(self):
        """Each skill entry has id and name fields."""
        card = get_agent_card()
        for skill in card["skills"]:
            assert "id" in skill
            assert "name" in skill

    def test_capabilities_present(self):
        """Card includes capabilities dict."""
        card = get_agent_card()
        assert "capabilities" in card
        assert card["capabilities"]["streaming"] is False


# ---------------------------------------------------------------------------
# build_cross_pipeline_envelope — US8
# ---------------------------------------------------------------------------


class TestBuildCrossPipelineEnvelope:
    def test_has_correlation_id(self):
        """Envelope gets a UUID correlation_id."""
        env = build_cross_pipeline_envelope("run-1", "test-pipe", ["step-a"])
        assert env.correlation_id
        assert len(env.correlation_id) == 36  # UUID format

    def test_includes_pipeline_info(self):
        """Envelope includes source pipeline and steps."""
        env = build_cross_pipeline_envelope("run-1", "test-pipe", ["step-a", "step-b"])
        assert "run-1" in env.source_pipeline
        assert "test-pipe" in env.source_pipeline
        assert env.completed_steps == ["step-a", "step-b"]

    def test_optional_quality_score(self):
        """Quality score is optional."""
        env = build_cross_pipeline_envelope("r1", "p1", [], quality_score=0.85)
        assert env.quality_score == 0.85

    def test_optional_artifacts(self):
        """Artifacts list is optional."""
        env = build_cross_pipeline_envelope("r1", "p1", [], artifacts=["/out/report.md"])
        assert env.artifacts == ["/out/report.md"]
