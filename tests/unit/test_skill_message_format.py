"""Unit tests for skill stage message format (v0.9.3)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import yaml

from clawpipe.runner import PipelineRunner
from clawpipe.stage import StageResult


def _write_pipeline(tmp_path: Path, stages: list[dict]) -> Path:
    config = {
        "pipeline": {"name": "msg-format-test", "version": "1.0"},
        "defaults": {"timeout": 10, "max_retries": 0, "backoff": "none"},
        "stages": stages,
        "paths": {
            "base": str(tmp_path / "runs" / "${pipeline_id}"),
            "artifacts": "${base}/artifacts",
            "logs": "${base}/logs",
        },
    }
    config_path = tmp_path / "pipeline.yaml"
    config_path.write_text(yaml.dump(config))
    return config_path


def _capture_command(tmp_path: Path, stages: list[dict]) -> dict[str, str]:
    config_path = _write_pipeline(tmp_path, stages)
    runner = PipelineRunner(str(config_path))
    captured: dict[str, str] = {}

    def mock_execute(name, command, **kwargs):
        captured["command"] = command
        captured["name"] = name
        return StageResult(
            name=name,
            exit_code=0,
            stdout='{"result":{"payloads":[{"text":"{}"}]}}',
            stderr="",
            duration_s=1.0,
        )

    with patch("clawpipe.runner.execute_stage", side_effect=mock_execute):
        runner.run(pipeline_id="test-msg", args={})

    return captured


def test_skill_message_starts_with_slash_command(tmp_path):
    captured = _capture_command(
        tmp_path,
        [
            {
                "name": "extract",
                "type": "skill",
                "skill": "brand-extract",
                "agent": "brand-designer",
            }
        ],
    )
    cmd = captured["command"]
    assert "/brand-extract" in cmd
    assert "Execute the" not in cmd


def test_skill_message_includes_execution_rules(tmp_path):
    with patch(
        "clawpipe.runner._resolve_skill_md_path",
        return_value="/tmp/skills/creative-director-pipeline/SKILL.md",
    ):
        captured = _capture_command(
            tmp_path,
            [
                {
                    "name": "assess",
                    "type": "skill",
                    "skill": "creative-director-pipeline",
                    "agent": "creative-director",
                }
            ],
        )
    cmd = captured["command"]
    assert "SKILL.md" in cmd
    assert "/tmp/skills/creative-director-pipeline/SKILL.md" in cmd
    assert "Do not search for it with shell commands" in cmd
    assert "You ARE the agent" in cmd
    assert "Do NOT wrap your response in conversational text" in cmd


def test_skill_message_falls_back_to_search_when_path_unavailable(tmp_path):
    with patch("clawpipe.runner._resolve_skill_md_path", return_value=None):
        captured = _capture_command(
            tmp_path,
            [
                {
                    "name": "extract",
                    "type": "skill",
                    "skill": "brand-extract",
                    "agent": "brand-designer",
                }
            ],
        )
    assert "Find the SKILL.md file for /brand-extract and follow it directly." in captured["command"]


def test_thinking_flag_for_design_agents(tmp_path):
    captured = _capture_command(
        tmp_path,
        [
            {
                "name": "assess",
                "type": "skill",
                "skill": "creative-director-pipeline",
                "agent": "creative-director",
            }
        ],
    )
    assert "--thinking medium" in captured["command"]


def test_no_thinking_flag_for_other_agents(tmp_path):
    captured = _capture_command(
        tmp_path,
        [
            {
                "name": "audit",
                "type": "skill",
                "skill": "audit",
                "agent": "qa-engineer",
            }
        ],
    )
    assert "--thinking medium" not in captured["command"]


def test_session_id_isolates_each_stage(tmp_path):
    captured = _capture_command(
        tmp_path,
        [
            {
                "name": "extract",
                "type": "skill",
                "skill": "brand-extract",
                "agent": "brand-designer",
            }
        ],
    )
    cmd = captured["command"]
    assert "--session-id" in cmd
    assert "clawpipe-test-msg-extract-attempt-" in cmd


def test_imp_stage_gets_pipeline_transform_preamble(tmp_path):
    captured = _capture_command(
        tmp_path,
        [
            {
                "name": "imp-critique",
                "type": "skill",
                "skill": "critique",
                "agent": "creative-director",
                "output_format": "html",
            }
        ],
    )
    cmd = captured["command"]
    assert "PIPELINE TRANSFORM MODE" in cmd
    assert "MANDATORY PREPARATION" in cmd
    assert "/frontend-design" in cmd
    assert "Return the COMPLETE modified HTML page. NOT JSON." in cmd


def test_generate_stage_gets_pipeline_generate_preamble_not_transform(tmp_path):
    """Generate stages create HTML from scratch — they should NOT get the
    'PIPELINE TRANSFORM MODE' preamble that tells the agent to modify
    existing HTML.  They get 'PIPELINE GENERATE MODE' instead."""
    captured = _capture_command(
        tmp_path,
        [
            {
                "name": "generate",
                "type": "skill",
                "skill": "demo-generate-v3",
                "agent": "frontend-engineer",
                "output_format": "html",
            }
        ],
    )
    cmd = captured["command"]
    assert "PIPELINE GENERATE MODE" in cmd
    assert "PIPELINE TRANSFORM MODE" not in cmd
    assert "Return the COMPLETE HTML page. NOT JSON." in cmd
    # Must NOT contain transform-specific instructions
    assert "SKIP 'MANDATORY PREPARATION'" not in cmd
    assert "Apply this skill's design improvements DIRECTLY" not in cmd
