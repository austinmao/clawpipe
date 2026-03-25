"""ClawWrap integration for ClawPipe — graceful degradation if unavailable."""

from __future__ import annotations

try:
    import httpx
except ImportError:
    httpx = None  # type: ignore[assignment]


def verify_outbound(
    context_key: str,
    audience: str,
    channel: str,
    base_url: str = "http://localhost:18789",
) -> bool | None:
    """Verify an outbound send target via the ClawWrap outbound gate.

    Returns:
        True if the send is allowed.
        False if the send is denied.
        None if the gate is unavailable (graceful degradation).
    """
    if httpx is None:
        return None
    try:
        response = httpx.post(
            f"{base_url}/tools/outbound.verify",
            json={
                "context_key": context_key,
                "audience": audience,
                "channel": channel,
            },
            timeout=5.0,
        )
        data = response.json()
        return bool(data.get("allowed", False))
    except Exception:
        return None
