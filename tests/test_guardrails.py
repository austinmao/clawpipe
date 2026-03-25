"""Tests for US6 — Guardrail evaluation, scope filtering, and on_fail actions.

Covers: evaluate_guardrail (all operators), evaluate_all_guardrails
(scope filtering), execute_on_fail (block/require_approval/warn).
"""

import pytest

from clawpipe.guardrails import (
    evaluate_all_guardrails,
    evaluate_guardrail,
    execute_on_fail,
)
from clawpipe.models import Guardrail, GuardrailOnFail, GuardrailScope, GuardrailSeverity


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def contact_count_guardrail():
    """Guardrail: contact_count <= 10000 (block on fail)."""
    return Guardrail(
        name="max-contacts",
        check="contact_count <= 10000",
        on_fail=GuardrailOnFail.BLOCK,
        description="Limit contact count per run",
        severity=GuardrailSeverity.CRITICAL,
        scope=GuardrailScope.PRE_RUN,
    )


@pytest.fixture
def cost_guardrail():
    """Guardrail: estimated_cost < 50 (require_approval on fail)."""
    return Guardrail(
        name="cost-cap",
        check="estimated_cost < 50",
        on_fail=GuardrailOnFail.REQUIRE_APPROVAL,
        scope=GuardrailScope.PRE_RUN,
    )


@pytest.fixture
def warn_guardrail():
    """Guardrail: retry_count >= 0 (warn on fail)."""
    return Guardrail(
        name="retry-check",
        check="retry_count >= 0",
        on_fail=GuardrailOnFail.WARN,
        scope=GuardrailScope.PER_STAGE,
    )


@pytest.fixture
def pre_send_guardrail():
    """Guardrail scoped to pre_send."""
    return Guardrail(
        name="recipient-check",
        check="recipient_count > 0",
        on_fail=GuardrailOnFail.BLOCK,
        scope=GuardrailScope.PRE_SEND,
    )


# ---------------------------------------------------------------------------
# evaluate_guardrail — passing cases
# ---------------------------------------------------------------------------


def test_evaluate_guardrail_passes_le(contact_count_guardrail):
    """contact_count=5000 <= 10000 passes."""
    result = evaluate_guardrail(
        contact_count_guardrail,
        {"contact_count": 5000},
    )
    assert result["name"] == "max-contacts"
    assert result["passed"] is True
    assert result["check"] == "contact_count <= 10000"
    assert result["on_fail"] == "block"


def test_evaluate_guardrail_passes_at_boundary(contact_count_guardrail):
    """contact_count=10000 <= 10000 passes (boundary)."""
    result = evaluate_guardrail(
        contact_count_guardrail,
        {"contact_count": 10000},
    )
    assert result["passed"] is True


def test_evaluate_guardrail_passes_lt(cost_guardrail):
    """estimated_cost=25 < 50 passes."""
    result = evaluate_guardrail(cost_guardrail, {"estimated_cost": 25})
    assert result["passed"] is True


# ---------------------------------------------------------------------------
# evaluate_guardrail — failing cases
# ---------------------------------------------------------------------------


def test_evaluate_guardrail_fails_le(contact_count_guardrail):
    """contact_count=15000 <= 10000 fails."""
    result = evaluate_guardrail(
        contact_count_guardrail,
        {"contact_count": 15000},
    )
    assert result["passed"] is False


def test_evaluate_guardrail_fails_lt_at_boundary(cost_guardrail):
    """estimated_cost=50 < 50 fails (strict less-than)."""
    result = evaluate_guardrail(cost_guardrail, {"estimated_cost": 50})
    assert result["passed"] is False


# ---------------------------------------------------------------------------
# evaluate_guardrail — all operators
# ---------------------------------------------------------------------------


def test_evaluate_guardrail_ge_operator():
    """'>=' operator works correctly."""
    g = Guardrail(name="min-score", check="score >= 80", on_fail=GuardrailOnFail.WARN)
    assert evaluate_guardrail(g, {"score": 80})["passed"] is True
    assert evaluate_guardrail(g, {"score": 79})["passed"] is False


