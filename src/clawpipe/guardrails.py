"""Pre-execution safety guardrails for ClawPipe pipelines.

Handles: expression parsing, context variable lookup, comparison evaluation,
on_fail action dispatch, and scope-based filtering.
"""

from __future__ import annotations

import operator
import re

from clawpipe.models import Guardrail, GuardrailOnFail, GuardrailScope

# ---------------------------------------------------------------------------
# Operator registry
# ---------------------------------------------------------------------------

_OPERATORS: dict[str, object] = {
    "<=": operator.le,
    ">=": operator.ge,
    "<": operator.lt,
    ">": operator.gt,
    "==": operator.eq,
    "!=": operator.ne,
}

# Regex: variable_name  op  numeric_or_string_value
# Matches patterns like: contact_count <= 10000
_CHECK_RE = re.compile(
    r"^\s*(\w+)\s*(<=|>=|<|>|==|!=)\s*(.+?)\s*$"
)


# ---------------------------------------------------------------------------
# Expression evaluation helpers
# ---------------------------------------------------------------------------


def _parse_check(expression: str) -> tuple[str, str, str]:
    """Parse a check expression into (variable, operator, value).

    Args:
        expression: A string like ``"contact_count <= 10000"``.

    Returns:
        A 3-tuple of (variable_name, operator_str, raw_value).

    Raises:
        ValueError: If the expression does not match the expected format.
    """
    match = _CHECK_RE.match(expression)
    if not match:
        raise ValueError(
            f"Invalid guardrail check expression: '{expression}'. "
            "Expected format: 'variable operator value' "
            "(e.g., 'contact_count <= 10000')"
        )
    return match.group(1), match.group(2), match.group(3)


def _coerce_value(raw: str) -> int | float | str:
    """Coerce a string value to int, float, or leave as str."""
    try:
        return int(raw)
    except ValueError:
        pass
    try:
        return float(raw)
    except ValueError:
        pass
    return raw.strip("'\"")


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def evaluate_guardrail(guardrail: Guardrail, context: dict) -> dict:
    """Evaluate a single guardrail against a context dict.

    Parses the guardrail's ``check`` expression (e.g. ``"contact_count <= 10000"``),
    looks up the variable in *context*, and compares using the operator.

    Args:
        guardrail: The guardrail to evaluate.
        context: Runtime context dict containing variable values.

    Returns:
        A dict with keys: ``name``, ``passed``, ``check``, ``on_fail``.

    Raises:
        ValueError: If the check expression is malformed or the variable
                    is missing from context.
    """
    variable, op_str, raw_value = _parse_check(guardrail.check)

    if variable not in context:
        raise ValueError(
            f"Guardrail '{guardrail.name}': variable '{variable}' "
            f"not found in context"
        )

    actual = context[variable]
    expected = _coerce_value(raw_value)
    compare_fn = _OPERATORS[op_str]
    passed = bool(compare_fn(actual, expected))

    return {
        "name": guardrail.name,
        "passed": passed,
        "check": guardrail.check,
        "on_fail": guardrail.on_fail.value,
    }


def evaluate_all_guardrails(
    guardrails: list[Guardrail],
    context: dict,
    scope: GuardrailScope,
) -> list[dict]:
    """Evaluate all guardrails matching *scope* against the given context.

    Args:
        guardrails: Full list of guardrails to filter and evaluate.
        context: Runtime context dict.
        scope: Only guardrails with this scope will be evaluated.

    Returns:
        A list of evaluation result dicts (one per matching guardrail).
    """
    results: list[dict] = []
    for g in guardrails:
        if g.scope == scope:
            results.append(evaluate_guardrail(g, context))
    return results


def execute_on_fail(guardrail: Guardrail, result: dict) -> str:
    """Execute the on_fail action for a guardrail that did not pass.

    Args:
        guardrail: The guardrail whose on_fail action to execute.
        result: The evaluation result dict (from ``evaluate_guardrail``).

    Returns:
        A status string: ``"approval_required"`` or ``"warning_logged"``.

    Raises:
        ValueError: If the on_fail action is ``"block"``.
    """
    if guardrail.on_fail == GuardrailOnFail.BLOCK:
        raise ValueError(f"GUARDRAIL_BLOCKED: {guardrail.name}")

    if guardrail.on_fail == GuardrailOnFail.REQUIRE_APPROVAL:
        return "approval_required"

    # GuardrailOnFail.WARN
    return "warning_logged"
