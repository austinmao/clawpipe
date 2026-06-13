import json

import pytest
import yaml

from clawpipe.contracts import (
    extract_meaningful_content,
    verify_output_contract,
    verify_output_format,
    verify_required_keys,
)
from clawpipe.config import load_config
from clawpipe.models import OutputContractInline


class TestInlineContractPreserved:
    """codex-gate H3: an inline output_contract dict must survive load_config.

    Earlier code flattened {required_keys:[...]} to a comma-joined string, which
    silently disabled required_keys enforcement (the runner then mis-read the
    string as a file path).
    """

    def _write(self, tmp_path, contract):
        cfg = {
            "pipeline": {"name": "oc", "version": "1.0"},
            "paths": {},
            "stages": [
                {"name": "s1", "command": "echo hi", "type": "command",
                 "output_contract": contract},
            ],
        }
        p = tmp_path / "oc.yaml"
        p.write_text(yaml.dump(cfg))
        return p

    def test_required_keys_dict_preserved(self, tmp_path):
        cfg = load_config(self._write(tmp_path, {"required_keys": ["colors", "tone"]}))
        oc = cfg.stages[0].output_contract
        assert isinstance(oc, dict)
        assert oc["required_keys"] == ["colors", "tone"]

    def test_empty_contract_normalised_to_none(self, tmp_path):
        cfg = load_config(self._write(tmp_path, {}))
        assert cfg.stages[0].output_contract is None

    def test_string_path_contract_unchanged(self, tmp_path):
        cfg = load_config(self._write(tmp_path, "contracts/s1.yaml"))
        assert cfg.stages[0].output_contract == "contracts/s1.yaml"


class TestExtractMeaningfulContent:
    def test_plain_text_passthrough(self):
        assert extract_meaningful_content("hello") == "hello"

    def test_json_envelope_payloads(self):
        raw = json.dumps({"result": {"payloads": [{"text": "actual"}]}})
        assert extract_meaningful_content(raw) == "actual"

    def test_json_envelope_text(self):
        raw = json.dumps({"result": {"text": "actual"}})
        assert extract_meaningful_content(raw) == "actual"

    def test_payloads_takes_priority_over_text(self):
        raw = json.dumps({"result": {"payloads": [{"text": "from_payloads"}], "text": "from_text"}})
        assert extract_meaningful_content(raw) == "from_payloads"

    def test_invalid_json_passthrough(self):
        raw = "{not valid json"
        assert extract_meaningful_content(raw) == raw

    def test_empty_payloads_list_falls_through_to_text(self):
        raw = json.dumps({"result": {"payloads": [], "text": "fallback"}})
        assert extract_meaningful_content(raw) == "fallback"

    def test_non_envelope_json_object_passthrough(self):
        raw = json.dumps({"key": "value"})
        assert extract_meaningful_content(raw) == raw

    def test_plain_yaml_passthrough(self):
        raw = "subject: hello\nbody: world"
        assert extract_meaningful_content(raw) == raw


class TestVerifyOutputFormat:
    def test_valid_yaml(self):
        assert verify_output_format("key: value", "yaml") == []

    def test_invalid_yaml(self):
        violations = verify_output_format("{{invalid", "yaml")
        assert len(violations) == 1
        assert "yaml" in violations[0]

    def test_text_always_passes(self):
        assert verify_output_format("anything at all", "text") == []

    def test_text_format_with_empty_string(self):
        assert verify_output_format("", "text") == []

    def test_valid_json(self):
        assert verify_output_format('{"key": "value"}', "json") == []

    def test_invalid_json(self):
        violations = verify_output_format("not json", "json")
        assert len(violations) == 1
        assert "json" in violations[0]

    def test_tsx_with_tags(self):
        assert verify_output_format("<div>Hello</div>", "tsx") == []

    def test_tsx_missing_tags(self):
        violations = verify_output_format("just plain text", "tsx")
        assert len(violations) == 1
        assert "tsx" in violations[0]

    def test_valid_html(self):
        assert verify_output_format("<!DOCTYPE html><html><body>ok</body></html>", "html") == []

    def test_invalid_html(self):
        violations = verify_output_format('{"key": "value"}', "html")
        assert len(violations) == 1
        assert "does not appear to be HTML" in violations[0]

    def test_unknown_format(self):
        violations = verify_output_format("content", "csv")
        assert len(violations) == 1
        assert "csv" in violations[0]

    def test_scalar_yaml_passes(self):
        assert verify_output_format("Done.", "yaml") == []

    def test_json_envelope_unwrapped_before_format_check(self):
        raw = json.dumps({"result": {"text": "key: value"}})
        assert verify_output_format(raw, "yaml") == []


