"""Tests for T014 — YAML loading, validation, cycle detection, and template sanitization.

TDD Red Phase: these tests import from clawpipe.config which does not yet exist.
All tests should FAIL with ImportError until config.py is implemented.
"""

import textwrap
from pathlib import Path

import pytest
import yaml

from clawpipe.config import load_config


# ---------------------------------------------------------------------------
# File-level errors
# ---------------------------------------------------------------------------


def test_load_config_missing_file(tmp_path):
    """load_config raises FileNotFoundError when the YAML file does not exist."""
    with pytest.raises(FileNotFoundError):
        load_config(tmp_path / "nonexistent.yaml")


def test_load_config_empty_file(tmp_path):
    """load_config raises ValueError when the YAML file is empty."""
    config_path = tmp_path / "empty.yaml"
    config_path.write_text("")
    with pytest.raises(ValueError, match="[Ee]mpty|[Ii]nvalid|[Mm]issing"):
        load_config(config_path)


def test_load_config_invalid_structure(tmp_path):
    """load_config raises ValueError when the YAML is missing the 'pipeline' key."""
    config_path = tmp_path / "bad.yaml"
    config_path.write_text(yaml.dump({"stages": [], "paths": {"base": "/tmp"}}))
    with pytest.raises(ValueError, match="pipeline"):
        load_config(config_path)


# ---------------------------------------------------------------------------
# Stage-level structural errors
# ---------------------------------------------------------------------------


def test_load_config_duplicate_stages(tmp_path):
    """load_config raises ValueError when two stages share the same name."""
    config = {
        "pipeline": {"name": "test", "version": "1.0"},
        "stages": [
            {"name": "build", "command": "echo 1"},
            {"name": "build", "command": "echo 2"},  # duplicate
        ],
        "paths": {"base": "/tmp/runs/${pipeline_id}"},
    }
    config_path = tmp_path / "duplicate.yaml"
    config_path.write_text(yaml.dump(config))
    with pytest.raises(ValueError, match="[Dd]uplicate"):
        load_config(config_path)


def test_load_config_cycle_detection(tmp_path, fixtures_dir):
    """load_config raises ValueError with 'cycle' in the message for cyclic depends_on."""
    cycle_yaml = fixtures_dir / "pipelines" / "invalid-cycle.yaml"
    with pytest.raises(ValueError, match="[Cc]ycle|[Cc]ircular"):
        load_config(cycle_yaml)


# ---------------------------------------------------------------------------
# Template resolution
# ---------------------------------------------------------------------------


def test_load_config_path_template_resolution(tmp_path):
    """${pipeline_id} in path values resolves correctly when pipeline_id is passed."""
    config = {
        "pipeline": {"name": "test", "version": "1.0"},
        "stages": [{"name": "s1", "command": "echo hi"}],
        "paths": {
            "base": "/tmp/runs/${pipeline_id}",
            "artifacts": "${base}/artifacts",
        },
    }
    config_path = tmp_path / "pipeline.yaml"
    config_path.write_text(yaml.dump(config))
    pipeline_config = load_config(config_path, pipeline_id="run-abc-123")
    # After resolution, ${pipeline_id} should be replaced with "run-abc-123"
    resolved_base = pipeline_config.paths["base"]
    assert "run-abc-123" in resolved_base
    assert "${pipeline_id}" not in resolved_base


def test_load_config_template_safe_chars(tmp_path):
    """Alphanumeric, hyphens, underscores, and dots are allowed in template values."""
    config = {
        "pipeline": {"name": "test", "version": "1.0"},
        "stages": [{"name": "s1", "command": "echo hello"}],
        "paths": {
            "base": "/tmp/runs/${pipeline_id}",
            "artifacts": "/safe/path/with-hyphens_and.dots/artifacts",
        },
    }
    config_path = tmp_path / "safe.yaml"
    config_path.write_text(yaml.dump(config))
    # Should not raise
    result = load_config(config_path, pipeline_id="safe-run-001")
    assert result is not None


# ---------------------------------------------------------------------------
# Template sanitization — shell metacharacter rejection
# ---------------------------------------------------------------------------


