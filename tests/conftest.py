"""Shared test fixtures for clawpipe tests."""

import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

# Prefer THIS checkout's clawpipe over any editable install pointing at a
# different worktree. Must happen in conftest (loaded before any test module
# imports clawpipe) so the WHOLE suite sees one consistent module identity —
# purging sys.modules from inside a single test file poisons class identity
# for every other test (spec-176 review: 66 cross-test failures).
_SRC = str((Path(__file__).resolve().parent / ".." / "src").resolve())
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)
for _mod in [m for m in list(sys.modules) if m == "clawpipe" or m.startswith("clawpipe.")]:
    del sys.modules[_mod]

import pytest
import yaml


@pytest.fixture(autouse=True, scope="session")
def add_venv_bin_to_path():
    """Ensure the venv's bin directory is in PATH so console_scripts are found."""
    venv_bin = str(Path(sys.executable).parent)
    original = os.environ.get("PATH", "")
    if venv_bin not in original:
        os.environ["PATH"] = venv_bin + os.pathsep + original


@pytest.fixture
def tmp_pipeline_dir(tmp_path):
    """Temporary directory for pipeline runs."""
    run_dir = tmp_path / "runs" / "test-run-001"
    run_dir.mkdir(parents=True)
    return run_dir


@pytest.fixture
def sample_state(tmp_pipeline_dir):
    """A minimal RunState dict for testing."""
    return {
        "pipeline_id": "test-run-001",
        "pipeline_name": "test-pipeline",
        "config_path": str(tmp_pipeline_dir / "pipeline.yaml"),
        "status": "running",
        "started_at": "2026-03-24T10:00:00Z",
        "completed_at": None,
        "stages": [
            {
                "name": "stage-one",
                "status": "pending",
                "attempt": 0,
                "started_at": None,
                "completed_at": None,
                "failure_class": None,
                "error": None,
                "approval": None,
                "parallel_results": None,
            }
        ],
        "args": {},
        "audit": [],
    }


@pytest.fixture
def mock_opik():
    """Mock Opik integration — trace emission stubbed."""
    with patch("clawpipe.integrations.opik.opik", create=True) as mock_opik_module:
        mock_client = MagicMock()
        mock_opik_module.Opik.return_value = mock_client
        yield mock_client


@pytest.fixture
def mock_agent_squad():
    """Mock Agent Squad sidecar — HTTP POST to localhost:18790/coordinate stubbed."""
    with patch("clawpipe.stage.httpx") as mock_httpx:
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "total": 2,
            "succeeded": 2,
            "failed": 0,
            "partial_success": False,
            "results": [
                {
                    "sub_task_id": "task-1",
                    "agent_id": "builder",
                    "status": "completed",
                    "artifact_path": "/tmp/artifact-1.yaml",
                    "error": None,
                    "duration_s": 5,
                },
                {
                    "sub_task_id": "task-2",
                    "agent_id": "builder",
                    "status": "completed",
                    "artifact_path": "/tmp/artifact-2.yaml",
                    "error": None,
                    "duration_s": 7,
                },
            ],
        }
        mock_httpx.post.return_value = mock_response
        yield mock_httpx



@pytest.fixture
def minimal_pipeline_yaml(tmp_path):
    """Minimal valid pipeline.yaml on disk."""
    config = {
        "pipeline": {"name": "test-pipeline", "version": "1.0"},
        "defaults": {"timeout": 30, "max_retries": 1, "backoff": "none"},
        "stages": [
            {"name": "stage-one", "command": "echo hello"},
            {"name": "stage-two", "command": "echo world", "depends_on": ["stage-one"]},
        ],
        "paths": {
            "base": str(tmp_path / "runs" / "${pipeline_id}"),
            "artifacts": "${base}/artifacts",
        },
    }
    config_path = tmp_path / "pipeline.yaml"
    config_path.write_text(yaml.dump(config))
    return config_path


@pytest.fixture
def fixtures_dir():
    """Path to the tests/fixtures/ directory."""
    return Path(__file__).parent / "fixtures"
