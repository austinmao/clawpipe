"""Tests for the ClawWrap integration module."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import httpx
import pytest
import respx


class TestVerifyOutbound:
    def test_verify_outbound_returns_true_on_allowed(self):
        """POST returns 200 with allowed=True — function returns True."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {"allowed": True, "reason": "in_allowlist"}

        with patch("clawpipe.integrations.clawwrap.httpx") as mock_httpx:
            mock_httpx.post.return_value = mock_response
            from clawpipe.integrations.clawwrap import verify_outbound

            result = verify_outbound(
                context_key="webinar-2026",
                audience="registrants",
                channel="email",
            )

        assert result is True

    def test_verify_outbound_returns_false_on_denied(self):
        """POST returns 200 with allowed=False — function returns False."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {"allowed": False, "reason": "not_in_allowlist"}

        with patch("clawpipe.integrations.clawwrap.httpx") as mock_httpx:
            mock_httpx.post.return_value = mock_response
            from clawpipe.integrations.clawwrap import verify_outbound

            result = verify_outbound(
                context_key="webinar-2026",
                audience="unknown-list",
                channel="email",
            )

        assert result is False

    def test_verify_outbound_unavailable_returns_none(self):
        """Network error returns None (graceful degradation)."""
        with patch("clawpipe.integrations.clawwrap.httpx") as mock_httpx:
            import httpx as real_httpx
            mock_httpx.post.side_effect = real_httpx.ConnectError("Connect failed")
            from clawpipe.integrations.clawwrap import verify_outbound

            result = verify_outbound(
                context_key="webinar-2026",
                audience="registrants",
                channel="email",
            )

        assert result is None

    def test_verify_outbound_generic_exception_returns_none(self):
        """Any exception returns None."""
        with patch("clawpipe.integrations.clawwrap.httpx") as mock_httpx:
            mock_httpx.post.side_effect = Exception("Unexpected error")
            from clawpipe.integrations.clawwrap import verify_outbound

            result = verify_outbound(
                context_key="webinar-2026",
                audience="registrants",
                channel="slack",
            )

        assert result is None

    def test_verify_outbound_httpx_none_returns_none(self):
        """When httpx is None (ImportError), returns None."""
        with patch("clawpipe.integrations.clawwrap.httpx", None):
            from clawpipe.integrations import clawwrap

            result = clawwrap.verify_outbound("key", "audience", "email")

        assert result is None


# ---------------------------------------------------------------------------
# respx-based tests — validate real HTTP request construction
# ---------------------------------------------------------------------------


class TestClawWrapRespx:
    @respx.mock
    def test_verify_outbound_respx_validates_request(self):
        """Validate actual HTTP request body using respx."""
        route = respx.post("http://localhost:18789/tools/outbound.verify").mock(
            return_value=httpx.Response(
                200, json={"allowed": True, "reason": "in_allowlist"}
            )
        )
        from clawpipe.integrations.clawwrap import verify_outbound

        result = verify_outbound(
            context_key="webinar-2026",
            audience="registrants",
            channel="email",
        )

        assert result is True
        assert route.called
        request = route.calls[0].request
        body = json.loads(request.content)
        assert body["context_key"] == "webinar-2026"
        assert body["audience"] == "registrants"
        assert body["channel"] == "email"

    @respx.mock
    def test_verify_outbound_respx_timeout(self):
        """Timeout returns graceful degradation."""
        respx.post("http://localhost:18789/tools/outbound.verify").mock(
            side_effect=httpx.ConnectTimeout("timed out")
        )
        from clawpipe.integrations.clawwrap import verify_outbound

        result = verify_outbound(
            context_key="webinar-2026",
            audience="registrants",
            channel="email",
        )

        assert result is None
