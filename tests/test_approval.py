"""Tests for US1 — Multi-Option Approval Gates (T013-T022).

Covers:
- present_approval_options: option extraction, defaults, timeout, preview
- validate_option_selection: valid and invalid option matching
- build_approval_response: full metadata capture
- check_approval_timeout: expired / not-expired / duration parsing
- Integration: PipelineRunner with multi-option approval fixture
- Integration: resume with option_value routes downstream stages correctly
"""

import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

from clawpipe.approval import (
    build_approval_response,
    check_approval_timeout,
    present_approval_options,
    validate_option_selection,
)
from clawpipe.models import ApprovalOption, ApprovalResponse, StageConfig, StageType
from clawpipe.runner import PipelineRunner

FIXTURES = Path(__file__).parent / "fixtures"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_stage_cfg_with_options(
    name: str = "review",
    options: list[dict] | None = None,
    timeout: str | None = "4h",
    preview: str | None = "Content ready for review.",
) -> StageConfig:
    """Create a StageConfig with approval_options for testing."""
    if options is None:
        options = [
            {"value": "send_now", "label": "Send Now", "description": "Send immediately"},
            {"value": "schedule", "label": "Schedule", "description": "Schedule later"},
            {"value": "revise", "label": "Revise", "description": "Send back for revision"},
            {"value": "cancel", "label": "Cancel", "description": "Cancel pipeline", "is_default": True},
        ]
    approval_options = [ApprovalOption(**opt) for opt in options]
    return StageConfig(
        name=name,
        type=StageType.APPROVAL,
        approval_options=approval_options,
        approval_timeout=timeout,
        preview_template=preview,
    )


# ---------------------------------------------------------------------------
# present_approval_options
# ---------------------------------------------------------------------------


class TestPresentApprovalOptions:
    def test_extracts_four_options(self):
        stage_cfg = _make_stage_cfg_with_options()
        result = present_approval_options(stage_cfg)

        assert len(result["options"]) == 4
        values = [o["value"] for o in result["options"]]
        assert values == ["send_now", "schedule", "revise", "cancel"]

    def test_identifies_default_option(self):
        stage_cfg = _make_stage_cfg_with_options()
        result = present_approval_options(stage_cfg)

        assert result["default_option"] == "cancel"

    def test_no_default_when_none_marked(self):
        options = [
            {"value": "a", "label": "A"},
            {"value": "b", "label": "B"},
        ]
        stage_cfg = _make_stage_cfg_with_options(options=options)
        result = present_approval_options(stage_cfg)

        assert result["default_option"] is None

    def test_includes_timeout(self):
        stage_cfg = _make_stage_cfg_with_options(timeout="4h")
        result = present_approval_options(stage_cfg)

        assert result["timeout"] == "4h"

    def test_includes_preview(self):
        stage_cfg = _make_stage_cfg_with_options(preview="Ready for review.")
        result = present_approval_options(stage_cfg)

        assert result["preview"] == "Ready for review."

    def test_no_timeout_when_none(self):
        stage_cfg = _make_stage_cfg_with_options(timeout=None)
        result = present_approval_options(stage_cfg)

        assert result["timeout"] is None

    def test_option_dicts_contain_all_fields(self):
        stage_cfg = _make_stage_cfg_with_options()
        result = present_approval_options(stage_cfg)

        for opt in result["options"]:
            assert "value" in opt
            assert "label" in opt
            assert "description" in opt
            assert "is_default" in opt

    def test_metadata_schema_included_when_present(self):
        options = [
            {
                "value": "schedule",
                "label": "Schedule",
                "metadata_schema": {"type": "object", "properties": {"send_at": {"type": "string"}}},
            },
        ]
        stage_cfg = _make_stage_cfg_with_options(options=options)
        result = present_approval_options(stage_cfg)

        assert "metadata_schema" in result["options"][0]
        assert result["options"][0]["metadata_schema"]["type"] == "object"


# ---------------------------------------------------------------------------
# validate_option_selection
# ---------------------------------------------------------------------------


