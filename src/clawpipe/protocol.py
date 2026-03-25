"""Typed message protocol for inter-stage communication in ClawPipe.

Provides MessageBus for publish/subscribe within a pipeline run,
JSONL serialization, env-var injection for downstream stages,
message validation via JSON Schema, and adversarial isolation.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema

from clawpipe.models import StageMessage


class MessageBus:
    """In-memory message store for typed inter-stage messages.

    Stages publish StageMessage objects; downstream stages subscribe
    by type and receive matching messages.
    """

    def __init__(self, log_path: Path | None = None) -> None:
        self._messages: dict[str, list[StageMessage]] = {}
        self._all: list[StageMessage] = []
        self.log_path = log_path

    def publish(self, message: StageMessage) -> None:
        """Add a message to the bus and optionally emit to JSONL log."""
        if message.type not in self._messages:
            self._messages[message.type] = []
        self._messages[message.type].append(message)
        self._all.append(message)

        if self.log_path is not None:
            _append_jsonl(self.log_path, message)

    def get_messages(self, msg_type: str) -> list[StageMessage]:
        """Return all messages of the given type."""
        return list(self._messages.get(msg_type, []))

    def all_messages(self) -> list[StageMessage]:
        """Return all messages across all types."""
        return list(self._all)


def serialize_messages(messages: list[StageMessage], log_path: Path) -> None:
    """Append messages to a JSONL file (like event_log pattern)."""
    log_path = Path(log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a") as f:
        for msg in messages:
            f.write(json.dumps(msg.model_dump()) + "\n")


def inject_subscribed_messages(
    bus: MessageBus,
    subscriptions: list[str],
) -> dict[str, str]:
    """Build env vars from subscribed message types.

    For each subscription type, retrieves messages from the bus and
    creates an env var: CLAWPIPE_MSG_{TYPE} = JSON array of message data.

    Returns a dict of env var name -> JSON value.
    """
    env_vars: dict[str, str] = {}
    for sub_type in subscriptions:
        messages = bus.get_messages(sub_type)
        if messages:
            data_list = [msg.data for msg in messages]
            env_key = f"CLAWPIPE_MSG_{sub_type.upper()}"
            env_vars[env_key] = json.dumps(data_list)
    return env_vars


def validate_message(
    message: StageMessage,
    schema: dict[str, Any] | None = None,
) -> bool:
    """Validate a StageMessage's data against a JSON Schema.

    If *schema* is None, returns True (no validation needed).
    On validation failure, raises ValueError with the error detail.
    """
    if schema is None:
        return True

    try:
        jsonschema.validate(instance=message.data, schema=schema)
    except jsonschema.ValidationError as exc:
        raise ValueError(f"Message validation failed: {exc.message}") from exc

    return True


def create_isolated_bus(log_path: Path | None = None) -> MessageBus:
    """Create a fresh MessageBus that shares no state with any other bus.

    Used for adversarial isolation: a stage with adversarial_review config
    gets its own bus so it cannot read or pollute other stages' messages.
    """
    return MessageBus(log_path=log_path)


def _append_jsonl(log_path: Path, message: StageMessage) -> None:
    """Append a single message to JSONL log file."""
    log_path = Path(log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a") as f:
        f.write(json.dumps(message.model_dump()) + "\n")
