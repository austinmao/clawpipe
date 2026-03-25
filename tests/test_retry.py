"""T027 (US2): Failing tests for retry classification, backoff, and error normalization.

These tests are written in TDD red phase — clawpipe.retry does not yet exist.
All tests are expected to FAIL until Phase 4 implementation is complete.
"""

import pytest

from clawpipe.retry import (
    calculate_backoff,
    classify_failure,
    is_retryable,
    normalize_error_signature,
)


# ---------------------------------------------------------------------------
# Failure classification — R3 regex-based classification
# ---------------------------------------------------------------------------


class TestClassifyFailure:
    """classify_failure(exit_code, stderr) -> str (one of 7 classes)."""

    def test_classify_permissions_failure(self):
        result = classify_failure(exit_code=1, stderr="Error: permission denied for path /etc/hosts")
        assert result == "permissions"

    def test_classify_permissions_failure_unauthorized(self):
        result = classify_failure(exit_code=1, stderr="HTTP 401 Unauthorized")
        assert result == "permissions"

    def test_classify_permissions_failure_forbidden(self):
        result = classify_failure(exit_code=1, stderr="403 Forbidden: you do not have access")
        assert result == "permissions"

    def test_classify_rate_limit_failure(self):
        result = classify_failure(exit_code=1, stderr="429 Too Many Requests — retry after 60s")
        assert result == "rate_limit"

    def test_classify_rate_limit_throttled(self):
        result = classify_failure(exit_code=1, stderr="throttled: exceeded rate limit for API")
        assert result == "rate_limit"

    def test_classify_external_failure(self):
        result = classify_failure(exit_code=1, stderr="Error: connection refused at localhost:18789")
        assert result == "external"

    def test_classify_external_timeout(self):
        result = classify_failure(exit_code=1, stderr="request timeout after 30s")
        assert result == "external"

    def test_classify_external_502(self):
        result = classify_failure(exit_code=1, stderr="502 Bad Gateway from upstream service")
        assert result == "external"

    def test_classify_engineering_failure(self):
        result = classify_failure(exit_code=1, stderr='SyntaxError: invalid syntax at line 42')
        assert result == "engineering"

    def test_classify_engineering_import_error(self):
        result = classify_failure(exit_code=1, stderr="ImportError: No module named 'missing_dep'")
        assert result == "engineering"

    def test_classify_engineering_type_error(self):
        result = classify_failure(exit_code=1, stderr="TypeError: 'NoneType' object is not subscriptable")
        assert result == "engineering"

    def test_classify_validation_failure(self):
        result = classify_failure(exit_code=1, stderr="schema validation failed: missing required property 'name'")
        assert result == "validation"

    def test_classify_validation_invalid_format(self):
        result = classify_failure(exit_code=1, stderr="invalid format: expected ISO date, got 'tomorrow'")
        assert result == "validation"

    def test_classify_data_failure(self):
        result = classify_failure(exit_code=1, stderr="file not found: input.yaml")
        assert result == "data"

    def test_classify_data_no_such_file(self):
        result = classify_failure(exit_code=1, stderr="No such file or directory: /tmp/pipeline/artifacts/output.yaml")
        assert result == "data"

    def test_classify_data_empty_input(self):
        result = classify_failure(exit_code=1, stderr="empty input: expected non-empty YAML document")
        assert result == "data"

    def test_classify_content_failure_default(self):
        """exit_code=1 with no matching stderr pattern → default class 'content'."""
        result = classify_failure(exit_code=1, stderr="stage produced unexpected output")
        assert result == "content"

    def test_classify_content_failure_empty_stderr(self):
        """exit_code=1 with empty stderr → 'content' fallback."""
        result = classify_failure(exit_code=1, stderr="")
        assert result == "content"

    def test_classify_exit_zero_raises_or_returns_none(self):
        """exit_code=0 is not a failure — should raise ValueError or return None."""
        with pytest.raises((ValueError, AssertionError)):
            classify_failure(exit_code=0, stderr="")


# ---------------------------------------------------------------------------
# Backoff calculation
# ---------------------------------------------------------------------------


class TestCalculateBackoff:
    """calculate_backoff(strategy, attempt, base) -> float seconds to wait."""

    @pytest.mark.parametrize(
        "attempt,expected",
        [
            (1, 1.0),   # 1 * 2^(1-1) = 1
            (2, 2.0),   # 1 * 2^(2-1) = 2
            (3, 4.0),   # 1 * 2^(3-1) = 4
            (4, 8.0),   # 1 * 2^(4-1) = 8
        ],
    )
    def test_backoff_exponential(self, attempt, expected):
        result = calculate_backoff(strategy="exponential", attempt=attempt, base=1)
        assert result == expected

    @pytest.mark.parametrize(
        "attempt,expected",
        [
            (1, 2.0),   # 2 * 1
            (2, 4.0),   # 2 * 2
            (3, 6.0),   # 2 * 3
        ],
    )
    def test_backoff_linear(self, attempt, expected):
        result = calculate_backoff(strategy="linear", attempt=attempt, base=2)
        assert result == expected

    @pytest.mark.parametrize("attempt", [1, 2, 3, 4, 5])
    def test_backoff_none(self, attempt):
        result = calculate_backoff(strategy="none", attempt=attempt, base=1)
        assert result == 0

    def test_backoff_exponential_base_2(self):
        """exponential with base=2: 2 * 2^(attempt-1)."""
        assert calculate_backoff(strategy="exponential", attempt=1, base=2) == 2.0
        assert calculate_backoff(strategy="exponential", attempt=2, base=2) == 4.0
        assert calculate_backoff(strategy="exponential", attempt=3, base=2) == 8.0

    def test_backoff_invalid_strategy_raises(self):
        with pytest.raises((ValueError, KeyError)):
            calculate_backoff(strategy="unknown", attempt=1, base=1)


