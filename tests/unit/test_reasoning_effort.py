"""Tests for ReasoningEffort enum and CognitionConfig model."""
import pytest


class TestReasoningEffort:
    def test_enum_values(self):
        from clawpipe.models import ReasoningEffort
        assert ReasoningEffort.LOW == "low"
        assert ReasoningEffort.MEDIUM == "medium"
        assert ReasoningEffort.HIGH == "high"
        assert ReasoningEffort.XHIGH == "xhigh"

    def test_enum_from_string(self):
        from clawpipe.models import ReasoningEffort
        assert ReasoningEffort("low") == ReasoningEffort.LOW
        assert ReasoningEffort("high") == ReasoningEffort.HIGH

    def test_invalid_value_raises(self):
        from clawpipe.models import ReasoningEffort
        with pytest.raises(ValueError):
            ReasoningEffort("invalid")


class TestCognitionConfig:
    def test_default_values(self):
        from clawpipe.models import CognitionConfig, ReasoningEffort
        config = CognitionConfig()
        assert config.profile == "standard"
        assert config.reasoning_effort == ReasoningEffort.MEDIUM

    def test_frozen_immutability(self):
        from clawpipe.models import CognitionConfig
        config = CognitionConfig()
        with pytest.raises(Exception):  # ValidationError for frozen model
            config.profile = "extended"

    def test_custom_values(self):
        from clawpipe.models import CognitionConfig, ReasoningEffort
        config = CognitionConfig(profile="extended", reasoning_effort=ReasoningEffort.HIGH)
        assert config.profile == "extended"
        assert config.reasoning_effort == ReasoningEffort.HIGH

    def test_cognition_on_stage_config(self):
        from clawpipe.models import StageConfig, CognitionConfig, ReasoningEffort
        stage = StageConfig(
            name="test",
            command="echo test",
            cognition=CognitionConfig(profile="extended", reasoning_effort=ReasoningEffort.HIGH),
        )
        assert stage.cognition is not None
        assert stage.cognition.profile == "extended"

    def test_cognition_defaults_to_none(self):
        from clawpipe.models import StageConfig
        stage = StageConfig(name="test", command="echo test")
        assert stage.cognition is None


class TestPipelineConfigVariables:
    def test_variables_field_exists(self):
        from clawpipe.models import PipelineConfig, PipelineBlock
        config = PipelineConfig(
            pipeline=PipelineBlock(name="test", version="1.0.0", description="test"),
            stages=[],
            paths={},
            variables={"target_url": "https://example.com"},
        )
        assert config.variables == {"target_url": "https://example.com"}

    def test_variables_defaults_to_none(self):
        from clawpipe.models import PipelineConfig, PipelineBlock
        config = PipelineConfig(
            pipeline=PipelineBlock(name="test", version="1.0.0", description="test"),
            stages=[],
            paths={},
        )
        assert config.variables is None
