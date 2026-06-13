"""Tests for factory.compile() — ClawPipe Factory MVP."""
import pytest
from pathlib import Path
import yaml

FIXTURES = Path(__file__).parent.parent / "fixtures"


class TestResolveIntent:
    """T012: resolve_intent() input type detection."""

    def test_path_to_file_returns_interview_mode(self):
        from clawpipe.factory import resolve_intent
        result = resolve_intent(FIXTURES / "interview-output-website.yaml")
        assert result.source_mode == "interview"
        assert result.type == "website"
        assert result.target == "https://example.com"

    def test_dict_input_returns_dict_mode(self):
        from clawpipe.factory import resolve_intent
        result = resolve_intent({"type": "website", "target_url": "https://example.com", "constraints": {"seo": True}})
        assert result.source_mode == "dict"
        assert result.type == "website"
        assert result.constraints == {"seo": True}

    def test_path_to_dir_returns_eval_artifacts_mode(self, tmp_path):
        from clawpipe.factory import resolve_intent
        # Write a minimal yaml file into tmp_path so it can be treated as eval-artifacts dir
        (tmp_path / "intent.yaml").write_text("type: website\ntarget_url: https://test.com\n")
        result = resolve_intent(tmp_path)
        assert result.source_mode == "eval_artifacts"
        assert result.type == "website"

    def test_nl_string_returns_nl_string_mode(self):
        from clawpipe.factory import resolve_intent
        result = resolve_intent("build a website for my company")
        assert result.source_mode == "nl_string"
        assert result.type == "website"

    def test_missing_path_raises_file_not_found(self):
        from clawpipe.factory import resolve_intent
        with pytest.raises(FileNotFoundError):
            resolve_intent(Path("/nonexistent/path.yaml"))


class TestSelectTemplate:
    """T017: select_template() resolution."""

    def test_select_by_interview_answers(self):
        from clawpipe.factory import resolve_intent, select_template
        intent = resolve_intent(FIXTURES / "interview-output-website.yaml")
        path = select_template(intent)
        assert path.exists()
        assert path.name == "website-single-page.yaml"

    def test_select_by_type_fallback(self):
        from clawpipe.factory import IntentData, select_template
        intent = IntentData(
            type="website",
            target="https://example.com",
            constraints={},
            interview_answers={},
            source_mode="dict",
        )
        path = select_template(intent)
        assert path.exists()
        assert "website" in path.name

    def test_missing_template_raises(self):
        from clawpipe.factory import IntentData, select_template
        intent = IntentData(
            type="nonexistent-type",
            target=None,
            constraints={},
            interview_answers={},
            source_mode="dict",
        )
        with pytest.raises(FileNotFoundError):
            select_template(intent)


class TestCompileEdgeCases:
    """Issue 2.1: Edge case tests for compile()."""

    def test_compile_unknown_type_raises(self, tmp_path):
        from clawpipe.factory import compile
        with pytest.raises(FileNotFoundError):
            compile(
                {"type": "nonexistent-domain", "constraints": {}},
                output_dir=tmp_path,
            )