# ---------------------------------------------------------------------------
# Retryable vs non-retryable classes
# ---------------------------------------------------------------------------


class TestIsRetryable:
    """is_retryable(failure_class) -> bool."""

    @pytest.mark.parametrize("failure_class", ["external", "rate_limit", "data"])
    def test_retryable_classes(self, failure_class):
        assert is_retryable(failure_class) is True

    @pytest.mark.parametrize(
        "failure_class", ["permissions", "engineering", "validation", "content"]
    )
    def test_non_retryable_classes(self, failure_class):
        assert is_retryable(failure_class) is False

    def test_unknown_class_raises(self):
        with pytest.raises((ValueError, KeyError)):
            is_retryable("unknown_class")


# ---------------------------------------------------------------------------
# max_retries=0 shortcut
# ---------------------------------------------------------------------------


def test_max_retries_zero():
    """When max_retries=0, even retryable classes are not retried.

    This is a policy-level check: is_retryable tells us the class CAN be
    retried, but max_retries=0 means no retry budget. The retry orchestrator
    should respect this. We test that calculate_backoff with attempt=1 still
    works (no error), but the caller decides not to retry.

    Alternatively: a convenience function retry_allowed(failure_class, attempt,
    max_retries) -> bool should return False when max_retries=0.
    """
    # If a retry_allowed helper exists, use it:
    try:
        from clawpipe.retry import retry_allowed

        assert retry_allowed(failure_class="external", attempt=1, max_retries=0) is False
        assert retry_allowed(failure_class="external", attempt=1, max_retries=2) is True
        assert retry_allowed(failure_class="external", attempt=3, max_retries=2) is False
        # attempt > max_retries: no more retries
        assert retry_allowed(failure_class="permissions", attempt=1, max_retries=5) is False
    except ImportError:
        # If retry_allowed doesn't exist, validate via is_retryable only.
        # This test should fail (ImportError) until Phase 4 is done.
        raise


# ---------------------------------------------------------------------------
# Error signature normalization — R6 Foundry pattern
# ---------------------------------------------------------------------------


class TestNormalizeErrorSignature:
    """normalize_error_signature(raw_error) -> str (normalized, max 150 chars)."""

    def test_normalize_numbers_to_N(self):
        raw = "retry attempt 3 failed after 42 seconds"
        result = normalize_error_signature(raw)
        assert "3" not in result
        assert "42" not in result
        assert "N" in result

    def test_normalize_hex_to_ADDR(self):
        raw = "segfault at address 0xdeadbeef in process"
        result = normalize_error_signature(raw)
        assert "0xdeadbeef" not in result
        assert "ADDR" in result

    def test_normalize_quoted_strings_to_STR(self):
        raw = 'missing key "config.yaml" in namespace'
        result = normalize_error_signature(raw)
        assert "config.yaml" not in result
        assert "STR" in result

    def test_normalize_single_quoted_strings_to_STR(self):
        raw = "module 'requests' is not installed"
        result = normalize_error_signature(raw)
        assert "requests" not in result
        assert "STR" in result

    def test_normalize_stack_trace_locations(self):
        raw = "Traceback: at runner.py:123:45 in execute_stage"
        result = normalize_error_signature(raw)
        assert "runner.py:123:45" not in result
        assert "LOCATION" in result

    def test_truncated_at_150_chars(self):
        raw = "x" * 300
        result = normalize_error_signature(raw)
        assert len(result) <= 150

    def test_short_string_not_truncated(self):
        raw = "connection refused"
        result = normalize_error_signature(raw)
        assert len(result) <= 150
        # "connection refused" has no numbers/hex/quotes/stacks — normalized form unchanged
        assert "connection refused" in result

    def test_combined_normalizations(self):
        """All replacements applied together in one string."""
        raw = 'Error at 0xABCD: "bad_file.yaml" missing, attempt 5, at module.py:10:2'
        result = normalize_error_signature(raw)
        assert "0xABCD" not in result
        assert "bad_file.yaml" not in result
        assert "5" not in result
        assert "module.py:10:2" not in result
        assert len(result) <= 150

    def test_empty_string_returns_empty_or_minimal(self):
        result = normalize_error_signature("")
        assert isinstance(result, str)
        assert len(result) <= 150