def _make_config_with_path(tmp_path: Path, bad_value: str) -> Path:
    """Helper: write a pipeline.yaml with a malicious value in paths.base."""
    config = {
        "pipeline": {"name": "test", "version": "1.0"},
        "stages": [{"name": "s1", "command": "echo hi"}],
        "paths": {
            "base": bad_value,
        },
    }
    config_path = tmp_path / "malicious.yaml"
    config_path.write_text(yaml.dump(config))
    return config_path


def test_load_config_template_reject_semicolon(tmp_path):
    """Template value containing ';' raises ValueError (shell injection prevention)."""
    config_path = _make_config_with_path(tmp_path, "/tmp/runs; rm -rf /")
    with pytest.raises(ValueError, match="[Ss]anitiz|[Ii]nvalid|[Ff]orbidden|[Mm]etachar"):
        load_config(config_path, pipeline_id="run-001")


def test_load_config_template_reject_pipe(tmp_path):
    """Template value containing '|' raises ValueError."""
    config_path = _make_config_with_path(tmp_path, "/tmp/runs | cat /etc/passwd")
    with pytest.raises(ValueError, match="[Ss]anitiz|[Ii]nvalid|[Ff]orbidden|[Mm]etachar"):
        load_config(config_path, pipeline_id="run-001")


def test_load_config_template_reject_ampersand(tmp_path):
    """Template value containing '&' raises ValueError."""
    config_path = _make_config_with_path(tmp_path, "/tmp/runs & evil-process")
    with pytest.raises(ValueError, match="[Ss]anitiz|[Ii]nvalid|[Ff]orbidden|[Mm]etachar"):
        load_config(config_path, pipeline_id="run-001")


def test_load_config_template_reject_dollar(tmp_path):
    """Template value with bare '$' (not a recognized ${...} ref) raises ValueError."""
    # $HOME is not a declared path variable — should be rejected
    config_path = _make_config_with_path(tmp_path, "$HOME/evil")
    with pytest.raises(ValueError, match="[Ss]anitiz|[Ii]nvalid|[Ff]orbidden|[Mm]etachar"):
        load_config(config_path, pipeline_id="run-001")


def test_load_config_template_reject_backtick(tmp_path):
    """Template value containing a backtick raises ValueError."""
    config_path = _make_config_with_path(tmp_path, "/tmp/`whoami`/runs")
    with pytest.raises(ValueError, match="[Ss]anitiz|[Ii]nvalid|[Ff]orbidden|[Mm]etachar"):
        load_config(config_path, pipeline_id="run-001")


# ---------------------------------------------------------------------------
# Happy path — fixture file
# ---------------------------------------------------------------------------


def test_load_config_valid_minimal(fixtures_dir):
    """minimal.yaml fixture loads successfully and returns a PipelineConfig."""
    from clawpipe.models import PipelineConfig

    config = load_config(fixtures_dir / "pipelines" / "minimal.yaml", pipeline_id="test-run-001")
    assert isinstance(config, PipelineConfig)
    assert config.pipeline["name"] == "minimal-pipeline"
    assert len(config.stages) == 2
    assert config.stages[0].name == "stage-one"
    assert config.stages[1].name == "stage-two"


def test_load_beautify_v2_pipeline():
    """The beautify v2.0 pipeline loads with tournament and image-generation stages."""
    repo_root = Path(__file__).resolve().parents[2]
    config_path = repo_root / "pipelines" / "beautify-v2.0.yaml"

    config = load_config(config_path, pipeline_id="beautify-v2-test")

    stage_names = {stage.name for stage in config.stages}
    assert "html-preprocess" in stage_names
    assert "image-generate" in stage_names
    assert "select-winner" in stage_names
    assert "generate-variant-2" in stage_names
    assert "generate-variant-3" in stage_names
    assert config.thoroughness is not None
    assert config.thoroughness.default.value == "auto"

    variant_2 = next(stage for stage in config.stages if stage.name == "generate-variant-2")
    variant_3 = next(stage for stage in config.stages if stage.name == "generate-variant-3")
    assert variant_2.env == {"VARIANT_SEED": "2"}
    assert variant_3.env == {"VARIANT_SEED": "3"}
    assert variant_2.output_format.value == "html"
    assert variant_3.output_format.value == "html"

    regen_stage = next(stage for stage in config.stages if stage.name == "regenerate-1")
    assert regen_stage.condition == "$taste-gate-1.output.composite_score < 0.65"

    assess_stage = next(stage for stage in config.stages if stage.name == "assess")
    assert assess_stage.depends_on == ["brand-extract", "html-preprocess"]

    imp_audit = next(stage for stage in config.stages if stage.name == "imp-audit")
    assert imp_audit.output_format.value == "html"
    assert imp_audit.inline_limit == 150000


