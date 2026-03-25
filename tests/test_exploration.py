"""Tests for clawpipe.exploration — US9 exploration pipeline generation."""

from __future__ import annotations

import json
from pathlib import Path

from clawpipe.exploration import (
    extract_discovery_triggers,
    generate_exploration_template,
    map_finding_to_goal,
)
from clawpipe.factory import parse_intent
from clawpipe.models import ExplorationFinding

# ---------------------------------------------------------------------------
# generate_exploration_template
# ---------------------------------------------------------------------------


class TestGenerateExplorationTemplate:
    def test_has_four_stages(self) -> None:
        """Exploration template always has exactly 4 stages."""
        tpl = generate_exploration_template("investigate flaky tests")
        assert len(tpl["stages"]) == 4

    def test_first_stage_is_reflection(self) -> None:
        """Stage 1 is a reflection stage with react reasoning mode."""
        tpl = generate_exploration_template("explore latency spikes")
        stage = tpl["stages"][0]
        assert stage["name"] == "generate-hypothesis"
        assert stage["type"] == "reflection"
        assert stage["reasoning_mode"] == "react"

    def test_last_stage_is_approval(self) -> None:
        """Stage 4 is an approval stage with refine/publish/discard options."""
        tpl = generate_exploration_template("audit deployment failures")
        stage = tpl["stages"][-1]
        assert stage["name"] == "decide"
        assert stage["type"] == "approval"
        option_values = [o["value"] for o in stage["approval_options"]]
        assert "refine" in option_values
        assert "publish" in option_values
        assert "discard" in option_values

    def test_has_advisory_novelty_goal(self) -> None:
        """Template includes an advisory novelty goal with target >= 0.5."""
        tpl = generate_exploration_template("discover optimization opportunities")
        goals = tpl.get("goals", [])
        assert len(goals) >= 1
        novelty_goal = goals[0]
        assert novelty_goal["name"] == "novelty"
        assert novelty_goal["advisory"] is True
        assert "0.5" in novelty_goal["target"]

    def test_pipeline_name_contains_intent_slug(self) -> None:
        """Pipeline name is derived from intent."""
        tpl = generate_exploration_template("investigate memory leaks")
        assert tpl["pipeline"]["name"].startswith("exploration-")
        assert "memory" in tpl["pipeline"]["name"] or "investigate" in tpl["pipeline"]["name"]

    def test_stages_have_depends_on_chain(self) -> None:
        """Stages form a linear dependency chain."""
        tpl = generate_exploration_template("explore something")
        stages = tpl["stages"]
        assert stages[0]["depends_on"] == []
        assert stages[1]["depends_on"] == ["generate-hypothesis"]
        assert stages[2]["depends_on"] == ["test-hypothesis"]
        assert stages[3]["depends_on"] == ["evaluate-results"]


# ---------------------------------------------------------------------------
# extract_discovery_triggers
# ---------------------------------------------------------------------------


class TestExtractDiscoveryTriggers:
    def test_finds_recurring_pattern_across_pipelines(self, tmp_path: Path) -> None:
        """Patterns appearing >= threshold across distinct pipelines are returned."""
        log_file = tmp_path / "events.jsonl"
        events = [
            {"event": "stage_failed", "error_signature": "timeout:api", "pipeline_id": "run-1", "error": "timeout"},
            {"event": "stage_failed", "error_signature": "timeout:api", "pipeline_id": "run-2", "error": "timeout"},
            {"event": "stage_failed", "error_signature": "timeout:api", "pipeline_id": "run-3", "error": "timeout"},
        ]
        with log_file.open("w") as f:
            for e in events:
                f.write(json.dumps(e) + "\n")

        triggers = extract_discovery_triggers(log_file, threshold=3)
        assert len(triggers) == 1
        assert triggers[0]["error_signature"] == "timeout:api"
        assert triggers[0]["occurrence_count"] == 3
        assert "suggested_exploration" in triggers[0]

    def test_below_threshold_returns_empty(self, tmp_path: Path) -> None:
        """Patterns below threshold count are not returned."""
        log_file = tmp_path / "events.jsonl"
        events = [
            {"event": "stage_failed", "error_signature": "rare_error", "pipeline_id": "run-1", "error": "rare"},
            {"event": "stage_failed", "error_signature": "rare_error", "pipeline_id": "run-2", "error": "rare"},
        ]
        with log_file.open("w") as f:
            for e in events:
                f.write(json.dumps(e) + "\n")

        triggers = extract_discovery_triggers(log_file, threshold=5)
        assert triggers == []

    def test_requires_distinct_pipelines(self, tmp_path: Path) -> None:
        """Same pipeline_id repeated does not count as distinct pipelines."""
        log_file = tmp_path / "events.jsonl"
        events = [
            {"event": "stage_failed", "error_signature": "same_pipe_err", "pipeline_id": "run-1", "error": "err"},
            {"event": "stage_failed", "error_signature": "same_pipe_err", "pipeline_id": "run-1", "error": "err"},
            {"event": "stage_failed", "error_signature": "same_pipe_err", "pipeline_id": "run-1", "error": "err"},
        ]
        with log_file.open("w") as f:
            for e in events:
                f.write(json.dumps(e) + "\n")

        # Count >= threshold (3) but only 1 distinct pipeline — not triggered
        triggers = extract_discovery_triggers(log_file, threshold=3)
        assert triggers == []

    def test_missing_log_returns_empty(self, tmp_path: Path) -> None:
        """Non-existent log path returns empty list."""
        triggers = extract_discovery_triggers(tmp_path / "nonexistent.jsonl")
        assert triggers == []

    def test_ignores_non_failure_events(self, tmp_path: Path) -> None:
        """Only stage_failed events are considered."""
        log_file = tmp_path / "events.jsonl"
        events = [
            {"event": "stage_completed", "error_signature": "not_a_failure", "pipeline_id": "run-1"},
            {"event": "pipeline_started", "pipeline_id": "run-2"},
        ]
        with log_file.open("w") as f:
            for e in events:
                f.write(json.dumps(e) + "\n")

        triggers = extract_discovery_triggers(log_file, threshold=1)
        assert triggers == []


