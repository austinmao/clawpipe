"""Tests for the Paperclip integration module."""

from __future__ import annotations

import sys
from unittest.mock import MagicMock, patch

import pytest


class TestCreateIssue:
    def test_create_issue_returns_dict(self):
        """POST returns 200 with {id: pclip-123} — function returns dict with id."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {"id": "pclip-123", "status": "open"}

        with patch("clawpipe.integrations.paperclip.httpx") as mock_httpx:
            mock_httpx.post.return_value = mock_response
            from clawpipe.integrations.paperclip import create_issue

            result = create_issue(
                pipeline_id="pipe-001",
                pipeline_name="test-pipeline",
                config_path="/tmp/pipeline.yaml",
            )

        assert result is not None
        assert result["id"] == "pclip-123"
        assert result["status"] == "open"

    def test_create_issue_network_error_returns_none(self):
        """Network error during POST returns None (graceful degradation)."""
        with patch("clawpipe.integrations.paperclip.httpx") as mock_httpx:
            mock_httpx.post.side_effect = Exception("Connection refused")
            from clawpipe.integrations.paperclip import create_issue

            result = create_issue(
                pipeline_id="pipe-001",
                pipeline_name="test-pipeline",
                config_path="/tmp/pipeline.yaml",
            )

        assert result is None

    def test_create_issue_connect_error_returns_none(self):
        """httpx.ConnectError during POST returns None."""
        with patch("clawpipe.integrations.paperclip.httpx") as mock_httpx:
            import httpx as real_httpx
            mock_httpx.post.side_effect = real_httpx.ConnectError("Connect failed")
            from clawpipe.integrations.paperclip import create_issue

            result = create_issue(
                pipeline_id="pipe-001",
                pipeline_name="test-pipeline",
                config_path="/tmp/pipeline.yaml",
            )

        assert result is None


class TestUpdateIssue:
    def test_update_issue_returns_dict(self):
        """PATCH returns 200 — function returns response dict."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {"id": "pclip-123", "status": "in_progress"}

        with patch("clawpipe.integrations.paperclip.httpx") as mock_httpx:
            mock_httpx.patch.return_value = mock_response
            from clawpipe.integrations.paperclip import update_issue

            result = update_issue(
                issue_id="pclip-123",
                stage="build",
                status="in_progress",
            )

        assert result is not None
        assert result["id"] == "pclip-123"

    def test_update_issue_network_error_returns_none(self):
        """Network error during PATCH returns None."""
        with patch("clawpipe.integrations.paperclip.httpx") as mock_httpx:
            mock_httpx.patch.side_effect = Exception("Connection refused")
            from clawpipe.integrations.paperclip import update_issue

            result = update_issue(issue_id="pclip-123", stage="build", status="running")

        assert result is None


class TestResolveIssue:
    def test_resolve_issue_success(self):
        """PATCH with success=True sets status=resolved."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {"id": "pclip-123", "status": "resolved"}

        with patch("clawpipe.integrations.paperclip.httpx") as mock_httpx:
            mock_httpx.patch.return_value = mock_response
            from clawpipe.integrations.paperclip import resolve_issue

            result = resolve_issue(issue_id="pclip-123", success=True)

        assert result is not None
        assert result["status"] == "resolved"
        # Verify the payload sent to PATCH
        call_kwargs = mock_httpx.patch.call_args
        assert call_kwargs.kwargs["json"]["status"] == "resolved"

    def test_resolve_issue_failure(self):
        """PATCH with success=False sets status=failed."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {"id": "pclip-123", "status": "failed"}

        with patch("clawpipe.integrations.paperclip.httpx") as mock_httpx:
            mock_httpx.patch.return_value = mock_response
            from clawpipe.integrations.paperclip import resolve_issue

            result = resolve_issue(issue_id="pclip-123", success=False, error="stage failed")

        assert result is not None
        call_kwargs = mock_httpx.patch.call_args
        assert call_kwargs.kwargs["json"]["status"] == "failed"
        assert call_kwargs.kwargs["json"]["error"] == "stage failed"

    def test_resolve_issue_network_error_returns_none(self):
        """Network error during resolve returns None."""
        with patch("clawpipe.integrations.paperclip.httpx") as mock_httpx:
            mock_httpx.patch.side_effect = Exception("Connection refused")
            from clawpipe.integrations.paperclip import resolve_issue

            result = resolve_issue(issue_id="pclip-123", success=True)

        assert result is None


class TestPaperclipImportError:
    def test_paperclip_httpx_none_returns_none(self):
        """When httpx is None (simulating ImportError), all functions return None."""
        with patch("clawpipe.integrations.paperclip.httpx", None):
            from clawpipe.integrations import paperclip

            assert paperclip.create_issue("p1", "name", "/path") is None
            assert paperclip.update_issue("i1", "stage", "status") is None
            assert paperclip.resolve_issue("i1", True) is None
