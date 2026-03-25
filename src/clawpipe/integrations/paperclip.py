"""Paperclip integration for ClawPipe — graceful degradation if httpx unavailable."""

from __future__ import annotations

try:
    import httpx
except ImportError:
    httpx = None  # type: ignore[assignment]


def create_issue(
    pipeline_id: str,
    pipeline_name: str,
    config_path: str,
    base_url: str = "http://localhost:3100",
) -> dict | None:
    """Create a Paperclip issue for a pipeline run.

    Returns the response dict on success, or None on failure/unavailability.
    """
    if httpx is None:
        return None
    try:
        response = httpx.post(
            f"{base_url}/api/issues",
            json={
                "pipeline_id": pipeline_id,
                "pipeline_name": pipeline_name,
                "config_path": config_path,
            },
            timeout=5.0,
        )
        return response.json()
    except Exception:
        return None


def update_issue(
    issue_id: str,
    stage: str,
    status: str,
    base_url: str = "http://localhost:3100",
) -> dict | None:
    """Update a Paperclip issue with current stage and status.

    Returns the response dict on success, or None on failure/unavailability.
    """
    if httpx is None:
        return None
    try:
        response = httpx.patch(
            f"{base_url}/api/issues/{issue_id}",
            json={"stage": stage, "status": status},
            timeout=5.0,
        )
        return response.json()
    except Exception:
        return None


def resolve_issue(
    issue_id: str,
    success: bool,
    error: str | None = None,
    base_url: str = "http://localhost:3100",
) -> dict | None:
    """Resolve a Paperclip issue as either resolved or failed.

    Returns the response dict on success, or None on failure/unavailability.
    """
    if httpx is None:
        return None
    try:
        payload: dict = {"status": "resolved" if success else "failed"}
        if error is not None:
            payload["error"] = error
        response = httpx.patch(
            f"{base_url}/api/issues/{issue_id}",
            json=payload,
            timeout=5.0,
        )
        return response.json()
    except Exception:
        return None