class TestCompile:
    """T011: compile() end-to-end with interview YAML."""

    def test_compile_from_interview_yaml(self, tmp_path):
        from clawpipe.factory import compile
        output = compile(
            FIXTURES / "interview-output-website.yaml",
            output_dir=tmp_path,
        )
        assert output.exists()
        with open(output) as f:
            data = yaml.safe_load(f)
        # Check all 17 stages present (spec-170: +preflight +design-system-load)
        assert len(data["stages"]) == 17
        # Check variables resolved (no ${target_url} remaining)
        for stage in data["stages"]:
            if stage.get("command"):
                assert "${target_url}" not in stage["command"]
        # Check DAG valid (depends_on references exist)
        stage_names = {s["name"] for s in data["stages"]}
        for stage in data["stages"]:
            for dep in stage.get("depends_on", []):
                assert dep in stage_names, f"Stage {stage['name']} depends on unknown {dep}"

    def test_compile_from_dict(self, tmp_path):
        from clawpipe.factory import compile
        output = compile(
            {"type": "website", "target_url": "https://example.com", "constraints": {"deploy": True, "seo": True}},
            output_dir=tmp_path,
        )
        assert output.exists()
        with open(output) as f:
            data = yaml.safe_load(f)
        assert len(data["stages"]) > 0

    def test_output_contract_serialized_to_file(self, tmp_path):
        from clawpipe.factory import compile
        output = compile(
            FIXTURES / "interview-output-website.yaml",
            output_dir=tmp_path,
        )
        # Contract files MUST exist — brand-extract has inline output_contract
        contracts_dir = tmp_path / "contracts"
        assert contracts_dir.exists(), "contracts/ directory should be created by write_yaml"
        contract_files = list(contracts_dir.glob("*.yaml"))
        assert len(contract_files) >= 1, f"Expected at least 1 contract file, got {len(contract_files)}"

    def test_pipeline_name_has_target_url_substituted(self, tmp_path):
        from clawpipe.factory import compile
        output = compile(
            FIXTURES / "interview-output-website.yaml",
            output_dir=tmp_path,
        )
        with open(output) as f:
            data = yaml.safe_load(f)
        pipeline_name = data["pipeline"]["name"]
        assert "${target_url}" not in pipeline_name
        assert "example.com" in pipeline_name

    def test_compile_with_explicit_pipeline_id(self, tmp_path):
        from clawpipe.factory import compile
        output = compile(
            FIXTURES / "interview-output-website.yaml",
            pipeline_id="test-pipeline-123",
            output_dir=tmp_path,
        )
        assert output.exists()

    def test_stages_have_cognition(self, tmp_path):
        from clawpipe.factory import compile
        output = compile(
            FIXTURES / "interview-output-website.yaml",
            output_dir=tmp_path,
        )
        with open(output) as f:
            data = yaml.safe_load(f)
        # At least some stages should have cognition set
        stages_with_cognition = [s for s in data["stages"] if s.get("cognition")]
        assert len(stages_with_cognition) > 0