def test_evaluate_guardrail_gt_operator():
    """'>' operator works correctly."""
    g = Guardrail(name="positive", check="value > 0", on_fail=GuardrailOnFail.WARN)
    assert evaluate_guardrail(g, {"value": 1})["passed"] is True
    assert evaluate_guardrail(g, {"value": 0})["passed"] is False


def test_evaluate_guardrail_eq_operator():
    """'==' operator works correctly."""
    g = Guardrail(name="exact", check="status == 1", on_fail=GuardrailOnFail.WARN)
    assert evaluate_guardrail(g, {"status": 1})["passed"] is True
    assert evaluate_guardrail(g, {"status": 2})["passed"] is False


def test_evaluate_guardrail_ne_operator():
    """'!=' operator works correctly."""
    g = Guardrail(name="not-zero", check="count != 0", on_fail=GuardrailOnFail.WARN)
    assert evaluate_guardrail(g, {"count": 5})["passed"] is True
    assert evaluate_guardrail(g, {"count": 0})["passed"] is False


# ---------------------------------------------------------------------------
# evaluate_guardrail — error cases
# ---------------------------------------------------------------------------


def test_evaluate_guardrail_missing_variable(contact_count_guardrail):
    """Raises ValueError when the variable is not in context."""
    with pytest.raises(ValueError, match="not found in context"):
        evaluate_guardrail(contact_count_guardrail, {"other_var": 5000})


def test_evaluate_guardrail_invalid_expression():
    """Raises ValueError for a malformed check expression."""
    g = Guardrail(name="bad", check="not a valid expression", on_fail=GuardrailOnFail.WARN)
    with pytest.raises(ValueError, match="Invalid guardrail check expression"):
        evaluate_guardrail(g, {})


# ---------------------------------------------------------------------------
# evaluate_all_guardrails — scope filtering
# ---------------------------------------------------------------------------


def test_evaluate_all_guardrails_filters_by_scope(
    contact_count_guardrail, warn_guardrail, pre_send_guardrail
):
    """Only guardrails matching the requested scope are evaluated."""
    all_guardrails = [contact_count_guardrail, warn_guardrail, pre_send_guardrail]
    context = {"contact_count": 5000, "retry_count": 1, "recipient_count": 10}

    results = evaluate_all_guardrails(all_guardrails, context, GuardrailScope.PRE_RUN)
    assert len(results) == 1
    assert results[0]["name"] == "max-contacts"


def test_evaluate_all_guardrails_per_stage_scope(warn_guardrail):
    """Per-stage guardrails are correctly selected."""
    results = evaluate_all_guardrails(
        [warn_guardrail],
        {"retry_count": 3},
        GuardrailScope.PER_STAGE,
    )
    assert len(results) == 1
    assert results[0]["name"] == "retry-check"
    assert results[0]["passed"] is True


def test_evaluate_all_guardrails_empty_when_no_match(contact_count_guardrail):
    """Returns empty list when no guardrails match the scope."""
    results = evaluate_all_guardrails(
        [contact_count_guardrail],
        {"contact_count": 100},
        GuardrailScope.PRE_SEND,
    )
    assert results == []


# ---------------------------------------------------------------------------
# execute_on_fail
# ---------------------------------------------------------------------------


def test_execute_on_fail_block_raises(contact_count_guardrail):
    """Block on_fail raises ValueError with GUARDRAIL_BLOCKED prefix."""
    result = {"name": "max-contacts", "passed": False}
    with pytest.raises(ValueError, match="GUARDRAIL_BLOCKED: max-contacts"):
        execute_on_fail(contact_count_guardrail, result)


def test_execute_on_fail_require_approval(cost_guardrail):
    """Require_approval on_fail returns 'approval_required'."""
    result = {"name": "cost-cap", "passed": False}
    assert execute_on_fail(cost_guardrail, result) == "approval_required"


def test_execute_on_fail_warn(warn_guardrail):
    """Warn on_fail returns 'warning_logged'."""
    result = {"name": "retry-check", "passed": False}
    assert execute_on_fail(warn_guardrail, result) == "warning_logged"
