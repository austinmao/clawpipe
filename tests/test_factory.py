"""Tests for clawpipe.factory — Pipeline Factory (US3 + v0.5.0 US2)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from clawpipe.factory import (
    build_review_summary,
    decompose_stages,
    generate_config,
    handle_modification,
    parse_intent,
    query_skill_catalog,
    refine_with_llm,
    validate_stage_paths,
)
from clawpipe.models import PipelineTemplate, TemplateStatus


# ---------------------------------------------------------------------------
# parse_intent
# ---------------------------------------------------------------------------


class TestParseIntent:
    def test_parse_email_sequence(self) -> None:
        """Extract domain, count, and target from an email intent."""
        result = parse_intent("Build a 3-email sequence for retreat signups")
        assert result["domain"] == "email"
        assert result["count"] == 3
        assert result["target"] == "retreat signups"
        assert result["constraints"] == []

    def test_parse_website_landing_page(self) -> None:
        """Website domain detected from 'landing page' keywords."""
        result = parse_intent("Create a website landing page")
        assert result["domain"] == "website"
        assert result["count"] == 1

    def test_parse_campaign_default(self) -> None:
        """Campaign is the default domain when no specific keywords match."""
        result = parse_intent("Do something cool for our audience")
        assert result["domain"] == "campaign"

    def test_parse_count_with_dash(self) -> None:
        """Count extracted from '5-email' pattern."""
        result = parse_intent("Create a 5-email drip campaign for new leads")
        assert result["count"] == 5

    def test_parse_count_with_space(self) -> None:
        """Count extracted from '7 stage' pattern."""
        result = parse_intent("Build a 7 stage pipeline for onboarding")
        assert result["count"] == 7

    def test_parse_no_count_defaults_to_one(self) -> None:
        """When no count is found, default to 1."""
        result = parse_intent("Send an email newsletter for subscribers")
        assert result["count"] == 1

    def test_parse_target_with_for(self) -> None:
        """Target extracted after 'for' keyword."""
        result = parse_intent("Build a 2-email sequence for new retreat participants")
        assert "new retreat participants" in result["target"]

    def test_parse_target_with_about(self) -> None:
        """Target extracted after 'about' keyword."""
        result = parse_intent("Write an email about summer retreat details")
        assert "summer retreat details" in result["target"]

    def test_parse_newsletter_maps_to_email(self) -> None:
        """'newsletter' keyword maps to email domain."""
        result = parse_intent("Create a newsletter for subscribers")
        assert result["domain"] == "email"

    def test_parse_funnel_maps_to_campaign(self) -> None:
        """'funnel' keyword maps to campaign domain."""
        result = parse_intent("Design a funnel for webinar signups")
        assert result["domain"] == "campaign"


# ---------------------------------------------------------------------------
# query_skill_catalog
# ---------------------------------------------------------------------------


class TestQuerySkillCatalog:
    def test_fallback_email_skills(self) -> None:
        """Fallback returns email-related skills."""
        skills = query_skill_catalog("email")
        names = [s["name"] for s in skills]
        assert "copywriting" in names
        assert "email-sequences" in names
        assert "resend" in names

    def test_fallback_website_skills(self) -> None:
        """Fallback returns website-related skills."""
        skills = query_skill_catalog("website")
        names = [s["name"] for s in skills]
        assert "frontend" in names
        assert "design-system" in names

    def test_fallback_campaign_skills(self) -> None:
        """Fallback returns campaign-related skills."""
        skills = query_skill_catalog("campaign")
        names = [s["name"] for s in skills]
        assert "campaign-strategy" in names

    def test_fallback_unknown_domain(self) -> None:
        """Unknown domain falls back to campaign skills."""
        skills = query_skill_catalog("unknown-domain")
        assert len(skills) > 0
        # Should get campaign skills as fallback
        names = [s["name"] for s in skills]
        assert "campaign-strategy" in names

    def test_skills_have_description(self) -> None:
        """Each skill entry has a non-empty description."""
        skills = query_skill_catalog("email")
        for skill in skills:
            assert "description" in skill
            assert len(skill["description"]) > 0


# ---------------------------------------------------------------------------
# decompose_stages
# ---------------------------------------------------------------------------


class TestDecomposeStages:
    def test_email_stages_with_count_3(self) -> None:
        """Email domain with count=3 produces 3 write-copy stages."""
        parsed = {"domain": "email", "count": 3, "target": "test"}
        stages = decompose_stages(parsed, [])
        names = [s["name"] for s in stages]

        # Should have: research, write-copy-1, write-copy-2, write-copy-3, review, render-html, send
        assert "research" in names
        assert "write-copy-1" in names
        assert "write-copy-2" in names
        assert "write-copy-3" in names
        assert "review" in names
        assert "render-html" in names
        assert "send" in names
        assert len(stages) == 7

    def test_email_stages_with_count_1(self) -> None:
        """Email domain with count=1 produces 1 write-copy stage."""
        parsed = {"domain": "email", "count": 1, "target": "test"}
        stages = decompose_stages(parsed, [])
        write_stages = [s for s in stages if s["name"].startswith("write-copy")]
        assert len(write_stages) == 1

    def test_website_stages(self) -> None:
        """Website domain produces design/build/review/deploy stages."""
        parsed = {"domain": "website", "count": 1, "target": ""}
        stages = decompose_stages(parsed, [])
        names = [s["name"] for s in stages]
        assert "design" in names
        assert "build" in names
        assert "review" in names
        assert "deploy" in names

    def test_campaign_stages(self) -> None:
        """Campaign domain produces plan/create/review/send stages."""
        parsed = {"domain": "campaign", "count": 1, "target": ""}
        stages = decompose_stages(parsed, [])
        names = [s["name"] for s in stages]
        assert "plan" in names
        assert "review" in names
        assert "send" in names

    def test_stages_have_depends_on(self) -> None:
        """All stages except the first have depends_on set."""
        parsed = {"domain": "email", "count": 1, "target": ""}
        stages = decompose_stages(parsed, [])

        assert stages[0]["depends_on"] == []
        for i in range(1, len(stages)):
            assert stages[i]["depends_on"] == [stages[i - 1]["name"]]

    def test_all_stages_have_agent(self) -> None:
        """Every stage has a non-empty agent assignment."""
        parsed = {"domain": "email", "count": 2, "target": ""}
        stages = decompose_stages(parsed, [])
        for stage in stages:
            assert "agent" in stage
            assert len(stage["agent"]) > 0


# ---------------------------------------------------------------------------
# generate_config
# ---------------------------------------------------------------------------


class TestGenerateConfig:
    def test_produces_valid_config_dict(self) -> None:
        """Config has pipeline, stages, and paths keys."""
        stages = [
            {"name": "research", "command": "cmd", "agent": "a", "depends_on": []},
            {"name": "send", "command": "cmd", "agent": "a", "depends_on": ["research"]},
        ]
        config = generate_config("Test intent", stages, [])
        assert "pipeline" in config
        assert "stages" in config
        assert "paths" in config
        assert config["pipeline"]["version"] == "0.1.0"

    def test_approval_gate_inserted_before_send(self) -> None:
        """An approval gate is inserted before the final send stage."""
        stages = [
            {"name": "write", "command": "cmd", "agent": "a", "depends_on": []},
            {"name": "send", "command": "cmd", "agent": "a", "depends_on": ["write"]},
        ]
        config = generate_config("Send emails", stages, [])
        stage_names = [s["name"] for s in config["stages"]]
        assert "approval-gate" in stage_names
        # approval-gate should be right before send
        gate_idx = stage_names.index("approval-gate")
        send_idx = stage_names.index("send")
        assert send_idx == gate_idx + 1

    def test_reasoning_mode_assigned(self) -> None:
        """Each stage gets a reasoning_mode based on its name."""
        stages = [
            {"name": "research", "command": "cmd", "agent": "a", "depends_on": []},
            {"name": "render-html", "command": "cmd", "agent": "a", "depends_on": ["research"]},
        ]
        config = generate_config("Test", stages, [])
        research = next(s for s in config["stages"] if s["name"] == "research")
        render = next(s for s in config["stages"] if s["name"] == "render-html")
        assert research["reasoning_mode"] == "standard"
        assert render["reasoning_mode"] == "simple"

    def test_skills_used_in_config(self) -> None:
        """Skills names are included in the config."""
        skills = [{"name": "copywriting", "description": "Write copy"}]
        config = generate_config("Test", [], skills)
        assert config["skills_used"] == ["copywriting"]


# ---------------------------------------------------------------------------
# build_review_summary
# ---------------------------------------------------------------------------


class TestBuildReviewSummary:
    def test_summary_contains_stages(self) -> None:
        """Review summary includes stage names and count."""
        template = PipelineTemplate(
            intent_description="Test intent",
            generated_stages=[
                {"name": "research"},
                {"name": "write"},
                {"name": "send"},
            ],
            confidence_score=0.85,
        )
        summary = build_review_summary(template)
        assert summary["stages"] == ["research", "write", "send"]
        assert summary["stage_count"] == 3
        assert summary["confidence"] == 0.85

    def test_summary_contains_status(self) -> None:
        """Summary includes the template status."""
        template = PipelineTemplate(
            intent_description="Test",
            status=TemplateStatus.REVIEWED,
        )
        summary = build_review_summary(template)
        assert summary["status"] == "reviewed"


# ---------------------------------------------------------------------------
# handle_modification
# ---------------------------------------------------------------------------


class TestHandleModification:
    def test_add_stage(self) -> None:
        """'add' modification appends a new stage."""
        template = PipelineTemplate(
            intent_description="Test",
            generated_stages=[{"name": "research", "command": "cmd"}],
        )
        updated = handle_modification(template, "add warmup-stage")
        names = [s["name"] for s in updated.generated_stages]
        assert "warmup-stage" in names
        assert len(updated.generated_stages) == 2

    def test_remove_stage(self) -> None:
        """'remove' modification removes a stage by name."""
        template = PipelineTemplate(
            intent_description="Test",
            generated_stages=[
                {"name": "research", "command": "cmd"},
                {"name": "send", "command": "cmd"},
            ],
        )
        updated = handle_modification(template, "remove send")
        names = [s["name"] for s in updated.generated_stages]
        assert "send" not in names
        assert len(updated.generated_stages) == 1

    def test_change_stage_command(self) -> None:
        """'change' modification updates a stage's command."""
        template = PipelineTemplate(
            intent_description="Test",
            generated_stages=[{"name": "build", "command": "old-cmd"}],
        )
        updated = handle_modification(template, "change build to new-build-cmd")
        assert updated.generated_stages[0]["command"] == "new-build-cmd"

    def test_modification_resets_to_draft(self) -> None:
        """Any modification resets template status to DRAFT."""
        template = PipelineTemplate(
            intent_description="Test",
            status=TemplateStatus.APPROVED,
            generated_stages=[{"name": "a"}],
        )
        updated = handle_modification(template, "add b")
        assert updated.status == TemplateStatus.DRAFT

    def test_modification_tracked(self) -> None:
        """Modification text is appended to modifications list."""
        template = PipelineTemplate(
            intent_description="Test",
            generated_stages=[],
        )
        updated = handle_modification(template, "add something")
        assert "add something" in updated.modifications


