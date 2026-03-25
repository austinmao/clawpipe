"""Tests for the Mem0 integration module."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import httpx
import pytest
import respx


class TestAddLesson:
    def test_add_lesson_returns_id(self):
        """POST to Mem0 returns response dict with id."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {"id": "mem0-123", "message": "Memory added"}

        with patch("clawpipe.integrations.mem0.httpx") as mock_httpx:
            mock_httpx.post.return_value = mock_response
            from clawpipe.integrations.mem0 import add_lesson

            result = add_lesson(
                pipeline_name="test-pipeline",
                lesson_signature="rate_limit:external:stage-one",
                lesson_text="Stage one failed with rate limit on attempt 2. Added backoff.",
            )

        assert isinstance(result, dict), "add_lesson must return a dict on success"
        assert "id" in result, "Response must contain an 'id' field"
        assert result["id"] == "mem0-123"

    def test_add_lesson_with_agent_namespace(self):
        """add_lesson uses agent_namespace as user_id when provided."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {"id": "mem0-456"}

        with patch("clawpipe.integrations.mem0.httpx") as mock_httpx:
            mock_httpx.post.return_value = mock_response
            from clawpipe.integrations.mem0 import add_lesson

            result = add_lesson(
                pipeline_name="test-pipeline",
                lesson_signature="sig-001",
                lesson_text="lesson content",
                agent_namespace="sales-lumina",
            )

        assert isinstance(result, dict), "add_lesson must return a dict on success"
        assert "id" in result, "Response must contain an 'id' field"
        call_kwargs = mock_httpx.post.call_args
        assert call_kwargs.kwargs["json"]["user_id"] == "sales-lumina"

    def test_add_lesson_network_error_returns_none(self):
        """Network error returns None (graceful degradation)."""
        with patch("clawpipe.integrations.mem0.httpx") as mock_httpx:
            mock_httpx.post.side_effect = Exception("Connection refused")
            from clawpipe.integrations.mem0 import add_lesson

            result = add_lesson(
                pipeline_name="test-pipeline",
                lesson_signature="sig-001",
                lesson_text="lesson content",
            )

        assert result is None

    def test_add_lesson_httpx_none_returns_none(self):
        """When httpx is None (ImportError), returns None."""
        with patch("clawpipe.integrations.mem0.httpx", None):
            from clawpipe.integrations import mem0

            result = mem0.add_lesson("pipeline", "sig", "text")

        assert result is None


class TestSearchLessons:
    def test_search_lessons_returns_list(self):
        """GET from Mem0 returns list of matching memories."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = [
            {"id": "mem0-001", "memory": "Stage one rate limit lesson"},
            {"id": "mem0-002", "memory": "Stage two timeout lesson"},
        ]

        with patch("clawpipe.integrations.mem0.httpx") as mock_httpx:
            mock_httpx.post.return_value = mock_response
            from clawpipe.integrations.mem0 import search_lessons

            result = search_lessons(
                pipeline_name="test-pipeline",
                query="rate limit retry",
            )

        assert isinstance(result, list), "search_lessons must return a list"
        assert len(result) == 2
        assert "id" in result[0], "Each result must contain an 'id' field"
        assert result[0]["id"] == "mem0-001"

    def test_search_lessons_results_key(self):
        """search_lessons handles response with 'results' key (dict response)."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "results": [{"id": "mem0-001", "memory": "lesson text"}]
        }

        with patch("clawpipe.integrations.mem0.httpx") as mock_httpx:
            mock_httpx.post.return_value = mock_response
            from clawpipe.integrations.mem0 import search_lessons

            result = search_lessons(
                pipeline_name="test-pipeline",
                query="lesson",
            )

        assert result is not None
        assert len(result) == 1

    def test_search_lessons_network_error_returns_none(self):
        """Network error returns None."""
        with patch("clawpipe.integrations.mem0.httpx") as mock_httpx:
            mock_httpx.post.side_effect = Exception("Connection refused")
            from clawpipe.integrations.mem0 import search_lessons

            result = search_lessons(pipeline_name="test-pipeline", query="rate limit")

        assert result is None

    def test_search_lessons_httpx_none_returns_none(self):
        """When httpx is None (ImportError), returns None."""
        with patch("clawpipe.integrations.mem0.httpx", None):
            from clawpipe.integrations import mem0

            result = mem0.search_lessons("pipeline", "query")

        assert result is None


# ---------------------------------------------------------------------------
# respx-based tests — validate real HTTP request construction
# ---------------------------------------------------------------------------


class TestAddLessonRespx:
    @respx.mock
    def test_add_lesson_respx_validates_request(self):
        """Validate actual HTTP request body using respx."""
        route = respx.post("http://localhost:19010/v1/memories/").mock(
            return_value=httpx.Response(200, json={"id": "mem0-respx"})
        )
        from clawpipe.integrations.mem0 import add_lesson

        result = add_lesson(
            pipeline_name="test-pipe",
            lesson_signature="sig-001",
            lesson_text="Rate limit failure in stage-one",
            agent_namespace="sales-lumina",
        )

        assert result == {"id": "mem0-respx"}
        assert route.called
        request = route.calls[0].request
        body = json.loads(request.content)
        assert body["user_id"] == "sales-lumina"
        assert body["metadata"]["pipeline_name"] == "test-pipe"
        assert body["metadata"]["lesson_signature"] == "sig-001"
        assert "Rate limit failure" in body["messages"][0]["content"]

    @respx.mock
    def test_add_lesson_respx_timeout(self):
        """ConnectTimeout returns None (graceful degradation)."""
        respx.post("http://localhost:19010/v1/memories/").mock(
            side_effect=httpx.ConnectTimeout("timed out")
        )
        from clawpipe.integrations.mem0 import add_lesson

        result = add_lesson(
            pipeline_name="test-pipe",
            lesson_signature="sig-timeout",
            lesson_text="This should timeout gracefully",
        )

        assert result is None


class TestSearchLessonsRespx:
    @respx.mock
    def test_search_lessons_respx_validates_request(self):
        """Validate actual HTTP request body using respx."""
        route = respx.post("http://localhost:19010/v1/memories/search/").mock(
            return_value=httpx.Response(
                200,
                json=[{"id": "mem0-s1", "memory": "Rate limit lesson"}],
            )
        )
        from clawpipe.integrations.mem0 import search_lessons

        result = search_lessons(
            pipeline_name="test-pipe",
            query="rate limit retry",
        )

        assert result is not None
        assert len(result) == 1
        assert result[0]["id"] == "mem0-s1"
        assert route.called
        request = route.calls[0].request
        body = json.loads(request.content)
        assert body["query"] == "rate limit retry"
        assert body["user_id"] == "test-pipe"