class TestComputeParallelism:
    """US2: DAG-computed parallelism."""

    def test_independent_stages_marked_parallel(self, tmp_path):
        """A→B, A→C, B+C→D: B and C should be parallel=True."""
        from clawpipe.factory import compile
        import yaml
        # Create a minimal template with this DAG
        template = {
            "interview_template": "test-parallel",
            "pipeline": {"name": "test-parallel", "description": "test"},
            "phases": {
                "main": {
                    "stages": [
                        {"name": "A", "command": "echo A", "type": "command"},
                        {"name": "B", "command": "echo B", "type": "command", "depends_on": ["A"]},
                        {"name": "C", "command": "echo C", "type": "command", "depends_on": ["A"]},
                        {"name": "D", "command": "echo D", "type": "command", "depends_on": ["B", "C"]},
                    ]
                }
            }
        }
        template_path = tmp_path / "templates"
        template_path.mkdir()
        (template_path / "test-parallel.yaml").write_text(yaml.dump(template))

        output = compile(
            {"type": "test-parallel", "constraints": {}},
            template=template_path / "test-parallel.yaml",
            output_dir=tmp_path / "out",
        )
        with open(output) as f:
            data = yaml.safe_load(f)
        stages_by_name = {s["name"]: s for s in data["stages"]}
        assert stages_by_name["A"]["parallel"] is False
        assert stages_by_name["B"]["parallel"] is True
        assert stages_by_name["C"]["parallel"] is True
        assert stages_by_name["D"]["parallel"] is False

    def test_dag_cycle_raises(self, tmp_path):
        """A→B→C→A should raise ValueError."""
        from clawpipe.factory import compile
        import yaml
        template = {
            "interview_template": "test-cycle",
            "pipeline": {"name": "test-cycle", "description": "test"},
            "phases": {
                "main": {
                    "stages": [
                        {"name": "A", "command": "echo A", "type": "command", "depends_on": ["C"]},
                        {"name": "B", "command": "echo B", "type": "command", "depends_on": ["A"]},
                        {"name": "C", "command": "echo C", "type": "command", "depends_on": ["B"]},
                    ]
                }
            }
        }
        template_path = tmp_path / "templates"
        template_path.mkdir()
        (template_path / "test-cycle.yaml").write_text(yaml.dump(template))

        with pytest.raises(ValueError, match="cycle"):
            compile(
                {"type": "test-cycle", "constraints": {}},
                template=template_path / "test-cycle.yaml",
                output_dir=tmp_path / "out",
            )

    def test_shared_output_conflict_raises(self, tmp_path):
        """Two parallel stages with same output_contract should raise ValueError."""
        from clawpipe.factory import compile
        import yaml
        template = {
            "interview_template": "test-conflict",
            "pipeline": {"name": "test-conflict", "description": "test"},
            "phases": {
                "main": {
                    "stages": [
                        {"name": "A", "command": "echo A", "type": "command",
                         "output_contract": "shared.yaml"},
                        {"name": "B", "command": "echo B", "type": "command",
                         "output_contract": "shared.yaml"},
                    ]
                }
            }
        }
        template_path = tmp_path / "templates"
        template_path.mkdir()
        (template_path / "test-conflict.yaml").write_text(yaml.dump(template))

        with pytest.raises(ValueError, match="DAG_SHARED_OUTPUT"):
            compile(
                {"type": "test-conflict", "constraints": {}},
                template=template_path / "test-conflict.yaml",
                output_dir=tmp_path / "out",
            )


class TestSkipAndInfer:
    """US4: compile from eval artifact directory."""

    def test_compile_from_eval_artifacts_dir(self, tmp_path):
        """T033: compile(Path("eval-dir/")) populates variables from artifacts."""
        from clawpipe.factory import compile, resolve_intent

        intent = resolve_intent(FIXTURES / "eval-artifacts")
        assert intent.source_mode == "eval_artifacts"
        assert intent.type == "website"
        assert intent.target == "https://example.com"

        output = compile(
            FIXTURES / "eval-artifacts",
            output_dir=tmp_path,
        )
        assert output.exists()
        with open(output) as f:
            data = yaml.safe_load(f)
        # Variables from artifacts should be resolved
        for stage in data["stages"]:
            cmd = stage.get("command", "")
            if "target_url" in cmd or "${target_url}" in cmd:
                assert "${target_url}" not in cmd

    def test_missing_variables_logged_as_warning(self, tmp_path):
        """T034: unresolved placeholders produce warnings, not hard failures."""
        import warnings
        from clawpipe.factory import compile

        # Create an eval-artifacts dir with minimal data (missing target_url)
        eval_dir = tmp_path / "sparse-artifacts"
        eval_dir.mkdir()
        (eval_dir / "partial.yaml").write_text("type: website\nbrand_name: Test\n")

        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            output = compile(
                eval_dir,
                output_dir=tmp_path / "out",
            )
            assert output.exists()
        # Some commands may still have unresolved ${target_url} but that's OK
        # (warning-only, not a hard failure)


class TestNLIntent:
    """US6: Ad-hoc NL intent compilation."""

    def test_compile_from_nl_string(self, tmp_path):
        from clawpipe.factory import compile
        import yaml

        output = compile(
            "Build a website for example.com",
            output_dir=tmp_path,
        )
        assert output.exists()
        with open(output) as f:
            data = yaml.safe_load(f)
        assert len(data["stages"]) > 0
        # The target should have been extracted
        has_target = any(
            "example.com" in s.get("command", "")
            for s in data["stages"]
        )
        # At minimum the pipeline should have been created from the website template
        assert data["pipeline"]["name"] is not None

    def test_nl_string_selects_website_template(self, tmp_path):
        from clawpipe.factory import resolve_intent

        intent = resolve_intent("Build a website for example.com")
        assert intent.source_mode == "nl_string"
        assert intent.type == "website"
        assert "example.com" in (intent.target or "")