# ---------------------------------------------------------------------------
# map_finding_to_goal
# ---------------------------------------------------------------------------


class TestMapFindingToGoal:
    def test_info_severity_passes(self) -> None:
        """Info severity maps to passed=True."""
        finding = ExplorationFinding(
            finding_type="latency-check",
            description="Latency within acceptable range",
            severity="info",
        )
        result = map_finding_to_goal(finding)
        assert result["passed"] is True
        assert result["severity"] == "info"

    def test_warning_severity_passes(self) -> None:
        """Warning severity maps to passed=True (advisory)."""
        finding = ExplorationFinding(
            finding_type="cost-check",
            description="Costs trending upward",
            severity="warning",
            goal_mapping="cost-efficiency",
        )
        result = map_finding_to_goal(finding)
        assert result["passed"] is True
        assert result["goal_name"] == "cost-efficiency"

    def test_critical_severity_fails(self) -> None:
        """Critical severity maps to passed=False."""
        finding = ExplorationFinding(
            finding_type="security-check",
            description="API key exposed in logs",
            severity="critical",
            suggested_action="Rotate keys immediately",
        )
        result = map_finding_to_goal(finding)
        assert result["passed"] is False
        assert result["suggested_action"] == "Rotate keys immediately"

    def test_goal_name_falls_back_to_finding_type(self) -> None:
        """When goal_mapping is None, goal_name uses finding_type."""
        finding = ExplorationFinding(
            finding_type="memory-usage",
            description="High memory",
            severity="info",
        )
        result = map_finding_to_goal(finding)
        assert result["goal_name"] == "memory-usage"


# ---------------------------------------------------------------------------
# Factory integration: exploration intent detection
# ---------------------------------------------------------------------------


class TestFactoryExplorationWiring:
    def test_explore_keyword_triggers_exploration(self) -> None:
        """'explore' keyword in intent activates exploration template."""
        result = parse_intent("explore why emails bounce")
        assert result["domain"] == "exploration"
        assert "exploration_template" in result
        tpl = result["exploration_template"]
        assert len(tpl["stages"]) == 4

    def test_investigate_keyword_triggers_exploration(self) -> None:
        """'investigate' keyword triggers exploration."""
        result = parse_intent("investigate recurring API failures")
        assert result["domain"] == "exploration"

    def test_discover_keyword_triggers_exploration(self) -> None:
        """'discover' keyword triggers exploration."""
        result = parse_intent("discover optimization opportunities")
        assert result["domain"] == "exploration"

    def test_audit_keyword_triggers_exploration(self) -> None:
        """'audit' keyword triggers exploration."""
        result = parse_intent("audit the deployment pipeline")
        assert result["domain"] == "exploration"

    def test_non_exploration_intent_unchanged(self) -> None:
        """Normal intents still produce standard domains."""
        result = parse_intent("Build a 3-email sequence for signups")
        assert result["domain"] == "email"
        assert "exploration_template" not in result


# ---------------------------------------------------------------------------
# Factory integration: full exploration pipeline config validation
# ---------------------------------------------------------------------------


class TestFactoryExplorationFullPipeline:
    def test_factory_exploration_produces_valid_config(self) -> None:
        """Factory with 'explore' intent generates valid pipeline config with stages and goals."""
        result = parse_intent("Explore website performance issues")
        assert result.get("domain") == "exploration"
        assert "exploration_template" in result
        template = result["exploration_template"]
        # Valid pipeline structure
        assert "stages" in template
        assert "pipeline" in template
        assert "goals" in template
        # Exactly 4 stages in exploration template
        assert len(template["stages"]) == 4
        # Must include an approval stage
        assert any(s.get("type") == "approval" for s in template["stages"])
        # Must include a reflection stage
        assert any(s.get("type") == "reflection" for s in template["stages"])
        # Goals must include advisory novelty goal
        goals = template["goals"]
        assert len(goals) >= 1
        assert goals[0]["name"] == "novelty"
        assert goals[0]["advisory"] is True

    def test_factory_exploration_pipeline_name_is_slugified(self) -> None:
        """Factory exploration pipeline name is a valid slug derived from intent."""
        result = parse_intent("Investigate memory leak in staging")
        template = result["exploration_template"]
        pipeline_name = template["pipeline"]["name"]
        assert pipeline_name.startswith("exploration-")
        # Name should not contain spaces or special characters
        assert " " not in pipeline_name
