"""Unit tests for campaign-newsletter ClawPipe factory template."""
import pytest
import yaml
from pathlib import Path

FIXTURES = Path(__file__).parent.parent / "fixtures"


class TestNewsletterCompile:
    """T004: Compile newsletter from interview YAML."""

    def test_compile_from_interview_yaml(self, tmp_path):
        from clawpipe.factory import compile
        output = compile(FIXTURES / "interview-output-newsletter.yaml", output_dir=tmp_path)
        assert output.exists()
        with open(output) as f:
            data = yaml.safe_load(f)
        assert len(data["stages"]) == 7
        # Variables should be resolved
        stage_names = [s["name"] for s in data["stages"]]
        assert "write-copy" in stage_names
        assert "approval" in stage_names
        # Check topic variable resolved in commands
        write_copy = next(s for s in data["stages"] if s["name"] == "write-copy")
        assert "Spring Equinox" in write_copy["command"]

    def test_compile_from_dict(self, tmp_path):
        """T005: Compile from dict intent with explicit template.

        Dict input mode requires variables passed explicitly or nested under
        an 'answers' key — top-level dict keys are not auto-promoted to
        substitution context (only intent.get('answers', {}) is used).
        Use the 'variables' kwarg to supply substitution values.
        """
        from clawpipe.factory import compile
        output = compile(
            {"type": "campaign-newsletter"},
            template="campaign-newsletter",
            output_dir=tmp_path,
            variables={"topic": "Full Moon Ceremony", "send_date": "2026-05-01",
                       "campaign_slug": "full-moon"},
        )
        assert output.exists()
        with open(output) as f:
            data = yaml.safe_load(f)
        assert len(data["stages"]) == 7
        write_copy = next(s for s in data["stages"] if s["name"] == "write-copy")
        assert "Full Moon Ceremony" in write_copy["command"]

    def test_pipeline_name_includes_slug(self, tmp_path):
        from clawpipe.factory import compile
        output = compile(FIXTURES / "interview-output-newsletter.yaml", output_dir=tmp_path)
        with open(output) as f:
            data = yaml.safe_load(f)
        assert "spring-equinox" in data["pipeline"]["name"]

    def test_minimal_fixture_compiles(self, tmp_path):
        from clawpipe.factory import compile
        output = compile(FIXTURES / "interview-output-newsletter-minimal.yaml", output_dir=tmp_path)
        assert output.exists()
        with open(output) as f:
            data = yaml.safe_load(f)
        assert len(data["stages"]) == 7


class TestNewsletterParallelism:
    """T006: write-copy and extract-brand should be parallel."""

    def test_parallel_creation_stages(self, tmp_path):
        from clawpipe.factory import compile
        output = compile(FIXTURES / "interview-output-newsletter.yaml", output_dir=tmp_path)
        with open(output) as f:
            data = yaml.safe_load(f)
        stages = {s["name"]: s for s in data["stages"]}
        assert stages["write-copy"]["parallel"] is True
        assert stages["extract-brand"]["parallel"] is True
        assert stages["build-email-html"]["parallel"] is False  # depends on both

    def test_dag_structure(self, tmp_path):
        from clawpipe.factory import compile
        output = compile(FIXTURES / "interview-output-newsletter.yaml", output_dir=tmp_path)
        with open(output) as f:
            data = yaml.safe_load(f)
        stages = {s["name"]: s for s in data["stages"]}
        # build-email-html depends on both parallel stages
        assert "write-copy" in stages["build-email-html"].get("depends_on", [])
        assert "extract-brand" in stages["build-email-html"].get("depends_on", [])
        # brand-gate depends on build-email-html
        assert "build-email-html" in stages["brand-gate"].get("depends_on", [])
        # approval depends on brand-gate
        assert "brand-gate" in stages["approval"].get("depends_on", [])


class TestNewsletterApproval:
    """T007: Approval gate and conditional publish stages."""

    def test_approval_stage_type(self, tmp_path):
        from clawpipe.factory import compile
        output = compile(FIXTURES / "interview-output-newsletter.yaml", output_dir=tmp_path)
        with open(output) as f:
            data = yaml.safe_load(f)
        approval = next(s for s in data["stages"] if s["name"] == "approval")
        assert approval["type"] == "approval"

    def test_publish_stages_have_condition(self, tmp_path):
        from clawpipe.factory import compile
        output = compile(FIXTURES / "interview-output-newsletter.yaml", output_dir=tmp_path)
        with open(output) as f:
            data = yaml.safe_load(f)
        stages = {s["name"]: s for s in data["stages"]}
        assert stages["record-create"].get("condition") == "$approval.approved"
        assert stages["batch-copy"].get("condition") == "$approval.approved"

    def test_publish_stages_depend_on_approval(self, tmp_path):
        from clawpipe.factory import compile
        output = compile(FIXTURES / "interview-output-newsletter.yaml", output_dir=tmp_path)
        with open(output) as f:
            data = yaml.safe_load(f)
        stages = {s["name"]: s for s in data["stages"]}
        assert "approval" in stages["record-create"].get("depends_on", [])
        assert "approval" in stages["batch-copy"].get("depends_on", [])


