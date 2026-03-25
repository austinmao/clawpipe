"""BEADS integration for ClawPipe — graceful degradation if bd CLI unavailable."""

from __future__ import annotations

import shutil
import subprocess

BEADS_CLI = "bd"


def check_beads_available() -> bool:
    """Check if the BEADS CLI (bd) is on PATH.

    Returns True if found, False otherwise.
    """
    return shutil.which(BEADS_CLI) is not None


def beads_ready(work_unit_id: str, timeout: int = 60) -> bool:
    """Check if a BEADS work unit is ready.

    Runs ``bd ready <work_unit_id>`` as a subprocess.

    Returns True if exit code 0 (ready), False if non-zero.
    Raises TimeoutError if bd hangs beyond *timeout* seconds.
    If bd is not found on PATH, returns True (graceful degradation).
    """
    try:
        result = subprocess.run(
            [BEADS_CLI, "ready", work_unit_id],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return result.returncode == 0
    except subprocess.TimeoutExpired:
        raise TimeoutError(
            f"BEADS ready check timed out after {timeout}s for work unit {work_unit_id}"
        )
    except FileNotFoundError:
        return True


def beads_prime(
    output_context: str,
    work_unit_id: str | None = None,
    timeout: int = 60,
) -> bool:
    """Prime BEADS with output context from a completed stage.

    Runs ``bd prime [work_unit_id]`` with *output_context* passed via stdin.

    Returns True on success (exit code 0), False otherwise.
    On timeout or missing CLI, returns False (non-fatal graceful degradation).
    """
    cmd = [BEADS_CLI, "prime"]
    if work_unit_id is not None:
        cmd.append(work_unit_id)
    try:
        result = subprocess.run(
            cmd,
            input=output_context,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return result.returncode == 0
    except subprocess.TimeoutExpired:
        return False
    except FileNotFoundError:
        return False
