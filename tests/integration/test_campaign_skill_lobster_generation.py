from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import patch

import yaml

from clawpipe.runner import PipelineRunner
from clawpipe.stage import StageResult


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
LIFECYCLE_TEMPLATE = REPO_ROOT / "clawpipe/src/clawpipe/templates/campaign-lifecycle.yaml"
LOBSTER_BRIDGE = REPO_ROOT / "workflows/campaign-intelligence-artifacts.lobster"


def _write_pipeline(tmp_path: Path, stages: list[dict]) -> Path:
    config = {
        "pipeline": {"name": "campaign-generation-test", "version": "1.0.0"},
        "defaults": {"timeout": 10, "max_retries": 0, "backoff": "none"},
        "paths": {
            "base": str(tmp_path / "runs" / "${pipeline_id}"),
            "artifacts": "${base}/artifacts",
        },
        "stages": stages,
    }
    config_path = tmp_path / "pipeline.yaml"
    config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
    return config_path


def test_skill_generation_stage_builds_openclaw_execution_envelope(tmp_path: Path) -> None:
    config_path = _write_pipeline(
        tmp_path,
        [
            {
                "name": "landing-page",
                "type": "skill",
                "skill": "ceremonia-page-copywriter",
                "agent": "marketing/ceremonia-page-copywriter",
                "output_format": "tsx",
                "prompt": (
                    "Author from $CLAWPIPE_ARTIFACTS/campaign-intelligence/"
                    "artifact-briefs/landing.yaml with side_effect_mode=generate_only"
                ),
            }
        ],
    )
    captured: dict[str, str] = {}

    def mock_execute(name: str, command: str, **_: object) -> StageResult:
        captured["command"] = command
        return StageResult(
            name=name,
            exit_code=0,
            stdout=json.dumps({"result": {"payloads": [{"text": "export default function Page() { return null }"}]}}),
            stderr="",
            duration_s=0.01,
        )

    with patch("clawpipe.runner.execute_stage", side_effect=mock_execute):
        PipelineRunner(str(config_path)).run(pipeline_id="campaign-skill", args={})

    assert "/ceremonia-page-copywriter" in captured["command"]
    assert "openclaw agent" in captured["command"]
    assert "artifact-briefs/landing.yaml" in captured["command"]
    assert "side_effect_mode=generate_only" in captured["command"]


def test_agent_dispatch_stage_carries_generation_provenance() -> None:
    data = yaml.safe_load(LIFECYCLE_TEMPLATE.read_text(encoding="utf-8"))
    dispatch_stages = [
        stage
        for phase in data["phases"].values()
        for stage in phase["stages"]
        if stage.get("type") == "agent_dispatch"
    ]
    names = {stage["name"] for stage in dispatch_stages}
    assert {"upsell-brief", "presentation-run"} <= names
    for stage in dispatch_stages:
        command = str(stage.get("command", ""))
        assert "side_effect_mode=generate_only" in command
        if stage["name"] == "presentation-run":
            assert "no campaign registration authority" in command
        if stage["name"] == "upsell-brief":
            assert "generator_type=agent_dispatch" in command


def test_lobster_bridge_declares_all_campaign_artifact_steps() -> None:
    data = yaml.safe_load(LOBSTER_BRIDGE.read_text(encoding="utf-8"))
    step_ids = {step["id"] for step in data["steps"]}
    assert {
        "landing-page",
        "thank-you-page",
        "replay-page",
        "transactional-email",
        "outbound-email-drafts",
        "nurture-email-drafts",
        "upsell-brief",
        "sms-draft",
        "generated-asset-provenance",
    } <= step_ids
    bridge_text = LOBSTER_BRIDGE.read_text(encoding="utf-8")
    assert "side_effect_mode=generate_only" in bridge_text
    assert "sendable=false" in bridge_text
    assert "schedulable=false" in bridge_text


def test_generated_asset_metadata_accepts_only_llm_generator_types() -> None:
    from campaign_intelligence_contracts import validate_generated_assets

    validate_generated_assets(
        [
            {
                "node_id": "landing",
                "artifact_type": "landing_page",
                "path": "artifacts/landing/page.tsx",
                "status": "generated",
                "generator_type": "openclaw_skill",
                "generator_name": "ceremonia-page-copywriter",
                "generator_run_id": "run-162",
                "clawpipe_stage_name": "landing-page",
                "brief_path": "artifact-briefs/landing.yaml",
                "claim_ids": ["claim-ceremonia-001"],
                "source_refs": ["tenants/ceremonia/DESIGN.md"],
                "design_refs": ["lumina-tenant-ceremonia/site/DESIGN.md"],
                "selected_image_refs": [
                    {
                        "id": "ceremonia-retreat-table-001",
                        "source": "tenant_approved",
                        "source_skill": "homepage-photo-selector",
                        "alt": "A grounded retreat table setting.",
                        "license": "tenant-owned",
                    }
                ],
                "output_path": "artifacts/landing/page.tsx",
                "render_kind": "tsx_page",
                "side_effect_mode": "generate_only",
            }
        ]
    )
