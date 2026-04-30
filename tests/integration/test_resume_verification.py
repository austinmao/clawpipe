"""Integration tests: resume() with output contract verification (v0.8.0)."""

import pytest
from pathlib import Path

from clawpipe.runner import PipelineRunner


@pytest.fixture
def pipeline_with_contract(tmp_path):
    """Create a pipeline config with output_contract on an agent_dispatch stage."""
    contracts_dir = tmp_path / "contracts"
    contracts_dir.mkdir()
    contract = contracts_dir / "write-copy-contract.yaml"
    contract.write_text(
        "required_keys:\n  - subject\n  - preview_text\n  - body\n  - cta\n"
    )

    config = tmp_path / "pipeline.yaml"
    config.write_text(f"""
pipeline:
  name: contract-test
  version: "1.0.0"
stages:
  - name: write-copy
    type: agent_dispatch
    agent_id: content/copywriter
    command: "Write newsletter copy"
    output_contract: "{contract}"
    output_format: yaml
paths:
  base: "{tmp_path}/runs/${{pipeline_id}}"
  state: "{tmp_path}/runs/${{pipeline_id}}/state.yaml"
defaults:
  timeout: 60
  max_retries: 0
  backoff: none
""")
    return config, tmp_path


class TestResumeContractVerification:
    def test_valid_output_completes(self, pipeline_with_contract):
        config_path, tmp_path = pipeline_with_contract
        runner = PipelineRunner(str(config_path))

        env = runner.run()
        assert env.status.value == "needs_dispatch"
        pid = env.pipeline_id

        output_file = tmp_path / "output.yaml"
        output_file.write_text(
            "subject: test\npreview_text: preview\nbody: hello\ncta: click\n"
        )

        env2 = runner.resume(pid, stage_result="completed", stage_output=str(output_file))
        assert env2.status.value == "ok"

    def test_missing_keys_returns_needs_dispatch(self, pipeline_with_contract):
        config_path, tmp_path = pipeline_with_contract
        runner = PipelineRunner(str(config_path))

        env = runner.run()
        pid = env.pipeline_id

        output_file = tmp_path / "output.yaml"
        output_file.write_text("subject: test\ncta: click\n")

        env2 = runner.resume(pid, stage_result="completed", stage_output=str(output_file))
        assert env2.status.value == "needs_dispatch"
        assert "missing keys" in (env2.task or "").lower() or "contract" in (env2.task or "").lower()

    def test_no_output_skips_verification(self, pipeline_with_contract):
        config_path, _ = pipeline_with_contract
        runner = PipelineRunner(str(config_path))

        env = runner.run()
        pid = env.pipeline_id

        # Resume without stage_output — stub dispatch, no verification
        env2 = runner.resume(pid, stage_result="completed")
        assert env2.status.value == "ok"

    def test_format_violation_returns_needs_dispatch(self, pipeline_with_contract):
        config_path, tmp_path = pipeline_with_contract
        runner = PipelineRunner(str(config_path))

        env = runner.run()
        pid = env.pipeline_id

        output_file = tmp_path / "output.yaml"
        output_file.write_text("Done. I've completed the newsletter copy.")

        env2 = runner.resume(pid, stage_result="completed", stage_output=str(output_file))
        # "Done." is actually valid YAML (a scalar string), so format check passes
        # but required_keys fails because it's not a dict
        assert env2.status.value == "needs_dispatch"


class TestResumeNoContract:
    def test_no_contract_completes_normally(self, tmp_path):
        config = tmp_path / "pipeline.yaml"
        config.write_text(f"""
pipeline:
  name: no-contract
  version: "1.0.0"
stages:
  - name: simple
    type: agent_dispatch
    agent_id: test/agent
    command: "Do something"
paths:
  base: "{tmp_path}/runs/${{pipeline_id}}"
  state: "{tmp_path}/runs/${{pipeline_id}}/state.yaml"
defaults:
  timeout: 60
  max_retries: 0
  backoff: none
""")
        runner = PipelineRunner(str(config))
        env = runner.run()
        pid = env.pipeline_id

        output_file = tmp_path / "output.yaml"
        output_file.write_text("anything goes here")

        env2 = runner.resume(pid, stage_result="completed", stage_output=str(output_file))
        assert env2.status.value == "ok"
