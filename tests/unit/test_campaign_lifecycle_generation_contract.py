from __future__ import annotations

from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
TEMPLATES = REPO_ROOT / "clawpipe" / "src" / "clawpipe" / "templates"

FINAL_STAGE_NAMES = {
    "landing-page",
    "thank-you-page",
    "replay-page",
    "registration-confirmation-email",
    "outbound-email-drafts",
    "nurture-email-drafts",
    "upsell-brief",
    "sms-draft",
    "campaign-copy",
    "render-assets",
}
DETERMINISTIC_RENDER_SCRIPTS = {
    "scripts/generate_campaign_artifacts.py",
    "generate_campaign_artifacts.py",
    "scripts/generate_campaign_intelligence_demo.py",
    "generate_campaign_intelligence_demo.py",
}


def _template_stages(template_name: str) -> dict[str, dict]:
    data = yaml.safe_load((TEMPLATES / template_name).read_text(encoding="utf-8"))
    stages: dict[str, dict] = {}
    for phase in data["phases"].values():
        for stage in phase.get("stages", []):
            stages[stage["name"]] = stage
    return stages


def test_campaign_lifecycle_final_artifacts_are_skill_dispatch_or_lobster() -> None:
    stages = _template_stages("campaign-lifecycle.yaml")

    for stage_name in FINAL_STAGE_NAMES & set(stages):
        assert stages[stage_name]["type"] in {"skill", "agent_dispatch"}

    lobster_stage = stages["lobster-artifact-manifest"]
    assert lobster_stage["type"] == "command"
    assert "write-generated-asset-manifest" in lobster_stage["command"]
    assert (REPO_ROOT / "workflows/campaign-intelligence-artifacts.lobster").exists()


def test_campaign_lifecycle_forbids_deterministic_final_artifact_scripts() -> None:
    stages = _template_stages("campaign-lifecycle.yaml")
    commands = "\n".join(str(stage.get("command", "")) for stage in stages.values())

    for script in DETERMINISTIC_RENDER_SCRIPTS:
        assert script not in commands


def test_campaign_webinar_compatibility_has_no_live_publish_controls() -> None:
    stages = _template_stages("campaign-webinar.yaml")

    assert "publish" not in stages
    assert "record-create" not in stages
    assert "send" not in stages
    assert "schedule" not in stages
    assert "queue" not in stages
    assert stages["admin-workbench-ready"]["condition"] == "$campaign-approval.approved"


def test_campaign_webinar_compatibility_uses_lobster_or_dispatch_for_assets() -> None:
    stages = _template_stages("campaign-webinar.yaml")

    assert stages["campaign-copy"]["type"] == "agent_dispatch"
    assert stages["render-assets"]["type"] == "agent_dispatch"
    assert "workflows/campaign-intelligence-artifacts.lobster" in stages["lobster-artifact-manifest"]["command"]
    commands = "\n".join(str(stage.get("command", "")) for stage in stages.values())
    for script in DETERMINISTIC_RENDER_SCRIPTS:
        assert script not in commands
