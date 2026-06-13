"""Integration test: factory compile output is loadable and runnable by ClawPipe runner."""
import subprocess
import pytest
from pathlib import Path
import yaml

FIXTURES = Path(__file__).parent.parent / "fixtures"


class TestFactoryRunnerRoundtrip:
    """Verify factory output is compatible with the ClawPipe runner."""

    def test_compiled_yaml_loads_as_pipeline_config(self, tmp_path):
        """Factory output should parse as a valid PipelineConfig."""
        from clawpipe.factory import compile
        from clawpipe.models import PipelineConfig

        output = compile(
            FIXTURES / "interview-output-website.yaml",
            output_dir=tmp_path,
        )
        with open(output) as f:
            data = yaml.safe_load(f)
        config = PipelineConfig(**data)
        assert len(config.stages) == 17  # 15 baseline + design-system-preflight + design-system-load (spec-170)
        assert config.pipeline.name

    def test_compiled_yaml_dag_computes_waves(self, tmp_path):
        """Factory output DAG should be processable by compute_execution_waves."""
        from clawpipe.factory import compile
        from clawpipe.models import PipelineConfig
        from clawpipe.dag import compute_execution_waves

        output = compile(
            FIXTURES / "interview-output-website.yaml",
            output_dir=tmp_path,
        )
        with open(output) as f:
            data = yaml.safe_load(f)
        config = PipelineConfig(**data)
        waves = compute_execution_waves(config.stages)
        assert len(waves) > 0
        # All stages should be covered
        all_stage_names = set()
        for wave in waves:
            all_stage_names.update(wave.stage_names)
        assert all_stage_names == {s.name for s in config.stages}

    def test_compiled_yaml_validate_dag_passes(self, tmp_path):
        """Factory output should pass validate_dag without errors."""
        from clawpipe.factory import compile
        from clawpipe.models import PipelineConfig
        from clawpipe.dag import validate_dag

        output = compile(
            FIXTURES / "interview-output-website.yaml",
            output_dir=tmp_path,
        )
        with open(output) as f:
            data = yaml.safe_load(f)
        config = PipelineConfig(**data)
        waves = validate_dag(config.stages, config.paths)
        assert len(waves) > 0

    def test_compiled_yaml_with_pruning_still_valid(self, tmp_path):
        """Factory output after pruning should still pass validation."""
        from clawpipe.factory import compile
        from clawpipe.models import PipelineConfig
        from clawpipe.dag import validate_dag

        output = compile(
            {"type": "website", "target_url": "https://example.com",
             "constraints": {"seo": False, "deploy": False}},
            output_dir=tmp_path,
        )
        with open(output) as f:
            data = yaml.safe_load(f)
        config = PipelineConfig(**data)
        waves = validate_dag(config.stages, config.paths)
        assert len(waves) > 0
        # Should have fewer stages than full template (spec-170: full=17)
        assert len(config.stages) < 17

    def test_compiled_yaml_with_cognition_registry_has_models(self, tmp_path):
        """Factory output with registry should have model overrides in the YAML."""
        from clawpipe.factory import compile

        registry = {
            "extended": {"model": "claude-opus-4-6", "reasoning_effort": "high"},
            "standard": {"model": "claude-sonnet-4-6"},
            "simple": {"model": "claude-haiku-4-5", "reasoning_effort": "low"},
        }
        output = compile(
            FIXTURES / "interview-output-website.yaml",
            output_dir=tmp_path,
            cognition_registry=registry,
        )
        with open(output) as f:
            data = yaml.safe_load(f)
        # At least some stages should have model field
        models_found = {s.get("model") for s in data["stages"] if s.get("model")}
        assert len(models_found) > 0
        assert "claude-opus-4-6" in models_found or "claude-sonnet-4-6" in models_found

    def test_cli_factory_compile_with_cognition_registry(self, tmp_path):
        """CLI --cognition-registry flag loads YAML file and resolves models."""
        registry_path = FIXTURES / "cognition-registry.yaml"
        result = subprocess.run(
            ["python3", "-m", "clawpipe", "factory", "compile",
             "--intent", str(FIXTURES / "interview-output-website.yaml"),
             "--output-dir", str(tmp_path),
             "--cognition-registry", str(registry_path)],
            capture_output=True, text=True,
            cwd=str(Path(__file__).parent.parent.parent),
        )
        assert result.returncode == 0, f"CLI failed: {result.stderr}"
        output_path = Path(result.stdout.strip())
        assert output_path.exists()
        with open(output_path) as f:
            data = yaml.safe_load(f)
        # Registry should have resolved models onto stages
        models_found = {s.get("model") for s in data["stages"] if s.get("model")}
        assert len(models_found) > 0, "Expected model resolution from --cognition-registry"

    def test_cli_factory_compile_returns_valid_path(self, tmp_path):
        """CLI factory compile subcommand should return a valid path."""
        result = subprocess.run(
            ["python3", "-m", "clawpipe", "factory", "compile",
             "--intent", "Build a website for example.com",
             "--output-dir", str(tmp_path)],
            capture_output=True, text=True,
            cwd=str(Path(__file__).parent.parent.parent),
        )
        assert result.returncode == 0, f"CLI failed: {result.stderr}"
        output_path = result.stdout.strip()
        assert Path(output_path).exists(), f"Output file does not exist: {output_path}"
