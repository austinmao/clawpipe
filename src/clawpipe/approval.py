"""Multi-option approval gates for ClawPipe pipelines.

Provides:
- present_approval_options: extract and structure approval choices from stage config
- validate_option_selection: verify operator selected a valid option
- build_approval_response: construct ApprovalResponse with metadata
- check_approval_timeout: auto-select default option when timeout expires
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from clawpipe.models import ApprovalOption, ApprovalResponse, StageConfig


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class KnowledgeApprovalTokenError(ValueError):
    """Raised when a signed tenant-knowledge approval token is invalid."""


def _as_utc(dt: datetime | None = None) -> datetime:
    value = dt or datetime.now(timezone.utc)
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64decode(raw: str) -> bytes:
    padding = "=" * (-len(raw) % 4)
    return base64.urlsafe_b64decode((raw + padding).encode("ascii"))


def _sign(payload_b64: str, secret: str) -> str:
    digest = hmac.new(secret.encode("utf-8"), payload_b64.encode("ascii"), hashlib.sha256).digest()
    return _b64encode(digest)


def _decode_signed_token(token: str, secret: str) -> dict[str, Any]:
    try:
        payload_b64, signature = token.split(".", 1)
    except ValueError as exc:
        raise KnowledgeApprovalTokenError("invalid token format") from exc
    expected = _sign(payload_b64, secret)
    if not hmac.compare_digest(signature, expected):
        raise KnowledgeApprovalTokenError("invalid token signature")
    try:
        payload = json.loads(_b64decode(payload_b64))
    except (json.JSONDecodeError, ValueError) as exc:
        raise KnowledgeApprovalTokenError("invalid token payload") from exc
    if not isinstance(payload, dict):
        raise KnowledgeApprovalTokenError("invalid token payload")
    return payload


def create_knowledge_approval_token(
    *,
    secret: str,
    tenant_id: str,
    run_id: str,
    stage: str,
    bundle_digest: str,
    allowed_options: list[str],
    role: str,
    ttl_seconds: int,
    now: datetime | None = None,
) -> str:
    issued_at = int(_as_utc(now).timestamp())
    payload = {
        "version": 1,
        "tenant_id": tenant_id,
        "run_id": run_id,
        "stage": stage,
        "bundle_digest": bundle_digest,
        "allowed_options": list(allowed_options),
        "role": role,
        "iat": issued_at,
        "exp": issued_at + int(ttl_seconds),
    }
    payload_b64 = _b64encode(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8"))
    return f"{payload_b64}.{_sign(payload_b64, secret)}"


def _require_equal(payload: dict[str, Any], key: str, expected: str, label: str) -> None:
    actual = payload.get(key)
    if actual != expected:
        raise KnowledgeApprovalTokenError(f"{label} binding mismatch: expected {expected}, got {actual}")


def _validate_selection_manifest(selection_manifest: dict[str, Any] | None, bundle_digest: str) -> None:
    if selection_manifest is None:
        raise KnowledgeApprovalTokenError("approve_partial requires a selection manifest")
    if not isinstance(selection_manifest, dict):
        raise KnowledgeApprovalTokenError("selection manifest must be an object")
    required = {"bundle_digest", "approved_ids", "rejected_ids", "held_ids", "operator_id", "approved_at"}
    missing = sorted(required - set(selection_manifest))
    if missing:
        raise KnowledgeApprovalTokenError(f"selection manifest missing required fields: {missing}")
    if selection_manifest.get("bundle_digest") != bundle_digest:
        raise KnowledgeApprovalTokenError("selection manifest bundle_digest does not match approval token")
    approved = set(selection_manifest.get("approved_ids") or [])
    rejected = set(selection_manifest.get("rejected_ids") or [])
    held = set(selection_manifest.get("held_ids") or [])
    if approved & rejected or approved & held or rejected & held:
        raise KnowledgeApprovalTokenError("selection manifest proposal id sets must be disjoint")


def validate_knowledge_approval_token(
    *,
    token: str,
    secret: str,
    tenant_id: str,
    run_id: str,
    stage: str,
    bundle_digest: str,
    option: str,
    role: str,
    now: datetime | None = None,
    used_tokens: set[str] | None = None,
    selection_manifest: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if used_tokens is not None and token in used_tokens:
        raise KnowledgeApprovalTokenError("approval token already used")

    payload = _decode_signed_token(token, secret)
    current_ts = int(_as_utc(now).timestamp())
    if current_ts > int(payload.get("exp", 0)):
        raise KnowledgeApprovalTokenError("approval token expired")

    _require_equal(payload, "tenant_id", tenant_id, "tenant")
    _require_equal(payload, "run_id", run_id, "run")
    _require_equal(payload, "stage", stage, "stage")
    _require_equal(payload, "bundle_digest", bundle_digest, "bundle")
    _require_equal(payload, "role", role, "role")

    allowed_options = payload.get("allowed_options") or []
    if option not in allowed_options:
        raise KnowledgeApprovalTokenError(f"approval option is not allowed: {option}")

    if option == "approve_partial":
        _validate_selection_manifest(selection_manifest, bundle_digest)

    if used_tokens is not None:
        used_tokens.add(token)

    return {**payload, "option": option}


_DURATION_RE = re.compile(r"^(\d+)\s*(h|m|d)$")

_DURATION_MULTIPLIERS: dict[str, int] = {
    "h": 3600,
    "m": 60,
    "d": 86400,
}


class KnowledgeApprovalTokenError(ValueError):
    """Raised when a signed knowledge approval token is invalid."""


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    padded = data + ("=" * (-len(data) % 4))
    return base64.urlsafe_b64decode(padded.encode("ascii"))


def _canonical_json(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _sign(secret: str, signing_input: str) -> str:
    digest = hmac.new(secret.encode("utf-8"), signing_input.encode("ascii"), hashlib.sha256).digest()
    return _b64url_encode(digest)


def _as_utc(dt: datetime | None) -> datetime:
    current = dt or datetime.now(timezone.utc)
    if current.tzinfo is None:
        return current.replace(tzinfo=timezone.utc)
    return current.astimezone(timezone.utc)


def create_knowledge_approval_token(
    *,
    secret: str,
    tenant_id: str,
    run_id: str,
    stage: str,
    bundle_digest: str,
    allowed_options: list[str],
    role: str,
    ttl_seconds: int,
    now: datetime | None = None,
) -> str:
    """Create a signed, context-bound token for tenant knowledge approvals."""
    if not secret:
        raise KnowledgeApprovalTokenError("secret is required")
    issued_at = _as_utc(now)
    expires_at = issued_at + timedelta(seconds=ttl_seconds)
    payload = {
        "typ": "clawpipe.knowledge_approval.v1",
        "jti": secrets.token_urlsafe(16),
        "tenant_id": tenant_id,
        "run_id": run_id,
        "stage": stage,
        "bundle_digest": bundle_digest,
        "allowed_options": sorted(set(allowed_options)),
        "role": role,
        "iat": int(issued_at.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    header = {"alg": "HS256", "typ": "JWT"}
    header_part = _b64url_encode(_canonical_json(header))
    payload_part = _b64url_encode(_canonical_json(payload))
    signing_input = f"{header_part}.{payload_part}"
    return f"{signing_input}.{_sign(secret, signing_input)}"


def validate_knowledge_approval_token(
    *,
    token: str,
    secret: str,
    tenant_id: str,
    run_id: str,
    stage: str,
    bundle_digest: str,
    option: str,
    role: str,
    now: datetime | None = None,
    selection_manifest: dict[str, Any] | None = None,
    used_tokens: set[str] | None = None,
) -> dict[str, Any]:
    """Validate a signed knowledge approval token and selected approval option."""
    if used_tokens is not None and token in used_tokens:
        raise KnowledgeApprovalTokenError("approval token already used")
    if not secret:
        raise KnowledgeApprovalTokenError("secret is required")

    try:
        header_part, payload_part, sig_part = token.split(".")
    except ValueError as exc:
        raise KnowledgeApprovalTokenError("approval token is malformed") from exc

    signing_input = f"{header_part}.{payload_part}"
    expected = _sign(secret, signing_input)
    if not hmac.compare_digest(sig_part, expected):
        raise KnowledgeApprovalTokenError("approval token signature is invalid")

    try:
        payload = json.loads(_b64url_decode(payload_part))
    except (json.JSONDecodeError, ValueError) as exc:
        raise KnowledgeApprovalTokenError("approval token payload is invalid") from exc

    current = int(_as_utc(now).timestamp())
    if current > int(payload.get("exp", 0)):
        raise KnowledgeApprovalTokenError("approval token expired")
    if payload.get("typ") != "clawpipe.knowledge_approval.v1":
        raise KnowledgeApprovalTokenError("approval token type is invalid")
    if payload.get("tenant_id") != tenant_id:
        raise KnowledgeApprovalTokenError("approval token tenant mismatch")
    if payload.get("run_id") != run_id:
        raise KnowledgeApprovalTokenError("approval token run mismatch")
    if payload.get("stage") != stage:
        raise KnowledgeApprovalTokenError("approval token stage mismatch")
    if payload.get("bundle_digest") != bundle_digest:
        raise KnowledgeApprovalTokenError("approval token bundle_digest mismatch")
    if payload.get("role") != role:
        raise KnowledgeApprovalTokenError("approval token role mismatch")

    allowed_options = payload.get("allowed_options")
    if not isinstance(allowed_options, list) or option not in allowed_options:
        raise KnowledgeApprovalTokenError("approval token option is not allowed")

    if option == "approve_partial":
        if not isinstance(selection_manifest, dict):
            raise KnowledgeApprovalTokenError("approve_partial requires a selection manifest")
        if selection_manifest.get("bundle_digest") != bundle_digest:
            raise KnowledgeApprovalTokenError("selection manifest bundle_digest mismatch")

    if used_tokens is not None:
        used_tokens.add(token)

    return {
        "tenant_id": tenant_id,
        "run_id": run_id,
        "stage": stage,
        "bundle_digest": bundle_digest,
        "option": option,
        "role": role,
        "jti": payload.get("jti"),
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
