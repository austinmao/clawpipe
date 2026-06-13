"""Stage executor — runs a single pipeline stage as a subprocess."""

from __future__ import annotations

import shlex
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

try:
    import httpx as _httpx
except ImportError:
    _httpx = None  # type: ignore


@dataclass
class StageResult:
    """Result of executing a single stage."""
    name: str
    exit_code: int
    stdout: str
    stderr: str
    duration_s: float
    attempt: int = 1

    @property
    def success(self) -> bool:
        return self.exit_code == 0


def execute_stage(
    name: str,
    command: str,
    timeout: int = 300,
    attempt: int = 1,
    cwd: Optional[str] = None,
    env: Optional[dict] = None,
) -> StageResult:
    """Execute a stage command as a subprocess.

    Args:
        name: Stage name (for logging)
        command: Shell command string (split with shlex, shell=False enforced)
        timeout: Maximum seconds to wait
        attempt: Attempt number (for logging)
        cwd: Working directory
        env: Environment variables to add/override

    Returns:
        StageResult with exit_code, stdout, stderr, duration_s

    Raises:
        subprocess.TimeoutExpired: if command exceeds timeout
    """
    import os
    import signal as _signal
    cmd_parts = shlex.split(command)
    merged_env = {**os.environ, **(env or {})}

    start = time.monotonic()
    # H5 (codex-gate Pass 2 HIGH): use Popen + start_new_session so grandchildren
    # (e.g. psql spawned by asset-write.sh) are placed in a new process group.
    # On timeout we kill the whole group, not just the direct bash child, which
    # prevents the grandchild from committing the DB transaction after the runner
    # has recorded the stage as timed out (duplicate-write hazard).
    proc = subprocess.Popen(
        cmd_parts,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=cwd,
        env=merged_env,
        shell=False,  # NEVER shell=True — security requirement
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
        duration = time.monotonic() - start
        return StageResult(
            name=name,
            exit_code=proc.returncode,
            stdout=stdout,
            stderr=stderr,
            duration_s=duration,
            attempt=attempt,
        )
    except subprocess.TimeoutExpired:
        duration = time.monotonic() - start
        # Kill the entire process group (TERM, then KILL after grace) so any
        # forked grandchildren cannot continue past the timeout.
        try:
            os.killpg(proc.pid, _signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            stdout, stderr = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, _signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                stdout, stderr = proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                stdout, stderr = "", ""
        return StageResult(
            name=name,
            exit_code=124,  # timeout exit code convention
            stdout=stdout or "",
            stderr=(stderr or "") + f"\nStage timed out after {timeout}s (process group killed)",
            duration_s=duration,
            attempt=attempt,
        )



def dispatch_parallel(
    stage_name: str,
    agent_id: str,
    pipeline_id: str,
    contract_path: Optional[str] = None,
    sidecar_url: str = "http://localhost:18790/coordinate",
) -> dict:
    """Dispatch a parallel stage to the Agent Squad sidecar.

    Returns the sidecar response dict, or raises on connection error.
    """
    if _httpx is None:
        raise RuntimeError("httpx is required for parallel stage dispatch")

    payload = {
        "pipeline": pipeline_id,
        "stage": stage_name,
        "tasks": [
            {
                "agent_id": agent_id,
                "task": f"Execute parallel stage {stage_name}",
                "artifact_path": f"/tmp/clawpipe/{pipeline_id}/{stage_name}/output.yaml",
                "contract_path": contract_path,
            }
        ],
    }

    try:
        resp = _httpx.post(sidecar_url, json=payload, timeout=300)
        resp.raise_for_status()
        return resp.json()
    except Exception as e:
        raise RuntimeError(f"Agent Squad sidecar unavailable: {e}") from e
