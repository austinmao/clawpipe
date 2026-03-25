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
    cmd_parts = shlex.split(command)
    merged_env = {**os.environ, **(env or {})}

    start = time.monotonic()
    try:
        proc = subprocess.run(
            cmd_parts,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=cwd,
            env=merged_env,
            shell=False,  # NEVER shell=True — security requirement
        )
        duration = time.monotonic() - start
        return StageResult(
            name=name,
            exit_code=proc.returncode,
            stdout=proc.stdout,
            stderr=proc.stderr,
            duration_s=duration,
            attempt=attempt,
        )
    except subprocess.TimeoutExpired as e:
        duration = time.monotonic() - start
        return StageResult(
            name=name,
            exit_code=124,  # timeout exit code convention
            stdout="",
            stderr=f"Stage timed out after {timeout}s",
            duration_s=duration,
            attempt=attempt,
        )


def dispatch_agent(
    agent_id: str,
    task: str,
    pipeline_id: str,
    timeout: int = 300,
    gateway_url: str = "http://localhost:18789",
) -> StageResult:
    """Dispatch a task to an OpenClaw agent via the gateway.

    POSTs to the gateway ``/tools/invoke`` endpoint with
    ``tool=sessions_spawn`` and the given agent_id + task.

    Args:
        agent_id: The agent identifier (e.g. ``"copywriter"``).
        task: The task description string to pass to the agent.
        pipeline_id: Pipeline identifier for logging/correlation.
        timeout: Maximum seconds to wait for agent completion.
        gateway_url: Base URL of the OpenClaw gateway.

    Returns:
        StageResult with the agent's output as stdout.

    Raises:
        RuntimeError: If the gateway is unreachable or returns an error.
    """
    if _httpx is None:
        raise RuntimeError("httpx is required for agent dispatch")

    payload = {
        "tool": "sessions_spawn",
        "args": {
            "agent_id": agent_id,
            "task": task,
        },
    }

    start = time.monotonic()
    try:
        resp = _httpx.post(
            f"{gateway_url}/tools/invoke",
            json=payload,
            timeout=timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        duration = time.monotonic() - start
        output = data.get("output", data.get("result", ""))
        return StageResult(
            name=f"agent:{agent_id}",
            exit_code=0,
            stdout=str(output),
            stderr="",
            duration_s=duration,
            attempt=1,
        )
    except Exception as e:
        raise RuntimeError(
            f"Agent dispatch failed for {agent_id}: {e}"
        ) from e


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
