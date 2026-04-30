import json
from pathlib import Path

import pytest

from clawpipe.runner import PipelineRunner

FIXTURES = Path(__file__).parent.parent / "fixtures"


@pytest.fixture
def runner(tmp_path):
    config_path = FIXTURES / "pipelines" / "minimal.yaml"
    return PipelineRunner(str(config_path))


class TestResolveArtifactRefs:
    def test_no_references(self, runner, tmp_path):
        result = runner._resolve_artifact_refs("simple task", str(tmp_path))
        assert result == "simple task"

    def test_none_artifacts_path(self, runner):
        task = "Read $CLAWPIPE_ARTIFACTS/stage-1/output.yaml"
        result = runner._resolve_artifact_refs(task, None)
        assert result == task

    def test_existing_artifact(self, runner, tmp_path):
        artifacts = tmp_path / "artifacts"
        stage_dir = artifacts / "write-copy"
        stage_dir.mkdir(parents=True)
        (stage_dir / "output.yaml").write_text("subject: hello\nbody: world")
        task = "Use $CLAWPIPE_ARTIFACTS/write-copy/output.yaml"
        result = runner._resolve_artifact_refs(task, str(artifacts))
        assert "write-copy output:" in result
        assert "subject: hello" in result

    def test_missing_artifact(self, runner, tmp_path):
        task = "Use $CLAWPIPE_ARTIFACTS/missing/output.yaml"
        result = runner._resolve_artifact_refs(task, str(tmp_path))
        assert "not yet available" in result

    def test_json_envelope_unwrapped(self, runner, tmp_path):
        artifacts = tmp_path / "artifacts"
        stage_dir = artifacts / "stage1"
        stage_dir.mkdir(parents=True)
        envelope = json.dumps({"result": {"payloads": [{"text": "actual content"}]}})
        (stage_dir / "output.yaml").write_text(envelope)
        task = "Use $CLAWPIPE_ARTIFACTS/stage1/output.yaml"
        result = runner._resolve_artifact_refs(task, str(artifacts))
        assert "actual content" in result

    def test_truncation(self, runner, tmp_path):
        artifacts = tmp_path / "artifacts"
        stage_dir = artifacts / "big"
        stage_dir.mkdir(parents=True)
        (stage_dir / "output.yaml").write_text("x" * 5000)
        task = "Use $CLAWPIPE_ARTIFACTS/big/output.yaml"
        result = runner._resolve_artifact_refs(task, str(artifacts))
        assert "truncated at 4000 chars" in result

    def test_binary_content(self, runner, tmp_path):
        artifacts = tmp_path / "artifacts"
        stage_dir = artifacts / "binary"
        stage_dir.mkdir(parents=True)
        (stage_dir / "output.yaml").write_bytes(b"hello\x00world")
        task = "Use $CLAWPIPE_ARTIFACTS/binary/output.yaml"
        result = runner._resolve_artifact_refs(task, str(artifacts))
        assert "binary content" in result

    def test_multiple_references(self, runner, tmp_path):
        artifacts = tmp_path / "artifacts"
        for name in ["s1", "s2"]:
            d = artifacts / name
            d.mkdir(parents=True)
            (d / "output.yaml").write_text(f"data: {name}")
        task = "A: $CLAWPIPE_ARTIFACTS/s1/output.yaml B: $CLAWPIPE_ARTIFACTS/s2/output.yaml"
        result = runner._resolve_artifact_refs(task, str(artifacts))
        assert "s1 output:" in result
        assert "s2 output:" in result

    def test_header_present_when_refs_resolved(self, runner, tmp_path):
        artifacts = tmp_path / "artifacts"
        stage_dir = artifacts / "stage-x"
        stage_dir.mkdir(parents=True)
        (stage_dir / "output.yaml").write_text("key: value")
        task = "Use $CLAWPIPE_ARTIFACTS/stage-x/output.yaml"
        result = runner._resolve_artifact_refs(task, str(artifacts))
        assert "--- PRIOR STAGE OUTPUTS (resolved by ClawPipe) ---" in result

    def test_original_task_preserved_as_prefix(self, runner, tmp_path):
        artifacts = tmp_path / "artifacts"
        stage_dir = artifacts / "st"
        stage_dir.mkdir(parents=True)
        (stage_dir / "output.yaml").write_text("v: 1")
        task = "Do the thing with $CLAWPIPE_ARTIFACTS/st/output.yaml"
        result = runner._resolve_artifact_refs(task, str(artifacts))
        assert result.startswith("Do the thing with")

    def test_empty_artifacts_path_string(self, runner):
        task = "Use $CLAWPIPE_ARTIFACTS/stage/output.yaml"
        result = runner._resolve_artifact_refs(task, "")
        assert result == task

    def test_truncated_content_length(self, runner, tmp_path):
        artifacts = tmp_path / "artifacts"
        stage_dir = artifacts / "long"
        stage_dir.mkdir(parents=True)
        (stage_dir / "output.yaml").write_text("y" * 5000)
        task = "Use $CLAWPIPE_ARTIFACTS/long/output.yaml"
        result = runner._resolve_artifact_refs(task, str(artifacts))
        suffix_start = result.index("--- PRIOR STAGE OUTPUTS")
        artifact_block = result[suffix_start:]
        content_start = artifact_block.index("### long output:") + len("### long output:\n")
        content_block = artifact_block[content_start:]
        assert len(content_block) <= 4000 + len("\n[truncated at 4000 chars]") + 5