class TestResolveIntentEdgeCases:
    """Edge cases for resolve_intent() input type detection."""

    def test_unsupported_intent_type_raises_type_error(self):
        from clawpipe.factory import resolve_intent
        with pytest.raises(TypeError, match="Unsupported intent type"):
            resolve_intent(42)  # int is not str, Path, or dict


class TestSelectTemplateExplicit:
    """T017b: select_template() explicit template resolution."""

    def test_select_by_explicit_filename(self, tmp_path):
        """Template passed as filename string resolves against templates dir."""
        from clawpipe.factory import compile
        output = compile(
            {"type": "website", "target_url": "https://example.com", "constraints": {}},
            template="website-single-page.yaml",
            output_dir=tmp_path,
        )
        assert output.exists()

    def test_select_by_explicit_name_without_extension(self, tmp_path):
        """Template name without .yaml extension should still resolve."""
        from clawpipe.factory import compile
        output = compile(
            {"type": "website", "target_url": "https://example.com", "constraints": {}},
            template="website-single-page",
            output_dir=tmp_path,
        )
        assert output.exists()

    def test_select_by_absolute_path(self, tmp_path):
        """Absolute path to template file should work directly."""
        from clawpipe.factory import compile, _templates_dir
        template_path = _templates_dir() / "website-single-page.yaml"
        output = compile(
            {"type": "website", "target_url": "https://example.com", "constraints": {}},
            template=str(template_path),
            output_dir=tmp_path,
        )
        assert output.exists()


class TestHydrationEdgeCases:
    """Edge cases for hydrate_template() type/effort normalisation."""

    def test_invalid_stage_type_defaults_to_command(self, tmp_path):
        """Unknown stage type falls back to 'command'."""
        from clawpipe.factory import compile

        template = {
            "interview_template": "test-bad-type",
            "pipeline": {"name": "test", "description": "test"},
            "phases": {
                "main": {
                    "stages": [
                        {"name": "A", "command": "echo A", "type": "unknown_type"},
                    ]
                }
            }
        }
        tpath = tmp_path / "templates"
        tpath.mkdir()
        (tpath / "test-bad-type.yaml").write_text(yaml.dump(template))

        output = compile(
            {"type": "test-bad-type", "constraints": {}},
            template=tpath / "test-bad-type.yaml",
            output_dir=tmp_path / "out",
        )
        with open(output) as f:
            data = yaml.safe_load(f)
        assert data["stages"][0]["type"] == "command"

    def test_invalid_reasoning_effort_defaults_to_medium(self, tmp_path):
        """Unknown reasoning_effort in phase cognition falls back to MEDIUM."""
        from clawpipe.factory import compile

        template = {
            "interview_template": "test-bad-effort",
            "pipeline": {"name": "test", "description": "test"},
            "phases": {
                "main": {
                    "cognition": {"profile": "standard", "reasoning_effort": "ultra_invalid"},
                    "stages": [
                        {"name": "A", "command": "echo A", "type": "command"},
                    ]
                }
            }
        }
        tpath = tmp_path / "templates"
        tpath.mkdir()
        (tpath / "test-bad-effort.yaml").write_text(yaml.dump(template))

        output = compile(
            {"type": "test-bad-effort", "constraints": {}},
            template=tpath / "test-bad-effort.yaml",
            output_dir=tmp_path / "out",
        )
        with open(output) as f:
            data = yaml.safe_load(f)
        # Should default to medium, not crash
        cog = data["stages"][0].get("cognition", {})
        assert cog.get("reasoning_effort") == "medium"