class TestNewsletterContracts:
    """T008: Output contracts on write-copy and build-email-html."""

    def test_write_copy_contract_serialized(self, tmp_path):
        from clawpipe.factory import compile
        output = compile(FIXTURES / "interview-output-newsletter.yaml", output_dir=tmp_path)
        contracts_dir = tmp_path / "contracts"
        assert contracts_dir.exists()
        contract = contracts_dir / "write-copy-contract.yaml"
        assert contract.exists()
        with open(contract) as f:
            data = yaml.safe_load(f)
        assert "subject" in data.get("required_keys", [])
        assert "preview_text" in data.get("required_keys", [])
        assert "body" in data.get("required_keys", [])
        assert "cta" in data.get("required_keys", [])

    def test_build_email_html_contract_serialized(self, tmp_path):
        from clawpipe.factory import compile
        output = compile(FIXTURES / "interview-output-newsletter.yaml", output_dir=tmp_path)
        contracts_dir = tmp_path / "contracts"
        contract = contracts_dir / "build-email-html-contract.yaml"
        assert contract.exists()
        with open(contract) as f:
            data = yaml.safe_load(f)
        assert "html" in data.get("required_keys", [])
        assert "plain_text" in data.get("required_keys", [])


class TestNewsletterCognition:
    """T009: Cognition profiles per phase."""

    def test_creation_stages_have_extended_cognition(self, tmp_path):
        from clawpipe.factory import compile
        output = compile(FIXTURES / "interview-output-newsletter.yaml", output_dir=tmp_path)
        with open(output) as f:
            data = yaml.safe_load(f)
        stages = {s["name"]: s for s in data["stages"]}
        assert stages["write-copy"].get("cognition", {}).get("profile") == "extended"
        assert stages["extract-brand"].get("cognition", {}).get("profile") == "extended"

    def test_production_stages_have_standard_cognition(self, tmp_path):
        from clawpipe.factory import compile
        output = compile(FIXTURES / "interview-output-newsletter.yaml", output_dir=tmp_path)
        with open(output) as f:
            data = yaml.safe_load(f)
        stages = {s["name"]: s for s in data["stages"]}
        assert stages["build-email-html"].get("cognition", {}).get("profile") == "standard"

    def test_publish_stages_have_simple_cognition(self, tmp_path):
        from clawpipe.factory import compile
        output = compile(FIXTURES / "interview-output-newsletter.yaml", output_dir=tmp_path)
        with open(output) as f:
            data = yaml.safe_load(f)
        stages = {s["name"]: s for s in data["stages"]}
        assert stages["record-create"].get("cognition", {}).get("profile") == "simple"
        assert stages["batch-copy"].get("cognition", {}).get("profile") == "simple"

    def test_cognition_resolution_with_registry(self, tmp_path):
        from clawpipe.factory import compile
        registry = {
            "extended": {"model": "claude-opus-4-6", "reasoning_effort": "high"},
            "standard": {"model": "claude-sonnet-4-6"},
            "simple": {"model": "claude-haiku-4-5", "reasoning_effort": "low"},
        }
        output = compile(
            FIXTURES / "interview-output-newsletter.yaml",
            output_dir=tmp_path,
            cognition_registry=registry,
        )
        with open(output) as f:
            data = yaml.safe_load(f)
        stages = {s["name"]: s for s in data["stages"]}
        assert stages["write-copy"].get("model") == "claude-opus-4-6"
        assert stages["record-create"].get("model") == "claude-haiku-4-5"


class TestNewsletterStageCount:
    """T010: Stage inventory — all 7 expected stages present."""

    EXPECTED_STAGES = [
        "write-copy",
        "extract-brand",
        "build-email-html",
        "brand-gate",
        "approval",
        "record-create",
        "batch-copy",
    ]

    def test_all_seven_stages_present(self, tmp_path):
        from clawpipe.factory import compile
        output = compile(FIXTURES / "interview-output-newsletter.yaml", output_dir=tmp_path)
        with open(output) as f:
            data = yaml.safe_load(f)
        stage_names = [s["name"] for s in data["stages"]]
        for expected in self.EXPECTED_STAGES:
            assert expected in stage_names, f"Missing stage: {expected}"

    def test_exactly_seven_stages(self, tmp_path):
        from clawpipe.factory import compile
        output = compile(FIXTURES / "interview-output-newsletter.yaml", output_dir=tmp_path)
        with open(output) as f:
            data = yaml.safe_load(f)
        assert len(data["stages"]) == 7

    def test_stage_names_from_dict_intent(self, tmp_path):
        from clawpipe.factory import compile
        output = compile(
            {"type": "campaign-newsletter", "campaign_slug": "test-slug"},
            template="campaign-newsletter",
            output_dir=tmp_path,
        )
        with open(output) as f:
            data = yaml.safe_load(f)
        stage_names = [s["name"] for s in data["stages"]]
        for expected in self.EXPECTED_STAGES:
            assert expected in stage_names, f"Missing stage: {expected}"

    def test_build_email_html_references_artifact_inputs(self, tmp_path):
        """build-email-html command references prior stage artifacts."""
        from clawpipe.factory import compile
        output = compile(FIXTURES / "interview-output-newsletter.yaml", output_dir=tmp_path)
        with open(output) as f:
            data = yaml.safe_load(f)
        build_stage = next(s for s in data["stages"] if s["name"] == "build-email-html")
        assert "$CLAWPIPE_ARTIFACTS/write-copy/output.yaml" in build_stage["command"]
        assert "$CLAWPIPE_ARTIFACTS/extract-brand/output.yaml" in build_stage["command"]
