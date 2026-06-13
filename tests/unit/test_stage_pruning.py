"""Tests for stage pruning in ClawPipe Factory."""
import pytest
import yaml
from pathlib import Path

FIXTURES = Path(__file__).parent.parent / "fixtures"


class TestStagePruning:
    """US5: Stage pruning from intent constraints."""

    def test_prune_seo_stages_when_seo_false(self, tmp_path):
        """T038: Stages with prune_when: intent.seo == false are removed when seo=false."""
        from clawpipe.factory import compile

        output = compile(
            {"type": "website", "target_url": "https://example.com", "constraints": {"seo": False}},
            output_dir=tmp_path,
        )
        with open(output) as f:
            data = yaml.safe_load(f)

        stage_names = [s["name"] for s in data["stages"]]
        assert "seo-optimize" not in stage_names

    def test_stages_present_when_constraint_true(self, tmp_path):
        """SEO stages remain when seo=true."""
        from clawpipe.factory import compile

        output = compile(
            {"type": "website", "target_url": "https://example.com", "constraints": {"seo": True}},
            output_dir=tmp_path,
        )
        with open(output) as f:
            data = yaml.safe_load(f)

        stage_names = [s["name"] for s in data["stages"]]
        assert "seo-optimize" in stage_names

    def test_prune_deploy_stages(self, tmp_path):
        """Stages with prune_when: intent.deploy == false are removed."""
        from clawpipe.factory import compile

        output = compile(
            {"type": "website", "target_url": "https://example.com", "constraints": {"deploy": False, "seo": True}},
            output_dir=tmp_path,
        )
        with open(output) as f:
            data = yaml.safe_load(f)

        stage_names = [s["name"] for s in data["stages"]]
        assert "deploy-preview" not in stage_names
        assert "final-qa" not in stage_names

    def test_no_pruning_with_empty_constraints(self, tmp_path):
        """Issue 2.2: Empty constraints should preserve all stages."""
        from clawpipe.factory import compile

        output = compile(
            {"type": "website", "target_url": "https://example.com", "constraints": {}},
            output_dir=tmp_path,
        )
        with open(output) as f:
            data = yaml.safe_load(f)

        # All 17 stages survive when no pruning constraints (spec-170: +preflight +design-system-load)
        assert len(data["stages"]) == 17

    def test_dangling_depends_on_cleaned(self, tmp_path):
        """T039: When a pruned stage is referenced in depends_on, the reference is removed."""
        from clawpipe.factory import compile

        output = compile(
            {"type": "website", "target_url": "https://example.com", "constraints": {"seo": False}},
            output_dir=tmp_path,
        )
        with open(output) as f:
            data = yaml.safe_load(f)

        # All depends_on references should point to existing stages
        stage_names = {s["name"] for s in data["stages"]}
        for stage in data["stages"]:
            for dep in stage.get("depends_on", []):
                assert dep in stage_names, (
                    f"Stage {stage['name']} has dangling dependency on pruned stage {dep}"
                )


class TestPruneConditionEdgeCases:
    """Edge cases for _evaluate_prune_expr expression parsing."""

    def test_unrecognized_expression_keeps_stage(self):
        """Malformed prune_when expression should warn and keep the stage."""
        import warnings
        from clawpipe.factory import _evaluate_prune_expr

        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            result = _evaluate_prune_expr("this is not a valid expression", {"seo": False})
            assert result is False  # stage kept
            assert any("Unrecognised prune_when" in str(x.message) for x in w)

    def test_prune_when_true(self):
        """prune_when: intent.debug == true should prune when debug=True."""
        from clawpipe.factory import _evaluate_prune_expr
        assert _evaluate_prune_expr("intent.debug == true", {"debug": True}) is True
        assert _evaluate_prune_expr("intent.debug == true", {"debug": False}) is False

    def test_prune_when_quoted_string(self):
        """prune_when: intent.env == 'production' should match string constraints."""
        from clawpipe.factory import _evaluate_prune_expr
        assert _evaluate_prune_expr('intent.env == "production"', {"env": "production"}) is True
        assert _evaluate_prune_expr('intent.env == "production"', {"env": "staging"}) is False

    def test_prune_with_missing_constraint_key(self):
        """Missing constraint key should not prune (safe default)."""
        from clawpipe.factory import _evaluate_prune_expr
        assert _evaluate_prune_expr("intent.missing_key == false", {}) is False

    def test_prune_string_actual_vs_bool_expected(self):
        """String 'false' actual should match bool False expected."""
        from clawpipe.factory import _evaluate_prune_expr
        assert _evaluate_prune_expr("intent.flag == false", {"flag": "false"}) is True
        assert _evaluate_prune_expr("intent.flag == true", {"flag": "true"}) is True

    def test_prune_or_compound_any_clause_prunes(self):
        """Compound `A or B` prunes when EITHER clause matches (codex-gate merge)."""
        from clawpipe.factory import _evaluate_prune_expr
        expr = "intent.seo == false or skip_seo == 'true'"
        # First clause matches (seo=False) → prune.
        assert _evaluate_prune_expr(expr, {"seo": False}) is True
        # Second clause matches (skip_seo='true'), bare key, no intent. prefix → prune.
        assert _evaluate_prune_expr(expr, {"seo": True, "skip_seo": "true"}) is True
        # Neither matches → keep.
        assert _evaluate_prune_expr(expr, {"seo": True, "skip_seo": "false"}) is False

    def test_prune_bare_key_without_intent_prefix(self):
        """A clause without the `intent.` prefix resolves against constraints."""
        from clawpipe.factory import _evaluate_prune_expr
        assert _evaluate_prune_expr("skip_seo == 'true'", {"skip_seo": "true"}) is True
        assert _evaluate_prune_expr("skip_seo == 'true'", {"skip_seo": "false"}) is False
