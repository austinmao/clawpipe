"""T019 (standalone fallback parity): Failing tests for _state_minimal.py.

These tests simulate ImportError from compiler.engine so the bundled minimal
fallback is exercised — verifying standalone install parity with state.py.

All tests are expected to FAIL until T018 (_state_minimal.py) is implemented.

Strategy: monkeypatch sys.modules to block compiler.engine before each import,
then import the minimal module directly.
"""

import importlib
import multiprocessing
import sys
import time
from pathlib import Path

import pytest
import yaml


# ---------------------------------------------------------------------------
# Fixture: block compiler.engine and import the minimal module cleanly
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _block_compiler(monkeypatch):
    """Ensure compiler.engine is not importable for every test in this file.

    This simulates a standalone pip-installed environment where the monorepo
    compiler package is absent.
    """
    # Block the compiler namespace entirely
    monkeypatch.setitem(sys.modules, "compiler", None)
    monkeypatch.setitem(sys.modules, "compiler.engine", None)
    monkeypatch.setitem(sys.modules, "compiler.engine.pipeline_state", None)

    # Force re-import of _state_minimal if it was already cached
    for key in list(sys.modules.keys()):
        if "clawpipe._state_minimal" in key or "clawpipe.state" in key:
            monkeypatch.delitem(sys.modules, key, raising=False)

    yield


@pytest.fixture
def minimal():
    """Import clawpipe._state_minimal after compiler is blocked."""
    import clawpipe._state_minimal as mod
    return mod


# ---------------------------------------------------------------------------
# Round-trip: load and save
# ---------------------------------------------------------------------------


def test_minimal_load_save(tmp_path, minimal):
    """State dict saved to YAML can be reloaded with identical content."""
    state_file = tmp_path / "state.yaml"
    original = {
        "pipeline_id": "run-001",
        "pipeline_name": "test-pipeline",
        "status": "running",
        "started_at": "2026-03-24T10:00:00+00:00",
        "completed_at": None,
        "stages": [
            {
                "name": "build",
                "status": "pending",
                "attempt": 0,
                "started_at": None,
                "completed_at": None,
                "failure_class": None,
                "error": None,
            }
        ],
        "args": {},
        "audit": [],
    }

    minimal.save_state(state=original, state_path=state_file)
    loaded = minimal.load_state(state_path=state_file)

    assert loaded["pipeline_id"] == original["pipeline_id"]
    assert loaded["pipeline_name"] == original["pipeline_name"]
    assert loaded["status"] == original["status"]
    assert loaded["stages"][0]["name"] == "build"
    assert loaded["stages"][0]["status"] == "pending"


def test_minimal_load_missing_file_raises(tmp_path, minimal):
    """Loading a non-existent state file raises FileNotFoundError."""
    missing = tmp_path / "nonexistent" / "state.yaml"
    with pytest.raises(FileNotFoundError):
        minimal.load_state(state_path=missing)


def test_minimal_save_creates_parent_dirs(tmp_path, minimal):
    """save_state creates parent directories if they don't exist."""
    state_file = tmp_path / "deep" / "nested" / "run-001" / "state.yaml"
    state = {"pipeline_id": "run-001", "status": "running", "stages": [], "audit": []}
    minimal.save_state(state=state, state_path=state_file)
    assert state_file.exists()


# ---------------------------------------------------------------------------
# FCNtl advisory locking
# ---------------------------------------------------------------------------


def _worker_write(state_path_str: str, pipeline_id: str, result_queue) -> None:
    """Worker process: acquire lock, write state, release."""
    import time

    # Re-import inside worker (fresh process, no monkeypatch)
    # We import directly since compiler may or may not be available in worker.
    try:
        import clawpipe._state_minimal as mod
    except ImportError:
        result_queue.put(("error", "import_failed"))
        return

    state = {
        "pipeline_id": pipeline_id,
        "status": "running",
        "stages": [],
        "audit": [],
    }
    try:
        mod.save_state(state=state, state_path=state_path_str)
        time.sleep(0.05)  # hold briefly to force contention
        loaded = mod.load_state(state_path=state_path_str)
        result_queue.put(("ok", loaded["pipeline_id"]))
    except Exception as exc:
        result_queue.put(("error", str(exc)))