# ---------------------------------------------------------------------------
# v0.2.0 — reflection stage parsing (T009/T010)
# ---------------------------------------------------------------------------


def test_load_reflection_stage_config(tmp_path):
    """Pipeline with type: reflection stage + reflection block parses correctly."""
    from clawpipe.models import ReflectionConfig, ReviewerIsolation, StageType

    config = {
        "pipeline": {"name": "reflection-test", "version": "1.0"},
        "stages": [
            {
                "name": "draft",
                "type": "reflection",
                "command": "echo draft",
                "reflection": {
                    "rubric_path": "rubrics/quality.yaml",
                    "max_iterations": 5,
                    "reviewer_isolation": "shared",
                    "critic_agent": "reviewer-bot",
                    "critic_model": "claude-sonnet-4-6",
                },
            },
        ],
        "paths": {"base": "/tmp/runs/${pipeline_id}"},
    }
    config_path = tmp_path / "pipeline.yaml"
    config_path.write_text(yaml.dump(config))

    result = load_config(config_path, pipeline_id="run-001")
    stage = result.stages[0]

    assert stage.type == StageType.REFLECTION
    assert isinstance(stage.reflection, ReflectionConfig)
    assert stage.reflection.rubric_path == "rubrics/quality.yaml"
    assert stage.reflection.max_iterations == 5
    assert stage.reflection.reviewer_isolation == ReviewerIsolation.SHARED
    assert stage.reflection.critic_agent == "reviewer-bot"
    assert stage.reflection.critic_model == "claude-sonnet-4-6"


def test_load_reflection_stage_missing_config(tmp_path):
    """type: reflection without a reflection block raises ValidationError."""
    from pydantic import ValidationError

    config = {
        "pipeline": {"name": "bad-reflection", "version": "1.0"},
        "stages": [
            {
                "name": "draft",
                "type": "reflection",
                "command": "echo draft",
                # No reflection block
            },
        ],
        "paths": {"base": "/tmp/runs/${pipeline_id}"},
    }
    config_path = tmp_path / "pipeline.yaml"
    config_path.write_text(yaml.dump(config))

    with pytest.raises(ValidationError, match="reflection"):
        load_config(config_path, pipeline_id="run-001")


# ---------------------------------------------------------------------------
# v0.2.0 — reasoning_mode parsing (T009/T010)
# ---------------------------------------------------------------------------


def test_load_reasoning_mode_config(tmp_path):
    """Stage with reasoning_mode: auto parses to ReasoningMode.AUTO."""
    from clawpipe.models import ReasoningMode

    config = {
        "pipeline": {"name": "reasoning-test", "version": "1.0"},
        "stages": [
            {
                "name": "analyze",
                "command": "echo analyze",
                "reasoning_mode": "auto",
            },
        ],
        "paths": {"base": "/tmp/runs/${pipeline_id}"},
    }
    config_path = tmp_path / "pipeline.yaml"
    config_path.write_text(yaml.dump(config))

    result = load_config(config_path, pipeline_id="run-001")
    assert result.stages[0].reasoning_mode == ReasoningMode.AUTO


# ---------------------------------------------------------------------------
# v0.2.0 — quality config parsing (T009/T010)
# ---------------------------------------------------------------------------


def test_load_quality_config(tmp_path):
    """Pipeline with quality block parses weights and thresholds correctly."""
    from clawpipe.models import QualityConfig

    config = {
        "pipeline": {"name": "quality-test", "version": "1.0"},
        "stages": [{"name": "s1", "command": "echo hi"}],
        "paths": {"base": "/tmp/runs/${pipeline_id}"},
        "quality": {
            "weights": {
                "confidence": 0.3,
                "cost": 0.1,
                "completeness": 0.3,
                "feedback": 0.2,
                "speed": 0.1,
            },
            "regression_threshold": 0.15,
            "baseline_window": 10,
        },
    }
    config_path = tmp_path / "pipeline.yaml"
    config_path.write_text(yaml.dump(config))

    result = load_config(config_path, pipeline_id="run-001")
    assert isinstance(result.quality, QualityConfig)
    assert result.quality.weights["confidence"] == 0.3
    assert result.quality.weights["cost"] == 0.1
    assert result.quality.regression_threshold == 0.15
    assert result.quality.baseline_window == 10


