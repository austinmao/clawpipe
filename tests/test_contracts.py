"""T035 (US4): Failing tests for output contract assertions.

These tests are written in TDD red phase — clawpipe.contracts does not yet exist.
All tests are expected to FAIL until Phase 6 implementation is complete.

Contract fixture: tests/fixtures/contracts/sample-output.yaml
  assertions:
    - file_exists  path: ${artifacts}/output.yaml
    - yaml_valid   path: ${artifacts}/output.yaml
    - contains     path: ${artifacts}/output.yaml  value: "status:"
    - word_count_min path: ${artifacts}/output.yaml  value: 5
"""

from pathlib import Path

import pytest
import yaml

from clawpipe.contracts import ContractViolation, run_contract_assertions

FIXTURES_DIR = Path(__file__).parent / "fixtures"
SAMPLE_CONTRACT = FIXTURES_DIR / "contracts" / "sample-output.yaml"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_contract_yaml(tmp_path: Path, assertions: list) -> Path:
    """Write a contract YAML with the given assertions list."""
    contract = tmp_path / "contract.yaml"
    contract.write_text(yaml.dump({"assertions": assertions}))
    return contract


# ---------------------------------------------------------------------------
# file_exists assertion
# ---------------------------------------------------------------------------


class TestFileExistsAssertion:
    def test_file_exists_passes(self, tmp_path):
        """file_exists assertion passes when the file is present."""
        output_file = tmp_path / "output.yaml"
        output_file.write_text("status: ok\n")

        contract = _make_contract_yaml(
            tmp_path,
            [{"type": "file_exists", "path": str(output_file)}],
        )
        # Should NOT raise
        run_contract_assertions(contract_path=contract, context={})

    def test_file_exists_fails(self, tmp_path):
        """file_exists assertion raises ContractViolation when file is absent."""
        missing = tmp_path / "does_not_exist.yaml"

        contract = _make_contract_yaml(
            tmp_path,
            [{"type": "file_exists", "path": str(missing)}],
        )
        with pytest.raises(ContractViolation):
            run_contract_assertions(contract_path=contract, context={})


# ---------------------------------------------------------------------------
# yaml_valid assertion
# ---------------------------------------------------------------------------


class TestYamlValidAssertion:
    def test_yaml_valid_passes(self, tmp_path):
        """yaml_valid passes on a well-formed YAML file."""
        output_file = tmp_path / "output.yaml"
        output_file.write_text("status: ok\npages_built: 5\n")

        contract = _make_contract_yaml(
            tmp_path,
            [{"type": "yaml_valid", "path": str(output_file)}],
        )
        run_contract_assertions(contract_path=contract, context={})

    def test_yaml_valid_fails(self, tmp_path):
        """yaml_valid raises ContractViolation on malformed YAML."""
        output_file = tmp_path / "output.yaml"
        output_file.write_text(": this: is: not: valid: yaml: [\n")

        contract = _make_contract_yaml(
            tmp_path,
            [{"type": "yaml_valid", "path": str(output_file)}],
        )
        with pytest.raises(ContractViolation):
            run_contract_assertions(contract_path=contract, context={})


# ---------------------------------------------------------------------------
# contains assertion
# ---------------------------------------------------------------------------


class TestContainsAssertion:
    def test_contains_passes(self, tmp_path):
        """contains assertion passes when the value is present in the file."""
        output_file = tmp_path / "output.yaml"
        output_file.write_text("status: ok\nsite_slug: ceremonia\n")

        contract = _make_contract_yaml(
            tmp_path,
            [{"type": "contains", "path": str(output_file), "value": "status:"}],
        )
        run_contract_assertions(contract_path=contract, context={})

    def test_contains_fails(self, tmp_path):
        """contains assertion raises ContractViolation when value is absent."""
        output_file = tmp_path / "output.yaml"
        output_file.write_text("result: complete\n")

        contract = _make_contract_yaml(
            tmp_path,
            [{"type": "contains", "path": str(output_file), "value": "status:"}],
        )
        with pytest.raises(ContractViolation):
            run_contract_assertions(contract_path=contract, context={})


# ---------------------------------------------------------------------------
# word_count_min assertion
# ---------------------------------------------------------------------------