def test_minimal_fcntl_lock(tmp_path, minimal):
    """Concurrent writes via two processes do not corrupt the state file.

    Both processes write sequentially (the lock serialises them); no mix of
    content from the two writes should appear in the final file.
    """
    state_file = tmp_path / "state.yaml"

    # Seed an initial state so the file exists
    initial_state = {"pipeline_id": "init", "status": "running", "stages": [], "audit": []}
    minimal.save_state(state=initial_state, state_path=state_file)

    q: multiprocessing.Queue = multiprocessing.Queue()
    p1 = multiprocessing.Process(
        target=_worker_write, args=(str(state_file), "process-1", q)
    )
    p2 = multiprocessing.Process(
        target=_worker_write, args=(str(state_file), "process-2", q)
    )

    p1.start()
    p2.start()
    p1.join(timeout=5)
    p2.join(timeout=5)

    results = []
    while not q.empty():
        results.append(q.get_nowait())

    # Both must have succeeded (no errors)
    errors = [r for r in results if r[0] == "error"]
    assert errors == [], f"Lock contention caused errors: {errors}"

    # File must still be valid YAML (not corrupted)
    content = state_file.read_text()
    loaded = yaml.safe_load(content)
    assert isinstance(loaded, dict)
    assert "pipeline_id" in loaded


# ---------------------------------------------------------------------------
# mark_stage_running
# ---------------------------------------------------------------------------


def test_minimal_mark_stage_running(tmp_path, minimal):
    """mark_stage_running sets the named stage status to 'running'."""
    state_file = tmp_path / "state.yaml"
    state = {
        "pipeline_id": "run-001",
        "status": "running",
        "stages": [
            {"name": "build", "status": "pending", "attempt": 0,
             "started_at": None, "completed_at": None,
             "failure_class": None, "error": None},
        ],
        "audit": [],
    }
    minimal.save_state(state=state, state_path=state_file)

    minimal.mark_stage_running(state_path=state_file, stage_name="build")

    loaded = minimal.load_state(state_path=state_file)
    build = next(s for s in loaded["stages"] if s["name"] == "build")
    assert build["status"] == "running"
    assert build["started_at"] is not None


# ---------------------------------------------------------------------------
# mark_stage_completed
# ---------------------------------------------------------------------------


def test_minimal_mark_stage_completed(tmp_path, minimal):
    """mark_stage_completed sets the named stage status to 'completed'."""
    state_file = tmp_path / "state.yaml"
    state = {
        "pipeline_id": "run-001",
        "status": "running",
        "stages": [
            {"name": "build", "status": "running", "attempt": 1,
             "started_at": "2026-03-24T10:00:00+00:00", "completed_at": None,
             "failure_class": None, "error": None},
        ],
        "audit": [],
    }
    minimal.save_state(state=state, state_path=state_file)

    minimal.mark_stage_completed(state_path=state_file, stage_name="build")

    loaded = minimal.load_state(state_path=state_file)
    build = next(s for s in loaded["stages"] if s["name"] == "build")
    assert build["status"] == "completed"
    assert build["completed_at"] is not None


# ---------------------------------------------------------------------------
# mark_stage_failed
# ---------------------------------------------------------------------------