class TestValidateOptionSelection:
    def test_valid_option_returns_match(self):
        options = [ApprovalOption(value="send_now", label="Send Now")]
        result = validate_option_selection("send_now", options)

        assert result.value == "send_now"
        assert result.label == "Send Now"

    def test_invalid_option_raises_valueerror(self):
        options = [
            ApprovalOption(value="send_now", label="Send Now"),
            ApprovalOption(value="cancel", label="Cancel"),
        ]
        with pytest.raises(ValueError, match="INVALID_OPTION"):
            validate_option_selection("nonexistent", options)

    def test_invalid_option_message_lists_valid_values(self):
        options = [
            ApprovalOption(value="a", label="A"),
            ApprovalOption(value="b", label="B"),
        ]
        with pytest.raises(ValueError, match="'a'") as exc_info:
            validate_option_selection("c", options)
        assert "'b'" in str(exc_info.value)

    def test_exact_match_required(self):
        """Partial matches must not pass."""
        options = [ApprovalOption(value="send_now", label="Send Now")]
        with pytest.raises(ValueError, match="INVALID_OPTION"):
            validate_option_selection("send", options)


# ---------------------------------------------------------------------------
# build_approval_response
# ---------------------------------------------------------------------------


class TestBuildApprovalResponse:
    def test_basic_response(self):
        result = build_approval_response("send_now")

        assert isinstance(result, ApprovalResponse)
        assert result.option_value == "send_now"
        assert result.timestamp != ""
        assert result.auto_selected is False

    def test_all_fields_populated(self):
        result = build_approval_response(
            option_value="schedule",
            operator_id="austin",
            channel="slack",
            reasoning="Need to wait for Friday",
            metadata={"send_at": "2026-03-28T09:00:00Z"},
        )

        assert result.option_value == "schedule"
        assert result.operator_id == "austin"
        assert result.channel == "slack"
        assert result.reasoning == "Need to wait for Friday"
        assert result.metadata == {"send_at": "2026-03-28T09:00:00Z"}
        assert result.auto_selected is False

    def test_auto_selected_flag(self):
        result = build_approval_response("cancel", auto_selected=True)

        assert result.auto_selected is True

    def test_timestamp_is_iso(self):
        result = build_approval_response("send_now")
        # Should parse as valid ISO 8601
        dt = datetime.fromisoformat(result.timestamp)
        assert dt.tzinfo is not None


# ---------------------------------------------------------------------------
# check_approval_timeout
# ---------------------------------------------------------------------------


class TestCheckApprovalTimeout:
    def test_expired_returns_auto_response(self):
        """5 hours ago with 4h timeout => expired."""
        started = (datetime.now(timezone.utc) - timedelta(hours=5)).isoformat()
        result = check_approval_timeout(started, "4h", "cancel")

        assert result is not None
        assert isinstance(result, ApprovalResponse)
        assert result.option_value == "cancel"
        assert result.auto_selected is True

    def test_not_expired_returns_none(self):
        """1 hour ago with 4h timeout => not expired."""
        started = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        result = check_approval_timeout(started, "4h", "cancel")

        assert result is None

    def test_minutes_duration(self):
        """31 minutes ago with 30m timeout => expired."""
        started = (datetime.now(timezone.utc) - timedelta(minutes=31)).isoformat()
        result = check_approval_timeout(started, "30m", "revise")

        assert result is not None
        assert result.option_value == "revise"

    def test_days_duration(self):
        """2 days ago with 1d timeout => expired."""
        started = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
        result = check_approval_timeout(started, "1d", "cancel")

        assert result is not None
        assert result.option_value == "cancel"

    def test_invalid_duration_raises(self):
        started = datetime.now(timezone.utc).isoformat()
        with pytest.raises(ValueError, match="Invalid duration format"):
            check_approval_timeout(started, "4x", "cancel")

    def test_expired_includes_reasoning(self):
        started = (datetime.now(timezone.utc) - timedelta(hours=5)).isoformat()
        result = check_approval_timeout(started, "4h", "cancel")

        assert result is not None
        assert "timeout" in result.reasoning.lower()


# ---------------------------------------------------------------------------
# Integration: PipelineRunner with multi-approval fixture
# ---------------------------------------------------------------------------