# ---------------------------------------------------------------------------
# validate_stage_paths (v0.5.0 US2)
# ---------------------------------------------------------------------------


class TestValidateStagePaths:
    def test_all_exist_returns_empty(self, tmp_path: Path) -> None:
        """When all referenced script paths exist, returns empty list."""
        script = tmp_path / "run.sh"
        script.write_text("#!/bin/bash\necho ok")
        config = {
            "stages": [
                {"name": "s1", "command": f"bash {script}"},
            ],
        }
        assert validate_stage_paths(config) == []

    def test_missing_script_returns_path(self) -> None:
        """When a script path does not exist, it appears in the result."""
        config = {
            "stages": [
                {"name": "s1", "command": "bash /nonexistent/path/script.sh"},
            ],
        }
        missing = validate_stage_paths(config)
        assert "/nonexistent/path/script.sh" in missing

    def test_bare_command_without_path_not_validated(self) -> None:
        """Commands that are bare names (no / or .) are not validated."""
        config = {
            "stages": [
                {"name": "s1", "command": "echo hello world"},
            ],
        }
        assert validate_stage_paths(config) == []

    def test_empty_command_skipped(self) -> None:
        """Stages with empty command are skipped."""
        config = {
            "stages": [
                {"name": "s1", "command": ""},
            ],
        }
        assert validate_stage_paths(config) == []

    def test_multiple_missing(self) -> None:
        """Multiple missing paths are all returned."""
        config = {
            "stages": [
                {"name": "s1", "command": "bash /missing/a.sh"},
                {"name": "s2", "command": "python3 /missing/b.py"},
            ],
        }
        missing = validate_stage_paths(config)
        assert len(missing) == 2
        assert "/missing/a.sh" in missing
        assert "/missing/b.py" in missing


