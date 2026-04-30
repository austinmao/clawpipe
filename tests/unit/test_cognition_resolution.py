"""Tests for cognition resolution in ClawPipe Factory."""
import warnings
import pytest
import yaml
from pathlib import Path

FIXTURES = Path(__file__).parent.parent / "fixtures"


class TestResolveCognition:
    """T028: resolve_cognition with registry."""

    def test_resolve_with_registry(self):
        from clawpipe.model_router import resolve_cognition
        from clawpipe.models import CognitionConfig, ReasoningEffort

        stage_cog = CognitionConfig(profile="extended", reasoning_effort=ReasoningEffort.HIGH)
        registry = {
            "extended": {"model": "claude-opus-4-6", "reasoning_effort": "high"},
            "standard": {"model": "claude-sonnet-4-6"},
        }

        result = resolve_cognition(stage_cog, None, None, registry)
        assert result is not None
        assert result["model"] == "claude-opus-4-6"

    def test_phase_cognition_used_when_stage_is_none(self):
        from clawpipe.model_router import resolve_cognition
        from clawpipe.models import CognitionConfig

        phase_cog = CognitionConfig(profile="standard")
        registry = {"standard": {"model": "claude-sonnet-4-6"}}

        result = resolve_cognition(None, phase_cog, None, registry)
        assert result is not None
        assert result["model"] == "claude-sonnet-4-6"

    def test_all_none_returns_none(self):
        from clawpipe.model_router import resolve_cognition
        result = resolve_cognition(None, None, None, None)
        assert result is None


class TestCognitionPassthrough:
    """T029: no registry passthrough."""

    def test_profile_preserved_without_registry(self):
        from clawpipe.model_router import resolve_cognition
        from clawpipe.models import CognitionConfig

        stage_cog = CognitionConfig(profile="extended")
        result = resolve_cognition(stage_cog, None, None, None)
        assert result is not None
        assert result["profile"] == "extended"
        assert "model" not in result  # no registry, no model resolution


class TestCognitionDeprecation:
    """T030: cognition + reasoning_mode deprecation."""

    def test_compile_with_both_cognition_and_reasoning_mode(self, tmp_path):
        """When both cognition and reasoning_mode are set on a stage, cognition wins."""
        from clawpipe.factory import compile
        import yaml

        # Create a template where a stage has both cognition and reasoning_mode
        template = {
            "interview_template": "test-deprecation",
            "pipeline": {"name": "test-deprecation", "description": "test"},
            "phases": {
                "main": {
                    "stages": [
                        {
                            "name": "dual-config",
                            "command": "echo test",
                            "type": "command",
                            "reasoning_mode": "simple",
                            "cognition": {"profile": "extended", "reasoning_effort": "high"},
                        },
                    ]
                }
            }
        }
        template_path = tmp_path / "templates"
        template_path.mkdir()
        (template_path / "test-deprecation.yaml").write_text(yaml.dump(template))

        registry = {"extended": {"model": "claude-opus-4-6", "reasoning_effort": "high"}}

        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            output = compile(
                {"type": "test-deprecation", "constraints": {}},
                template=template_path / "test-deprecation.yaml",
                output_dir=tmp_path / "out",
                cognition_registry=registry,
            )
            # Should have emitted a deprecation warning
            deprecation_warnings = [x for x in w if issubclass(x.category, DeprecationWarning)]
            assert len(deprecation_warnings) > 0

        with open(output) as f:
            data = yaml.safe_load(f)
        stage = data["stages"][0]
        # cognition MUST win over reasoning_mode — model resolved from registry
        assert stage.get("model") == "claude-opus-4-6"


class TestCompileWithRegistry:
    """Test compile() with cognition_registry end-to-end."""

    def test_compile_resolves_cognition_from_registry(self, tmp_path):
        from clawpipe.factory import compile
        import yaml

        with open(FIXTURES / "cognition-registry.yaml") as f:
            registry = yaml.safe_load(f)

        output = compile(
            FIXTURES / "interview-output-website.yaml",
            output_dir=tmp_path,
            cognition_registry=registry,
        )

        with open(output) as f:
            data = yaml.safe_load(f)

        # Stages MUST have model resolved from registry (not just cognition from hydration)
        stages_with_model = [s for s in data["stages"] if s.get("model")]
        assert len(stages_with_model) > 0, "At least some stages should have 'model' resolved from registry"


class TestCompositeRegistryKeys:
    """Composite cognition registry keys (e.g., medium/standard/low)."""

    def test_exact_match_works(self):
        """Simple profile key resolves when it matches exactly."""
        from clawpipe.model_router import resolve_cognition
        from clawpipe.models import CognitionConfig

        registry = {
            "extended": {"model": "claude-opus-4-6"},
            "medium/standard/low": {"model": "claude-sonnet-4-6"},
        }
        cog = CognitionConfig(profile="extended")
        result = resolve_cognition(cog, None, None, registry)
        assert result == {"model": "claude-opus-4-6"}

    def test_composite_key_exact_match(self):
        """Composite key resolves when profile matches the full composite string."""
        from clawpipe.model_router import resolve_cognition
        from clawpipe.models import CognitionConfig

        registry = {
            "medium/standard/low": {"model": "claude-sonnet-4-6"},
        }
        # Profile set to the full composite key — should match
        cog = CognitionConfig(profile="medium/standard/low")
        result = resolve_cognition(cog, None, None, registry)
        assert result == {"model": "claude-sonnet-4-6"}

    def test_composite_key_no_partial_fallback(self):
        """Currently, partial match against composite keys is NOT implemented.

        This test documents that profile='standard' does NOT match a
        composite key 'medium/standard/low'. If we implement the spec's
        'falls back to the profile portion' behavior later, this test
        should be updated.
        """
        from clawpipe.model_router import resolve_cognition
        from clawpipe.models import CognitionConfig

        registry = {
            "medium/standard/low": {"model": "claude-sonnet-4-6"},
        }
        cog = CognitionConfig(profile="standard")
        result = resolve_cognition(cog, None, None, registry)
        # No exact match → passthrough (no model resolution)
        assert result is not None
        assert "model" not in result
        assert result["profile"] == "standard"