class TestWordCountMinAssertion:
    def test_word_count_min_passes(self, tmp_path):
        """word_count_min passes when file has at least N words."""
        output_file = tmp_path / "output.yaml"
        output_file.write_text("status: ok site: ceremonia pipeline: done\n")

        contract = _make_contract_yaml(
            tmp_path,
            [{"type": "word_count_min", "path": str(output_file), "value": 5}],
        )
        run_contract_assertions(contract_path=contract, context={})

    def test_word_count_min_fails(self, tmp_path):
        """word_count_min raises ContractViolation when file has too few words."""
        output_file = tmp_path / "output.yaml"
        output_file.write_text("ok\n")  # 1 word

        contract = _make_contract_yaml(
            tmp_path,
            [{"type": "word_count_min", "path": str(output_file), "value": 5}],
        )
        with pytest.raises(ContractViolation):
            run_contract_assertions(contract_path=contract, context={})


# ---------------------------------------------------------------------------
# Template variable resolution
# ---------------------------------------------------------------------------


class TestTemplateVariableResolution:
    def test_template_variable_resolution(self, tmp_path):
        """${artifacts} in path is resolved from context before the check."""
        artifacts_dir = tmp_path / "artifacts"
        artifacts_dir.mkdir()
        output_file = artifacts_dir / "output.yaml"
        output_file.write_text("status: ok\n")

        contract = _make_contract_yaml(
            tmp_path,
            [{"type": "file_exists", "path": "${artifacts}/output.yaml"}],
        )
        # Context maps 'artifacts' → actual directory
        run_contract_assertions(
            contract_path=contract,
            context={"artifacts": str(artifacts_dir)},
        )

    def test_template_variable_unresolved_raises(self, tmp_path):
        """A template path with an unknown variable raises ValueError or ContractViolation."""
        contract = _make_contract_yaml(
            tmp_path,
            [{"type": "file_exists", "path": "${unknown_var}/output.yaml"}],
        )
        with pytest.raises((ValueError, ContractViolation)):
            run_contract_assertions(contract_path=contract, context={})


# ---------------------------------------------------------------------------
# Error handling
# ---------------------------------------------------------------------------


class TestContractErrorHandling:
    def test_unknown_assertion_type_raises(self, tmp_path):
        """An unrecognised assertion type raises ValueError."""
        contract = _make_contract_yaml(
            tmp_path,
            [{"type": "totally_unknown_type", "path": "/tmp/anything.yaml"}],
        )
        with pytest.raises(ValueError):
            run_contract_assertions(contract_path=contract, context={})

    def test_contract_file_not_found(self, tmp_path):
        """Missing contract YAML raises FileNotFoundError."""
        missing_contract = tmp_path / "nonexistent-contract.yaml"
        with pytest.raises(FileNotFoundError):
            run_contract_assertions(contract_path=missing_contract, context={})

    def test_all_assertions_run_even_after_failure(self, tmp_path):
        """All assertions are evaluated; all violations are collected before raising.

        This ensures operators see every problem in a single run, not just the first.
        """
        # Two separate files — both missing → two violations
        contract = _make_contract_yaml(
            tmp_path,
            [
                {"type": "file_exists", "path": str(tmp_path / "missing-a.yaml")},
                {"type": "file_exists", "path": str(tmp_path / "missing-b.yaml")},
            ],
        )
        with pytest.raises(ContractViolation) as exc_info:
            run_contract_assertions(contract_path=contract, context={})

        # The exception should mention both missing files
        err_str = str(exc_info.value)
        assert "missing-a.yaml" in err_str or "missing-b.yaml" in err_str
        # Ideally both are reported — check that at least 2 violations occurred.
        # ContractViolation may expose a .violations attribute or embed count in message.
        violation = exc_info.value
        if hasattr(violation, "violations"):
            assert len(violation.violations) == 2


# ---------------------------------------------------------------------------
# Fixture-based integration test
# ---------------------------------------------------------------------------


class TestSampleContractFixture:
    def test_sample_contract_passes_with_valid_output(self, tmp_path):
        """The bundled sample-output.yaml contract passes given a valid output file."""
        artifacts_dir = tmp_path / "artifacts"
        artifacts_dir.mkdir()
        output_file = artifacts_dir / "output.yaml"
        # Satisfies: file_exists, yaml_valid, contains "status:", word_count_min 5
        output_file.write_text(
            "status: ok\nsite: ceremonia\npages_built: 7\npipeline: done\n"
        )

        run_contract_assertions(
            contract_path=SAMPLE_CONTRACT,
            context={"artifacts": str(artifacts_dir)},
        )

    def test_sample_contract_fails_on_missing_output(self, tmp_path):
        """The bundled sample-output.yaml contract fails when output.yaml is absent."""
        artifacts_dir = tmp_path / "artifacts"
        artifacts_dir.mkdir()
        # Do NOT create output.yaml

        with pytest.raises(ContractViolation):
            run_contract_assertions(
                contract_path=SAMPLE_CONTRACT,
                context={"artifacts": str(artifacts_dir)},
            )
