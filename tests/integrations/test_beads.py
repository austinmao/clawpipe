"""Tests for the BEADS integration module."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from clawpipe.integrations.beads import (
    BEADS_CLI,
    beads_prime,
    beads_ready,
    check_beads_available,
)


class TestCheckBeadsAvailable:
    def test_check_beads_available_found(self):
        """When bd is on PATH, returns True."""
        with patch("clawpipe.integrations.beads.shutil.which", return_value="/usr/local/bin/bd"):
            assert check_beads_available() is True

    def test_check_beads_available_not_found(self):
        """When bd is not on PATH, returns False."""
        with patch("clawpipe.integrations.beads.shutil.which", return_value=None):
            assert check_beads_available() is False


class TestBeadsReady:
    def test_beads_ready_success(self):
        """When bd ready exits 0, returns True."""
        mock_result = MagicMock()
        mock_result.returncode = 0
        with patch("clawpipe.integrations.beads.subprocess.run", return_value=mock_result) as mock_run:
            assert beads_ready("wu-001") is True
            mock_run.assert_called_once_with(
                [BEADS_CLI, "ready", "wu-001"],
                capture_output=True,
                text=True,
                timeout=60,
            )

    def test_beads_ready_not_ready(self):
        """When bd ready exits non-zero, returns False."""
        mock_result = MagicMock()
        mock_result.returncode = 1
        with patch("clawpipe.integrations.beads.subprocess.run", return_value=mock_result):
            assert beads_ready("wu-002") is False

    def test_beads_ready_timeout(self):
        """When bd hangs beyond timeout, raises TimeoutError."""
        with patch(
            "clawpipe.integrations.beads.subprocess.run",
            side_effect=subprocess.TimeoutExpired(cmd="bd ready wu-003", timeout=60),
        ):
            with pytest.raises(TimeoutError, match="timed out"):
                beads_ready("wu-003")

    def test_beads_ready_cli_not_found(self):
        """When bd is not installed, returns True (graceful degradation)."""
        with patch(
            "clawpipe.integrations.beads.subprocess.run",
            side_effect=FileNotFoundError("No such file or directory: 'bd'"),
        ):
            assert beads_ready("wu-004") is True


class TestBeadsPrime:
    def test_beads_prime_success(self):
        """When bd prime exits 0, returns True."""
        mock_result = MagicMock()
        mock_result.returncode = 0
        with patch("clawpipe.integrations.beads.subprocess.run", return_value=mock_result) as mock_run:
            assert beads_prime("stage output text", work_unit_id="wu-010") is True
            mock_run.assert_called_once_with(
                [BEADS_CLI, "prime", "wu-010"],
                input="stage output text",
                capture_output=True,
                text=True,
                timeout=60,
            )

    def test_beads_prime_success_without_work_unit_id(self):
        """When work_unit_id is None, bd prime is called without the ID arg."""
        mock_result = MagicMock()
        mock_result.returncode = 0
        with patch("clawpipe.integrations.beads.subprocess.run", return_value=mock_result) as mock_run:
            assert beads_prime("context data") is True
            mock_run.assert_called_once_with(
                [BEADS_CLI, "prime"],
                input="context data",
                capture_output=True,
                text=True,
                timeout=60,
            )

    def test_beads_prime_failure(self):
        """When bd prime exits non-zero, returns False."""
        mock_result = MagicMock()
        mock_result.returncode = 1
        with patch("clawpipe.integrations.beads.subprocess.run", return_value=mock_result):
            assert beads_prime("bad context", work_unit_id="wu-011") is False

    def test_beads_prime_timeout(self):
        """When bd prime times out, returns False (non-fatal)."""
        with patch(
            "clawpipe.integrations.beads.subprocess.run",
            side_effect=subprocess.TimeoutExpired(cmd="bd prime", timeout=60),
        ):
            assert beads_prime("slow context") is False

    def test_beads_prime_cli_not_found(self):
        """When bd is not installed, returns False (graceful degradation)."""
        with patch(
            "clawpipe.integrations.beads.subprocess.run",
            side_effect=FileNotFoundError("No such file or directory: 'bd'"),
        ):
            assert beads_prime("orphan context") is False


# ---------------------------------------------------------------------------
# Real-script integration tests — exercise actual subprocess.run code paths
# without mocking, using a temporary bash script that stands in for `bd`.
# ---------------------------------------------------------------------------


class TestBeadsRealScriptReady:
    """beads_ready with a real bash script on PATH instead of mocks."""

    def test_beads_ready_real_script_success(self, tmp_path: Path, monkeypatch):
        """A real bd script that exits 0 for 'ready' — beads_ready returns True."""
        marker = tmp_path / "ready_called.marker"
        bd_script = tmp_path / "bd"
        bd_script.write_text(
            "#!/usr/bin/env bash\n"
            f'echo "$@" > "{marker}"\n'
            "exit 0\n"
        )
        bd_script.chmod(bd_script.stat().st_mode | stat.S_IEXEC)

        monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")

        assert check_beads_available() is True
        assert beads_ready("test-wu") is True
        assert marker.exists(), "Marker file should have been written by the bd script"
        assert "ready test-wu" in marker.read_text()

    def test_beads_ready_real_script_not_ready(self, tmp_path: Path, monkeypatch):
        """A real bd script that exits 1 for 'ready' — beads_ready returns False."""
        bd_script = tmp_path / "bd"
        bd_script.write_text(
            "#!/usr/bin/env bash\n"
            "exit 1\n"
        )
        bd_script.chmod(bd_script.stat().st_mode | stat.S_IEXEC)

        monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")

        assert beads_ready("test-wu") is False


class TestBeadsPrimeRealScript:
    """beads_prime with a real bash script that captures stdin."""

    def test_beads_prime_real_script(self, tmp_path: Path, monkeypatch):
        """A real bd script reads stdin and writes it to a marker — verify content."""
        marker = tmp_path / "prime_stdin.marker"
        bd_script = tmp_path / "bd"
        bd_script.write_text(
            "#!/usr/bin/env bash\n"
            f'cat > "{marker}"\n'
            "exit 0\n"
        )
        bd_script.chmod(bd_script.stat().st_mode | stat.S_IEXEC)

        monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")

        assert beads_prime("test context", work_unit_id="wu-test") is True
        assert marker.exists(), "Marker file should have been written by the bd script"
        assert marker.read_text() == "test context"
