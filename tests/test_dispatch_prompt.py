"""Dispatch-stage prompt forwarding (spec-176 review D2 fix).

The website-single-page template used to carry its creative instructions
(motion components, bold/conversion guardrails, design_intensity branches)
in a stage ``notes:`` field that does not exist on StageConfig — pydantic
silently discarded it, so the text never reached any agent. The fix moves
the text into the REAL ``prompt:`` field and makes ``_build_dispatch_data``
forward it as TASK INSTRUCTIONS with raw ``${var}`` resolution (no shlex
quoting — it's prose for an agent, not a shell command).

These tests exercise the runtime path itself, not a local re-implementation
of the substitution (codex/red-team finding: structural assertions on dead
text stay green forever).
"""
from __future__ import annotations

import os

import yaml

# Worktree-source preference lives in conftest.py (must run before ANY test
# module imports clawpipe — doing it here poisoned module identity suite-wide).
from clawpipe.models import StageConfig
from clawpipe.runner import PipelineRunner

TEMPLATE_PATH = os.path.join(
    os.path.dirname(__file__),
    "..",
    "src",
    "clawpipe",
    "templates",
    "website-single-page.yaml",
)


def _runner() -> PipelineRunner:
    # _build_dispatch_data never touches the config file — a dummy path keeps
    # the unit test free of filesystem fixtures.
    return PipelineRunner(config_path="/nonexistent/pipeline.yaml")


class TestBuildDispatchDataPrompt:
    def test_prompt_forwarded_as_task_instructions(self) -> None:
        stage = StageConfig(
            name="wireframe",
            type="agent_dispatch",
            command="Design the wireframe",
            prompt="design_intensity=${design_intensity}. Apply kinetic-hero boldly.",
        )
        _agent, task, data = _runner()._build_dispatch_data(
            stage,
            paths={},
            args={"design_intensity": "bold"},
            pipeline_id="pid-1",
        )
        assert "TASK INSTRUCTIONS:" in task
        assert "design_intensity=bold." in task, (
            "placeholder must resolve from caller args on the runtime path"
        )
        assert "kinetic-hero" in task
        assert data["task"] == task

    def test_prompt_resolution_is_raw_not_shell_quoted(self) -> None:
        stage = StageConfig(
            name="html-build",
            type="agent_dispatch",
            command="Build the page",
            prompt="${bold_guardrails}",
        )
        guardrails = "hero clamp() sizing; ONE dominant CTA; it's prose"
        _agent, task, _data = _runner()._build_dispatch_data(
            stage, paths={}, args={"bold_guardrails": guardrails}, pipeline_id="p"
        )
        assert guardrails in task, "prose must land verbatim — no shlex quoting"

    def test_no_prompt_means_no_task_instructions_block(self) -> None:
        stage = StageConfig(
            name="copy-draft",
            type="agent_dispatch",
            command="Draft the copy",
        )
        _agent, task, _data = _runner()._build_dispatch_data(
            stage, paths={}, args={}, pipeline_id="p"
        )
        assert "TASK INSTRUCTIONS:" not in task

    def test_backward_compatible_without_resolution_context(self) -> None:
        # Legacy call shape (no paths/args/pipeline_id) must not raise;
        # placeholders are left verbatim for contract lint to flag.
        stage = StageConfig(
            name="wireframe",
            type="agent_dispatch",
            command="Design",
            prompt="design_intensity=${design_intensity}.",
        )
        _agent, task, _data = _runner()._build_dispatch_data(stage)
        assert "TASK INSTRUCTIONS:" in task
        assert "${design_intensity}" in task


class TestTemplatePromptIsRealSchemaField:
    def test_creative_stage_instructions_survive_stageconfig_parse(self) -> None:
        # The decisive regression guard: parse the template's creative stages
        # through the REAL pydantic model and assert the instruction text is
        # still there afterwards. With the old notes: field this fails —
        # pydantic discards unknown fields silently.
        with open(TEMPLATE_PATH) as fh:
            template = yaml.safe_load(fh)

        def find(obj, name):
            if isinstance(obj, dict):
                if obj.get("name") == name:
                    return obj
                for v in obj.values():
                    r = find(v, name)
                    if r is not None:
                        return r
            elif isinstance(obj, list):
                for item in obj:
                    r = find(item, name)
                    if r is not None:
                        return r
            return None

        for stage_name in ("wireframe", "html-build"):
            raw = find(template, stage_name)
            assert raw is not None, f"{stage_name} stage missing from template"
            parsed = StageConfig(**raw)
            assert parsed.prompt, (
                f"{stage_name}: instruction text must live in a real "
                "StageConfig field, not a silently-discarded one"
            )
            assert "${bold_guardrails}" in parsed.prompt
            assert "${design_intensity}" in parsed.prompt
