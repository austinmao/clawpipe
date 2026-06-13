from __future__ import annotations

from pathlib import Path

import yaml


def test_failed_presentation_dependency_blocks_downstream_stage(tmp_path: Path) -> None:
    from clawpipe.models import StageConfig
    from clawpipe.runner import PipelineRunner

    runner = PipelineRunner(tmp_path)
    stage = StageConfig(
        name="campaign-approval",
        type="approval",
        depends_on=["validate-presentation-handoff"],
    )
    assert (
        runner._depends_satisfied(
            stage,
            {"validate-presentation-handoff": "failed"},
        )
        is False
    )


def _compile(template: str, tmp_path: Path, *, include_presentation: str):
    from clawpipe.factory import compile

    return compile(
        {"type": template, "constraints": {}},
        template=template,
        output_dir=tmp_path,
        variables={
            "campaign_slug": "demo",
            "topic": "Demo",
            "tenant_id": "10ff8ebe-e6c3-4b67-a428-a807d4a665e0",
            "tenant_slug": "ceremonia",
            "include_presentation": include_presentation,
        },
    )


def _stages(path: Path) -> dict[str, dict]:
    data = yaml.safe_load(path.read_text())
    return {stage["name"]: stage for stage in data["stages"]}


def test_include_presentation_false_prunes_presentation_dispatch(tmp_path: Path) -> None:
    stages = _stages(_compile("campaign-lifecycle", tmp_path, include_presentation="false"))
    assert "presentation-run" not in stages
    assert "validate-presentation-handoff" not in stages
    assert "validate-generated-provenance" in stages


def test_include_presentation_true_keeps_dispatch_and_handoff_validation(tmp_path: Path) -> None:
    stages = _stages(_compile("campaign-lifecycle", tmp_path, include_presentation="true"))
    assert stages["presentation-run"]["type"] == "agent_dispatch"
    assert stages["validate-presentation-handoff"]["type"] == "command"
    assert "presentation-run" in stages["validate-presentation-handoff"]["depends_on"]
    assert "validate-presentation-handoff" in stages["campaign-approval"]["depends_on"]


def test_campaign_webinar_has_no_publish_or_record_create_controls(tmp_path: Path) -> None:
    stages = _stages(_compile("campaign-webinar", tmp_path, include_presentation="false"))
    assert stages["campaign-approval"]["type"] == "approval"
    assert "publish" not in stages
    assert "record-create" not in stages
    assert stages["admin-workbench-ready"]["condition"] == "$campaign-approval.approved"


def test_campaign_lifecycle_has_generate_only_workbench_ready_terminal(tmp_path: Path) -> None:
    stages = _stages(_compile("campaign-lifecycle", tmp_path, include_presentation="true"))
    assert stages["admin-workbench-ready"]["condition"] == "$campaign-approval.approved"
    assert "send" not in stages
    assert "schedule" not in stages
    assert "queue" not in stages
    assert "publish" not in stages
    assert "record-create" not in stages