def test_load_quality_weights_invalid(tmp_path):
    """Quality weights that don't sum to 1.0 raise ValidationError."""
    from pydantic import ValidationError

    config = {
        "pipeline": {"name": "bad-quality", "version": "1.0"},
        "stages": [{"name": "s1", "command": "echo hi"}],
        "paths": {"base": "/tmp/runs/${pipeline_id}"},
        "quality": {
            "weights": {
                "confidence": 0.5,
                "cost": 0.5,
                "completeness": 0.5,  # sum = 1.5
                "feedback": 0.0,
                "speed": 0.0,
            },
        },
    }
    config_path = tmp_path / "pipeline.yaml"
    config_path.write_text(yaml.dump(config))

    with pytest.raises(ValidationError, match="weights must sum to 1.0"):
        load_config(config_path, pipeline_id="run-001")


# ---------------------------------------------------------------------------
# v0.2.0 — BEADS dependency/prime parsing (T009/T010)
# ---------------------------------------------------------------------------


def test_load_beads_config(tmp_path):
    """Stage with beads_dependency and beads_prime parses correctly."""
    config = {
        "pipeline": {"name": "beads-test", "version": "1.0"},
        "stages": [
            {
                "name": "research",
                "command": "echo research",
                "beads_dependency": "web-search",
                "beads_prime": True,
            },
            {
                "name": "synthesize",
                "command": "echo synthesize",
                "depends_on": ["research"],
                "beads_dependency": "research",
                "beads_prime": False,
            },
        ],
        "paths": {"base": "/tmp/runs/${pipeline_id}"},
    }
    config_path = tmp_path / "pipeline.yaml"
    config_path.write_text(yaml.dump(config))

    result = load_config(config_path, pipeline_id="run-001")

    assert result.stages[0].beads_dependency == "web-search"
    assert result.stages[0].beads_prime is True
    assert result.stages[1].beads_dependency == "research"
    assert result.stages[1].beads_prime is False


# ---------------------------------------------------------------------------
# v0.3.0 — multi-approval options parsing (T007/T008)
# ---------------------------------------------------------------------------


def test_load_multi_approval_options(fixtures_dir):
    """with-multi-approval.yaml fixture parses approval_options on StageConfig."""
    from clawpipe.models import ApprovalOption, StageType

    config = load_config(fixtures_dir / "pipelines" / "with-multi-approval.yaml", pipeline_id="run-001")
    assert config.pipeline["name"] == "test-multi-approval"

    # Find the review stage
    review_stage = next(s for s in config.stages if s.name == "review")
    assert review_stage.type == StageType.APPROVAL
    assert review_stage.approval_options is not None
    assert len(review_stage.approval_options) == 4

    # Verify first option
    opt = review_stage.approval_options[0]
    assert isinstance(opt, ApprovalOption)
    assert opt.value == "send_now"
    assert opt.label == "Send Now"
    assert opt.description == "Send immediately to all recipients"
    assert opt.is_default is False

    # Verify approval_timeout
    assert review_stage.approval_timeout == "4h"


# ---------------------------------------------------------------------------
# v0.3.0 — goals parsing (T007/T008)
# ---------------------------------------------------------------------------


def test_load_goals_config(fixtures_dir):
    """with-goals.yaml fixture parses PipelineConfig.goals."""
    from clawpipe.models import Goal, GoalEvaluationFrequency

    config = load_config(fixtures_dir / "pipelines" / "with-goals.yaml", pipeline_id="run-001")
    assert config.pipeline["name"] == "test-goals"
    assert config.goals is not None
    assert len(config.goals) == 3

    quality_goal = config.goals[0]
    assert isinstance(quality_goal, Goal)
    assert quality_goal.name == "quality-target"
    assert quality_goal.metric_ref == "quality_score.composite"
    assert quality_goal.target == ">= 0.8"
    assert quality_goal.alert_threshold == 0.7
    assert quality_goal.evaluation_frequency == GoalEvaluationFrequency.PER_RUN

    cost_goal = config.goals[1]
    assert cost_goal.name == "cost-budget"
    assert cost_goal.metric_ref == "opik.cost"
    assert cost_goal.target == "<= 5.0"
    assert cost_goal.alert_threshold == 4.0


