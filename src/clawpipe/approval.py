"""Multi-option approval gates for ClawPipe pipelines.

Provides:
- present_approval_options: extract and structure approval choices from stage config
- validate_option_selection: verify operator selected a valid option
- build_approval_response: construct ApprovalResponse with metadata
- check_approval_timeout: auto-select default option when timeout expires
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Optional

from clawpipe.models import ApprovalOption, ApprovalResponse, StageConfig


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


_DURATION_RE = re.compile(r"^(\d+)\s*(h|m|d)$")

_DURATION_MULTIPLIERS: dict[str, int] = {
    "h": 3600,
    "m": 60,
    "d": 86400,
}


def _parse_duration_seconds(duration_str: str) -> int:
    """Parse a human-friendly duration string into seconds.

    Supported formats: "4h" (hours), "30m" (minutes), "1d" (days).

    Raises:
        ValueError: If the format is not recognized.
    """
    match = _DURATION_RE.match(duration_str.strip())
    if not match:
        raise ValueError(
            f"Invalid duration format: {duration_str!r}. "
            "Expected format like '4h', '30m', or '1d'."
        )
    value = int(match.group(1))
    unit = match.group(2)
    return value * _DURATION_MULTIPLIERS[unit]


def present_approval_options(stage_cfg: StageConfig) -> dict[str, Any]:
    """Extract approval options, timeout, and default from a stage config.

    Args:
        stage_cfg: A StageConfig with approval_options set.

    Returns:
        Dict with keys:
        - options: list of option dicts (value, label, description, is_default, metadata_schema)
        - timeout: timeout string (e.g. "4h") or None
        - default_option: the option value marked is_default=True, or None
        - preview: preview_template string or None
    """
    options_list: list[dict[str, Any]] = []
    default_option: Optional[str] = None

    for opt in (stage_cfg.approval_options or []):
        opt_dict: dict[str, Any] = {
            "value": opt.value,
            "label": opt.label,
            "description": opt.description,
            "is_default": opt.is_default,
        }
        if opt.metadata_schema is not None:
            opt_dict["metadata_schema"] = opt.metadata_schema
        options_list.append(opt_dict)
        if opt.is_default:
            default_option = opt.value

    return {
        "options": options_list,
        "timeout": stage_cfg.approval_timeout,
        "default_option": default_option,
        "preview": stage_cfg.preview_template,
    }


def validate_option_selection(
    option_value: str, options: list[ApprovalOption]
) -> ApprovalOption:
    """Find and return the matching ApprovalOption by value.

    Args:
        option_value: The value string selected by the operator.
        options: List of valid ApprovalOption objects.

    Returns:
        The matching ApprovalOption.

    Raises:
        ValueError: If no option matches the given value.
    """
    valid_values = [opt.value for opt in options]
    for opt in options:
        if opt.value == option_value:
            return opt
    raise ValueError(
        f"INVALID_OPTION: '{option_value}' is not a valid option. "
        f"Valid options: {valid_values}"
    )


def build_approval_response(
    option_value: str,
    operator_id: Optional[str] = None,
    channel: Optional[str] = None,
    reasoning: Optional[str] = None,
    metadata: Optional[dict[str, Any]] = None,
    auto_selected: bool = False,
) -> ApprovalResponse:
    """Create an ApprovalResponse with a timestamp.

    Args:
        option_value: The selected option value string.
        operator_id: Optional identifier for the operator who selected.
        channel: Optional channel through which the approval was received.
        reasoning: Optional text explaining the selection rationale.
        metadata: Optional additional metadata dict.
        auto_selected: True if the option was auto-selected (e.g. by timeout).

    Returns:
        A populated ApprovalResponse model.
    """
    return ApprovalResponse(
        option_value=option_value,
        operator_id=operator_id,
        timestamp=_now_iso(),
        channel=channel,
        reasoning=reasoning,
        metadata=metadata or {},
        auto_selected=auto_selected,
    )


def check_approval_timeout(
    started_at: str,
    timeout_str: str,
    default_option: str,
) -> Optional[ApprovalResponse]:
    """Check whether an approval gate has timed out.

    If the elapsed time since started_at exceeds the parsed duration from
    timeout_str, return an auto-selected ApprovalResponse for default_option.
    Otherwise return None.

    Args:
        started_at: ISO 8601 timestamp when the approval gate was presented.
        timeout_str: Human-friendly duration string (e.g. "4h", "30m", "1d").
        default_option: The option value to auto-select on timeout.

    Returns:
        ApprovalResponse with auto_selected=True if timed out, None otherwise.
    """
    timeout_seconds = _parse_duration_seconds(timeout_str)

    # Parse started_at — handle both offset-aware and offset-naive ISO strings
    started_dt = datetime.fromisoformat(started_at)
    if started_dt.tzinfo is None:
        started_dt = started_dt.replace(tzinfo=timezone.utc)

    now = datetime.now(timezone.utc)
    elapsed = (now - started_dt).total_seconds()

    if elapsed >= timeout_seconds:
        return build_approval_response(
            option_value=default_option,
            auto_selected=True,
            reasoning=f"Auto-selected after timeout ({timeout_str})",
        )

    return None