class TestVerifyRequiredKeys:
    def test_all_keys_present(self):
        content = "subject: test\nbody: hello\ncta: click"
        assert verify_required_keys(content, ["subject", "body", "cta"]) == []

    def test_missing_key(self):
        content = "subject: test\ncta: click"
        violations = verify_required_keys(content, ["subject", "body", "cta"])
        assert len(violations) == 1
        assert "body" in violations[0]

    def test_multiple_missing_keys(self):
        content = "subject: test"
        violations = verify_required_keys(content, ["subject", "body", "cta"])
        assert len(violations) == 1
        assert "body" in violations[0]
        assert "cta" in violations[0]

    def test_empty_required_keys(self):
        content = "subject: test"
        assert verify_required_keys(content, []) == []

    def test_non_dict_yaml(self):
        violations = verify_required_keys("- item1\n- item2", ["key"])
        assert len(violations) == 1
        assert "mapping" in violations[0]

    def test_invalid_yaml(self):
        violations = verify_required_keys("{{bad", ["key"])
        assert len(violations) == 1
        assert "YAML" in violations[0]

    def test_json_envelope_unwrapped_before_key_check(self):
        inner = "subject: test\nbody: hello"
        raw = json.dumps({"result": {"text": inner}})
        assert verify_required_keys(raw, ["subject", "body"]) == []


class TestVerifyOutputContract:
    def test_file_not_found(self, tmp_path):
        violations = verify_output_contract(str(tmp_path / "missing.yaml"), None, None)
        assert len(violations) == 1
        assert "not found" in violations[0]

    def test_empty_file(self, tmp_path):
        f = tmp_path / "out.yaml"
        f.write_text("   ")
        violations = verify_output_contract(str(f), None, None)
        assert len(violations) == 1
        assert "empty" in violations[0]

    def test_valid_output_no_contract(self, tmp_path):
        f = tmp_path / "out.yaml"
        f.write_text("key: value")
        assert verify_output_contract(str(f), None, None) == []

    def test_format_check_fails_fast(self, tmp_path):
        f = tmp_path / "out.yaml"
        f.write_text("{{invalid yaml")
        contract = OutputContractInline(required_keys=["subject"])
        violations = verify_output_contract(str(f), contract, "yaml")
        assert len(violations) == 1
        assert "yaml" in violations[0]

    def test_required_keys_checked_after_format_passes(self, tmp_path):
        f = tmp_path / "out.yaml"
        f.write_text("title: hello")
        contract = OutputContractInline(required_keys=["title", "body"])
        violations = verify_output_contract(str(f), contract, "yaml")
        assert len(violations) == 1
        assert "body" in violations[0]

    def test_all_checks_pass(self, tmp_path):
        f = tmp_path / "out.yaml"
        f.write_text("title: hello\nbody: world")
        contract = OutputContractInline(required_keys=["title", "body"])
        assert verify_output_contract(str(f), contract, "yaml") == []

    def test_no_format_no_contract_valid_file(self, tmp_path):
        f = tmp_path / "out.txt"
        f.write_text("some output")
        assert verify_output_contract(str(f), None, None) == []
