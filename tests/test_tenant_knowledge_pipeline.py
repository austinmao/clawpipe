from __future__ import annotations

from pathlib import Path

from clawpipe.config import load_config
import yaml


ROOT = Path(__file__).resolve().parents[2]
PIPELINE = ROOT / "pipelines" / "knowledge" / "tenant-knowledge-refresh.yaml"


def _stages() -> dict[str, dict]:
    payload = yaml.safe_load(PIPELINE.read_text())
    return {stage["name"]: stage for stage in payload["stages"]}


def test_approval_stage_exposes_required_options_and_partial_manifest_schema() -> None:
    approval = _stages()["approval"]
    options = {option["value"]: option for option in approval["approval_options"]}

    assert list(options) == ["approve", "approve_partial", "revise", "hold", "reject"]
    assert options["approve_partial"]["metadata_schema"]["$ref"] == "schemas/approval-selection-manifest.schema.json"
    assert approval["knowledge_approval"]["bundle_digest_path"] == "validate-final-proposals.output.bundle_digest"
    assert approval["knowledge_approval"]["role"] == "tenant-knowledge-approver"


def test_pipeline_has_explicit_approval_branches_for_all_options() -> None:
    stages = _stages()

    assert stages["apply-approved"]["condition"] == "$approval.approval.value == approve"
    assert stages["apply-partial"]["condition"] == "$approval.approval.value == approve_partial"
    assert stages["no-write-revise"]["condition"] == "$approval.approval.value == revise"
    assert stages["no-write-hold"]["condition"] == "$approval.approval.value == hold"
    assert stages["no-write-reject"]["condition"] == "$approval.approval.value == reject"


def test_no_write_branches_do_not_feed_sync_or_promote() -> None:
    stages = _stages()
    no_write = {"no-write-revise", "no-write-hold", "no-write-reject"}

    assert no_write.isdisjoint(set(stages["validate-staged"]["depends_on"]))
    assert no_write.isdisjoint(set(stages["sync-staged-to-gbrain"]["depends_on"]))
    assert no_write.isdisjoint(set(stages["promote-canonical"]["depends_on"]))


def test_promote_runs_only_after_validate_export_and_reindex() -> None:
    stages = _stages()

    assert stages["validate-staged"]["depends_on"] == ["apply-approved", "apply-partial"]
    assert stages["export-staged-schema"]["depends_on"] == ["validate-staged"]
    assert stages["sync-staged-to-gbrain"]["depends_on"] == ["export-staged-schema"]
    assert stages["promote-canonical"]["depends_on"] == ["sync-staged-to-gbrain"]


def test_pipeline_loads_with_clawpipe_schema() -> None:
    config = load_config(PIPELINE, pipeline_id="spec158-smoke")

    assert config.paths["artifacts"].endswith("spec158-smoke/artifacts")
    assert config.stages[5].name == "approval"


def test_executable_command_stages_include_required_clawrubrics_arguments() -> None:
    stages = _stages()

    assert "--tenant" in stages["resolve-tenant-authority"]["command"]
    assert "--batch" in stages["scan-and-quarantine"]["command"]
    assert "--authority" in stages["corpus-sync"]["command"]
    assert "--bundle" in stages["validate-final-proposals"]["command"]
    assert "--snapshot" in stages["sync-staged-to-gbrain"]["command"]
    assert "--snapshot" in stages["promote-canonical"]["command"]
    assert "${artifacts}/staged-snapshot/rubrics" in stages["validate-staged"]["command"]
