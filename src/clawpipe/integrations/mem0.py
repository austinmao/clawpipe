"""Mem0 integration for ClawPipe — graceful degradation if httpx unavailable."""

from __future__ import annotations

from typing import Any

try:
    import httpx
except ImportError:
    httpx = None  # type: ignore[assignment]


def add_lesson(
    pipeline_name: str,
    lesson_signature: str,
    lesson_text: str,
    agent_namespace: str | None = None,
    base_url: str = "http://localhost:19010",
) -> dict | None:
    """Add a lesson to Mem0 for future pipeline runs.

    Returns the response dict on success, or None on failure/unavailability.
    """
    if httpx is None:
        return None
    try:
        namespace = agent_namespace or pipeline_name
        response = httpx.post(
            f"{base_url}/v1/memories/",
            json={
                "messages": [{"role": "user", "content": lesson_text}],
                "user_id": namespace,
                "metadata": {
                    "pipeline_name": pipeline_name,
                    "lesson_signature": lesson_signature,
                },
            },
            timeout=5.0,
        )
        return response.json()
    except Exception:
        return None


def search_lessons(
    pipeline_name: str,
    query: str,
    base_url: str = "http://localhost:19010",
) -> list[dict[str, Any]] | None:
    """Search Mem0 for lessons relevant to a pipeline.

    Returns a list of matching memory entries, or None on failure/unavailability.
    """
    if httpx is None:
        return None
    try:
        response = httpx.post(
            f"{base_url}/v1/memories/search/",
            json={
                "query": query,
                "user_id": pipeline_name,
            },
            timeout=5.0,
        )
        data = response.json()
        if isinstance(data, list):
            return data
        return data.get("results", [])
    except Exception:
        return None
