"""Integration test: interview YAML → compile → parse output as PipelineConfig."""
import pytest
from pathlib import Path
import yaml

FIXTURES = Path(__file__).parent.parent / "fixtures"


class TestFactoryIntegration:
    def test_compile_produces_parseable_pipeline(self, tmp_path):
        from clawpipe.factory import compile
        from clawpipe.models import PipelineConfig

        output = compile(
            FIXTURES / "interview-output-website.yaml",
            output_dir=tmp_path,
        )

        with open(output) as f:
            data = yaml.safe_load(f)

        # Should parse without validation errors
        config = PipelineConfig(**data)
        assert len(config.stages) > 0
        assert config.pipeline.name  # pipeline block has a name

    def test_compiled_pipeline_dag_is_valid(self, tmp_path):
        from clawpipe.factory import compile
        from clawpipe.dag import validate_dag
        from clawpipe.models import PipelineConfig

        output = compile(
            FIXTURES / "interview-output-website.yaml",
            output_dir=tmp_path,
        )

        with open(output) as f:
            data = yaml.safe_load(f)

        config = PipelineConfig(**data)
        # validate_dag raises ValueError on cycle or shared-output conflict
        waves = validate_dag(config.stages, config.paths)
        assert len(waves) > 0

    def test_all_stage_dependencies_exist(self, tmp_path):
        from clawpipe.factory import compile
        from clawpipe.models import PipelineConfig

        output = compile(
            FIXTURES / "interview-output-website.yaml",
            output_dir=tmp_path,
        )

        with open(output) as f:
            data = yaml.safe_load(f)

        config = PipelineConfig(**data)
        stage_names = {s.name for s in config.stages}
        for stage in config.stages:
            for dep in stage.depends_on:
                assert dep in stage_names, (
                    f"Stage '{stage.name}' depends on unknown stage '{dep}'"
                )
