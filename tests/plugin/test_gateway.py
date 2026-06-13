"""Tests for the ClawPipe gateway plugin.

Covers:
1. Plugin handles "run" action → calls PipelineRunner.run() → returns Envelope dict
2. Plugin handles "resume" action with approved=True → calls PipelineRunner.resume()
3. Plugin handles unknown action → returns error dict
4. Envelope format validation — all required fields present
5. Plugin gracefully handles PipelineRunner exceptions
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from clawpipe.plugin.gateway import handle_tool_call


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_ok_envelope_dict(pipeline_id: str = "test-run-01") -> dict:
    return {
        "status": "ok",
        "pipeline_id": pipeline_id,
        "stages_completed": 3,
        "stages_remaining": 0,
        "duration_s": 1.23,
        "total_retries": 0,
        "lessons_extracted": 0,
    }


def _make_needs_approval_dict(pipeline_id: str = "test-run-01") -> dict:
    return {
        "status": "needs_approval",
        "pipeline_id": pipeline_id,
        "stage": "review",
        "resumeToken": "rt_abc123",
        "preview": "Ready for review.",
        "options": ["approve", "reject"],
    }


def _make_failed_dict(pipeline_id: str = "test-run-01") -> dict:
    return {
        "status": "failed",
        "pipeline_id": pipeline_id,
        "stage": "build",
        "failure_class": "engineering",
        "error": "Command exited with code 1",
        "resumable": True,
    }


# ---------------------------------------------------------------------------
# Test 1: "run" action → PipelineRunner.run() called, returns Envelope dict
# ---------------------------------------------------------------------------

class TestRunAction:
    def test_run_calls_pipeline_runner_run(self):
        """run action instantiates PipelineRunner and calls run()."""
        mock_envelope = MagicMock()
        mock_envelope.model_dump.return_value = _make_ok_envelope_dict()

        with patch("clawpipe.plugin.gateway.PipelineRunner") as MockRunner:
            MockRunner.return_value.run.return_value = mock_envelope
            result = handle_tool_call({
                "action": "run",
                "config_path": "/tmp/pipeline.yaml",
                "pipeline_id": "test-run-01",
            })

        MockRunner.assert_called_once_with("/tmp/pipeline.yaml")
        MockRunner.return_value.run.assert_called_once_with("test-run-01", args=None)
        assert result["status"] == "ok"
        assert result["pipeline_id"] == "test-run-01"

    def test_run_passes_pipeline_id_none_when_omitted(self):
        """run action passes None pipeline_id when not supplied."""
        mock_envelope = MagicMock()
        mock_envelope.model_dump.return_value = _make_ok_envelope_dict()

        with patch("clawpipe.plugin.gateway.PipelineRunner") as MockRunner:
            MockRunner.return_value.run.return_value = mock_envelope
            handle_tool_call({
                "action": "run",
                "config_path": "/tmp/pipeline.yaml",
            })

        MockRunner.return_value.run.assert_called_once_with(None, args=None)

    def test_run_returns_model_dump_exclude_none(self):
        """run action returns model_dump(exclude_none=True) result."""
        expected = _make_ok_envelope_dict()
        mock_envelope = MagicMock()
        mock_envelope.model_dump.return_value = expected

        with patch("clawpipe.plugin.gateway.PipelineRunner") as MockRunner:
            MockRunner.return_value.run.return_value = mock_envelope
            result = handle_tool_call({
                "action": "run",
                "config_path": "/tmp/pipeline.yaml",
                "pipeline_id": "test-run-01",
            })

        mock_envelope.model_dump.assert_called_once_with(exclude_none=True)
        assert result == expected

    def test_run_needs_approval_response(self):
        """run action correctly surfaces a needs_approval envelope."""
        expected = _make_needs_approval_dict()
        mock_envelope = MagicMock()
        mock_envelope.model_dump.return_value = expected

        with patch("clawpipe.plugin.gateway.PipelineRunner") as MockRunner:
            MockRunner.return_value.run.return_value = mock_envelope
            result = handle_tool_call({
                "action": "run",
                "config_path": "/tmp/pipeline.yaml",
                "pipeline_id": "test-run-01",
            })

        assert result["status"] == "needs_approval"
        assert "resumeToken" in result
        assert "preview" in result
        assert "options" in result


# ---------------------------------------------------------------------------
# Test 2: "resume" action with approved=True → PipelineRunner.resume() called
# ---------------------------------------------------------------------------

class TestResumeAction:
    def test_resume_approved_true_calls_runner_resume(self):
        """resume action with approved=True calls runner.resume(pipeline_id, approved=True)."""
        mock_envelope = MagicMock()
        mock_envelope.model_dump.return_value = _make_ok_envelope_dict()

        with patch("clawpipe.plugin.gateway.PipelineRunner") as MockRunner:
            MockRunner.return_value.resume.return_value = mock_envelope
            result = handle_tool_call({
                "action": "resume",
                "config_path": "/tmp/pipeline.yaml",
                "pipeline_id": "test-run-01",
                "approved": True,
            })

        MockRunner.assert_called_once_with("/tmp/pipeline.yaml")
        MockRunner.return_value.resume.assert_called_once_with(
            "test-run-01",
            approved=True,
            stage_result=None,
            stage_error=None,
            cost=None,
        )
        assert result["status"] == "ok"

    def test_resume_approved_false_calls_runner_resume(self):
        """resume action with approved=False calls runner.resume with approved=False."""
        mock_envelope = MagicMock()
        mock_envelope.model_dump.return_value = {
            "status": "cancelled",
            "pipeline_id": "test-run-01",
        }

        with patch("clawpipe.plugin.gateway.PipelineRunner") as MockRunner:
            MockRunner.return_value.resume.return_value = mock_envelope
            result = handle_tool_call({
                "action": "resume",
                "config_path": "/tmp/pipeline.yaml",
                "pipeline_id": "test-run-01",
                "approved": False,
            })

        MockRunner.return_value.resume.assert_called_once_with(
            "test-run-01",
            approved=False,
            stage_result=None,
            stage_error=None,
            cost=None,
        )
        assert result["status"] == "cancelled"

    def test_resume_approved_omitted_passes_none(self):
        """resume action without approved field passes approved=None."""
        mock_envelope = MagicMock()
        mock_envelope.model_dump.return_value = _make_ok_envelope_dict()

        with patch("clawpipe.plugin.gateway.PipelineRunner") as MockRunner:
            MockRunner.return_value.resume.return_value = mock_envelope
            handle_tool_call({
                "action": "resume",
                "config_path": "/tmp/pipeline.yaml",
                "pipeline_id": "test-run-01",
            })

        MockRunner.return_value.resume.assert_called_once_with(
            "test-run-01",
            approved=None,
            stage_result=None,
            stage_error=None,
            cost=None,
        )

    def test_resume_returns_model_dump_exclude_none(self):
        """resume returns model_dump(exclude_none=True) result."""
        expected = _make_ok_envelope_dict()
        mock_envelope = MagicMock()
        mock_envelope.model_dump.return_value = expected

        with patch("clawpipe.plugin.gateway.PipelineRunner") as MockRunner:
            MockRunner.return_value.resume.return_value = mock_envelope
            result = handle_tool_call({
                "action": "resume",
                "config_path": "/tmp/pipeline.yaml",
                "pipeline_id": "test-run-01",
                "approved": True,
            })

        mock_envelope.model_dump.assert_called_once_with(exclude_none=True)
        assert result == expected

    def test_resume_stage_payload_passthrough(self):
        """resume forwards stage_result, stage_error, and cost to PipelineRunner."""
        mock_envelope = MagicMock()
        mock_envelope.model_dump.return_value = _make_ok_envelope_dict()

        with patch("clawpipe.plugin.gateway.PipelineRunner") as MockRunner:
            MockRunner.return_value.resume.return_value = mock_envelope
            handle_tool_call({
                "action": "resume",
                "config_path": "/tmp/pipeline.yaml",
                "pipeline_id": "test-run-01",
                "stage_result": "draft output",
                "stage_error": "should be ignored by caller logic",
                "cost": 1.25,
            })

        MockRunner.return_value.resume.assert_called_once_with(
            "test-run-01",
            approved=None,
            stage_result="draft output",
            stage_error="should be ignored by caller logic",
            cost=1.25,
        )


# ---------------------------------------------------------------------------
# Test 3: Unknown action → returns error dict
# ---------------------------------------------------------------------------

class TestUnknownAction:
    def test_unknown_action_returns_error(self):
        """Unknown action returns status=error with descriptive message."""
        result = handle_tool_call({"action": "delete_everything"})

        assert result["status"] == "error"
        assert "delete_everything" in result["error"]

    def test_none_action_returns_error(self):
        """None action returns status=error."""
        result = handle_tool_call({"action": None})

        assert result["status"] == "error"
        assert "None" in result["error"]

    def test_missing_action_returns_error(self):
        """Missing action key returns status=error."""
        result = handle_tool_call({})

        assert result["status"] == "error"

    def test_error_dict_has_status_and_error_keys(self):
        """Error response always has both status and error keys."""
        result = handle_tool_call({"action": "bogus"})

        assert "status" in result
        assert "error" in result
        assert result["status"] == "error"


# ---------------------------------------------------------------------------
# Test 4: Envelope format validation — required fields present
# ---------------------------------------------------------------------------

class TestEnvelopeFormat:
    def test_ok_envelope_has_required_fields(self):
        """ok envelope dict has status and pipeline_id."""
        mock_envelope = MagicMock()
        mock_envelope.model_dump.return_value = _make_ok_envelope_dict()

        with patch("clawpipe.plugin.gateway.PipelineRunner") as MockRunner:
            MockRunner.return_value.run.return_value = mock_envelope
            result = handle_tool_call({
                "action": "run",
                "config_path": "/tmp/pipeline.yaml",
                "pipeline_id": "test-run-01",
            })

        assert "status" in result
        assert "pipeline_id" in result

    def test_needs_approval_envelope_has_approval_fields(self):
        """needs_approval envelope has resumeToken, preview, options."""
        expected = _make_needs_approval_dict()
        mock_envelope = MagicMock()
        mock_envelope.model_dump.return_value = expected

        with patch("clawpipe.plugin.gateway.PipelineRunner") as MockRunner:
            MockRunner.return_value.run.return_value = mock_envelope
            result = handle_tool_call({
                "action": "run",
                "config_path": "/tmp/pipeline.yaml",
                "pipeline_id": "test-run-01",
            })

        assert result["status"] == "needs_approval"
        assert result["resumeToken"] == "rt_abc123"
        assert result["preview"] == "Ready for review."
        assert result["options"] == ["approve", "reject"]

    def test_failed_envelope_has_failure_fields(self):
        """failed envelope has failure_class and error."""
        expected = _make_failed_dict()
        mock_envelope = MagicMock()
        mock_envelope.model_dump.return_value = expected

        with patch("clawpipe.plugin.gateway.PipelineRunner") as MockRunner:
            MockRunner.return_value.run.return_value = mock_envelope
            result = handle_tool_call({
                "action": "run",
                "config_path": "/tmp/pipeline.yaml",
                "pipeline_id": "test-run-01",
            })

        assert result["status"] == "failed"
        assert "failure_class" in result
        assert "error" in result
        assert "resumable" in result

    def test_result_is_json_serializable(self):
        """Result dict is JSON-serializable (no Pydantic models or non-primitives)."""
        import json

        mock_envelope = MagicMock()
        mock_envelope.model_dump.return_value = _make_ok_envelope_dict()

        with patch("clawpipe.plugin.gateway.PipelineRunner") as MockRunner:
            MockRunner.return_value.run.return_value = mock_envelope
            result = handle_tool_call({
                "action": "run",
                "config_path": "/tmp/pipeline.yaml",
                "pipeline_id": "test-run-01",
            })

        # Should not raise
        serialized = json.dumps(result)
        assert isinstance(serialized, str)


# ---------------------------------------------------------------------------
# Test 5: PipelineRunner exceptions are handled gracefully
# ---------------------------------------------------------------------------

class TestExceptionHandling:
    def test_run_exception_returns_error_dict(self):
        """Exception in PipelineRunner.run() returns status=error."""
        with patch("clawpipe.plugin.gateway.PipelineRunner") as MockRunner:
            MockRunner.return_value.run.side_effect = RuntimeError("disk full")
            result = handle_tool_call({
                "action": "run",
                "config_path": "/tmp/pipeline.yaml",
                "pipeline_id": "test-run-01",
            })

        assert result["status"] == "error"
        assert "disk full" in result["error"]

    def test_resume_exception_returns_error_dict(self):
        """Exception in PipelineRunner.resume() returns status=error."""
        with patch("clawpipe.plugin.gateway.PipelineRunner") as MockRunner:
            MockRunner.return_value.resume.side_effect = FileNotFoundError("state.yaml not found")
            result = handle_tool_call({
                "action": "resume",
                "config_path": "/tmp/pipeline.yaml",
                "pipeline_id": "missing-run",
                "approved": True,
            })

        assert result["status"] == "error"
        assert "state.yaml not found" in result["error"]

    def test_constructor_exception_returns_error_dict(self):
        """Exception during PipelineRunner construction returns status=error."""
        with patch("clawpipe.plugin.gateway.PipelineRunner") as MockRunner:
            MockRunner.side_effect = ValueError("config_path is required")
            result = handle_tool_call({
                "action": "run",
                "config_path": None,
            })

        assert result["status"] == "error"
        assert "config_path is required" in result["error"]

    def test_exception_error_message_is_string(self):
        """error field in exception response is a string."""
        with patch("clawpipe.plugin.gateway.PipelineRunner") as MockRunner:
            MockRunner.return_value.run.side_effect = Exception("something went wrong")
            result = handle_tool_call({
                "action": "run",
                "config_path": "/tmp/pipeline.yaml",
            })

        assert isinstance(result["error"], str)

    def test_exception_does_not_propagate(self):
        """Exceptions from PipelineRunner never propagate to the caller."""
        with patch("clawpipe.plugin.gateway.PipelineRunner") as MockRunner:
            MockRunner.return_value.run.side_effect = SystemExit(1)
            # Should not raise
            try:
                result = handle_tool_call({
                    "action": "run",
                    "config_path": "/tmp/pipeline.yaml",
                })
                assert result["status"] == "error"
            except SystemExit:
                pytest.fail("SystemExit propagated out of handle_tool_call")


# ---------------------------------------------------------------------------
# Test 6: "show" action
# ---------------------------------------------------------------------------

class TestShowAction:
    def test_show_calls_runner_show(self):
        """show action calls runner.show(pipeline_id)."""
        expected = {
            "status": "ok",
            "state": {
                "pipeline_id": "test-run-01",
                "pipeline_name": "test",
                "status": "running",
                "current_stage": "build",
                "stages": [],
            },
        }

        with patch("clawpipe.plugin.gateway.PipelineRunner") as MockRunner:
            MockRunner.return_value.show.return_value = expected
            result = handle_tool_call({
                "action": "show",
                "config_path": "/tmp/pipeline.yaml",
                "pipeline_id": "test-run-01",
            })

        MockRunner.return_value.show.assert_called_once_with("test-run-01")
        assert result == expected


# ---------------------------------------------------------------------------
# Test 7: "lessons" action
# ---------------------------------------------------------------------------

class TestLessonsAction:
    def test_lessons_calls_runner_lessons_summary(self):
        """lessons action calls runner.lessons_summary(pipeline_id)."""
        expected = {"status": "ok", "lessons": []}

        with patch("clawpipe.plugin.gateway.PipelineRunner") as MockRunner:
            MockRunner.return_value.lessons_summary.return_value = expected
            result = handle_tool_call({
                "action": "lessons",
                "config_path": "/tmp/pipeline.yaml",
                "pipeline_id": "test-run-01",
            })

        MockRunner.return_value.lessons_summary.assert_called_once_with("test-run-01")
        assert result == expected


# ---------------------------------------------------------------------------
# Test 8: "watch" action
# ---------------------------------------------------------------------------

class TestWatchAction:
    def test_watch_calls_check_stalled(self):
        """watch action calls check_stalled with runs_dir."""
        with patch("clawpipe.plugin.gateway.check_stalled") as mock_check:
            mock_check.return_value = []
            result = handle_tool_call({
                "action": "watch",
                "runs_dir": "/tmp/clawpipe-runs",
            })

        mock_check.assert_called_once_with("/tmp/clawpipe-runs")
        assert result["status"] == "ok"
        assert result["stall_reports"] == []

    def test_watch_uses_default_runs_dir_when_omitted(self):
        """watch action uses DEFAULT_RUNS_DIR when runs_dir not in payload."""
        from clawpipe.plugin.gateway import DEFAULT_RUNS_DIR

        with patch("clawpipe.plugin.gateway.check_stalled") as mock_check:
            mock_check.return_value = []
            handle_tool_call({"action": "watch"})

        mock_check.assert_called_once_with(DEFAULT_RUNS_DIR)

    def test_watch_returns_stall_report_dicts(self):
        """watch action serializes StallReport objects to dicts."""
        from clawpipe.watchdog import StallReport

        report = StallReport(
            pipeline_id="run-99",
            pipeline_name="test-pipeline",
            stage="slow-step",
            stalled_at="2026-03-24T10:00:00+00:00",
            duration_s=999.0,
        )

        with patch("clawpipe.plugin.gateway.check_stalled") as mock_check:
            mock_check.return_value = [report]
            result = handle_tool_call({"action": "watch"})

        assert len(result["stall_reports"]) == 1
        sr = result["stall_reports"][0]
        assert sr["pipeline_id"] == "run-99"
        assert sr["stage"] == "slow-step"
        assert sr["duration_s"] == 999.0
