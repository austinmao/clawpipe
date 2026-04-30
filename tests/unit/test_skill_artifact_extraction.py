"""Unit tests for skill stage artifact extraction from gateway stdout (v0.9.2).

When `execute_stage()` runs an OpenClaw skill via `openclaw agent --json`,
the stdout contains a JSON envelope. The runner must extract the payload
text and write it to the expected artifact path on disk so downstream
stages can chain off it.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import yaml

from clawpipe.runner import PipelineRunner
from clawpipe.stage import StageResult


def _write_pipeline(tmp_path: Path, stages: list[dict]) -> Path:
    config = {
        "pipeline": {"name": "artifact-test", "version": "1.0"},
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


def _gateway_envelope(text: str) -> str:
    """Build a realistic openclaw agent --json envelope."""
    return json.dumps({
        "runId": "test-run-id",
        "status": "ok",
        "result": {
            "payloads": [{"text": text}],
            "meta": {"durationMs": 1000},
        },
    })


def _run_pipeline(tmp_path: Path, stages: list[dict], stdout: str) -> dict:
    config_path = _write_pipeline(tmp_path, stages)
    runner = PipelineRunner(str(config_path))
    captured: dict = {}

    def mock_execute(name, command, **kwargs):
        captured["command"] = command
        captured["name"] = name
        return StageResult(
            name=name,
            exit_code=0,
            stdout=stdout,
            stderr="",
            duration_s=1.0,
        )

    with patch("clawpipe.runner.execute_stage", side_effect=mock_execute):
        runner.run(pipeline_id="art-test", args={})

    return captured


# --- Test 1: Extract payload from gateway envelope ---

def test_skill_extracts_payload_from_gateway_envelope(tmp_path):
    """Gateway JSON envelope text is extracted and written to artifact file."""
    payload = json.dumps({"direction": "modern wellness redesign"})
    stdout = _gateway_envelope(payload)

    _run_pipeline(
        tmp_path,
        [{"name": "assess", "type": "skill", "skill": "creative-director-pipeline",
          "agent": "creative-director"}],
        stdout=stdout,
    )

    artifact = tmp_path / "runs" / "art-test" / "artifacts" / "assess.json"
    assert artifact.exists(), f"Expected artifact at {artifact}"
    content = artifact.read_text()
    assert "modern wellness redesign" in content


# --- Test 2: Write to output_contract path ---

def test_skill_writes_to_output_contract_path(tmp_path):
    """Both default (stage_name.json) and output_contract path get written."""
    payload = '{"score": 0.85}'
    stdout = _gateway_envelope(payload)

    contract_path = str(tmp_path / "runs" / "art-test" / "artifacts" / "taste-gate-1.json")

    _run_pipeline(
        tmp_path,
        [{"name": "taste", "type": "skill", "skill": "taste-gate",
          "agent": "creative-director", "output_contract": "${artifacts}/taste-gate-1.json"}],
        stdout=stdout,
    )

    # Default path
    default = tmp_path / "runs" / "art-test" / "artifacts" / "taste.json"
    assert default.exists()
    assert "0.85" in default.read_text()

    # Contract path
    contract = tmp_path / "runs" / "art-test" / "artifacts" / "taste-gate-1.json"
    assert contract.exists()
    assert "0.85" in contract.read_text()


# --- Test 3: Empty stdout ---

def test_skill_handles_empty_stdout(tmp_path):
    """Empty stdout produces no artifact, no crash."""
    _run_pipeline(
        tmp_path,
        [{"name": "extract", "type": "skill", "skill": "brand-extract",
          "agent": "brand-designer"}],
        stdout="",
    )

    artifact = tmp_path / "runs" / "art-test" / "artifacts" / "extract.json"
    assert not artifact.exists()


# --- Test 4: Raw JSON stdout (not envelope) ---

def test_skill_handles_raw_json_stdout(tmp_path):
    """Non-envelope JSON is written as-is."""
    raw = '{"colors": ["#14B8A6", "#F5F0EB"]}'

    _run_pipeline(
        tmp_path,
        [{"name": "colors", "type": "skill", "skill": "brand-extract",
          "agent": "brand-designer"}],
        stdout=raw,
    )

    artifact = tmp_path / "runs" / "art-test" / "artifacts" / "colors.json"
    assert artifact.exists()
    content = artifact.read_text()
    assert "#14B8A6" in content


# --- Test 5: Non-JSON stdout ---

def test_skill_handles_non_json_stdout(tmp_path):
    """Plain text stdout is written as-is."""
    _run_pipeline(
        tmp_path,
        [{"name": "gen", "type": "skill", "skill": "demo-generate-v3",
          "agent": "creative-director"}],
        stdout="<!DOCTYPE html><html><body>Hello</body></html>",
    )

    artifact = tmp_path / "runs" / "art-test" / "artifacts" / "gen.json"
    assert artifact.exists()
    assert "Hello" in artifact.read_text()


# --- Test 6: Extraction overwrites on retry ---

def test_extraction_overwrites_on_retry(tmp_path):
    """Second run overwrites first artifact."""
    first_payload = _gateway_envelope('{"version": 1}')
    second_payload = _gateway_envelope('{"version": 2}')

    config_path = _write_pipeline(
        tmp_path,
        [{"name": "gen", "type": "skill", "skill": "demo-generate-v3",
          "agent": "creative-director"}],
    )

    call_count = 0

    def mock_execute_v1(name, command, **kwargs):
        nonlocal call_count
        call_count += 1
        return StageResult(
            name=name, exit_code=0,
            stdout=first_payload if call_count == 1 else second_payload,
            stderr="", duration_s=1.0,
        )

    # First run
    runner1 = PipelineRunner(str(config_path))
    with patch("clawpipe.runner.execute_stage", side_effect=mock_execute_v1):
        runner1.run(pipeline_id="art-test", args={})

    artifact = tmp_path / "runs" / "art-test" / "artifacts" / "gen.json"
    assert '"version": 1' in artifact.read_text()

    # Second run (same pipeline_id = overwrites)
    runner2 = PipelineRunner(str(config_path))
    with patch("clawpipe.runner.execute_stage", side_effect=mock_execute_v1):
        runner2.run(pipeline_id="art-test", args={})

    assert '"version": 2' in artifact.read_text()


# --- Test 7: HTML in envelope is extracted correctly ---

def test_html_payload_extracted_from_envelope(tmp_path):
    """Full HTML page in gateway envelope is extracted and written."""
    html = "<!DOCTYPE html><html><head><title>Test</title></head><body><h1>Ceremonia</h1></body></html>"
    stdout = _gateway_envelope(html)

    _run_pipeline(
        tmp_path,
        [{"name": "generate", "type": "skill", "skill": "demo-generate-v3",
          "agent": "creative-director"}],
        stdout=stdout,
    )

    artifact = tmp_path / "runs" / "art-test" / "artifacts" / "generate.json"
    assert artifact.exists()
    content = artifact.read_text()
    assert "<!DOCTYPE html>" in content
    assert "Ceremonia" in content


# --- Test 8: Failed stage (non-zero exit) does not write artifact ---

def test_failed_stage_does_not_extract_artifact(tmp_path):
    """Non-zero exit code means no artifact extraction."""
    config_path = _write_pipeline(
        tmp_path,
        [{"name": "gen", "type": "skill", "skill": "demo-generate-v3",
          "agent": "creative-director"}],
    )
    runner = PipelineRunner(str(config_path))

    def mock_fail(name, command, **kwargs):
        return StageResult(
            name=name, exit_code=1,
            stdout=_gateway_envelope("should not be written"),
            stderr="agent crashed", duration_s=1.0,
        )

    with patch("clawpipe.runner.execute_stage", side_effect=mock_fail):
        runner.run(pipeline_id="art-test", args={})

    artifact = tmp_path / "runs" / "art-test" / "artifacts" / "gen.json"
    # The extraction block only runs for exit_code == 0
    # But the artifact scan below might still pick up a pre-existing file
    # In this case, no file should exist since nothing wrote it
    assert not artifact.exists()


# --- Test 9: Skipped deps walk back to completed ancestor ---

def test_skipped_dep_walks_back_to_completed_ancestor(tmp_path):
    """When a dependency is skipped, the runner walks back to find the
    last completed stage in the chain and inlines that artifact instead."""
    stages = [
        {
            "name": "generate",
            "type": "skill",
            "skill": "demo-generate-v3",
            "agent": "creative-director",
        },
        {
            "name": "imp-critique",
            "type": "skill",
            "skill": "critique",
            "agent": "creative-director",
            "depends_on": ["generate"],
        },
        {
            "name": "imp-typeset",
            "type": "skill",
            "skill": "typeset",
            "agent": "creative-director",
            "depends_on": ["imp-critique"],
            "thoroughness_min": "high",
        },
        {
            "name": "imp-polish",
            "type": "skill",
            "skill": "polish",
            "agent": "creative-director",
            "depends_on": ["imp-typeset"],
        },
    ]

    config = {
        "pipeline": {"name": "walkback-test", "version": "1.0"},
        "defaults": {"timeout": 10, "max_retries": 0, "backoff": "none"},
        "thoroughness": {
            "default": "low",
            "low": {
                "max_iterations": 1,
                "quality_threshold": 0.5,
                "tournament_variants": 0,
                "impeccable_passes": ["critique", "polish"],
            },
        },
        "stages": stages,
        "paths": {
            "base": str(tmp_path / "runs" / "${pipeline_id}"),
            "artifacts": "${base}/artifacts",
            "logs": "${base}/logs",
        },
    }
    config_path = tmp_path / "walkback.yaml"
    config_path.write_text(yaml.dump(config))

    commands_seen: list[str] = []

    def mock_execute(name, command, **kwargs):
        commands_seen.append(name)
        # generate returns HTML
        if name == "generate":
            return StageResult(
                name=name, exit_code=0,
                stdout=_gateway_envelope("<html>Generated</html>"),
                stderr="", duration_s=1.0,
            )
        # imp-critique returns critique
        if name == "imp-critique":
            return StageResult(
                name=name, exit_code=0,
                stdout=_gateway_envelope('{"critique": "needs work"}'),
                stderr="", duration_s=1.0,
            )
        # imp-polish should get imp-critique's artifact (imp-typeset skipped)
        if name == "imp-polish":
            return StageResult(
                name=name, exit_code=0,
                stdout=_gateway_envelope("<html>Polished</html>"),
                stderr="", duration_s=1.0,
            )
        return StageResult(
            name=name, exit_code=0, stdout="", stderr="", duration_s=1.0,
        )

    runner = PipelineRunner(str(config_path), thoroughness="low")
    with patch("clawpipe.runner.execute_stage", side_effect=mock_execute):
        runner.run(pipeline_id="wb-test", args={})

    # imp-typeset should be skipped (thoroughness_min: high, running at low)
    assert "imp-typeset" not in commands_seen
    # imp-critique and imp-polish should have run
    assert "imp-critique" in commands_seen
    assert "imp-polish" in commands_seen

    # imp-polish's artifact should exist
    polish_artifact = tmp_path / "runs" / "wb-test" / "artifacts" / "imp-polish.json"
    assert polish_artifact.exists()
    assert "Polished" in polish_artifact.read_text()

    # imp-critique's artifact should also exist (the ancestor that imp-polish
    # walks back to when imp-typeset is skipped)
    critique_artifact = tmp_path / "runs" / "wb-test" / "artifacts" / "imp-critique.json"
    assert critique_artifact.exists()
    assert "needs work" in critique_artifact.read_text()