class TestMultiOptionApprovalIntegration:
    def _make_config(self, tmp_path: Path, extra_stages: list | None = None) -> Path:
        """Build a pipeline config with multi-option approval."""
        stages = [
            {"name": "generate-content", "command": f"bash {FIXTURES}/scripts/stage-pass.sh"},
            {
                "name": "review",
                "type": "approval",
                "depends_on": ["generate-content"],
                "preview_template": "Content ready for review.",
                "approval_options": [
                    {"value": "send_now", "label": "Send Now", "description": "Send immediately"},
                    {"value": "schedule", "label": "Schedule", "description": "Schedule later"},
                    {"value": "revise", "label": "Revise", "description": "Send back for revision"},
                    {"value": "cancel", "label": "Cancel", "description": "Cancel pipeline"},
                ],
                "approval_timeout": "4h",
            },
            {
                "name": "send",
                "command": f"bash {FIXTURES}/scripts/stage-pass.sh",
                "depends_on": ["review"],
                "condition": "$review.approval.value == send_now",
            },
            {
                "name": "schedule-send",
                "command": f"bash {FIXTURES}/scripts/stage-pass.sh",
                "depends_on": ["review"],
                "condition": "$review.approval.value == schedule",
            },
        ]
        if extra_stages:
            stages.extend(extra_stages)

        config = {
            "pipeline": {"name": "multi-approval-test", "version": "1.0"},
            "defaults": {"timeout": 10, "max_retries": 0, "backoff": "none"},
            "stages": stages,
            "paths": {
                "base": str(tmp_path / "runs" / "${pipeline_id}"),
                "artifacts": "${base}/artifacts",
                "logs": "${base}/logs",
            },
        }
        config_path = tmp_path / "multi-approval.yaml"
        config_path.write_text(yaml.dump(config))
        return config_path

    def test_multi_option_gate_returns_needs_approval(self, tmp_path):
        """Pipeline pauses at multi-option gate with full option data."""
        config_path = self._make_config(tmp_path)
        runner = PipelineRunner(config_path=str(config_path))
        envelope = runner.run(pipeline_id="multi-001", args={})

        assert envelope.status == "needs_approval"
        assert envelope.stage == "review"
        assert envelope.resumeToken is not None
        assert envelope.preview == "Content ready for review."
        # Options should include all 4 values
        assert "send_now" in envelope.options
        assert "schedule" in envelope.options
        assert "revise" in envelope.options
        assert "cancel" in envelope.options

    def test_multi_option_gate_includes_timeout(self, tmp_path):
        """Envelope includes timeout and default_option when configured."""
        config_path = self._make_config(tmp_path)
        runner = PipelineRunner(config_path=str(config_path))
        envelope = runner.run(pipeline_id="multi-002", args={})

        assert envelope.timeout == "4h"

    def test_resume_with_send_now_routes_to_send_stage(self, tmp_path):
        """Selecting send_now routes to the send stage, skips schedule-send."""
        config_path = self._make_config(tmp_path)
        runner = PipelineRunner(config_path=str(config_path))

        pause = runner.run(pipeline_id="route-001", args={})
        assert pause.status == "needs_approval"

        result = runner.resume(pipeline_id="route-001", option_value="send_now")
        assert result.status == "ok"

        # Verify state: send completed, schedule-send skipped
        from clawpipe.state import load_state

        state = load_state(tmp_path / "runs" / "route-001" / "state.yaml")
        statuses = {s["name"]: s["status"] for s in state["stages"]}
        assert statuses["send"] == "completed"
        assert statuses["schedule-send"] == "skipped"

    def test_resume_with_schedule_routes_to_schedule_stage(self, tmp_path):
        """Selecting schedule routes to the schedule-send stage, skips send."""
        config_path = self._make_config(tmp_path)
        runner = PipelineRunner(config_path=str(config_path))

        pause = runner.run(pipeline_id="route-002", args={})
        assert pause.status == "needs_approval"

        result = runner.resume(pipeline_id="route-002", option_value="schedule")
        assert result.status == "ok"

        from clawpipe.state import load_state

        state = load_state(tmp_path / "runs" / "route-002" / "state.yaml")
        statuses = {s["name"]: s["status"] for s in state["stages"]}
        assert statuses["send"] == "skipped"
        assert statuses["schedule-send"] == "completed"

    def test_resume_with_invalid_option_returns_failed(self, tmp_path):
        """Invalid option value returns a failed envelope."""
        config_path = self._make_config(tmp_path)
        runner = PipelineRunner(config_path=str(config_path))

        pause = runner.run(pipeline_id="invalid-001", args={})
        assert pause.status == "needs_approval"

        result = runner.resume(pipeline_id="invalid-001", option_value="nonexistent")
        assert result.status == "failed"
        assert "INVALID_OPTION" in result.error

    def test_resume_with_boolean_approved_backward_compat(self, tmp_path):
        """Boolean approved=True selects first non-cancel option for backward compat."""
        config_path = self._make_config(tmp_path)
        runner = PipelineRunner(config_path=str(config_path))

        pause = runner.run(pipeline_id="compat-001", args={})
        assert pause.status == "needs_approval"

        result = runner.resume(pipeline_id="compat-001", approved=True)
        assert result.status == "ok"

        # First non-cancel option is send_now
        from clawpipe.state import load_state

        state = load_state(tmp_path / "runs" / "compat-001" / "state.yaml")
        review_stage = next(s for s in state["stages"] if s["name"] == "review")
        assert review_stage["approval"]["option_value"] == "send_now"

    def test_resume_with_boolean_rejected_backward_compat(self, tmp_path):
        """Boolean approved=False selects cancel option for backward compat."""
        config_path = self._make_config(tmp_path)
        runner = PipelineRunner(config_path=str(config_path))

        pause = runner.run(pipeline_id="compat-002", args={})
        assert pause.status == "needs_approval"

        result = runner.resume(pipeline_id="compat-002", approved=False)
        assert result.status == "cancelled"

    def test_approval_response_persisted_in_state(self, tmp_path):
        """Full ApprovalResponse is persisted in stage state."""
        config_path = self._make_config(tmp_path)
        runner = PipelineRunner(config_path=str(config_path))

        pause = runner.run(pipeline_id="persist-001", args={})
        assert pause.status == "needs_approval"

        runner.resume(
            pipeline_id="persist-001",
            option_value="send_now",
            operator_id="austin",
            channel="slack",
            reasoning="Looks good to send",
        )

        from clawpipe.state import load_state

        state = load_state(tmp_path / "runs" / "persist-001" / "state.yaml")
        review_stage = next(s for s in state["stages"] if s["name"] == "review")
        approval = review_stage["approval"]

        assert approval["option_value"] == "send_now"
        assert approval["operator_id"] == "austin"
        assert approval["channel"] == "slack"
        assert approval["reasoning"] == "Looks good to send"
        assert approval["timestamp"] != ""

    def test_approval_tracked_in_run_level_approvals(self, tmp_path):
        """Approval responses are also tracked in run-level approvals list."""
        config_path = self._make_config(tmp_path)
        runner = PipelineRunner(config_path=str(config_path))

        runner.run(pipeline_id="track-001", args={})
        runner.resume(
            pipeline_id="track-001",
            option_value="send_now",
            operator_id="austin",
        )

        from clawpipe.state import load_state

        state = load_state(tmp_path / "runs" / "track-001" / "state.yaml")
        assert len(state.get("approvals", [])) >= 1
        assert state["approvals"][0]["stage"] == "review"
        assert state["approvals"][0]["option_value"] == "send_now"


