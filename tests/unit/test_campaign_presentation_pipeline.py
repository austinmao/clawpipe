"""Unit tests for campaign + presentation ClawPipe templates."""

from __future__ import annotations

import yaml


def _compile(template: str, tmp_path, *, variables=None, constraints=None):
    from clawpipe.factory import compile

    default_variables = {
        "campaign_slug": "safety-webinar",
        "presentation_slug": "safety-webinar",
        "topic": "Nervous System Safety",
        "tenant_id": "10ff8ebe-e6c3-4b67-a428-a807d4a665e0",
        "tenant_slug": "ceremonia",
        "include_presentation": "false",
    }
    default_variables.update(variables or {})

    return compile(
        {"type": template, "constraints": constraints or {}},
        template=template,
        output_dir=tmp_path,
        variables=default_variables,
    )


def _load_yaml(path):
    with open(path) as f:
        return yaml.safe_load(f)


def _stages(data):
    return {stage["name"]: stage for stage in data["stages"]}


class TestPresentationTemplate:
    def test_presentation_template_compiles(self, tmp_path):
        output = _compile(
            "presentation-orchestrator",
            tmp_path,
            variables={
                "presentation_slug": "safety-webinar",
                "topic": "Nervous System Safety",
            },
        )

        data = _load_yaml(output)
        stage_names = [stage["name"] for stage in data["stages"]]

        assert "discovery-brief" in stage_names
        assert "outline-approval" in stage_names
        assert "handoff-manifest" in stage_names
        assert "preview-publish" not in stage_names
        assert "preview-artifact" in stage_names

    def test_presentation_has_approval_and_no_registration(self, tmp_path):
        output = _compile("presentation-orchestrator", tmp_path)
        stages = _stages(_load_yaml(output))

        assert stages["outline-approval"]["type"] == "approval"
        assert "campaign-registration" not in stages
        assert "record-create" not in stages

    def test_handoff_manifest_is_deterministic(self, tmp_path):
        output = _compile("presentation-orchestrator", tmp_path)
        stages = _stages(_load_yaml(output))

        assert stages["handoff-manifest"]["type"] == "command"
        assert "preview-artifact" in stages["handoff-manifest"].get("depends_on", [])


class TestCampaignWebinarTemplate:
    def test_campaign_lifecycle_template_compiles_with_intelligence_stages(self, tmp_path):
        output = _compile(
            "campaign-lifecycle",
            tmp_path,
            variables={
                "campaign_slug": "source-grounded-campaign",
                "topic": "Source Grounded Campaign",
            },
        )
        stages = _stages(_load_yaml(output))

        assert "campaign-contracts" in stages
        assert "validate-campaign-contracts" in stages
        assert "campaign-photo-selection" in stages
        assert "landing-page" in stages
        assert "lobster-artifact-manifest" in stages
        assert "validate-generated-provenance" in stages
        assert "admin-workbench-ready" in stages

    def test_campaign_webinar_template_compiles(self, tmp_path):
        output = _compile(
            "campaign-webinar",
            tmp_path,
            variables={
                "campaign_slug": "safety-webinar",
                "topic": "Nervous System Safety",
                "tenant_id": "10ff8ebe-e6c3-4b67-a428-a807d4a665e0",
            },
        )

        data = _load_yaml(output)
        stage_names = [stage["name"] for stage in data["stages"]]

        assert "normalize-intake" in stage_names
        assert "campaign-dossier" in stage_names
        assert "campaign-sequence-plan" in stage_names
        assert "campaign-artifact-graph" in stage_names
        assert "artifact-briefs" in stage_names
        assert "campaign-approval" in stage_names
        assert "admin-workbench-ready" in stage_names
        assert "record-create" not in stage_names
        assert "presentation-run" not in stage_names

    def test_false_include_presentation_prunes_presentation_branch(self, tmp_path):
        output = _compile(
            "campaign-webinar",
            tmp_path,
            constraints={"include_presentation": False},
        )
        stage_names = [stage["name"] for stage in _load_yaml(output)["stages"]]

        assert "presentation-run" not in stage_names
        assert "validate-presentation-handoff" not in stage_names

    def test_true_include_presentation_keeps_presentation_branch(self, tmp_path):
        output = _compile(
            "campaign-webinar",
            tmp_path,
            constraints={"include_presentation": True},
        )
        stages = _stages(_load_yaml(output))

        assert "presentation-run" in stages
        assert "validate-presentation-handoff" in stages
        assert "condition" not in stages["presentation-run"]
        assert "condition" not in stages["validate-presentation-handoff"]

    def test_true_include_presentation_variable_keeps_presentation_branch(self, tmp_path):
        output = _compile(
            "campaign-webinar",
            tmp_path,
            variables={"include_presentation": "true"},
        )
        stage_names = [stage["name"] for stage in _load_yaml(output)["stages"]]

        assert "presentation-run" in stage_names
        assert "validate-presentation-handoff" in stage_names

    def test_webinar_compatibility_stops_at_generate_only_workbench(self, tmp_path):
        output = _compile("campaign-webinar", tmp_path)
        stages = _stages(_load_yaml(output))

        assert stages["campaign-approval"]["type"] == "approval"
        assert stages["admin-workbench-ready"].get("condition") == "$campaign-approval.approved"
        assert "publish" not in stages
        assert "record-create" not in stages

    def test_presentation_handoff_is_validated_before_campaign_approval(self, tmp_path):
        output = _compile(
            "campaign-webinar",
            tmp_path,
            constraints={"include_presentation": True},
        )
        stages = _stages(_load_yaml(output))

        assert "validate-presentation-handoff" in stages["campaign-approval"].get("depends_on", [])
        assert stages["validate-presentation-handoff"]["type"] == "command"
