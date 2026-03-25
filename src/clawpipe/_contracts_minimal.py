"""Standalone contract assertion fallback for clawpipe.

Used when the full clawpipe package is not available (e.g., standalone pip
install without the OpenClaw monorepo).

~100 LOC: same interface as contracts.py but depends only on stdlib + PyYAML.
No pydantic, no monorepo modules.

Supports: file_exists, yaml_valid, contains, word_count_min
Non-fail-fast: collects all violations before raising.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml


class ContractViolation(Exception):
    """Raised when one or more contract assertions fail.

    Attributes:
        assertion_type: Type of the failing assertion (or "multiple").
        path: Path related to the failing assertion.
        violations: List of individual ContractViolation instances when
                    multiple assertions fail.
    """

    def __init__(
        self,
        message: str,
        assertion_type: str,
        path: str,
        violations: list["ContractViolation"] | None = None,
    ) -> None:
        super().__init__(message)
        self.assertion_type = assertion_type
        self.path = path
        self.violations: list[ContractViolation] = violations or []


_TEMPLATE_VAR_RE = re.compile(r"\$\{([^}]+)\}")

_KNOWN_ASSERTION_TYPES = {"file_exists", "yaml_valid", "contains", "word_count_min"}


def _resolve_path(template: str, context: dict[str, str]) -> str:
    """Resolve ${var} references in a path template using context values."""

    def replace(match: re.Match) -> str:  # type: ignore[type-arg]
        key = match.group(1)
        if key in context:
            return context[key]
        # Return the original placeholder — unresolved vars cause assertion failure
        return match.group(0)

    return _TEMPLATE_VAR_RE.sub(replace, template)


def _run_assertion(
    assertion: dict[str, Any], context: dict[str, str]
) -> "ContractViolation | None":
    """Run a single assertion.

    Returns:
        ContractViolation if the assertion fails, None if it passes.

    Raises:
        ValueError: If the assertion type is unknown.
    """
    assertion_type = assertion.get("type")

    if assertion_type not in _KNOWN_ASSERTION_TYPES:
        raise ValueError(
            f"Unknown assertion type: {assertion_type!r}. "
            f"Expected one of: {', '.join(sorted(_KNOWN_ASSERTION_TYPES))}"
        )

    raw_path = assertion.get("path", "")
    resolved = _resolve_path(raw_path, context)

    # Check for unresolved template variables
    if _TEMPLATE_VAR_RE.search(resolved):
        return ContractViolation(
            f"Unresolved template variable in path: {resolved!r}",
            assertion_type=assertion_type,
            path=resolved,
        )

    path = Path(resolved)

    if assertion_type == "file_exists":
        if not path.exists():
            return ContractViolation(
                f"file_exists: file not found: {resolved}",
                assertion_type="file_exists",
                path=resolved,
            )
        return None

    elif assertion_type == "yaml_valid":
        if not path.exists():
            return ContractViolation(
                f"yaml_valid: file not found: {resolved}",
                assertion_type="yaml_valid",
                path=resolved,
            )
        try:
            with open(path) as f:
                yaml.safe_load(f)
        except yaml.YAMLError as e:
            return ContractViolation(
                f"yaml_valid: invalid YAML in {resolved}: {e}",
                assertion_type="yaml_valid",
                path=resolved,
            )
        return None

    elif assertion_type == "contains":
        value = assertion.get("value", "")
        if not path.exists():
            return ContractViolation(
                f"contains: file not found: {resolved}",
                assertion_type="contains",
                path=resolved,
            )
        text = path.read_text()
        if value not in text:
            return ContractViolation(
                f"contains: {resolved!r} does not contain {value!r}",
                assertion_type="contains",
                path=resolved,
            )
        return None

    elif assertion_type == "word_count_min":
        min_words = int(assertion.get("value", 0))
        if not path.exists():
            return ContractViolation(
                f"word_count_min: file not found: {resolved}",
                assertion_type="word_count_min",
                path=resolved,
            )
        text = path.read_text()
        word_count = len(text.split())
        if word_count < min_words:
            return ContractViolation(
                f"word_count_min: {resolved} has {word_count} words, expected >= {min_words}",
                assertion_type="word_count_min",
                path=resolved,
            )
        return None

    # Should not reach here due to the check at the top
    return None


def run_contract_assertions(
    contract_path: "str | Path",
    context: dict[str, str],
) -> None:
    """Run all assertions defined in a contract YAML file.

    All assertions are evaluated before raising; violations are collected and
    reported together (non-fail-fast).

    Args:
        contract_path: Path to the contract YAML file.
        context: Dictionary of template variable values for path resolution.

    Raises:
        FileNotFoundError: If the contract YAML file does not exist.
        ValueError: If an unknown assertion type is encountered.
        ContractViolation: If one or more assertions fail. The exception
            contains all violations in its ``violations`` attribute and
            a summary message.
    """
    contract_path = Path(contract_path)
    if not contract_path.exists():
        raise FileNotFoundError(f"Contract file not found: {contract_path}")

    with open(contract_path) as f:
        contract = yaml.safe_load(f)

    assertions = contract.get("assertions", [])
    violations: list[ContractViolation] = []

    for assertion in assertions:
        # Validate type first — unknown type raises immediately (not collected)
        assertion_type = assertion.get("type")
        if assertion_type not in _KNOWN_ASSERTION_TYPES:
            raise ValueError(
                f"Unknown assertion type: {assertion_type!r}. "
                f"Expected one of: {', '.join(sorted(_KNOWN_ASSERTION_TYPES))}"
            )

        violation = _run_assertion(assertion, context)
        if violation is not None:
            violations.append(violation)

    if violations:
        messages = "\n".join(str(v) for v in violations)
        raise ContractViolation(
            f"{len(violations)} contract violation(s):\n{messages}",
            assertion_type="multiple",
            path=str(contract_path),
            violations=violations,
        )