# ---------------------------------------------------------------------------
# v0.3.0 — guardrails parsing (T007/T008)
# ---------------------------------------------------------------------------


def test_load_guardrails_config(fixtures_dir):
    """with-guardrails.yaml fixture parses PipelineConfig.guardrails."""
    from clawpipe.models import Guardrail, GuardrailOnFail, GuardrailScope, GuardrailSeverity

    config = load_config(fixtures_dir / "pipelines" / "with-guardrails.yaml", pipeline_id="run-001")
    assert config.pipeline["name"] == "test-guardrails"
    assert config.guardrails is not None
    assert len(config.guardrails) == 3

    # First guardrail: contact-limit
    g1 = config.guardrails[0]
    assert isinstance(g1, Guardrail)
    assert g1.name == "contact-limit"
    assert g1.check == "contact_count <= 10000"
    assert g1.on_fail == GuardrailOnFail.BLOCK
    assert g1.severity == GuardrailSeverity.CRITICAL
    assert g1.scope == GuardrailScope.PRE_RUN

    # Second guardrail: cost-budget with require_approval
    g2 = config.guardrails[1]
    assert g2.on_fail == GuardrailOnFail.REQUIRE_APPROVAL
    assert g2.severity == GuardrailSeverity.HIGH

    # Third guardrail: warn scope
    g3 = config.guardrails[2]
    assert g3.on_fail == GuardrailOnFail.WARN
    assert g3.scope == GuardrailScope.PRE_SEND


# ---------------------------------------------------------------------------
# v0.3.0 — webhook trigger parsing (T007/T008)
# ---------------------------------------------------------------------------


def test_load_webhook_trigger_config(fixtures_dir):
    """webhook-trigger.yaml fixture parses PipelineConfig.trigger."""
    from clawpipe.models import EventTrigger, TriggerType

    config = load_config(fixtures_dir / "pipelines" / "webhook-trigger.yaml", pipeline_id="run-001")
    assert config.pipeline["name"] == "test-webhook-trigger"
    assert config.trigger is not None

    trigger = config.trigger
    assert isinstance(trigger, EventTrigger)
    assert trigger.type == TriggerType.WEBHOOK
    assert trigger.queue_depth == 20
    assert trigger.dedup_window_ms == 10000
    assert trigger.enabled is True
    assert trigger.config["endpoint"] == "/api/pipeline/trigger"
    assert trigger.config["secret_env"] == "PIPELINE_WEBHOOK_SECRET"


# ---------------------------------------------------------------------------
# v0.3.0 — regression: v0.2.0 fixtures still parse (T007/T008)
# ---------------------------------------------------------------------------


def test_v020_fixtures_still_parse(fixtures_dir):
    """v0.2.0 fixture files (with-dag, with-reflection) still parse correctly."""
    from clawpipe.models import PipelineConfig

    # DAG fixture
    dag_config = load_config(fixtures_dir / "pipelines" / "with-dag.yaml", pipeline_id="run-001")
    assert isinstance(dag_config, PipelineConfig)
    assert dag_config.pipeline["name"] == "test-dag-pipeline"
    assert len(dag_config.stages) == 5

    # Reflection fixture
    ref_config = load_config(fixtures_dir / "pipelines" / "with-reflection.yaml", pipeline_id="run-001")
    assert isinstance(ref_config, PipelineConfig)
    assert ref_config.pipeline["name"] == "test-reflection-pipeline"
    assert ref_config.stages[0].reflection is not None


def test_v010_minimal_fixture_still_parses(fixtures_dir):
    """v0.1.0 minimal fixture still loads without error (backward compat)."""
    from clawpipe.models import PipelineConfig

    config = load_config(fixtures_dir / "pipelines" / "minimal.yaml", pipeline_id="run-001")
    assert isinstance(config, PipelineConfig)
    assert len(config.stages) == 2
