"""Structured audit logger for ClawPipe pipeline runs.

Provides:
- write_audit_entry: append a YAML audit entry to a date-partitioned log
- load_audit_entries: read audit entries for a given date
"""

from __future__ import annotations

import fcntl
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from clawpipe.models import AuditEntry


def write_audit_entry(entry: AuditEntry, log_dir: str | Path) -> str:
    """Append a YAML audit entry to {log_dir}/YYYY-MM-DD.yaml.

    Creates directories if missing. Uses fcntl advisory lock to prevent
    concurrent write corruption.

    Args:
        entry: The AuditEntry to persist.
        log_dir: Directory where date-partitioned audit files are stored.

    Returns:
        Absolute path of the file written to.
    """
    log_dir = Path(log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    log_path = log_dir / f"{today}.yaml"

    entry_dict = entry.model_dump(mode="json")
    yaml_fragment = yaml.dump(
        entry_dict,
        default_flow_style=False,
        allow_unicode=True,
        sort_keys=False,
    )

    with open(log_path, "a", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            f.write("---\n")
            f.write(yaml_fragment)
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)

    return str(log_path.resolve())


def load_audit_entries(
    log_dir: str | Path,
    date: str | None = None,
) -> list[dict[str, Any]]:
    """Load audit entries from a date-partitioned YAML file.

    Args:
        log_dir: Directory where date-partitioned audit files are stored.
        date: ISO date string (YYYY-MM-DD). If None, uses today (UTC).

    Returns:
        List of audit entry dicts in file order. Empty list if file does
        not exist or contains no documents.
    """
    log_dir = Path(log_dir)

    if date is None:
        date = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    log_path = log_dir / f"{date}.yaml"

    if not log_path.exists():
        return []

    with open(log_path, encoding="utf-8") as f:
        content = f.read()

    if not content.strip():
        return []

    entries: list[dict[str, Any]] = []
    for doc in yaml.safe_load_all(content):
        if doc is not None:
            entries.append(doc)

    return entries