def test_minimal_mark_stage_failed(tmp_path, minimal):
    """mark_stage_failed sets the named stage status to 'failed' with error info."""
    state_file = tmp_path / "state.yaml"
    state = {
        "pipeline_id": "run-001",
        "status": "running",
        "stages": [
            {"name": "deploy", "status": "running", "attempt": 1,
             "started_at": "2026-03-24T10:00:00+00:00", "completed_at": None,
             "failure_class": None, "error": None},
        ],
        "audit": [],
    }
    minimal.save_state(state=state, state_path=state_file)

    minimal.mark_stage_failed(
        state_path=state_file,
        stage_name="deploy",
        failure_class="external",
        error="connection refused at localhost:18789",
    )

    loaded = minimal.load_state(state_path=state_file)
    deploy = next(s for s in loaded["stages"] if s["name"] == "deploy")
    assert deploy["status"] == "failed"
    assert deploy["failure_class"] == "external"
    assert "connection refused" in deploy["error"]
    assert deploy["completed_at"] is not None


# ---------------------------------------------------------------------------
# Transition guards — parity with state.py
# ---------------------------------------------------------------------------


def test_minimal_transition_guards_enforced(tmp_path, minimal):
    """Invalid transitions raise InvalidTransitionError (parity with state.py).

    Allow-list:
      pending → {running, skipped}
      running → {completed, failed, stalled, awaiting_approval, partial}
      completed → {}   (terminal)
    """
    from clawpipe._state_minimal import InvalidTransitionError

    state_file = tmp_path / "state.yaml"
    state = {
        "pipeline_id": "run-001",
        "status": "running",
        "stages": [
            {"name": "build", "status": "completed", "attempt": 1,
             "started_at": "2026-03-24T10:00:00+00:00",
             "completed_at": "2026-03-24T10:01:00+00:00",
             "failure_class": None, "error": None},
        ],
        "audit": [],
    }
    minimal.save_state(state=state, state_path=state_file)

    # completed → running is NOT in the allow-list
    with pytest.raises(InvalidTransitionError):
        minimal.mark_stage_running(state_path=state_file, stage_name="build")


def test_minimal_pending_to_running_allowed(tmp_path, minimal):
    """pending → running is a valid transition and must not raise."""
    state_file = tmp_path / "state.yaml"
    state = {
        "pipeline_id": "run-001",
        "status": "running",
        "stages": [
            {"name": "build", "status": "pending", "attempt": 0,
             "started_at": None, "completed_at": None,
             "failure_class": None, "error": None},
        ],
        "audit": [],
    }
    minimal.save_state(state=state, state_path=state_file)

    # Must NOT raise
    minimal.mark_stage_running(state_path=state_file, stage_name="build")

    loaded = minimal.load_state(state_path=state_file)
    build = next(s for s in loaded["stages"] if s["name"] == "build")
    assert build["status"] == "running"


def test_minimal_failed_to_running_allowed(tmp_path, minimal):
    """failed → running is allowed (retry path)."""
    state_file = tmp_path / "state.yaml"
    state = {
        "pipeline_id": "run-001",
        "status": "running",
        "stages": [
            {"name": "build", "status": "failed", "attempt": 1,
             "started_at": "2026-03-24T10:00:00+00:00",
             "completed_at": "2026-03-24T10:01:00+00:00",
             "failure_class": "external", "error": "timeout"},
        ],
        "audit": [],
    }
    minimal.save_state(state=state, state_path=state_file)

    # Must NOT raise — retry transition
    minimal.mark_stage_running(state_path=state_file, stage_name="build")

    loaded = minimal.load_state(state_path=state_file)
    build = next(s for s in loaded["stages"] if s["name"] == "build")
    assert build["status"] == "running"


def test_minimal_unknown_stage_raises(tmp_path, minimal):
    """Attempting to mark a stage that does not exist raises an appropriate error."""
    state_file = tmp_path / "state.yaml"
    state = {
        "pipeline_id": "run-001",
        "status": "running",
        "stages": [
            {"name": "build", "status": "pending", "attempt": 0,
             "started_at": None, "completed_at": None,
             "failure_class": None, "error": None},
        ],
        "audit": [],
    }
    minimal.save_state(state=state, state_path=state_file)

    with pytest.raises((KeyError, ValueError, LookupError)):
        minimal.mark_stage_running(state_path=state_file, stage_name="nonexistent-stage")
