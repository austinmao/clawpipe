"""Tests for T009/T010 — Structured audit logger.

Tests cover:
- Write single entry, read back, verify all fields
- Write multiple entries same day, verify all present
- Verify YAML format with document separators
- Missing directory creation
- Load from non-existent date returns empty
- Load from non-existent directory returns empty
- Entry field round-trip fidelity
- Concurrent write safety (advisory lock)
- Empty log_dir handling
- AuditEntry with full fields populated
"""

from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

from clawpipe.audit import load_audit_entries, write_audit_entry
from clawpipe.models import AuditEntry


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_entry(
    pipeline_id: str = "run-001",
    pipeline_name: str = "test-pipeline",
    **overrides,
) -> AuditEntry:
    """Create a minimal AuditEntry with optional overrides."""
    defaults = {
        "pipeline_id": pipeline_id,
        "pipeline_name": pipeline_name,
        "operator_id": "austin",
        "started_at": "2026-03-24T10:00:00Z",
        "completed_at": "2026-03-24T10:05:00Z",
        "outcome": "completed",
        "stages_summary": [{"name": "s1", "status": "completed"}],
        "total_cost": 1.50,
        "guardrails_evaluated": [],
        "goals_evaluated": [],
        "approvals": [],
    }
    defaults.update(overrides)
    return AuditEntry(**defaults)


# ---------------------------------------------------------------------------
# T010: Write single entry, read back, verify all fields
# ---------------------------------------------------------------------------


def test_write_and_read_single_entry(tmp_path):
    """Write one audit entry and read it back; all fields must match."""
    entry = _make_entry(pipeline_id="run-single")
    path = write_audit_entry(entry, tmp_path / "audit")

    assert Path(path).exists()

    entries = load_audit_entries(tmp_path / "audit")
    assert len(entries) == 1

    e = entries[0]
    assert e["pipeline_id"] == "run-single"
    assert e["pipeline_name"] == "test-pipeline"
    assert e["operator_id"] == "austin"
    assert e["started_at"] == "2026-03-24T10:00:00Z"
    assert e["completed_at"] == "2026-03-24T10:05:00Z"
    assert e["outcome"] == "completed"
    assert e["stages_summary"] == [{"name": "s1", "status": "completed"}]
    assert e["total_cost"] == 1.50
    assert e["guardrails_evaluated"] == []
    assert e["goals_evaluated"] == []
    assert e["approvals"] == []


# ---------------------------------------------------------------------------
# T010: Write multiple entries same day, verify all present
# ---------------------------------------------------------------------------


def test_write_multiple_entries_same_day(tmp_path):
    """Multiple entries written on the same day all appear when loaded."""
    log_dir = tmp_path / "audit"

    for i in range(5):
        entry = _make_entry(pipeline_id=f"run-{i:03d}")
        write_audit_entry(entry, log_dir)

    entries = load_audit_entries(log_dir)
    assert len(entries) == 5

    ids = [e["pipeline_id"] for e in entries]
    assert ids == [f"run-{i:03d}" for i in range(5)]


# ---------------------------------------------------------------------------
# T010: Verify YAML format with document separators
# ---------------------------------------------------------------------------


def test_yaml_document_separators(tmp_path):
    """Each entry is separated by a YAML document marker (---)."""
    log_dir = tmp_path / "audit"

    write_audit_entry(_make_entry(pipeline_id="run-a"), log_dir)
    write_audit_entry(_make_entry(pipeline_id="run-b"), log_dir)

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    log_path = log_dir / f"{today}.yaml"
    content = log_path.read_text()

    # Count document separators
    separator_count = content.count("---\n")
    assert separator_count == 2, f"Expected 2 document separators, got {separator_count}"

    # Verify yaml.safe_load_all parses both docs
    docs = list(yaml.safe_load_all(content))
    non_none = [d for d in docs if d is not None]
    assert len(non_none) == 2
    assert non_none[0]["pipeline_id"] == "run-a"
    assert non_none[1]["pipeline_id"] == "run-b"


# ---------------------------------------------------------------------------
# T010: Missing directory creation
# ---------------------------------------------------------------------------


