"""Tests for design-token-pipeline.yaml template structure and stage contracts.

Validates:
- Template loads without error (yaml.safe_load)
- All 7 stages present with correct names
- Stage depends_on DAG matches pipeline-stages.md contract
- output_contract.required_keys match pipeline-stages.md for each stage
- expand-tokens rubric weights sum to 1.0, pass_score == 80
- expand-tokens cognition profile=extended, reasoning_effort=high
- brand-interview output_contract has required parity keys
- No tenant-specific content in platform template
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
TEMPLATE_PATH = REPO_ROOT / "clawpipe/src/clawpipe/templates/design-token-pipeline.yaml"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _load_template() -> dict:
    with TEMPLATE_PATH.open() as fh:
        return yaml.safe_load(fh) or {}


def _flatten_stages(raw: dict) -> list[dict]:
    """Flatten phases.<name>.stages into a single ordered list."""
    stages = []
    for _phase_name, phase_data in raw.get("phases", {}).items():
        stages.extend(phase_data.get("stages", []))
    return stages


def _stage_by_name(stages: list[dict], name: str) -> dict:
    for s in stages:
        if s.get("name") == name:
            return s
    raise KeyError(f"Stage '{name}' not found in template")


# ---------------------------------------------------------------------------
# Template load
# ---------------------------------------------------------------------------


class TestTemplateLoad:
    def test_template_file_exists(self):
        assert TEMPLATE_PATH.exists(), f"Template not found: {TEMPLATE_PATH}"

    def test_template_parses_as_yaml(self):
        raw = _load_template()
        assert isinstance(raw, dict), "Template must parse as a YAML mapping"

    def test_top_level_pipeline_key(self):
        raw = _load_template()
        assert "pipeline" in raw
        assert "name" in raw["pipeline"]
        assert "description" in raw["pipeline"]

    def test_top_level_variables(self):
        raw = _load_template()
        variables = raw.get("variables", {})
        assert "tenant_id" in variables
        assert "target_url" in variables
        assert "namespace" in variables

    def test_top_level_cognition(self):
        raw = _load_template()
        assert "cognition" in raw
        cog = raw["cognition"]
        assert "profile" in cog
        assert "reasoning_effort" in cog

    def test_phases_key_present(self):
        raw = _load_template()
        assert "phases" in raw
        assert isinstance(raw["phases"], dict)
        assert len(raw["phases"]) > 0

    def test_interview_template_key(self):
        raw = _load_template()
        assert raw.get("interview_template") == "brand"


# ---------------------------------------------------------------------------
# Stage count and names (pipeline-stages.md §Stage table)
# ---------------------------------------------------------------------------


EXPECTED_STAGES = [
    "brand-interview",
    "extract-tokens",
    "format-dtcg",
    "plan-expand",
    "expand-tokens",
    "merge-expand",
    "design-md",
]


class TestStageCoverage:
    def test_seven_stages_total(self):
        raw = _load_template()
        stages = _flatten_stages(raw)
        assert len(stages) == 7, (
            f"Expected 7 stages, got {len(stages)}: {[s.get('name') for s in stages]}"
        )

    def test_all_stage_names_present(self):
        raw = _load_template()
        stages = _flatten_stages(raw)
        names = [s.get("name") for s in stages]
        for expected in EXPECTED_STAGES:
            assert expected in names, f"Stage '{expected}' missing from template"

    def test_stage_order(self):
        raw = _load_template()
        stages = _flatten_stages(raw)
        names = [s.get("name") for s in stages]
        assert names == EXPECTED_STAGES, f"Stage order mismatch: {names}"


# ---------------------------------------------------------------------------
# Stage types (pipeline-stages.md §type column)
# ---------------------------------------------------------------------------


class TestStageTypes:
    def test_brand_interview_type_is_interview(self):
        raw = _load_template()
        stages = _flatten_stages(raw)
        stage = _stage_by_name(stages, "brand-interview")
        assert stage.get("type") == "interview"

    def test_extract_tokens_type_is_command(self):
        raw = _load_template()
        stages = _flatten_stages(raw)
        stage = _stage_by_name(stages, "extract-tokens")
        assert stage.get("type") == "command"

    def test_format_dtcg_type_is_command(self):
        raw = _load_template()
        stages = _flatten_stages(raw)
        stage = _stage_by_name(stages, "format-dtcg")
        assert stage.get("type") == "command"

    def test_plan_expand_type_is_command(self):
        raw = _load_template()
        stages = _flatten_stages(raw)
        stage = _stage_by_name(stages, "plan-expand")
        assert stage.get("type") == "command"

    def test_expand_tokens_type_is_agent_dispatch(self):
        raw = _load_template()
        stages = _flatten_stages(raw)
        stage = _stage_by_name(stages, "expand-tokens")
        assert stage.get("type") == "agent_dispatch"

    def test_merge_expand_type_is_command(self):
        raw = _load_template()
        stages = _flatten_stages(raw)
        stage = _stage_by_name(stages, "merge-expand")
        assert stage.get("type") == "command"

    def test_design_md_type_is_command(self):
        raw = _load_template()
        stages = _flatten_stages(raw)
        stage = _stage_by_name(stages, "design-md")
        assert stage.get("type") == "command"


# ---------------------------------------------------------------------------
# Stage depends_on DAG (pipeline-stages.md §depends_on column)
# ---------------------------------------------------------------------------


class TestStageDependencies:
    def test_brand_interview_has_no_deps(self):
        raw = _load_template()
        stages = _flatten_stages(raw)
        stage = _stage_by_name(stages, "brand-interview")
        deps = stage.get("depends_on") or []
        assert deps == []

    def test_extract_tokens_has_no_deps(self):
        raw = _load_template()
        stages = _flatten_stages(raw)
        stage = _stage_by_name(stages, "extract-tokens")
        deps = stage.get("depends_on") or []
        assert deps == []

    def test_format_dtcg_depends_on_extract_tokens(self):
        raw = _load_template()
        stages = _flatten_stages(raw)
        stage = _stage_by_name(stages, "format-dtcg")
        deps = stage.get("depends_on", [])
        assert "extract-tokens" in deps

    def test_plan_expand_depends_on_brand_interview_and_format_dtcg(self):
        raw = _load_template()
        stages = _flatten_stages(raw)
        stage = _stage_by_name(stages, "plan-expand")
        deps = stage.get("depends_on", [])
        assert "brand-interview" in deps
        assert "format-dtcg" in deps

    def test_expand_tokens_depends_on_plan_expand(self):
        raw = _load_template()
        stages = _flatten_stages(raw)
        stage = _stage_by_name(stages, "expand-tokens")
        deps = stage.get("depends_on", [])
        assert "plan-expand" in deps

    def test_merge_expand_depends_on_expand_tokens(self):
        raw = _load_template()
        stages = _flatten_stages(raw)
        stage = _stage_by_name(stages, "merge-expand")
        deps = stage.get("depends_on", [])
        assert "expand-tokens" in deps

    def test_design_md_depends_on_merge_expand(self):
        raw = _load_template()
        stages = _flatten_stages(raw)
        stage = _stage_by_name(stages, "design-md")
        deps = stage.get("depends_on", [])
        assert "merge-expand" in deps


# ---------------------------------------------------------------------------
# Output contracts — required_keys (pipeline-stages.md §output_contract)
# ---------------------------------------------------------------------------


class TestOutputContracts:
    def test_brand_interview_output_required_keys(self):
        raw = _load_template()
        stages = _flatten_stages(raw)
        stage = _stage_by_name(stages, "brand-interview")
        oc = stage.get("output_contract", {})
        required = oc.get("required_keys", [])
        assert "design_read" in required
        assert "voice_profile" in required
        assert "facets" in required

    def test_extract_tokens_output_required_keys(self):
        raw = _load_template()
        stages = _flatten_stages(raw)
        stage = _stage_by_name(stages, "extract-tokens")
        oc = stage.get("output_contract", {})
        required = oc.get("required_keys", [])
        assert "design_tokens_path" in required

    def test_format_dtcg_output_required_keys(self):
        raw = _load_template()
        stages = _flatten_stages(raw)
        stage = _stage_by_name(stages, "format-dtcg")
        oc = stage.get("output_contract", {})
        required = oc.get("required_keys", [])
        assert "extracted_dtcg_path" in required
        assert "categories_present" in required
        assert "categories_missing" in required

    def test_expand_tokens_output_required_keys(self):
        raw = _load_template()
        stages = _flatten_stages(raw)
        stage = _stage_by_name(stages, "expand-tokens")
        oc = stage.get("output_contract", {})
        required = oc.get("required_keys", [])
        assert "proposals_path" in required

    def test_plan_expand_output_required_keys(self):
        raw = _load_template()
        stages = _flatten_stages(raw)
        stage = _stage_by_name(stages, "plan-expand")
        oc = stage.get("output_contract", {})
        required = oc.get("required_keys", [])
        assert "plan_bundle_path" in required

    def test_merge_expand_output_required_keys(self):
        raw = _load_template()
        stages = _flatten_stages(raw)
        stage = _stage_by_name(stages, "merge-expand")
        oc = stage.get("output_contract", {})
        required = oc.get("required_keys", [])
        assert "expanded_dtcg_path" in required
        assert "parity_report_path" in required

    def test_design_md_output_required_keys(self):
        raw = _load_template()
        stages = _flatten_stages(raw)
        stage = _stage_by_name(stages, "design-md")
        oc = stage.get("output_contract", {})
        required = oc.get("required_keys", [])
        assert "design_md_path" in required


# ---------------------------------------------------------------------------
# expand-tokens rubric (pipeline-stages.md §expand-tokens rubric)
# ---------------------------------------------------------------------------


class TestExpandTokensRubric:
    def _oc(self) -> dict:
        raw = _load_template()
        stages = _flatten_stages(raw)
        stage = _stage_by_name(stages, "expand-tokens")
        return stage.get("output_contract", {})

    def test_rubric_has_three_dimensions(self):
        rubric = self._oc().get("rubric", {})
        assert len(rubric) == 3, f"Expected 3 rubric dimensions, got {len(rubric)}"

    def test_rubric_completeness_weight(self):
        rubric = self._oc().get("rubric", {})
        assert "completeness" in rubric
        assert rubric["completeness"]["weight"] == pytest.approx(0.4)

    def test_rubric_provenance_coverage_weight(self):
        rubric = self._oc().get("rubric", {})
        assert "provenance_coverage" in rubric
        assert rubric["provenance_coverage"]["weight"] == pytest.approx(0.3)

    def test_rubric_no_override_weight(self):
        rubric = self._oc().get("rubric", {})
        assert "no_override" in rubric
        assert rubric["no_override"]["weight"] == pytest.approx(0.3)

    def test_rubric_weights_sum_to_one(self):
        rubric = self._oc().get("rubric", {})
        total = sum(d["weight"] for d in rubric.values())
        assert total == pytest.approx(1.0), f"Rubric weights sum to {total}, expected 1.0"

    def test_pass_score_is_80(self):
        oc = self._oc()
        assert oc.get("pass_score") == 80


# ---------------------------------------------------------------------------
# expand-tokens cognition (extended / high per pipeline-stages.md)
# ---------------------------------------------------------------------------


class TestExpandTokensCognition:
    def _phase_cognition(self) -> dict:
        raw = _load_template()
        for _phase_name, phase_data in raw.get("phases", {}).items():
            stage_names = [s.get("name") for s in phase_data.get("stages", [])]
            if "expand-tokens" in stage_names:
                return phase_data.get("cognition", {})
        return {}

    def _stage_cognition(self) -> dict | None:
        raw = _load_template()
        stages = _flatten_stages(raw)
        stage = _stage_by_name(stages, "expand-tokens")
        return stage.get("cognition")

    def test_expand_tokens_cognition_profile_is_extended(self):
        cog = self._stage_cognition() or self._phase_cognition()
        assert cog.get("profile") == "extended", f"Expected extended, got {cog.get('profile')}"

    def test_expand_tokens_cognition_reasoning_effort_is_high(self):
        cog = self._stage_cognition() or self._phase_cognition()
        assert cog.get("reasoning_effort") == "high", f"Expected high, got {cog.get('reasoning_effort')}"


# ---------------------------------------------------------------------------
# Security / injection constraints (FR-014 present in command)
# ---------------------------------------------------------------------------


class TestSecurityConstraints:
    def test_expand_tokens_command_contains_fr014_data_only(self):
        raw = _load_template()
        stages = _flatten_stages(raw)
        stage = _stage_by_name(stages, "expand-tokens")
        command = stage.get("command", "")
        assert "FR-014" in command or "DATA only" in command or "data only" in command, \
            "expand-tokens command must reference FR-014 / data-only constraint"

    def test_expand_tokens_command_contains_fr007_no_override(self):
        raw = _load_template()
        stages = _flatten_stages(raw)
        stage = _stage_by_name(stages, "expand-tokens")
        command = stage.get("command", "")
        assert "FR-007" in command or "extracted" in command.lower(), \
            "expand-tokens command must reference FR-007 / extracted-wins constraint"

    def test_expand_tokens_command_contains_sc008_unresolved(self):
        raw = _load_template()
        stages = _flatten_stages(raw)
        stage = _stage_by_name(stages, "expand-tokens")
        command = stage.get("command", "")
        assert "unresolved" in command.lower(), \
            "expand-tokens command must instruct model to mark no-evidence required categories unresolved"


# ---------------------------------------------------------------------------
# No tenant-specific content (platform boundary)
# ---------------------------------------------------------------------------


class TestPlatformBoundary:
    def test_no_tenant_slug_in_template(self):
        raw_text = TEMPLATE_PATH.read_text()
        for slug in ("ceremonia", "austinmao", "ericedmeades"):
            assert slug not in raw_text, f"Tenant slug '{slug}' found in platform template"

    def test_no_hardcoded_urls_in_template(self):
        raw_text = TEMPLATE_PATH.read_text()
        assert "holalumina.com" not in raw_text
        assert "ceremoniacircle.org" not in raw_text


# ---------------------------------------------------------------------------
# Golden-fixture: adapt-designlang.mjs --comprehensive CLI output contract
# Verifies comprehensive-summary.json shape matches output_contract.required_keys
# for the format-dtcg stage (TEST-GAP).
# ---------------------------------------------------------------------------


import json
import os
import subprocess
import tempfile
from pathlib import Path

ADAPT_SCRIPT = (
    REPO_ROOT
    / "skills/product/design/website-design-extractor/scripts/adapt-designlang.mjs"
)

FIXTURE_DTCG = {
    "$metadata": {"source": "https://fixture.test/", "generatedAt": "2026-06-09T00:00:00.000Z"},
    "primitive": {
        "color": {
            "brand": {"primary": {"$value": "#d9601a", "$type": "color"}},
            "background": {"bg0": {"$value": "#2c1f14", "$type": "color"}},
            "text": {"text1": {"$value": "#f2ead8", "$type": "color"}},
        },
        "fontFamily": {
            "heading": {"$value": "Cormorant Garamond", "$type": "fontFamily"},
            "body": {"$value": "Instrument Sans", "$type": "fontFamily"},
        },
        "radius": {"sm": {"$value": "8px", "$type": "dimension"}},
    },
    "semantic": {
        "color": {
            "surface": {
                "default": {"$value": "{primitive.color.background.bg0}", "$type": "color"}
            }
        }
    },
}


@pytest.mark.skipif(
    not ADAPT_SCRIPT.exists(), reason="adapt-designlang.mjs not found"
)
class TestAdaptDesignlangComprehensiveCLI:
    """Golden-fixture test: comprehensive-summary.json output_contract shape."""

    def test_comprehensive_summary_required_keys(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tokens_path = Path(tmpdir) / "design-tokens.json"
            tokens_path.write_text(json.dumps(FIXTURE_DTCG))
            out_dir = Path(tmpdir) / "out"

            result = subprocess.run(
                [
                    "node",
                    str(ADAPT_SCRIPT),
                    "--tokens", str(tokens_path),
                    "--out", str(out_dir),
                    "--namespace", "site",
                    "--comprehensive",
                ],
                capture_output=True,
                text=True,
            )
            assert result.returncode == 0, (
                f"adapt-designlang.mjs exited {result.returncode}\n"
                f"stderr: {result.stderr}"
            )

            summary_path = out_dir / "comprehensive-summary.json"
            assert summary_path.exists(), "comprehensive-summary.json not written"

            summary = json.loads(summary_path.read_text())
            assert "extracted_dtcg_path" in summary, "missing extracted_dtcg_path"
            assert "categories_present" in summary, "missing categories_present"
            assert "categories_missing" in summary, "missing categories_missing"
            assert isinstance(summary["categories_present"], list)
            assert isinstance(summary["categories_missing"], list)
            # color + fontFamily must be present in fixture
            assert "color" in summary["categories_present"]
            assert "fontFamily" in summary["categories_present"]

    def test_comprehensive_dtcg_json_written_atomically(self):
        """dtcg.json must exist and be valid JSON after a successful run (H-5)."""
        with tempfile.TemporaryDirectory() as tmpdir:
            tokens_path = Path(tmpdir) / "design-tokens.json"
            tokens_path.write_text(json.dumps(FIXTURE_DTCG))
            out_dir = Path(tmpdir) / "out"

            subprocess.run(
                [
                    "node", str(ADAPT_SCRIPT),
                    "--tokens", str(tokens_path),
                    "--out", str(out_dir),
                    "--comprehensive",
                ],
                capture_output=True,
                check=True,
            )
            dtcg_path = out_dir / "dtcg.json"
            assert dtcg_path.exists(), "dtcg.json not written"
            dtcg = json.loads(dtcg_path.read_text())
            assert "$metadata" in dtcg, "dtcg.json missing $metadata"
            # Verify no stray .tmp files left behind
            tmp_files = list(out_dir.glob("*.tmp"))
            assert tmp_files == [], f"stale .tmp files: {tmp_files}"

    def test_run_artifacts_comment_documents_uniqueness_requirement(self):
        """YAML template run_artifacts comment must mention run_id (H-2 doc gate)."""
        raw = TEMPLATE_PATH.read_text()
        assert "run_id" in raw or "unique" in raw, (
            "run_artifacts variable comment must document uniqueness/run_id requirement (H-2)"
        )
