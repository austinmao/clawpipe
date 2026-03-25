"""Tests for the Opik integration module."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest


class TestEmitTrace:
    def test_emit_trace_when_opik_available(self):
        """When opik module is available, emit_trace creates a trace and returns it."""
        mock_trace = MagicMock()
        mock_client = MagicMock()
        mock_client.trace.return_value = mock_trace
        mock_opik_module = MagicMock()
        mock_opik_module.Opik.return_value = mock_client

        with patch("clawpipe.integrations.opik.opik", mock_opik_module):
            from clawpipe.integrations.opik import emit_trace

            result = emit_trace(
                pipeline_id="pipe-001",
                stage_name="build",
                inputs={"key": "value"},
                outputs={"result": "ok"},
                tags=["test"],
            )

        assert result is mock_trace
        mock_opik_module.Opik.assert_called_once()
        mock_client.trace.assert_called_once()
        call_kwargs = mock_client.trace.call_args
        assert "pipe-001/build" in call_kwargs.kwargs.get("name", call_kwargs.args[0] if call_kwargs.args else "")

    def test_emit_trace_opik_unavailable_returns_none(self):
        """When opik module is None (ImportError), emit_trace returns None."""
        with patch("clawpipe.integrations.opik.opik", None):
            from clawpipe.integrations.opik import emit_trace

            result = emit_trace(
                pipeline_id="pipe-001",
                stage_name="build",
            )

        assert result is None

    def test_emit_trace_exception_returns_none(self):
        """If opik raises an exception during trace emission, returns None."""
        mock_opik_module = MagicMock()
        mock_opik_module.Opik.side_effect = Exception("Opik server unavailable")

        with patch("clawpipe.integrations.opik.opik", mock_opik_module):
            from clawpipe.integrations.opik import emit_trace

            result = emit_trace(pipeline_id="pipe-001", stage_name="build")

        assert result is None

    def test_emit_trace_defaults(self):
        """emit_trace works with only required args, defaulting inputs/outputs/tags."""
        mock_trace = MagicMock()
        mock_client = MagicMock()
        mock_client.trace.return_value = mock_trace
        mock_opik_module = MagicMock()
        mock_opik_module.Opik.return_value = mock_client

        with patch("clawpipe.integrations.opik.opik", mock_opik_module):
            from clawpipe.integrations.opik import emit_trace

            result = emit_trace(pipeline_id="pipe-001", stage_name="deploy")

        assert result is mock_trace


class TestEmitStageSpan:
    def test_emit_stage_span_with_all_fields(self):
        """When opik is available, emit_stage_span creates a span with all metadata."""
        mock_span = MagicMock()
        mock_client = MagicMock()
        mock_client.span.return_value = mock_span
        mock_opik_module = MagicMock()
        mock_opik_module.Opik.return_value = mock_client

        with patch("clawpipe.integrations.opik.opik", mock_opik_module):
            from clawpipe.integrations.opik import emit_stage_span

            result = emit_stage_span(
                pipeline_id="pipe-010",
                stage_name="generate-copy",
                model_used="claude-sonnet-4-6",
                token_count={"input": 1200, "output": 800},
                duration_s=3.45,
                cost_estimate=0.012,
                failure_class=None,
                quality_dimensions={"confidence": 0.9, "completeness": 0.85},
            )

        assert result is mock_span
        mock_opik_module.Opik.assert_called_once()
        mock_client.span.assert_called_once()

        call_kwargs = mock_client.span.call_args.kwargs
        assert call_kwargs["name"] == "pipe-010/generate-copy"
        metadata = call_kwargs["metadata"]
        assert metadata["model_used"] == "claude-sonnet-4-6"
        assert metadata["token_count"] == {"input": 1200, "output": 800}
        assert metadata["duration_s"] == 3.45
        assert metadata["cost_estimate"] == 0.012
        assert metadata["quality_dimensions"] == {"confidence": 0.9, "completeness": 0.85}
        # failure_class was None, so it should not be in metadata
        assert "failure_class" not in metadata

    def test_emit_stage_span_opik_unavailable(self):
        """When opik is None, emit_stage_span returns None without crashing."""
        with patch("clawpipe.integrations.opik.opik", None):
            from clawpipe.integrations.opik import emit_stage_span

            result = emit_stage_span(
                pipeline_id="pipe-010",
                stage_name="generate-copy",
            )

        assert result is None

    def test_emit_stage_span_opik_exception(self):
        """When opik raises during span creation, returns None gracefully."""
        mock_opik_module = MagicMock()
        mock_opik_module.Opik.side_effect = RuntimeError("Connection refused")

        with patch("clawpipe.integrations.opik.opik", mock_opik_module):
            from clawpipe.integrations.opik import emit_stage_span

            result = emit_stage_span(
                pipeline_id="pipe-010",
                stage_name="generate-copy",
                model_used="claude-sonnet-4-6",
            )

        assert result is None


class TestEmitPipelineTrace:
    def test_emit_pipeline_trace_with_quality(self):
        """When opik is available, emit_pipeline_trace creates a trace with composite score."""
        mock_trace = MagicMock()
        mock_client = MagicMock()
        mock_client.trace.return_value = mock_trace
        mock_opik_module = MagicMock()
        mock_opik_module.Opik.return_value = mock_client

        stage_spans = [
            {"stage": "build", "duration_s": 1.2},
            {"stage": "deploy", "duration_s": 0.8},
        ]

        with patch("clawpipe.integrations.opik.opik", mock_opik_module):
            from clawpipe.integrations.opik import emit_pipeline_trace

            result = emit_pipeline_trace(
                pipeline_id="pipe-020",
                pipeline_name="webinar-campaign",
                stage_spans=stage_spans,
                composite_quality_score=0.87,
                total_cost=0.045,
                stage_count=2,
            )

        assert result is mock_trace
        mock_opik_module.Opik.assert_called_once()
        mock_client.trace.assert_called_once()

        call_kwargs = mock_client.trace.call_args.kwargs
        assert call_kwargs["name"] == "pipe-020/webinar-campaign"
        assert call_kwargs["input"] == {"stage_spans": stage_spans}
        assert call_kwargs["output"] == {"composite_quality_score": 0.87}
        assert call_kwargs["tags"] == ["pipeline_trace"]
        metadata = call_kwargs["metadata"]
        assert metadata["pipeline_name"] == "webinar-campaign"
        assert metadata["composite_quality_score"] == 0.87
        assert metadata["total_cost"] == 0.045
        assert metadata["stage_count"] == 2

    def test_emit_pipeline_trace_opik_unavailable(self):
        """When opik is None, emit_pipeline_trace returns None gracefully."""
        with patch("clawpipe.integrations.opik.opik", None):
            from clawpipe.integrations.opik import emit_pipeline_trace

            result = emit_pipeline_trace(
                pipeline_id="pipe-020",
                pipeline_name="webinar-campaign",
                stage_spans=[],
            )

        assert result is None


class TestIsOpikAvailable:
    def test_is_opik_available_true(self):
        """When opik module is present and client can be instantiated, returns True."""
        mock_opik_module = MagicMock()
        mock_opik_module.Opik.return_value = MagicMock()

        with patch("clawpipe.integrations.opik.opik", mock_opik_module):
            from clawpipe.integrations.opik import is_opik_available

            result = is_opik_available()

        assert result is True

    def test_is_opik_available_false(self):
        """When opik module is None (ImportError), returns False."""
        with patch("clawpipe.integrations.opik.opik", None):
            from clawpipe.integrations.opik import is_opik_available

            result = is_opik_available()

        assert result is False
