"""Failure classification, backoff calculation, and error normalization for ClawPipe.

Based on research.md R3 (failure classification) and R6 (error signature normalization).
"""

from __future__ import annotations

import re

# ---------------------------------------------------------------------------
# Failure classification patterns — ORDER MATTERS (first match wins)
# ---------------------------------------------------------------------------

_FAILURE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("permissions", re.compile(r"permission denied|unauthorized|forbidden|401|403", re.IGNORECASE)),
    ("rate_limit", re.compile(r"429|rate limit|too many requests|throttled", re.IGNORECASE)),
    ("external", re.compile(r"timeout|connection refused|503|502|ECONNRESET", re.IGNORECASE)),
    ("engineering", re.compile(r"SyntaxError|IndentationError|ImportError|TypeError|NameError", re.IGNORECASE)),
    ("validation", re.compile(r"schema|validation|missing required|invalid format", re.IGNORECASE)),
    ("data", re.compile(r"file not found|no such file|empty|missing input", re.IGNORECASE)),
]

_RETRYABLE_CLASSES = {"external", "rate_limit", "data"}

_ALL_CLASSES = {
    "permissions",
    "rate_limit",
    "external",
    "engineering",
    "validation",
    "data",
    "content",
}


def classify_failure(exit_code: int, stderr: str) -> str:
    """Classify a stage failure by exit code + stderr pattern matching.

    Args:
        exit_code: Process exit code. Must be non-zero (failure).
        stderr: Standard error output from the failed process.

    Returns:
        One of: "permissions", "rate_limit", "external", "engineering",
        "validation", "data", "content".

    Raises:
        ValueError: If exit_code is 0 (not a failure).
    """
    if exit_code == 0:
        raise ValueError("exit_code=0 is not a failure; cannot classify a successful run")

    for failure_class, pattern in _FAILURE_PATTERNS:
        if pattern.search(stderr):
            return failure_class

    # Default fallback
    return "content"


def calculate_backoff(strategy: str, attempt: int, base: float = 1.0) -> float:
    """Calculate wait time (in seconds) before the next retry attempt.

    Strategies:
    - exponential: base * 2^(attempt-1)  — attempt 1→base, 2→base*2, 3→base*4
    - linear:      base * attempt         — attempt 1→base, 2→base*2, 3→base*3
    - none:        0 always

    Args:
        strategy: One of "exponential", "linear", "none".
        attempt: 1-indexed attempt number.
        base: Base multiplier in seconds (default 1.0).

    Returns:
        Seconds to wait before next attempt.

    Raises:
        ValueError: If strategy is unknown.
    """
    if strategy == "exponential":
        return base * (2 ** (attempt - 1))
    elif strategy == "linear":
        return base * attempt
    elif strategy == "none":
        return 0.0
    else:
        raise ValueError(f"Unknown backoff strategy: {strategy!r}. Expected one of: exponential, linear, none")


def is_retryable(failure_class: str) -> bool:
    """Return True if the failure class is eligible for retry.

    Retryable classes: external, rate_limit, data.
    Non-retryable: permissions, engineering, validation, content.

    Args:
        failure_class: One of the 7 known failure class strings.

    Returns:
        True if retryable, False otherwise.

    Raises:
        ValueError: If failure_class is not one of the 7 known classes.
    """
    if failure_class not in _ALL_CLASSES:
        raise ValueError(
            f"Unknown failure class: {failure_class!r}. "
            f"Expected one of: {', '.join(sorted(_ALL_CLASSES))}"
        )
    return failure_class in _RETRYABLE_CLASSES


def retry_allowed(failure_class: str, attempt: int, max_retries: int) -> bool:
    """Return True if a retry should be attempted given class, attempt, and budget.

    Args:
        failure_class: The classified failure class string.
        attempt: Current 1-indexed attempt number (1 = first try).
        max_retries: Maximum number of retries allowed (0 = no retries).

    Returns:
        True if retry is allowed (class is retryable AND attempt <= max_retries).
    """
    if not is_retryable(failure_class):
        return False
    if max_retries <= 0:
        return False
    return attempt <= max_retries


# ---------------------------------------------------------------------------
# Error signature normalization — R6 Foundry pattern
# ---------------------------------------------------------------------------

# Normalization patterns applied in order
_NORM_HEX = re.compile(r"0x[a-fA-F0-9]+")
_NORM_STACK = re.compile(r"at [^\s:]+:\d+:\d+")
_NORM_NUMBERS = re.compile(r"\d+")
_NORM_QUOTED = re.compile(r'["\'][^"\']*["\']')


def normalize_error_signature(error: str) -> str:
    """Normalize an error string for deduplication (Foundry pattern from R6).

    Normalization rules applied in order:
    1. Hex addresses: 0x[a-fA-F0-9]+  → ADDR
    2. Stack traces:  at <file>:<line>:<col>  → at LOCATION
    3. Numbers:       \\d+  → N
    4. Quoted strings: ["'][^"']*["']  → STR
    5. Truncate to 150 characters.

    Args:
        error: Raw error string to normalize.

    Returns:
        Normalized string of at most 150 characters.
    """
    result = _NORM_HEX.sub("ADDR", error)
    result = _NORM_STACK.sub("at LOCATION", result)
    result = _NORM_NUMBERS.sub("N", result)
    result = _NORM_QUOTED.sub("STR", result)
    return result[:150]
