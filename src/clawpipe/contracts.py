"""Output contract assertion runner for ClawPipe pipeline stages.

v0.1.0 — file-based assertions (file_exists, yaml_valid, contains, word_count_min)
v0.8.0 — inline contract verification (required_keys, output_format, rubric scoring)
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

if TYPE_CHECKING:
    from clawpipe.models import OutputContractInline, RubricScore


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

    def replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key in context:
            return context[key]
        # Return the original placeholder — unresolved vars will cause assertion failure
        return match.group(0)

    return _TEMPLATE_VAR_RE.sub(replace, template)


def _run_assertion(
    assertion: dict[str, Any], context: dict[str, str]
) -> ContractViolation | None:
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
    contract_path: str | Path,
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


# ---------------------------------------------------------------------------
# v0.8.0 — Inline contract verification (agentic foundation)
# ---------------------------------------------------------------------------


def extract_meaningful_content(raw: str) -> str:
    """Extract meaningful text from potentially JSON-wrapped agent output.

    Handles the ``openclaw agent --json`` envelope format:
    ``{"result": {"payloads": [{"text": "..."}]}}`` or
    ``{"result": {"text": "..."}}``.

    Returns the extracted text, or the original string if not a JSON envelope.
    """
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            # Try openclaw agent --json envelope formats
            result = parsed.get("result")
            if isinstance(result, dict):
                payloads = result.get("payloads")
                if isinstance(payloads, list) and payloads:
                    text = payloads[0].get("text")
                    if text:
                        return str(text)
                text = result.get("text")
                if text:
                    return str(text)
    except (json.JSONDecodeError, IndexError, TypeError):
        pass
    return raw


def verify_output_format(content: str, expected_format: str) -> list[str]:
    """Verify content matches expected format after JSON envelope unwrapping.

    Args:
        content: Raw stage output content.
        expected_format: Expected format (yaml, json, text, tsx, html).

    Returns:
        List of violation strings (empty means pass).
    """
    # Unwrap JSON envelopes first
    unwrapped = extract_meaningful_content(content)

    if expected_format == "text":
        return []

    if expected_format == "yaml":
        try:
            yaml.safe_load(unwrapped)
            return []
        except yaml.YAMLError as e:
            return [f"output_format=yaml: content is not valid YAML: {e}"]

    if expected_format == "json":
        try:
            json.loads(unwrapped)
            return []
        except json.JSONDecodeError as e:
            return [f"output_format=json: content is not valid JSON: {e}"]

    if expected_format == "tsx":
        if "<" in unwrapped and ">" in unwrapped:
            return []
        return ["output_format=tsx: content does not contain JSX-like tags"]

    if expected_format == "html":
        stripped = unwrapped.strip()
        if not stripped.startswith("<!") and "<html" not in stripped[:500].lower():
            return [
                "output_format=html: content does not appear to be HTML "
                f"(first 100 chars: {stripped[:100]!r})"
            ]
        return []

    return [f"output_format={expected_format}: unknown format"]


def validate_wireframe_output(wireframe: dict) -> None:
    """Validate a wireframe output dict against the spec-172 contract.

    Rules enforced (read-only; input is never mutated):
    1. Exactly one section with cta_weight == "primary".
    2. At least 2 sections with layout_type != "flat".
    3. scale_contrast >= 4.0.
    4. Every section_name in layout_architecture is present in funnel_map.

    Args:
        wireframe: Wireframe output dict with keys:
            - layout_architecture: list of section dicts
            - scale_contrast: float
            - funnel_map: dict mapping section_name -> funnel entry

    Raises:
        ContractViolation: If any rule is violated. The message lists all
            violations found so callers get the full picture at once.
    """
    layout_architecture: list[dict] = wireframe.get("layout_architecture", [])
    scale_contrast: float = wireframe.get("scale_contrast", 0.0)
    funnel_map: dict = wireframe.get("funnel_map", {})

    violations: list[str] = []

    # Rule 1 — exactly one primary CTA
    primary_count = sum(
        1 for s in layout_architecture if s.get("cta_weight") == "primary"
    )
    if primary_count != 1:
        violations.append(
            f"cta_weight: expected exactly 1 section with cta_weight='primary', "
            f"found {primary_count}"
        )

    # Rule 2 — at least 2 non-flat sections
    non_flat_count = sum(
        1 for s in layout_architecture if s.get("layout_type") != "flat"
    )
    if non_flat_count < 2:
        violations.append(
            f"layout_type: expected >= 2 non-flat sections, found {non_flat_count}"
        )

    # Rule 3 — scale_contrast >= 4.0
    if float(scale_contrast) < 4.0:
        violations.append(
            f"scale_contrast: expected >= 4.0, got {scale_contrast}"
        )

    # Rule 4 — every section_name present in funnel_map
    funnel_keys = set(funnel_map.keys())
    unmapped = [
        s["section_name"]
        for s in layout_architecture
        if s.get("section_name") not in funnel_keys
    ]
    if unmapped:
        violations.append(
            f"funnel_map: section(s) missing from funnel_map: {unmapped}"
        )

    if violations:
        raise ContractViolation(
            f"{len(violations)} wireframe contract violation(s):\n"
            + "\n".join(f"  - {v}" for v in violations),
            assertion_type="wireframe_output",
            path="",
        )


def verify_required_keys(content: str, required_keys: list[str]) -> list[str]:
    """Verify YAML content contains all required keys.

    Args:
        content: Raw stage output (may be JSON envelope wrapped).
        required_keys: Keys that must be present at the top level.

    Returns:
        List of violation strings (empty means pass).
    """
    unwrapped = extract_meaningful_content(content)

    try:
        parsed = yaml.safe_load(unwrapped)
    except yaml.YAMLError:
        return [
            f"required_keys: output is not valid YAML. Content preview: "
            f"{unwrapped[:200]!r}"
        ]

    if not isinstance(parsed, dict):
        return [
            f"required_keys: output is not a YAML mapping (got {type(parsed).__name__}). "
            f"Content preview: {unwrapped[:200]!r}"
        ]

    missing = [k for k in required_keys if k not in parsed]
    if missing:
        return [f"required_keys: missing keys: {missing}"]
    return []


def score_rubric(
    evaluator_output: dict[str, Any],
    rubric: dict[str, Any],
    pass_score: float = 80.0,
) -> "RubricScore":
    """Score evaluator output against rubric dimensions.

    Args:
        evaluator_output: Dict with dimension names as keys and scores (0-100) as values.
        rubric: Dict mapping dimension names to objects with ``weight`` attribute/key.
        pass_score: Minimum composite score to pass.

    Returns:
        RubricScore with per-dimension scores, weighted composite, and pass/fail.
    """
    from clawpipe.models import RubricScore

    dimension_scores: dict[str, float] = {}
    weighted_sum = 0.0

    for dim_name, dim_config in rubric.items():
        weight = dim_config.weight if hasattr(dim_config, "weight") else dim_config.get("weight", 0.0)
        score = float(evaluator_output.get(dim_name, 0.0))
        dimension_scores[dim_name] = score
        weighted_sum += weight * score

    composite = round(weighted_sum, 2)
    return RubricScore(
        dimension_scores=dimension_scores,
        composite=composite,
        passed=composite >= pass_score,
        pass_score=pass_score,
    )


def verify_output_contract(
    stage_output_path: str | Path,
    output_contract: "OutputContractInline | None",
    output_format: str | None = None,
) -> list[str]:
    """Run format + key + rubric verification on stage output.

    Verification order:
    1. output_format (if set)
    2. required_keys (if set)
    3. rubric scoring is NOT done here — it requires evaluator output,
       not the stage's own output. Rubric scoring is triggered separately.

    Args:
        stage_output_path: Path to the stage output file.
        output_contract: Parsed inline output contract (or None).
        output_format: Expected output format (or None).

    Returns:
        List of violation strings (empty means pass).
    """
    path = Path(stage_output_path)
    if not path.exists():
        return [f"stage_output file not found: {stage_output_path}"]

    content = path.read_text()
    if not content.strip():
        return ["stage_output file is empty"]

    violations: list[str] = []

    # 1. Format verification
    if output_format:
        violations.extend(verify_output_format(content, output_format))
        if violations:
            return violations  # fail fast on format — keys won't be meaningful

    # 2. Required keys verification
    if output_contract and output_contract.required_keys:
        violations.extend(verify_required_keys(content, output_contract.required_keys))

    return violations