# ---------------------------------------------------------------------------
# refine_with_llm (v0.5.0 US2)
# ---------------------------------------------------------------------------


class TestRefineWithLlm:
    def test_no_env_var_returns_none(self) -> None:
        """When CLAWPIPE_PLANNER_CMD is not set, returns None."""
        with patch.dict("os.environ", {}, clear=False):
            # Make sure the env var is absent
            import os
            os.environ.pop("CLAWPIPE_PLANNER_CMD", None)
            result = refine_with_llm({"stages": []}, "test intent")
            assert result is None

    def test_env_var_set_calls_subprocess(self, tmp_path: Path) -> None:
        """When CLAWPIPE_PLANNER_CMD is set, subprocess is called and output parsed."""
        # Create a simple script that echoes modified JSON
        script = tmp_path / "planner.sh"
        script.write_text('#!/bin/bash\ncat | python3 -c "import sys,json; d=json.load(sys.stdin); d[\'refined\']=True; print(json.dumps(d))"')
        script.chmod(0o755)

        with patch.dict("os.environ", {"CLAWPIPE_PLANNER_CMD": f"bash {script}"}):
            result = refine_with_llm({"stages": []}, "refine this")
            assert isinstance(result, dict), "refine_with_llm must return a dict on success"
            assert "stages" in result, "Refined config must preserve 'stages' key"
            assert result.get("refined") is True

    def test_subprocess_failure_returns_none(self, tmp_path: Path) -> None:
        """When the planner command fails, returns None gracefully."""
        script = tmp_path / "fail.sh"
        script.write_text("#!/bin/bash\nexit 1")
        script.chmod(0o755)

        with patch.dict("os.environ", {"CLAWPIPE_PLANNER_CMD": f"bash {script}"}):
            result = refine_with_llm({"stages": []}, "fail intent")
            assert result is None

    def test_invalid_json_output_returns_none(self, tmp_path: Path) -> None:
        """When the planner outputs invalid JSON, returns None."""
        script = tmp_path / "bad_json.sh"
        script.write_text("#!/bin/bash\necho 'not json'")
        script.chmod(0o755)

        with patch.dict("os.environ", {"CLAWPIPE_PLANNER_CMD": f"bash {script}"}):
            result = refine_with_llm({"stages": []}, "bad output")
            assert result is None
