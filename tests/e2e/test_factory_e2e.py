"""Full E2E: factory.compile() → PipelineRunner.run() → verify completion.

Uses the e2e-simple template with bash echo commands so stages actually
execute via subprocess — no mocking, no gateway dependency.
"""
import pytest
import yaml
from pathlib import Path

FIXTURES = Path(__file__).parent.parent / "fixtures"


class TestFactoryToRunnerE2E:
    """Compile a pipeline through the factory, then run it through PipelineRunner."""

    def test_compile_and_run_full_pipeline(self, tmp_path):
        """Factory output runs to completion through PipelineRunner."""
        from clawpipe.factory import compile as factory_compile
        from clawpipe.runner import PipelineRunner

        output_yaml = factory_compile(
            FIXTURES / "interview-output-e2e.yaml",
            output_dir=tmp_path,
        )
        assert output_yaml.exists()

        runner = PipelineRunner(config_path=str(output_yaml))
        envelope = runner.run(pipeline_id="e2e-full-001")

        assert envelope.status.value == "ok", (
            f"Pipeline failed with status={envelope.status.value}, "
            f"error={getattr(envelope, 'error', None)}"
        )

        # Verify state file was created
        run_dir = tmp_path / "runs" / "e2e-full-001"
        assert (run_dir / "state.yaml").exists()
        assert (run_dir / "pipeline.jsonl").exists()

    def test_compile_and_run_produces_artifacts(self, tmp_path):
        """Runner creates artifact files from bash echo commands."""
        from clawpipe.factory import compile as factory_compile
        from clawpipe.runner import PipelineRunner

        output_yaml = factory_compile(
            FIXTURES / "interview-output-e2e.yaml",
            output_dir=tmp_path,
        )

        runner = PipelineRunner(config_path=str(output_yaml))
        envelope = runner.run(pipeline_id="e2e-artifacts-001")

        assert envelope.status.value == "ok"

        artifacts_dir = tmp_path / "runs" / "e2e-artifacts-001" / "artifacts"
        # Each stage should have written its artifact
        assert (artifacts_dir / "research" / "output.txt").exists()
        assert (artifacts_dir / "build" / "index.html").exists()
        assert (artifacts_dir / "verify" / "output.txt").exists()

    def test_compile_with_pruning_and_run(self, tmp_path):
        """Pruned pipeline runs with fewer stages."""
        from clawpipe.factory import compile as factory_compile
        from clawpipe.runner import PipelineRunner

        output_yaml = factory_compile(
            {"type": "e2e-simple", "target_name": "prune-test",
             "constraints": {"skip_verify": True}},
            template="e2e-simple",
            output_dir=tmp_path,
        )

        # Verify the verify stage was pruned from YAML
        with open(output_yaml) as f:
            data = yaml.safe_load(f)
        stage_names = [s["name"] for s in data["stages"]]
        assert "verify" not in stage_names
        assert len(stage_names) == 5  # 6 - 1 pruned

        runner = PipelineRunner(config_path=str(output_yaml))
        envelope = runner.run(pipeline_id="e2e-prune-001")

        assert envelope.status.value == "ok"

        # verify artifact should NOT exist (stage was pruned)
        artifacts_dir = tmp_path / "runs" / "e2e-prune-001" / "artifacts"
        assert not (artifacts_dir / "verify" / "output.txt").exists()
        # but build artifact should exist
        assert (artifacts_dir / "build" / "index.html").exists()

    def test_parallel_stages_both_complete(self, tmp_path):
        """Parallel stages (research + analyze) both execute."""
        from clawpipe.factory import compile as factory_compile
        from clawpipe.runner import PipelineRunner

        output_yaml = factory_compile(
            FIXTURES / "interview-output-e2e.yaml",
            output_dir=tmp_path,
        )

        # Verify parallel flags in compiled YAML
        with open(output_yaml) as f:
            data = yaml.safe_load(f)
        stages_by_name = {s["name"]: s for s in data["stages"]}
        assert stages_by_name["research"]["parallel"] is True
        assert stages_by_name["analyze"]["parallel"] is True

        runner = PipelineRunner(config_path=str(output_yaml))
        envelope = runner.run(pipeline_id="e2e-parallel-001")

        assert envelope.status.value == "ok"

        # Both parallel stages should have produced artifacts
        artifacts_dir = tmp_path / "runs" / "e2e-parallel-001" / "artifacts"
        assert (artifacts_dir / "research" / "output.txt").exists()
        assert (artifacts_dir / "analyze" / "output.txt").exists()

    def test_cli_compile_then_run(self, tmp_path):
        """CLI: factory compile → clawpipe run (subprocess)."""
        import subprocess

        cwd = str(Path(__file__).parent.parent.parent)

        # 1. Compile via CLI
        compile_result = subprocess.run(
            ["python3", "-m", "clawpipe", "factory", "compile",
             "--intent", str(FIXTURES / "interview-output-e2e.yaml"),
             "--output-dir", str(tmp_path)],
            capture_output=True, text=True, cwd=cwd,
        )
        assert compile_result.returncode == 0, f"Compile failed: {compile_result.stderr}"
        config_path = compile_result.stdout.strip()
        assert Path(config_path).exists()

        # 2. Run via CLI
        run_result = subprocess.run(
            ["python3", "-m", "clawpipe", "run",
             "--config", config_path,
             "--pipeline-id", "e2e-cli-001",
             "--json"],
            capture_output=True, text=True, cwd=cwd,
        )
        assert run_result.returncode == 0, f"Run failed: {run_result.stderr}\nstdout: {run_result.stdout}"