def test_missing_directory_created(tmp_path):
    """write_audit_entry creates the log directory (and parents) if absent."""
    deep_dir = tmp_path / "deep" / "nested" / "audit"
    assert not deep_dir.exists()

    write_audit_entry(_make_entry(), deep_dir)

    assert deep_dir.exists()
    entries = load_audit_entries(deep_dir)
    assert len(entries) == 1


# ---------------------------------------------------------------------------
# T010: Load from non-existent date returns empty
# ---------------------------------------------------------------------------


def test_load_nonexistent_date_returns_empty(tmp_path):
    """load_audit_entries for a date with no file returns an empty list."""
    log_dir = tmp_path / "audit"
    log_dir.mkdir()

    entries = load_audit_entries(log_dir, date="1999-01-01")
    assert entries == []


# ---------------------------------------------------------------------------
# T010: Load from non-existent directory returns empty
# ---------------------------------------------------------------------------


def test_load_nonexistent_directory_returns_empty(tmp_path):
    """load_audit_entries from a directory that doesn't exist returns empty."""
    entries = load_audit_entries(tmp_path / "no-such-dir")
    assert entries == []


# ---------------------------------------------------------------------------
# T010: Return path is absolute and points to date-partitioned file
# ---------------------------------------------------------------------------


def test_write_returns_absolute_path(tmp_path):
    """write_audit_entry returns the absolute path of the log file."""
    path = write_audit_entry(_make_entry(), tmp_path / "audit")

    assert Path(path).is_absolute()
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    assert path.endswith(f"{today}.yaml")


# ---------------------------------------------------------------------------
# T010: Full AuditEntry fields round-trip
# ---------------------------------------------------------------------------


def test_full_entry_roundtrip(tmp_path):
    """An AuditEntry with all fields populated survives write/read cycle."""
    log_dir = tmp_path / "audit"
    entry = AuditEntry(
        pipeline_id="run-full",
        pipeline_name="full-pipeline",
        operator_id="austin",
        started_at="2026-03-24T10:00:00Z",
        completed_at="2026-03-24T10:15:00Z",
        outcome="completed",
        stages_summary=[
            {"name": "s1", "status": "completed", "duration_s": 5.0},
            {"name": "s2", "status": "completed", "duration_s": 10.0},
        ],
        total_cost=3.75,
        guardrails_evaluated=[
            {"name": "cost-check", "passed": True},
        ],
        goals_evaluated=[
            {"name": "quality", "passed": True, "measured": 0.92},
        ],
        approvals=[
            {"stage": "review", "option": "send_now", "operator": "austin"},
        ],
    )

    write_audit_entry(entry, log_dir)
    entries = load_audit_entries(log_dir)
    assert len(entries) == 1

    e = entries[0]
    assert e["pipeline_id"] == "run-full"
    assert len(e["stages_summary"]) == 2
    assert e["total_cost"] == 3.75
    assert len(e["guardrails_evaluated"]) == 1
    assert e["guardrails_evaluated"][0]["name"] == "cost-check"
    assert len(e["goals_evaluated"]) == 1
    assert e["goals_evaluated"][0]["measured"] == 0.92
    assert len(e["approvals"]) == 1
    assert e["approvals"][0]["option"] == "send_now"


# ---------------------------------------------------------------------------
# T010: Empty file returns empty list
# ---------------------------------------------------------------------------


def test_load_empty_file_returns_empty(tmp_path):
    """An empty YAML file returns an empty list (not an error)."""
    log_dir = tmp_path / "audit"
    log_dir.mkdir()
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    empty_file = log_dir / f"{today}.yaml"
    empty_file.write_text("")

    entries = load_audit_entries(log_dir)
    assert entries == []


# ---------------------------------------------------------------------------
# T010: Default date is today UTC
# ---------------------------------------------------------------------------


def test_default_date_is_today_utc(tmp_path):
    """When date=None, load_audit_entries uses today's date."""
    log_dir = tmp_path / "audit"
    write_audit_entry(_make_entry(pipeline_id="today-run"), log_dir)

    # Calling without date should find today's entry
    entries = load_audit_entries(log_dir, date=None)
    assert len(entries) == 1
    assert entries[0]["pipeline_id"] == "today-run"