# ---------------------------------------------------------------------------
# Existing v0.1.0 binary approval still works
# ---------------------------------------------------------------------------


class TestBinaryApprovalBackwardCompat:
    def test_simple_approval_still_works(self, tmp_path):
        """Pipeline without approval_options uses classic binary approval."""
        config = {
            "pipeline": {"name": "binary-approval", "version": "1.0"},
            "defaults": {"timeout": 10, "max_retries": 0, "backoff": "none"},
            "stages": [
                {"name": "build", "command": f"bash {FIXTURES}/scripts/stage-pass.sh"},
                {
                    "name": "review",
                    "type": "approval",
                    "depends_on": ["build"],
                    "preview_template": "Build done.",
                },
                {
                    "name": "deploy",
                    "command": f"bash {FIXTURES}/scripts/stage-pass.sh",
                    "depends_on": ["review"],
                    "condition": "$review.approved",
                },
            ],
            "paths": {
                "base": str(tmp_path / "runs" / "${pipeline_id}"),
                "artifacts": "${base}/artifacts",
                "logs": "${base}/logs",
            },
        }
        config_path = tmp_path / "binary.yaml"
        config_path.write_text(yaml.dump(config))

        runner = PipelineRunner(config_path=str(config_path))
        pause = runner.run(pipeline_id="bin-001", args={})
        assert pause.status == "needs_approval"
        assert pause.options == ["approve", "reject"]

        result = runner.resume(pipeline_id="bin-001", approved=True)
        assert result.status == "ok"
