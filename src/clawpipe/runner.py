"""Pipeline runner — orchestrates stage execution, approval gates, and resume."""

from __future__ import annotations

import concurrent.futures
import copy
import json
import os
import re
import secrets
import shlex
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import yaml

from clawpipe.config import load_config
from clawpipe.contracts import (
    ContractViolation,
    extract_meaningful_content,
    run_contract_assertions,
    verify_output_format,
)
from clawpipe.dag import compute_execution_waves
from clawpipe.event_log import emit_event
from clawpipe.guardrails import evaluate_all_guardrails
from clawpipe.integrations.opik import emit_pipeline_trace, emit_stage_span
from clawpipe.models import (
    Envelope,
    EnvelopeStatus,
    FailureClass,
    GuardrailOnFail,
    GuardrailScope,
    OutputFormat,
    PipelineConfig,
    StageStatus,
    StageType,
    ThoroughnessLevel,
)
from clawpipe.retry import calculate_backoff, classify_failure, is_retryable, retry_allowed
from clawpipe.stage import StageResult, execute_stage
from clawpipe.state import InvalidTransitionError, load_state, save_state
from clawpipe.validation import ValidationError, validate_input


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _resolve_paths(paths: dict, pipeline_id: str) -> dict:
    """Resolve ${pipeline_id} and ${base} references in path templates."""
    resolved: dict[str, str] = {
        key: template.replace("${pipeline_id}", pipeline_id)
        for key, template in paths.items()
    }
    for _ in range(max(len(resolved), 1)):
        changed = False
        for key, value in list(resolved.items()):
            new_value = value
            for other_key, other_value in resolved.items():
                if other_key == key:
                    continue
                new_value = new_value.replace(f"${{{other_key}}}", other_value)
            if new_value != value:
                resolved[key] = new_value
                changed = True
        if not changed:
            break
    return resolved


def _resolve_template_path(template: str | None, paths: dict[str, str], pipeline_id: str) -> str | None:
    """Resolve ${pipeline_id} and known ${path_key} references in a template string.

    An inline output_contract is a dict, not a path — return None so callers treat
    it as "no file path" (the inline contract is verified directly by the runner).
    """
    if not template or not isinstance(template, str):
        return None

    resolved = template.replace("${pipeline_id}", pipeline_id)
    for key, value in paths.items():
        resolved = resolved.replace(f"${{{key}}}", value)
    return resolved


def _resolve_runtime_command(
    command: str | None,
    paths: dict[str, str],
    args: dict[str, Any],
    pipeline_id: str,
) -> str:
    """Resolve command templates using pipeline paths, args, and pipeline_id."""
    if not command:
        return ""

    resolved = command.replace("${pipeline_id}", shlex.quote(str(pipeline_id)))
    for key, value in paths.items():
        resolved = resolved.replace(f"${{{key}}}", shlex.quote(str(value)))
    for key, value in args.items():
        resolved = resolved.replace(f"${{{key}}}", shlex.quote(str(value)))
    return resolved


def _resolve_env_value(
    value: str,
    paths: dict[str, str],
    args: dict[str, Any],
    pipeline_id: str,
) -> str:
    """Resolve ``${var}`` placeholders in a stage env value.

    Mirrors _resolve_runtime_command but WITHOUT shlex quoting — env values
    must stay raw (quoting would embed literal quote chars in the payload).
    Unknown placeholders are left verbatim so contract lint can flag them.
    """
    if not value or "${" not in value:
        return value
    resolved = value.replace("${pipeline_id}", str(pipeline_id))
    for key, val in paths.items():
        resolved = resolved.replace(f"${{{key}}}", str(val))
    for key, val in args.items():
        resolved = resolved.replace(f"${{{key}}}", str(val))
    return resolved


def _resolve_skill_md_path(skill_name: str, workspace_cwd: str | None = None) -> str | None:
    """Return an explicit SKILL.md path when the managed skill exists locally."""
    managed_root = os.getenv("OPENCLAW_MANAGED_SKILLS_DIR")
    candidates: list[Path] = []
    if managed_root:
        candidates.append(Path(managed_root) / skill_name / "SKILL.md")
    candidates.append(Path.home() / ".openclaw" / "skills" / skill_name / "SKILL.md")
    if workspace_cwd:
        workspace = Path(workspace_cwd)
        candidates.append(workspace / "skills" / skill_name / "SKILL.md")
    for candidate in candidates:
        if candidate.exists():
            return str(candidate)
    return None


def _is_contract_spec_path(path: str | None) -> bool:
    """Return True when the output_contract points to a YAML contract spec."""
    if not path or not isinstance(path, str):
        return False
    lowered = path.lower()
    return ("${" not in path) and (lowered.endswith(".yaml") or lowered.endswith(".yml"))


def _is_html_transform_stage(stage_cfg: StageConfig) -> bool:
    """Return True when a skill stage should rewrite existing HTML (imp-* stages)."""
    return stage_cfg.name.startswith("imp-")


def _is_html_generate_stage(stage_cfg: StageConfig) -> bool:
    """Return True when a skill stage should create HTML from scratch."""
    return (
        not stage_cfg.name.startswith("imp-")
        and stage_cfg.output_format == OutputFormat.HTML
    )


def _inline_budget(stage_cfg: StageConfig, dependency_count: int) -> tuple[int, int]:
    """Compute total/per-dependency inline budgets for prior artifacts."""
    max_total_inline = stage_cfg.inline_limit if stage_cfg.inline_limit is not None else 12000
    if stage_cfg.inline_limit is not None and stage_cfg.inline_limit > 0:
        per_dep_limit = max_total_inline // max(dependency_count, 1)
    else:
        per_dep_limit = min(4000, max_total_inline // max(dependency_count, 1))
    return max_total_inline, per_dep_limit


def _resolve_json_path(data: dict[str, Any] | None, path: str) -> Any | None:
    """Traverse a dot-separated path into a nested dict/list.

    Examples:
        _resolve_json_path({"a": {"b": 1}}, "a.b") => 1
        _resolve_json_path({"x": [10, 20]}, "x.0") => 10

    Returns the resolved value, or None if any segment is missing.
    """
    current = data
    for segment in path.split("."):
        if current is None:
            return None
        if isinstance(current, dict):
            current = current.get(segment)
        elif isinstance(current, (list, tuple)):
            try:
                current = current[int(segment)]
            except (ValueError, IndexError):
                return None
        else:
            return None
    return current


def _resolve_stage_json_path(state: dict[str, Any], path: str) -> Any | None:
    """Resolve paths like `stage-name.output.bundle_digest` from run state."""
    stage_name, _, rest = path.partition(".")
    if not stage_name or not rest:
        return None
    for stage in state.get("stages", []):
        if stage.get("name") == stage_name:
            return _resolve_json_path(stage, rest)
    return None


def _knowledge_approval_bundle_digest(
    stage_cfg: StageConfig,
    state: dict[str, Any],
    log_path: Path | None = None,
) -> str | None:
    cfg = stage_cfg.knowledge_approval or {}
    path = cfg.get("bundle_digest_path")
    if not isinstance(path, str) or not path:
        return None
    value = _resolve_stage_json_path(state, path)
    if value is not None:
        return str(value)

    stage_name, _, rest = path.partition(".")
    if rest.startswith("output.") and log_path and log_path.exists():
        try:
            from clawpipe.event_log import filter_events
            for ev in reversed(filter_events(log_path, "stage_completed")):
                if ev.get("stage") != stage_name:
                    continue
                stdout = ev.get("stdout", "")
                if not stdout:
                    continue
                parsed = json.loads(stdout)
                value = _resolve_json_path({"output": parsed}, rest)
                if value is not None:
                    return str(value)
        except (json.JSONDecodeError, OSError):
            return None
    return None


_THOROUGHNESS_ORDER = {
    ThoroughnessLevel.LOW: 1,
    ThoroughnessLevel.MEDIUM: 2,
    ThoroughnessLevel.HIGH: 3,
    ThoroughnessLevel.MAX: 4,
}


def _resolve_auto_thoroughness(stages: list[dict]) -> ThoroughnessLevel:
    """Map the latest available avg_score to a concrete thoroughness level."""
    for stage in reversed(stages):
        avg_score = _resolve_json_path(stage.get("output"), "avg_score")
        if avg_score is None:
            continue
        try:
            score = float(avg_score)
        except (TypeError, ValueError):
            continue
        if score >= 0.7:
            return ThoroughnessLevel.LOW
        if score >= 0.5:
            return ThoroughnessLevel.MEDIUM
        if score >= 0.3:
            return ThoroughnessLevel.HIGH
        return ThoroughnessLevel.MAX
    return ThoroughnessLevel.MEDIUM


def _thoroughness_satisfied(stage_cfg, current_thoroughness: ThoroughnessLevel) -> bool:
    """Return True when the current run level meets the stage minimum."""
    if stage_cfg.thoroughness_min is None:
        return True
    if current_thoroughness == ThoroughnessLevel.AUTO:
        return True
    stage_level = _THOROUGHNESS_ORDER.get(stage_cfg.thoroughness_min, 0)
    current_level = _THOROUGHNESS_ORDER.get(current_thoroughness, 4)
    return current_level >= stage_level


# Numeric comparison operators
_COMPARE_OPS = {
    "<": lambda a, b: a < b,
    "<=": lambda a, b: a <= b,
    ">": lambda a, b: a > b,
    ">=": lambda a, b: a >= b,
    "==": lambda a, b: a == b,
    "!=": lambda a, b: a != b,
}

# Match: $stage.output.path.to.field <op> <number_or_string>
_CONDITION_NUMERIC_RE = re.compile(
    r"\$([a-zA-Z0-9_\-]+)\.output\.([a-zA-Z0-9_.]+)\s*(<=|>=|!=|<|>|==)\s*(.+)"
)

# Match: $stage.approval.value == literal (v0.3.0)
_CONDITION_APPROVAL_RE = re.compile(
    r"\$([a-zA-Z0-9_\-]+)\.approval\.value\s*==\s*(\S+)"
)


def _evaluate_condition(condition: str, stages: list[dict]) -> bool:
    """Evaluate a condition expression against stage state.

    Supports (checked in order):
    - '$stage.approved'                           — boolean check (v0.1.0)
    - '$stage.approval.value == option_val'       — multi-option check (v0.3.0)
    - '$stage.output.field.path <op> <value>'     — numeric/string comparison (v0.9.0)
      where <op> is one of: <, <=, >, >=, ==, !=
      and <value> is a number (float) or quoted string

    Returns True if condition is satisfied, False otherwise.
    Returns True if condition is empty (no condition = always run).
    Returns False if the referenced stage or field is not found.
    """
    if not condition:
        return True

    # v0.9.0: numeric/string comparison against structured output
    num_match = _CONDITION_NUMERIC_RE.match(condition)
    if num_match:
        stage_name = num_match.group(1)
        field_path = num_match.group(2)
        operator = num_match.group(3)
        raw_value = num_match.group(4).strip().strip("'\"")

        for stage in stages:
            if stage["name"] == stage_name:
                output = stage.get("output")
                if output is None:
                    return False
                actual = _resolve_json_path(output, field_path)
                if actual is None:
                    return False
                # Try numeric comparison first
                try:
                    actual_num = float(actual)
                    expected_num = float(raw_value)
                    return _COMPARE_OPS[operator](actual_num, expected_num)
                except (ValueError, TypeError):
                    # Fall back to string comparison
                    return _COMPARE_OPS[operator](str(actual), raw_value)
        return False

    # v0.3.0: match '$stage.approval.value == literal' pattern
    eq_match = _CONDITION_APPROVAL_RE.match(condition)
    if eq_match:
        stage_name = eq_match.group(1)
        expected_value = eq_match.group(2)
        for stage in stages:
            if stage["name"] == stage_name:
                approval = stage.get("approval") or {}
                actual = approval.get("option_value") or approval.get("selected_option", "")
                return actual == expected_value
        return False

    # v0.1.0: '$stage.field' dot-path
    path = condition.lstrip("$")
    parts = path.split(".", 1)
    stage_name = parts[0]
    field = parts[1] if len(parts) > 1 else "approved"

    for stage in stages:
        if stage["name"] == stage_name:
            if field == "approved":
                approval = stage.get("approval") or {}
                return bool(approval.get("approved", False))
            # For other fields, check status
            return stage.get("status") == field
    return False


def _evaluate_handoff_verification(stage_result: str, verification: list[dict]) -> list[str]:
    """Evaluate handoff verification assertions. Returns list of failure messages."""
    failures: list[str] = []
    words = stage_result.split()
    for assertion in verification:
        atype = assertion.get("type", "")
        value = assertion.get("value")
        if atype == "word_count_max" and len(words) > int(value):
            failures.append(f"word_count_max: {len(words)} > {value}")
        elif atype == "word_count_min" and len(words) < int(value):
            failures.append(f"word_count_min: {len(words)} < {value}")
        elif atype == "contains" and str(value) not in stage_result:
            failures.append(f"contains: '{value}' not found")
        elif atype == "not_contains" and str(value) in stage_result:
            failures.append(f"not_contains: '{value}' found")
    return failures


def _make_envelope(status: str, pipeline_id: str, **kwargs) -> Envelope:
    return Envelope(status=status, pipeline_id=pipeline_id, **kwargs)


class PipelineRunner:
    """Orchestrates pipeline execution: init, sequence, approval gates, resume."""

    def __init__(
        self,
        config_path: str,
        thoroughness: str | ThoroughnessLevel | None = None,
    ):
        self.config_path = config_path
        self._workspace_cwd = str(Path.cwd())
        self._config: Optional[PipelineConfig] = None
        self._thoroughness = (
            thoroughness
            if isinstance(thoroughness, ThoroughnessLevel) or thoroughness is None
            else ThoroughnessLevel(thoroughness)
        )
        self._last_auto_resolved: Optional[ThoroughnessLevel] = None

    def _get_config(self, pipeline_id: Optional[str] = None) -> PipelineConfig:
        if self._config is None:
            self._config = load_config(self.config_path, args={"pipeline_id": pipeline_id or "unknown"})
        return self._config

    def _run_dir(self, config: PipelineConfig, pipeline_id: str) -> Path:
        paths = _resolve_paths(dict(config.paths), pipeline_id)
        base = paths.get("base", f"/tmp/clawpipe-runs/{pipeline_id}")
        return Path(base)

    def _state_path(self, run_dir: Path) -> Path:
        return run_dir / "state.yaml"

    def _log_path(self, run_dir: Path) -> Path:
        return run_dir / "pipeline.jsonl"

    def _init_state(self, config: PipelineConfig, pipeline_id: str, run_dir: Path, args: dict) -> dict:
        """Create initial RunState and write to disk."""
        stages = []
        for stage_cfg in config.stages:
            stages.append({
                "name": stage_cfg.name,
                "status": "pending",
                "attempt": 0,
                "started_at": None,
                "completed_at": None,
                "failure_class": None,
                "error": None,
                "approval": None,
                "parallel_results": None,
                "timeout": stage_cfg.timeout or config.defaults.get("timeout", 300),
                "max_retries": stage_cfg.max_retries if stage_cfg.max_retries is not None else config.defaults.get("max_retries", 2),
                "backoff": (stage_cfg.backoff.value if stage_cfg.backoff else None)
                           or config.defaults.get("backoff", "exponential"),
            })

        # Merge template variable defaults with caller-provided args (caller wins).
        merged_args = {**(config.variables or {}), **args}

        # Auto-set run_artifacts when empty — prevents EACCES from resolving to a root path.
        if not merged_args.get("run_artifacts"):
            merged_args["run_artifacts"] = str(run_dir / "artifacts")


        state = {
            "pipeline_id": pipeline_id,
            "pipeline_name": config.pipeline["name"] if isinstance(config.pipeline, dict) else config.pipeline.name,
            "config_path": self.config_path,
            "status": "running",
            "started_at": _now_iso(),
            "completed_at": None,
            "stages": stages,
            "args": merged_args,
            "audit": [],
        }
        run_dir.mkdir(parents=True, exist_ok=True)
        save_state(state, self._state_path(run_dir))
        return state

    def _update_stage_status(self, state: dict, stage_name: str, new_status: str,
                              extra: Optional[dict] = None, state_path: Optional[Path] = None) -> dict:
        """Update a stage's status and optional fields, persist to disk."""
        for stage in state["stages"]:
            if stage["name"] == stage_name:
                stage["status"] = new_status
                if new_status == "running":
                    stage["started_at"] = _now_iso()
                    stage["attempt"] = stage.get("attempt", 0) + 1
                elif new_status in ("completed", "failed", "skipped", "stalled", "partial"):
                    stage["completed_at"] = _now_iso()
                if extra:
                    stage.update(extra)
                break
        if state_path:
            save_state(state, state_path)
        return state

    def _count_completed(self, stages: list) -> int:
        return sum(1 for s in stages if s["status"] in ("completed", "skipped", "partial"))

    def _count_remaining(self, stages: list) -> int:
        return sum(1 for s in stages if s["status"] in ("pending", "running", "awaiting_approval"))

    def _depends_satisfied(
        self, stage_cfg, stage_statuses: dict, stage_cfg_map: dict | None = None
    ) -> bool:
        """Return True if every depends_on stage has reached a satisfying terminal state.

        Non-optional failed dependencies must block downstream execution. This
        prevents a failed Presentation dispatch or malformed handoff from allowing
        Campaign approval, publish, or record-create stages to proceed.

        A dependency marked ``optional: true`` is terminal even when it fails:
        ``failed`` (alongside ``completed``/``skipped``/``partial``) is treated as
        a satisfied dependency so downstream stages are not stalled by an optional
        stage that did not succeed.
        """
        satisfied_terminal = ("completed", "skipped", "partial")
        for dep in (stage_cfg.depends_on or []):
            dep_status = stage_statuses.get(dep, "pending")
            if dep_status in satisfied_terminal:
                continue
            dep_cfg = (stage_cfg_map or {}).get(dep)
            dep_is_optional = bool(getattr(dep_cfg, "optional", False))
            # An optional dependency is terminal on failure and does not block.
            if dep_status == "failed" and dep_is_optional:
                continue
            return False
        return True

    def _condition_satisfied(self, stage_cfg, stages: list) -> bool:
        """Return True if stage condition is met (or no condition)."""
        if not stage_cfg.condition:
            return True
        return _evaluate_condition(stage_cfg.condition, stages)

    def _current_thoroughness(
        self,
        config: PipelineConfig,
        stages: list[dict],
        log_path: Optional[Path] = None,
    ) -> ThoroughnessLevel:
        """Resolve the active thoroughness, including AUTO mode."""
        configured = self._thoroughness
        if configured is None:
            configured = (
                config.thoroughness.default
                if config.thoroughness is not None
                else ThoroughnessLevel.AUTO
            )

        if configured != ThoroughnessLevel.AUTO:
            return configured

        resolved = _resolve_auto_thoroughness(stages)
        if log_path is not None and resolved != self._last_auto_resolved:
            emit_event(
                log_path,
                "thoroughness_auto_resolved",
                resolved=resolved.value,
            )
            self._last_auto_resolved = resolved
        return resolved

    def _get_preceding_stdout(self, state: dict, depends_on: list, run_dir: Path) -> str:
        """Get last 500 chars of the preceding stage's stdout from the event log."""
        if not depends_on:
            return ""
        last_dep = depends_on[-1]
        log_path = self._log_path(run_dir)
        if not log_path.exists():
            return ""
        try:
            from clawpipe.event_log import filter_events
            events = filter_events(log_path, "stage_completed")
            for ev in reversed(events):
                if ev.get("stage") == last_dep:
                    stdout = ev.get("stdout", "")
                    return stdout[-500:] if stdout else ""
        except Exception:
            pass
        return ""

    def _verify_stage_contract(
        self,
        stage_cfg,
        stage_output_path: str,
        log_path: Path,
        pipeline_id: str,
    ) -> list[str]:
        """Verify stage output against inline output contract (v0.8.0).

        Returns list of violation strings (empty = pass).
        """
        from clawpipe.contracts import verify_output_contract
        from clawpipe.models import OutputContractInline, RubricDimension

        # Parse output_contract — may be a file path (str) or inline dict
        contract = None
        oc = stage_cfg.output_contract
        if isinstance(oc, dict):
            # Inline contract dict from config
            rubric_raw = oc.get("rubric", {})
            rubric = {}
            for k, v in rubric_raw.items():
                if isinstance(v, dict):
                    rubric[k] = RubricDimension(**v)
                else:
                    rubric[k] = v
            contract = OutputContractInline(
                required_keys=oc.get("required_keys", []),
                rubric=rubric,
                pass_score=oc.get("pass_score", 80.0),
            )
        elif isinstance(oc, str) and oc:
            # File path — try to load as YAML
            try:
                oc_path = Path(oc)
                if oc_path.exists():
                    with open(oc_path) as f:
                        oc_data = yaml.safe_load(f) or {}
                    if isinstance(oc_data, dict):
                        rubric_raw = oc_data.get("rubric", {})
                        rubric = {}
                        for k, v in rubric_raw.items():
                            if isinstance(v, dict):
                                rubric[k] = RubricDimension(**v)
                            else:
                                rubric[k] = v
                        contract = OutputContractInline(
                            required_keys=oc_data.get("required_keys", []),
                            rubric=rubric,
                            pass_score=oc_data.get("pass_score", 80.0),
                        )
            except Exception:
                pass

        if not contract:
            return []

        output_format = (
            stage_cfg.output_format.value
            if stage_cfg.output_format
            else None
        )
        return verify_output_contract(stage_output_path, contract, output_format)

    # v0.8.0 — artifact reference pattern
    _ARTIFACT_REF_RE = re.compile(
        r"\$CLAWPIPE_ARTIFACTS/([a-zA-Z0-9_-]+)/output\.yaml"
    )
    _ARTIFACT_FLAT_RE = re.compile(
        r"\$CLAWPIPE_ARTIFACTS/([a-zA-Z0-9_.-]+)(?=$|[^/A-Za-z0-9_.-])"
    )

    def _resolve_artifact_refs(
        self, task_desc: str, artifacts_path: str | None,
        max_chars_per_ref: int = 4000,
    ) -> str:
        """Replace ``$CLAWPIPE_ARTIFACTS/<stage>/output.yaml`` refs with content.

        Reads the actual artifact file, extracts meaningful content from JSON
        envelopes, and inlines it into the task description (truncated at
        *max_chars_per_ref* chars per reference).
        """
        if not artifacts_path:
            return task_desc

        from clawpipe.contracts import extract_meaningful_content

        refs: list[tuple[str, Path, str]] = []
        for match in self._ARTIFACT_REF_RE.finditer(task_desc):
            stage_name = match.group(1)
            refs.append(
                (stage_name, Path(artifacts_path) / stage_name / "output.yaml", stage_name)
            )
        for match in self._ARTIFACT_FLAT_RE.finditer(task_desc):
            filename = match.group(1)
            refs.append((filename, Path(artifacts_path) / filename, filename))

        if not refs:
            return task_desc

        suffix_parts: list[str] = []
        for label, file_path, heading in refs:
            if not file_path.exists():
                suffix_parts.append(
                    f"\n### {heading}: [not yet available — file not found]"
                )
                continue
            try:
                raw = file_path.read_text()
            except (OSError, UnicodeDecodeError):
                suffix_parts.append(
                    f"\n### {heading}: [error reading artifact file]"
                )
                continue
            # Binary content check
            if "\x00" in raw:
                suffix_parts.append(
                    f"\n### {heading}: [binary content — cannot inline]"
                )
                continue
            meaningful = extract_meaningful_content(raw)
            if len(meaningful) > max_chars_per_ref:
                meaningful = meaningful[:max_chars_per_ref] + f"\n[truncated at {max_chars_per_ref} chars]"
            suffix_parts.append(f"\n### {label} output:\n{meaningful}")

        if suffix_parts:
            task_desc += (
                "\n\n--- PRIOR STAGE OUTPUTS (resolved by ClawPipe) ---"
                + "".join(suffix_parts)
            )
        return task_desc

    def _build_dispatch_data(
        self,
        stage_cfg,
        artifacts_path: str | None = None,
        paths: dict[str, str] | None = None,
        args: dict[str, Any] | None = None,
        pipeline_id: str = "",
    ) -> tuple[str, str, dict]:
        """Build the dispatch payload for an agent_dispatch stage.

        When *artifacts_path* is provided it is included in ``dispatch_data``
        so that callers (gateway plugins, E2E tests) can forward it to the
        dispatched agent as ``$CLAWPIPE_ARTIFACTS``.

        v0.8.0: Resolves ``$CLAWPIPE_ARTIFACTS/<stage>/output.yaml`` references
        in the task description before building the envelope.
        """
        agent_id = stage_cfg.agent_id or stage_cfg.agent or stage_cfg.name
        task_desc = stage_cfg.command or f"Execute stage {stage_cfg.name}"
        # v0.8.0 — resolve artifact references in task description
        _ref_limit = stage_cfg.inline_limit if stage_cfg.inline_limit else 4000
        task_desc = self._resolve_artifact_refs(task_desc, artifacts_path, max_chars_per_ref=_ref_limit)
        # Forward stage prompt: as TASK INSTRUCTIONS (mirrors the skill-stage
        # path) — resolved raw via _resolve_env_value, NOT shlex-quoted, since
        # this is prose for an agent, not a shell command. Without this,
        # instruction text on dispatch stages would silently never reach the
        # agent (spec-176 review: the old notes: field was dropped entirely).
        if stage_cfg.prompt:
            _dispatch_prompt = _resolve_env_value(
                stage_cfg.prompt, paths or {}, args or {}, pipeline_id
            )
            task_desc += "\n\nTASK INSTRUCTIONS:\n" + _dispatch_prompt
        dispatch_data: dict[str, object] = {
            "agent_id": agent_id,
            "task": task_desc,
            "stage": stage_cfg.name,
        }
        if artifacts_path:
            dispatch_data["artifacts_path"] = artifacts_path
        if stage_cfg.timeout:
            dispatch_data["timeout"] = stage_cfg.timeout
        if stage_cfg.handoff_contract:
            dispatch_data["handoff_contract"] = stage_cfg.handoff_contract.model_dump(mode="json")
        if stage_cfg.publishes:
            dispatch_data["publishes"] = stage_cfg.publishes
        return agent_id, task_desc, dispatch_data

    def _build_run_summary(
        self,
        stages: list,
        *,
        pipeline_id: Optional[str] = None,
        dry_run: bool = False,
    ) -> dict:
        """Aggregate per-stage outputs into a run-level summary (spec-173).

        Returns a dict with schema_version, pipeline_id, dry_run,
        all_stages_full_richness, stages[], and optionally halted_at.
        Top-level created_count/updated_count/skipped_count are also
        included for backward-compat with T022 callers.
        """
        all_full = all(
            not (s.get("output") or {}).get("degraded", False)
            for s in stages
            if s.get("status") == "completed"
        )

        stages_out: list[dict] = []
        for s in stages:
            out = s.get("output") or {}
            _status_to_gate: dict[str, str] = {"completed": "pass", "failed": "halted"}
            entry: dict = {
                "name": s["name"],
                "degraded": out.get("degraded", False),
                "gate_outcome": _status_to_gate.get(s.get("status", ""), "n/a"),
            }
            if any(k in out for k in ("created_count", "updated_count", "skipped_count")):
                entry["created"] = out.get("created_count", 0)
                entry["updated"] = out.get("updated_count", 0)
                entry["skipped"] = out.get("skipped_count", 0)
            stages_out.append(entry)

        result: dict = {
            "schema_version": "173-1",
            "pipeline_id": pipeline_id or "",
            "dry_run": dry_run,
            "all_stages_full_richness": all_full,
            "stages": stages_out,
        }

        for s in stages:
            if s.get("status") == "failed":
                result["halted_at"] = s["name"]
                break

        for s in stages:
            if s.get("status") == "completed":
                out = s.get("output") or {}
                if "created_count" in out or "updated_count" in out:
                    for key in ("created_count", "updated_count", "skipped_count"):
                        if key in out:
                            result[key] = out[key]
                    break

        return result

    def run(self, pipeline_id: Optional[str] = None, args: Optional[dict] = None) -> Envelope:
        """Start a new pipeline run.

        Returns an Envelope:
        - status="ok" if all stages complete
        - status="needs_approval" if paused at an approval gate
        - status="failed" if a stage fails and retries are exhausted
        """
        if pipeline_id is None:
            pipeline_id = str(uuid.uuid4())[:8]
        # Copy caller args at the boundary so per-run defaults never mutate the
        # caller's dict — a shared args object would otherwise cross-wire the
        # run_artifacts path between concurrent runs.
        args = dict(args or {})

        # Auto-set run_artifacts to the per-run directory if not provided by caller.
        # Must happen before load_config so ${run_artifacts} resolves in command templates.
        if not args.get("run_artifacts"):
            args["run_artifacts"] = f"/tmp/clawpipe-runs/{pipeline_id}"

        config = load_config(self.config_path, args={"pipeline_id": pipeline_id, **args})
        run_dir = self._run_dir(config, pipeline_id)

        # Prime lessons from prior runs
        try:
            from clawpipe.lessons import prime_lessons
            pipeline_name = config.pipeline["name"] if isinstance(config.pipeline, dict) else config.pipeline.name
            runs_parent = run_dir.parent
            prime_lessons(pipeline_name, runs_parent)
        except Exception:
            pass

        state = self._init_state(config, pipeline_id, run_dir, args)
        state_path = self._state_path(run_dir)
        log_path = self._log_path(run_dir)

        emit_event(log_path, "pipeline_started", pipeline_id=pipeline_id)

        return self._execute(config, state, state_path, log_path, run_dir, pipeline_id)

    def resume(
        self,
        pipeline_id: str,
        approved: Optional[bool] = None,
        option_value: Optional[str] = None,
        operator_id: Optional[str] = None,
        channel: Optional[str] = None,
        reasoning: Optional[str] = None,
        metadata: Optional[dict] = None,
        stage_result: Optional[str] = None,
        stage_error: Optional[str] = None,
        cost: Optional[float] = None,
        stage_output: Optional[str] = None,
    ) -> Envelope:
        """Resume a paused or failed pipeline.

        Args:
            pipeline_id: The pipeline run to resume
            approved: For approval gates — True to approve, False to reject (v0.1.0 compat)
            option_value: For multi-option approval — the selected option value (v0.3.0)
            operator_id: Optional identifier of the approving operator
            channel: Optional channel through which approval was received
            reasoning: Optional text explaining the approval decision
            metadata: Optional additional metadata dict
        """
        # Find run dir by scanning common locations
        config = load_config(self.config_path)
        run_dir = self._run_dir(config, pipeline_id)
        state_path = self._state_path(run_dir)

        if not state_path.exists():
            return _make_envelope(
                EnvelopeStatus.FAILED.value, pipeline_id,
                failure_class=FailureClass.DATA.value,
                error=f"No state found for pipeline {pipeline_id}",
                resumable=False,
            )

        state = load_state(state_path)
        log_path = self._log_path(run_dir)

        # Handle approval gate resume (multi-option or boolean)
        if approved is not None or option_value is not None:
            awaiting = [s for s in state["stages"] if s["status"] == "awaiting_approval"]
            if awaiting:
                approval_stage = awaiting[0]

                # Find the stage config to check for multi-option
                stage_cfg_map = {s.name: s for s in config.stages}
                stage_cfg = stage_cfg_map.get(approval_stage["name"])

                # Multi-option approval (v0.3.0)
                if stage_cfg and stage_cfg.approval_options and option_value is not None:
                    from clawpipe.approval import (
                        build_approval_response,
                        validate_option_selection,
                    )

                    try:
                        validate_option_selection(option_value, stage_cfg.approval_options)
                    except ValueError as e:
                        return _make_envelope(
                            EnvelopeStatus.FAILED.value, pipeline_id,
                            failure_class=FailureClass.VALIDATION.value,
                            error=str(e),
                            resumable=True,
                        )

                    if stage_cfg.knowledge_approval:
                        from clawpipe.approval import (
                            KnowledgeApprovalTokenError,
                            validate_knowledge_approval_token,
                        )

                        secret = os.getenv("CLAWPIPE_KNOWLEDGE_APPROVAL_SECRET", "")
                        token = (metadata or {}).get("knowledge_approval_token")
                        bundle_digest = _knowledge_approval_bundle_digest(stage_cfg, state, log_path)
                        role = str(stage_cfg.knowledge_approval.get("role", "tenant-knowledge-approver"))
                        if not token or not bundle_digest:
                            return _make_envelope(
                                EnvelopeStatus.FAILED.value, pipeline_id,
                                failure_class=FailureClass.VALIDATION.value,
                                error="knowledge approval token is required",
                                resumable=True,
                            )
                        # Per-run replay prevention: maintain the set of already-used
                        # tokens in persisted state so a token cannot be replayed even
                        # across separate resume invocations / process restarts.
                        used_tokens: set[str] = set(state.get("used_knowledge_approval_tokens", []))
                        try:
                            validate_knowledge_approval_token(
                                token=str(token),
                                secret=secret,
                                tenant_id=str(state.get("args", {}).get("tenant_id", "")),
                                run_id=pipeline_id,
                                stage=stage_cfg.name,
                                bundle_digest=bundle_digest,
                                option=option_value,
                                role=role,
                                used_tokens=used_tokens,
                                selection_manifest=(metadata or {}).get("selection_manifest"),
                            )
                        except KnowledgeApprovalTokenError as e:
                            return _make_envelope(
                                EnvelopeStatus.FAILED.value, pipeline_id,
                                failure_class=FailureClass.VALIDATION.value,
                                error=f"knowledge approval token invalid: {e}",
                                resumable=True,
                            )
                        # Persist the consumed token so subsequent resumes reject replays.
                        state["used_knowledge_approval_tokens"] = sorted(used_tokens)
                        save_state(state, state_path)

                    response = build_approval_response(
                        option_value=option_value,
                        operator_id=operator_id,
                        channel=channel,
                        reasoning=reasoning,
                        metadata=metadata,
                    )
                    approval_dict = response.model_dump()
                    # Also keep legacy 'approved' key for backward compat
                    approval_dict["approved"] = True

                    approval_stage["status"] = "completed"
                    approval_stage["completed_at"] = _now_iso()
                    approval_stage["approval"] = approval_dict
                    emit_event(
                        log_path, "stage_approved",
                        stage=approval_stage["name"],
                        option_value=option_value,
                    )

                    # Track in run-level approvals list
                    if "approvals" not in state:
                        state["approvals"] = []
                    state["approvals"].append({
                        "stage": approval_stage["name"],
                        **approval_dict,
                    })

                    save_state(state, state_path)

                # Multi-option approval via boolean backward compat
                elif stage_cfg and stage_cfg.approval_options and option_value is None:
                    from clawpipe.approval import build_approval_response

                    if approved:
                        # Pick first non-cancel option
                        selected = None
                        for opt in stage_cfg.approval_options:
                            if opt.value not in ("cancel", "reject"):
                                selected = opt.value
                                break
                        if selected is None:
                            selected = stage_cfg.approval_options[0].value

                        response = build_approval_response(
                            option_value=selected,
                            operator_id=operator_id,
                            channel=channel,
                            reasoning=reasoning,
                            metadata=metadata,
                        )
                        approval_dict = response.model_dump()
                        approval_dict["approved"] = True

                        approval_stage["status"] = "completed"
                        approval_stage["completed_at"] = _now_iso()
                        approval_stage["approval"] = approval_dict
                        emit_event(
                            log_path, "stage_approved",
                            stage=approval_stage["name"],
                            option_value=selected,
                        )

                        if "approvals" not in state:
                            state["approvals"] = []
                        state["approvals"].append({
                            "stage": approval_stage["name"],
                            **approval_dict,
                        })

                        save_state(state, state_path)
                    else:
                        # Pick cancel/reject option
                        selected = None
                        for opt in stage_cfg.approval_options:
                            if opt.value in ("cancel", "reject"):
                                selected = opt.value
                                break
                        if selected is None:
                            selected = stage_cfg.approval_options[-1].value

                        response = build_approval_response(
                            option_value=selected,
                            operator_id=operator_id,
                            channel=channel,
                            reasoning=reasoning,
                            metadata=metadata,
                        )
                        approval_dict = response.model_dump()
                        approval_dict["approved"] = False

                        approval_stage["status"] = "skipped"
                        approval_stage["completed_at"] = _now_iso()
                        approval_stage["approval"] = approval_dict
                        emit_event(
                            log_path, "stage_rejected",
                            stage=approval_stage["name"],
                            option_value=selected,
                        )
                        self._skip_conditioned_stages(config, state, approval_stage["name"])
                        save_state(state, state_path)

                        completed = self._count_completed(state["stages"])
                        remaining = self._count_remaining(state["stages"])
                        state["status"] = "cancelled"
                        state["completed_at"] = _now_iso()
                        save_state(state, state_path)
                        emit_event(log_path, "pipeline_failed", pipeline_id=pipeline_id, reason="rejected")
                        return _make_envelope(
                            EnvelopeStatus.CANCELLED.value, pipeline_id,
                            stages_completed=completed,
                            stages_remaining=remaining,
                        )

                # Simple binary approval (v0.1.0 compat — no approval_options)
                elif approved is not None:
                    if approved:
                        # Mark stage as approved and resume execution
                        approval_stage["status"] = "running"
                        approval_stage["approval"] = {
                            "approved": True,
                            "approved_at": _now_iso(),
                            "selected_option": "approve",
                        }
                        approval_stage["status"] = "completed"
                        approval_stage["completed_at"] = _now_iso()
                        emit_event(log_path, "stage_approved", stage=approval_stage["name"])
                        save_state(state, state_path)
                    else:
                        # Reject: mark stage skipped
                        approval_stage["status"] = "skipped"
                        approval_stage["completed_at"] = _now_iso()
                        approval_stage["approval"] = {
                            "approved": False,
                            "approved_at": _now_iso(),
                            "selected_option": "reject",
                        }
                        emit_event(log_path, "stage_rejected", stage=approval_stage["name"])
                        # Skip all stages that depend on this via condition
                        self._skip_conditioned_stages(config, state, approval_stage["name"])
                        save_state(state, state_path)

                        completed = self._count_completed(state["stages"])
                        remaining = self._count_remaining(state["stages"])
                        state["status"] = "cancelled"
                        state["completed_at"] = _now_iso()
                        save_state(state, state_path)
                        emit_event(log_path, "pipeline_failed", pipeline_id=pipeline_id, reason="rejected")
                        return _make_envelope(
                            EnvelopeStatus.CANCELLED.value, pipeline_id,
                            stages_completed=completed,
                            stages_remaining=remaining,
                        )

        # Handle dispatched stage resume (v0.6.0 native dispatch)
        if stage_result is not None or stage_error is not None:
            running_stages = [s for s in state["stages"] if s["status"] == "running"]
            if running_stages:
                dispatched = running_stages[0]
                if stage_result is not None:
                    dispatched["status"] = "completed"
                    dispatched["completed_at"] = _now_iso()
                    emit_event(log_path, "agent_dispatch_completed",
                              stage=dispatched["name"], pipeline_id=pipeline_id)
                    # Record cost if provided
                    if cost is not None:
                        emit_event(log_path, "dispatch_cost_recorded",
                                  stage=dispatched["name"], cost=cost)
                    # Record artifact output path if provided (v0.7.0)
                    if stage_output is not None:
                        dispatched["output_path"] = stage_output
                        emit_event(log_path, "stage_output_recorded",
                                  stage=dispatched["name"], output_path=stage_output,
                                  pipeline_id=pipeline_id)
                    # US4: Publish to message bus if stage has publishes
                    _us4_config = load_config(self.config_path, args={"pipeline_id": pipeline_id})
                    _us4_stage_map = {s.name: s for s in _us4_config.stages}
                    _us4_dcfg = _us4_stage_map.get(dispatched["name"])
                    if _us4_dcfg and _us4_dcfg.publishes:
                        try:
                            from clawpipe.protocol import MessageBus
                            from clawpipe.models import StageMessage
                            bus = MessageBus(log_path=log_path)
                            for msg_type in _us4_dcfg.publishes:
                                msg = StageMessage(
                                    type=msg_type,
                                    data={"stdout": stage_result[:500]},
                                    publisher=dispatched["name"],
                                    published_at=datetime.now(timezone.utc).isoformat(),
                                )
                                bus.publish(msg)
                                emit_event(log_path, "message_published",
                                          stage=dispatched["name"],
                                          message_type=msg_type,
                                          pipeline_id=pipeline_id)
                        except Exception:
                            pass
                    # US7: Handoff contract verification
                    if _us4_dcfg and _us4_dcfg.handoff_contract and _us4_dcfg.handoff_contract.verification:
                        hc_failures = _evaluate_handoff_verification(
                            stage_result, _us4_dcfg.handoff_contract.verification
                        )
                        if hc_failures:
                            dispatched["status"] = "failed"
                            dispatched["failure_class"] = FailureClass.CONTENT.value
                            dispatched["error"] = f"Handoff verification failed: {'; '.join(hc_failures)}"
                            emit_event(log_path, "handoff_verification_failed",
                                      stage=dispatched["name"],
                                      failures=hc_failures,
                                      pipeline_id=pipeline_id)
                            save_state(state, state_path)
                        else:
                            emit_event(log_path, "handoff_verification_passed",
                                      stage=dispatched["name"],
                                      pipeline_id=pipeline_id)
                    # v0.8.0: Output contract verification
                    if (
                        dispatched["status"] == "completed"
                        and stage_output is not None
                        and _us4_dcfg
                    ):
                        _contract_violations = self._verify_stage_contract(
                            _us4_dcfg, stage_output, log_path, pipeline_id
                        )
                        if _contract_violations:
                            dispatched["status"] = "running"
                            dispatched["completed_at"] = None
                            original_task = _us4_dcfg.command or f"Execute stage {dispatched['name']}"
                            feedback = (
                                "Previous output failed contract verification:\n"
                                + "\n".join(f"- {v}" for v in _contract_violations)
                                + "\n\nFix the issues and resubmit. Original task:\n"
                                + original_task
                            )
                            save_state(state, state_path)
                            emit_event(
                                log_path, "contract_verification_failed",
                                stage=dispatched["name"],
                                violations=_contract_violations,
                                pipeline_id=pipeline_id,
                            )
                            return _make_envelope(
                                EnvelopeStatus.NEEDS_DISPATCH.value, pipeline_id,
                                stage=dispatched["name"],
                                agent_id=_us4_dcfg.agent_id or _us4_dcfg.agent or dispatched["name"],
                                task=feedback,
                                parallel=False,
                            )
                        else:
                            emit_event(
                                log_path, "contract_verification_passed",
                                stage=dispatched["name"],
                                pipeline_id=pipeline_id,
                            )
                elif stage_error is not None:
                    dispatched["status"] = "failed"
                    dispatched["completed_at"] = _now_iso()
                    dispatched["failure_class"] = FailureClass.EXTERNAL.value
                    dispatched["error"] = stage_error
                    emit_event(log_path, "agent_dispatch_failed",
                              stage=dispatched["name"], error=stage_error,
                              pipeline_id=pipeline_id)
                save_state(state, state_path)

                # Check for fallback_agent_id on the dispatched stage config
                config = load_config(self.config_path, args={"pipeline_id": pipeline_id})
                stage_cfg_map = {s.name: s for s in config.stages}
                dcfg = stage_cfg_map.get(dispatched["name"])
                if (
                    stage_error is not None
                    and dcfg
                    and dcfg.fallback_agent_id
                    and not dispatched.get("_fallback_attempted")
                ):
                    # Return needs_dispatch with fallback agent
                    dispatched["status"] = "running"
                    dispatched["_fallback_attempted"] = True
                    dispatched["failure_class"] = None
                    dispatched["error"] = None
                    save_state(state, state_path)
                    emit_event(log_path, "agent_fallback_triggered",
                              stage=dispatched["name"],
                              fallback_agent_id=dcfg.fallback_agent_id,
                              pipeline_id=pipeline_id)
                    return _make_envelope(
                        EnvelopeStatus.NEEDS_DISPATCH.value, pipeline_id,
                        stage=dispatched["name"],
                        agent_id=dcfg.fallback_agent_id,
                        task=dcfg.command or f"Execute stage {dispatched['name']}",
                        parallel=False,
                    )

                if (
                    stage_error is not None
                    and dcfg
                    and dcfg.type == StageType.AGENT_DISPATCH
                ):
                    remaining_stages = [
                        s["name"] for s in state["stages"] if s["status"] == "pending"
                    ]
                    if remaining_stages:
                        emit_event(
                            log_path, "replan_requested",
                            stage=dispatched["name"],
                            remaining_stages=remaining_stages,
                            pipeline_id=pipeline_id,
                        )
                        return _make_envelope(
                            EnvelopeStatus.NEEDS_REPLAN.value, pipeline_id,
                            stage=dispatched["name"],
                            failure_context={
                                "failed_stage": dispatched["name"],
                                "error": dispatched.get("error", ""),
                                "failure_class": dispatched.get("failure_class", ""),
                                "remaining_stages": remaining_stages,
                            },
                        )

                # Quality gate check (US10 + US14)
                if dcfg and dcfg.min_quality is not None and stage_result is not None:
                    from clawpipe.lessons import evaluate_with_llm_judge

                    scores = evaluate_with_llm_judge(stage_result, dispatched["name"], "")
                    avg_score = sum(scores.values()) / len(scores) if scores else 0.0

                    quality_retries = dispatched.get("_quality_retries", 0)

                    if avg_score >= dcfg.min_quality:
                        # PASS or PASS_WITH_WARNINGS
                        verdict = (
                            "pass"
                            if avg_score >= dcfg.min_quality + 0.1
                            else "pass_with_warnings"
                        )
                        emit_event(
                            log_path, "quality_gate_passed",
                            stage=dispatched["name"],
                            verdict=verdict,
                            score=round(avg_score, 3),
                        )
                    elif avg_score >= 0.3 and quality_retries < dcfg.max_quality_retries:
                        # REVISE -- return needs_dispatch with feedback
                        dispatched["status"] = "running"
                        dispatched["_quality_retries"] = quality_retries + 1
                        save_state(state, state_path)

                        feedback = [
                            f"{k}: {v:.2f}"
                            for k, v in scores.items()
                            if v < 0.7
                        ]
                        emit_event(
                            log_path, "quality_gate_rejected",
                            stage=dispatched["name"],
                            verdict="revise",
                            score=round(avg_score, 3),
                            feedback=feedback,
                        )

                        revised_task = (
                            f"{dcfg.command}\n\n"
                            f"Quality feedback (attempt {quality_retries + 1}): "
                            f"{'; '.join(feedback)}"
                        )
                        return _make_envelope(
                            EnvelopeStatus.NEEDS_DISPATCH.value, pipeline_id,
                            stage=dispatched["name"],
                            agent_id=dcfg.agent_id or dcfg.agent or dispatched["name"],
                            task=revised_task,
                            parallel=False,
                        )
                    else:
                        # FAIL -- mark failed immediately
                        dispatched["status"] = "failed"
                        dispatched["failure_class"] = "content"
                        dispatched["error"] = (
                            f"Quality gate FAIL: score {avg_score:.3f} "
                            f"below threshold {dcfg.min_quality}"
                        )
                        save_state(state, state_path)
                        emit_event(
                            log_path, "quality_gate_rejected",
                            stage=dispatched["name"],
                            verdict="fail",
                            score=round(avg_score, 3),
                        )

                # Continue execution from where we left off
                config = load_config(self.config_path, args={"pipeline_id": pipeline_id})
                return self._execute(config, state, state_path, log_path, run_dir, pipeline_id)

        # Reset failed/stalled stages to pending so they can be re-executed
        for s in state["stages"]:
            if s["status"] in ("failed", "stalled"):
                s["status"] = "pending"
                s["attempt"] = s.get("attempt", 0)
                s["failure_class"] = None
                s["error"] = None
                s["started_at"] = None
                s["completed_at"] = None
        state["status"] = "running"
        save_state(state, state_path)

        # Re-load config with pipeline_id context
        config = load_config(self.config_path, args={"pipeline_id": pipeline_id})
        return self._execute(config, state, state_path, log_path, run_dir, pipeline_id)

    def heartbeat(self, pipeline_id: str, stage: str, progress: str = "") -> dict:
        """Update heartbeat for a running dispatched stage (US16)."""
        config = load_config(self.config_path)
        run_dir = self._run_dir(config, pipeline_id)
        state_path = self._state_path(run_dir)
        log_path = self._log_path(run_dir)

        if not state_path.exists():
            return {"status": "error", "error": f"Pipeline {pipeline_id} not found"}

        state = load_state(state_path)
        for s in state["stages"]:
            if s["name"] == stage and s["status"] == "running":
                s["last_heartbeat"] = _now_iso()
                s["heartbeat_progress"] = progress
                save_state(state, state_path)
                emit_event(
                    log_path, "heartbeat_received",
                    stage=stage, progress=progress,
                    pipeline_id=pipeline_id,
                )
                return {"status": "ok", "stage": stage, "progress": progress}

        return {"status": "error", "error": f"Stage {stage} is not running"}

    def _skip_conditioned_stages(self, config: PipelineConfig, state: dict, rejected_stage: str) -> None:
        """Mark stages with conditions referencing rejected_stage as skipped."""
        for stage_cfg in config.stages:
            if stage_cfg.condition and rejected_stage in stage_cfg.condition:
                for s in state["stages"]:
                    if s["name"] == stage_cfg.name and s["status"] == "pending":
                        s["status"] = "skipped"
                        s["completed_at"] = _now_iso()

    def _execute(self, config: PipelineConfig, state: dict, state_path: Path,
                 log_path: Path, run_dir: Path, pipeline_id: str) -> Envelope:
        """Core execution loop — runs stages in dependency order."""
        start_time = time.monotonic()
        total_retries = 0
        opik_stage_spans: list[dict] = []

        # Initialize message bus for typed inter-stage messaging (v0.4.1)
        try:
            from clawpipe.protocol import MessageBus
            self._message_bus = MessageBus(log_path=log_path)
        except Exception:
            self._message_bus = None  # type: ignore[assignment]

        # Publish Agent Card at pipeline start (v0.5.1 — Pattern 15)
        try:
            from clawpipe.agent_card import get_agent_card
            emit_event(log_path, "agent_card_published", pipeline_id=pipeline_id,
                      **{k: v for k, v in get_agent_card().items() if isinstance(v, (str, int, float, bool))})
        except Exception:
            pass

        # Build a stage config map for easy lookup
        stage_cfg_map = {s.name: s for s in config.stages}

        # --- US1: Pre-run guardrails evaluation ---
        try:
            if config.guardrails:
                guardrail_context = {
                    "stage_count": len(config.stages),
                    **state.get("args", {}),
                }
                guardrail_results = evaluate_all_guardrails(
                    config.guardrails, guardrail_context, GuardrailScope.PRE_RUN,
                )
                state["guardrails_checked"] = guardrail_results
                save_state(state, state_path)

                for result in guardrail_results:
                    if not result["passed"]:
                        on_fail = result["on_fail"]
                        if on_fail == GuardrailOnFail.BLOCK.value:
                            emit_event(
                                log_path, "guardrail_blocked",
                                pipeline_id=pipeline_id,
                                guardrail=result["name"],
                                check=result["check"],
                            )
                            return _make_envelope(
                                EnvelopeStatus.FAILED.value, pipeline_id,
                                failure_class=FailureClass.VALIDATION.value,
                                error=f"GUARDRAIL_BLOCKED: {result['name']}",
                                resumable=False,
                                guardrails_checked=guardrail_results,
                            )
                        elif on_fail == GuardrailOnFail.REQUIRE_APPROVAL.value:
                            emit_event(
                                log_path, "guardrail_requires_approval",
                                pipeline_id=pipeline_id,
                                guardrail=result["name"],
                                check=result["check"],
                            )
                            return _make_envelope(
                                EnvelopeStatus.NEEDS_APPROVAL.value, pipeline_id,
                                stage="guardrail",
                                resumeToken=f"rt_{secrets.token_hex(8)}",
                                preview=f"Guardrail '{result['name']}' requires approval: {result['check']}",
                                options=["approve", "reject"],
                                guardrails_checked=guardrail_results,
                            )
                        else:
                            # warn — emit event and continue
                            emit_event(
                                log_path, "guardrail_checked",
                                pipeline_id=pipeline_id,
                                guardrail=result["name"],
                                passed=False,
                            )
                    else:
                        emit_event(
                            log_path, "guardrail_checked",
                            pipeline_id=pipeline_id,
                            guardrail=result["name"],
                            passed=True,
                        )
        except Exception:
            # Guardrail evaluation itself failed — treat as warn, continue
            pass

        # --- US3: Compute DAG execution waves ---
        try:
            execution_waves = compute_execution_waves(config.stages)
            state["execution_waves"] = [
                {"wave_index": w.wave_index, "stage_names": w.stage_names,
                 "dispatch_mode": w.dispatch_mode.value}
                for w in execution_waves
            ]
            save_state(state, state_path)
        except Exception:
            execution_waves = None

        while True:
            # Get current stage statuses
            stage_statuses = {s["name"]: s["status"] for s in state["stages"]}
            depends_cfg_map = {s.name: s for s in config.stages}

            # Find ALL runnable stages (US3: wave-based dispatch)
            runnable = []
            for stage_cfg in config.stages:
                st = stage_statuses.get(stage_cfg.name, "pending")
                if st != "pending":
                    continue
                if not self._depends_satisfied(
                    stage_cfg, stage_statuses, depends_cfg_map
                ):
                    continue
                runnable.append(stage_cfg)

            if not runnable:
                # Check if all done
                all_done = all(
                    s["status"] in ("completed", "skipped", "partial", "failed", "stalled")
                    for s in state["stages"]
                )
                if all_done:
                    # Check for failures
                    failed = [s for s in state["stages"] if s["status"] == "failed"]
                    if failed:
                        f = failed[0]
                        state["status"] = "failed"
                        state["completed_at"] = _now_iso()
                        save_state(state, state_path)
                        emit_event(log_path, "pipeline_failed", pipeline_id=pipeline_id, stage=f["name"])
                        return _make_envelope(
                            EnvelopeStatus.FAILED.value, pipeline_id,
                            stage=f["name"],
                            failure_class=f.get("failure_class") or FailureClass.CONTENT.value,
                            error=f.get("error") or "Stage failed",
                            resumable=True,
                            total_retries=total_retries,
                            lessons_extracted=0,
                        )

                    # All completed/skipped
                    completed_count = self._count_completed(state["stages"])
                    duration = time.monotonic() - start_time
                    state["status"] = "completed"
                    state["completed_at"] = _now_iso()
                    save_state(state, state_path)
                    emit_event(log_path, "pipeline_completed", pipeline_id=pipeline_id)

                    # US2: Emit Opik pipeline trace on completion
                    try:
                        pipeline_name_for_opik = (
                            config.pipeline["name"]
                            if isinstance(config.pipeline, dict)
                            else config.pipeline.name
                        )
                        composite_score = None
                        emit_pipeline_trace(
                            pipeline_id, pipeline_name_for_opik,
                            opik_stage_spans,
                            composite_quality_score=composite_score,
                            stage_count=len(config.stages),
                        )
                    except Exception:
                        emit_event(log_path, "opik_unavailable",
                                  pipeline_id=pipeline_id, context="pipeline_trace")

                    # Extract lessons
                    lessons_count = 0
                    try:
                        from clawpipe.lessons import extract_lessons
                        lessons = extract_lessons(log_path)
                        lessons_count = len(lessons)
                    except Exception:
                        pass

                    # Quality scoring post-run (v0.2.0 T038)
                    quality_score_obj = None
                    regression_detected = None
                    try:
                        from clawpipe.quality import (
                            check_regression,
                            compute_quality_score,
                            load_baseline,
                            update_baseline,
                        )
                        pipeline_name = (
                            config.pipeline["name"]
                            if isinstance(config.pipeline, dict)
                            else config.pipeline.name
                        )
                        stage_results = [
                            {
                                "name": s["name"],
                                "status": s["status"],
                                "duration_s": 0.0,
                                "attempt": s.get("attempt", 1),
                                "failure_class": s.get("failure_class"),
                            }
                            for s in state["stages"]
                        ]
                        quality_score_obj = compute_quality_score(
                            pipeline_id, stage_results, config.quality
                        )
                        state["quality_score"] = quality_score_obj.model_dump()
                        emit_event(
                            log_path,
                            "quality_scored",
                            pipeline_id=pipeline_id,
                            composite=quality_score_obj.composite,
                        )

                        # Regression detection
                        runs_parent = run_dir.parent
                        baseline = load_baseline(runs_parent, pipeline_name)
                        updated_baseline = update_baseline(
                            runs_parent, pipeline_name, quality_score_obj,
                            window_size=(config.quality.baseline_window if config.quality else 5),
                        )
                        if baseline and len(baseline.scores) >= 2:
                            threshold = (
                                config.quality.regression_threshold
                                if config.quality
                                else 0.2
                            )
                            regression_detected = check_regression(
                                baseline, quality_score_obj, threshold
                            )
                            if regression_detected:
                                emit_event(
                                    log_path,
                                    "regression_detected",
                                    pipeline_id=pipeline_id,
                                    composite=quality_score_obj.composite,
                                    baseline=updated_baseline.composite_average,
                                )

                        save_state(state, state_path)
                    except Exception:
                        pass

                    # Goal evaluation post-run (v0.3.0 T029)
                    goal_results = None
                    try:
                        from clawpipe.goals import evaluate_goals, load_goals
                        goals = load_goals(config)
                        if goals:
                            goal_evals = evaluate_goals(
                                goals, quality_score=quality_score_obj, run_state=state,
                            )
                            goal_results = [ge.model_dump(mode="json") for ge in goal_evals]
                            state["goal_evaluations"] = goal_results
                            for ge in goal_evals:
                                emit_event(log_path, "goal_evaluated",
                                          pipeline_id=pipeline_id, goal=ge.goal_name,
                                          passed=ge.passed, measured=ge.measured_value)
                            save_state(state, state_path)
                    except Exception:
                        pass

                    # Post-run learning: mine event log + extract principles (v0.5.1)
                    try:
                        from clawpipe.lessons import mine_event_log, transform_to_principle
                        patterns = mine_event_log(log_path)
                        for _pat in patterns:
                            principle = transform_to_principle(_pat)
                            emit_event(log_path, "principle_extracted",
                                      pipeline_id=pipeline_id,
                                      principle=principle.get("principle", ""),
                                      confidence=principle.get("confidence", 0.0))
                    except Exception:
                        pass

                    # Post-run exploration: extract discovery triggers (v0.5.1)
                    try:
                        from clawpipe.exploration import extract_discovery_triggers
                        triggers = extract_discovery_triggers(log_path, threshold=3)
                        for _trig in triggers:
                            emit_event(log_path, "discovery_trigger",
                                      pipeline_id=pipeline_id,
                                      error_signature=_trig.get("error_signature", ""),
                                      count=_trig.get("count", 0))
                    except Exception:
                        pass

                    # Mandatory audit logging (v0.3.0 T064)
                    audit_entry_path = None
                    try:
                        from clawpipe.audit import write_audit_entry
                        from clawpipe.models import AuditEntry
                        _pname = config.pipeline["name"] if isinstance(config.pipeline, dict) else config.pipeline.name
                        audit = AuditEntry(
                            pipeline_id=pipeline_id, pipeline_name=_pname,
                            started_at=state.get("started_at", ""),
                            completed_at=state.get("completed_at", ""), outcome=state["status"],
                            stages_summary=[{"name": s["name"], "status": s["status"]} for s in state["stages"]],
                            guardrails_evaluated=state.get("guardrails_checked", []),
                            goals_evaluated=state.get("goal_evaluations", []),
                            approvals=state.get("approvals", []),
                        )
                        audit_entry_path = write_audit_entry(audit, run_dir.parent / "audit")
                    except Exception:
                        pass

                    # Write run-summary.json (spec-173 FR-006/007)
                    try:
                        import json as _json
                        _dry_run_flag = state.get("args", {}).get("dry_run", "")
                        _run_summary = self._build_run_summary(
                            state["stages"],
                            pipeline_id=pipeline_id,
                            dry_run=bool(_dry_run_flag),
                        )
                        (run_dir / "run-summary.json").write_text(
                            _json.dumps(_run_summary, indent=2), encoding="utf-8"
                        )
                    except Exception as _e:
                        emit_event(log_path, "run_summary_write_failed", error=str(_e))

                    return _make_envelope(
                        EnvelopeStatus.OK.value, pipeline_id,
                        stages_completed=completed_count,
                        stages_remaining=0,
                        duration_s=round(duration, 2),
                        total_retries=total_retries,
                        lessons_extracted=lessons_count,
                        quality_score=quality_score_obj,
                        reflection_iterations=state.get("reflection_iterations") or None,
                        model_routes=None,
                        regression_detected=regression_detected,
                        goal_results=goal_results,
                        audit_entry_path=audit_entry_path,
                    )
                else:
                    # Stuck — some stages can't run but not all done
                    # (e.g. waiting for a dep that failed)
                    # US8: Adaptive replanning — if the blocker is an agent_dispatch
                    # stage and there are remaining stages, offer replan
                    failed_stages = [s for s in state["stages"] if s["status"] == "failed"]
                    remaining_stages = [
                        s["name"] for s in state["stages"]
                        if s["status"] in ("pending",)
                    ]
                    if failed_stages and remaining_stages:
                        f = failed_stages[0]
                        f_cfg = stage_cfg_map.get(f["name"])
                        if f_cfg and f_cfg.type == StageType.AGENT_DISPATCH:
                            emit_event(log_path, "replan_requested",
                                      stage=f["name"],
                                      remaining_stages=remaining_stages,
                                      pipeline_id=pipeline_id)
                            return _make_envelope(
                                EnvelopeStatus.NEEDS_REPLAN.value, pipeline_id,
                                stage=f["name"],
                                failure_context={
                                    "failed_stage": f["name"],
                                    "error": f.get("error", ""),
                                    "failure_class": f.get("failure_class", ""),
                                    "remaining_stages": remaining_stages,
                                },
                            )
                    # Write run-summary.json for failed/halted runs (spec-173 FR-006/007)
                    try:
                        import json as _json
                        _dry_run_flag = state.get("args", {}).get("dry_run", "")
                        _run_summary = self._build_run_summary(
                            state["stages"],
                            pipeline_id=pipeline_id,
                            dry_run=bool(_dry_run_flag),
                        )
                        (run_dir / "run-summary.json").write_text(
                            _json.dumps(_run_summary, indent=2), encoding="utf-8"
                        )
                    except Exception as _e:
                        emit_event(log_path, "run_summary_write_failed", error=str(_e))
                    break

            # --- US3: Wave dispatch — if multiple runnable command stages, run in parallel ---
            # Filter out stages whose thoroughness or conditions are not met first
            current_thoroughness = self._current_thoroughness(
                config, state["stages"], log_path=log_path
            )
            runnable_filtered = []
            for rc in runnable:
                if not _thoroughness_satisfied(rc, current_thoroughness):
                    self._update_stage_status(
                        state,
                        rc.name,
                        "skipped",
                        extra={
                            "skip_reason": "thoroughness",
                            "thoroughness_min": rc.thoroughness_min.value,
                            "thoroughness_current": current_thoroughness.value,
                        },
                        state_path=state_path,
                    )
                    emit_event(
                        log_path,
                        "stage_skipped",
                        stage=rc.name,
                        reason="thoroughness",
                        thoroughness_min=rc.thoroughness_min.value,
                        current=current_thoroughness.value,
                    )
                elif not self._condition_satisfied(rc, state["stages"]):
                    self._update_stage_status(state, rc.name, "skipped",
                                              state_path=state_path)
                    emit_event(log_path, "stage_skipped", stage=rc.name,
                              reason="condition_not_met")
                else:
                    runnable_filtered.append(rc)

            if not runnable_filtered:
                continue

            dispatch_stages = [
                s for s in runnable_filtered if s.type == StageType.AGENT_DISPATCH
            ]
            if len(dispatch_stages) > 1 and len(dispatch_stages) == len(runnable_filtered):
                dispatches: list[dict] = []
                emit_event(
                    log_path, "wave_dispatched",
                    pipeline_id=pipeline_id,
                    stage_names=[s.name for s in dispatch_stages],
                )
                _dispatch_paths = _resolve_paths(dict(config.paths), pipeline_id)
                _dispatch_artifacts = _dispatch_paths.get("artifacts", str(run_dir / "artifacts"))
                for dispatch_stage in dispatch_stages:
                    agent_id, task_desc, dispatch_data = self._build_dispatch_data(
                        dispatch_stage,
                        artifacts_path=_dispatch_artifacts,
                        paths=_dispatch_paths,
                        args=state.get("args") or {},
                        pipeline_id=pipeline_id,
                    )
                    self._update_stage_status(
                        state, dispatch_stage.name, "running", state_path=state_path
                    )
                    emit_event(
                        log_path, "agent_dispatch_requested",
                        stage=dispatch_stage.name,
                        agent_id=agent_id,
                        pipeline_id=pipeline_id,
                    )
                    dispatches.append(dispatch_data)
                save_state(state, state_path)
                return _make_envelope(
                    EnvelopeStatus.NEEDS_DISPATCH.value, pipeline_id,
                    stage=dispatch_stages[0].name,
                    agent_id=dispatches[0]["agent_id"],
                    task=dispatches[0]["task"],
                    dispatches=dispatches,
                    parallel=True,
                    artifacts_path=_dispatch_artifacts,
                )

            # Parallel execution for multiple command stages in the same wave
            command_stages = [
                s for s in runnable_filtered
                if (not s.type or s.type.value == "command") and s.type != StageType.REFLECTION
            ]
            non_command_stages = [
                s for s in runnable_filtered if s not in command_stages
            ]

            if len(command_stages) > 1:
                # Emit wave_dispatched event
                emit_event(
                    log_path, "wave_dispatched",
                    pipeline_id=pipeline_id,
                    stage_names=[s.name for s in command_stages],
                )

                def _run_one_command_stage(sc):
                    """Execute a single command stage with full retry logic. Returns (stage_name, success, span_data)."""
                    stage_state_local = next(s for s in state["stages"] if s["name"] == sc.name)
                    max_retries_local = stage_state_local.get("max_retries", 0)
                    timeout_local = stage_state_local.get("timeout", 300)
                    backoff_local = stage_state_local.get("backoff", "none")

                    # Input validation
                    if sc.input_schema:
                        input_data_path = str(run_dir / "input.json")
                        input_file = Path(input_data_path)
                        if input_file.exists():
                            try:
                                validate_input(input_data_path, sc.input_schema)
                            except (ValidationError, FileNotFoundError, ValueError) as e:
                                return (sc.name, False, {"failure_class": FailureClass.VALIDATION.value, "error": str(e)})

                    # Build pipeline context env for parallel stages
                    _par_env: dict[str, str] = {
                        "CLAWPIPE_PIPELINE_ID": pipeline_id,
                        "CLAWPIPE_RUN_DIR": str(run_dir),
                        "CLAWPIPE_STAGE_NAME": sc.name,
                    }
                    _par_paths = _resolve_paths(dict(config.paths), pipeline_id)
                    for pk, pv in _par_paths.items():
                        _par_env[f"CLAWPIPE_{pk.upper()}"] = str(pv)
                    for ak, av in (state.get("args") or {}).items():
                        _par_env[f"CLAWPIPE_{ak.upper()}"] = str(av)
                    for ek, ev in (sc.env or {}).items():
                        _par_env[str(ek)] = _resolve_env_value(
                            str(ev), _par_paths, state.get("args") or {}, pipeline_id
                        )

                    attempt_local = 0
                    while True:
                        attempt_local += 1
                        stage_start = time.monotonic()
                        result = execute_stage(
                            name=sc.name,
                            command=_resolve_runtime_command(
                                sc.command,
                                _par_paths,
                                state.get("args") or {},
                                pipeline_id,
                            ),
                            timeout=timeout_local,
                            attempt=attempt_local,
                            cwd=self._workspace_cwd,
                            env=_par_env,
                        )
                        stage_duration = time.monotonic() - stage_start

                        if result.success:
                            # Output contract enforcement
                            if _is_contract_spec_path(sc.output_contract):
                                contract_context = {
                                    "artifacts": _par_paths.get("artifacts", str(run_dir / "artifacts")),
                                    "base": _par_paths.get("base", str(run_dir)),
                                }
                                try:
                                    run_contract_assertions(
                                        _resolve_template_path(
                                            sc.output_contract, contract_context, pipeline_id
                                        ) or sc.output_contract,
                                        contract_context,
                                    )
                                except ContractViolation as e:
                                    return (sc.name, False, {"failure_class": FailureClass.CONTENT.value, "error": str(e)})

                            span_data = {
                                "stage_name": sc.name,
                                "duration_s": result.duration_s or stage_duration,
                                "model_used": None,
                                "failure_class": None,
                            }
                            return (sc.name, True, span_data)
                        else:
                            failure_class = classify_failure(result.exit_code, result.stderr)
                            retryable = retry_allowed(failure_class, attempt_local, max_retries_local)
                            if retryable:
                                wait = calculate_backoff(backoff_local, attempt_local)
                                if wait > 0:
                                    time.sleep(wait)
                                continue
                            else:
                                span_data = {
                                    "stage_name": sc.name,
                                    "duration_s": result.duration_s or stage_duration,
                                    "model_used": None,
                                    "failure_class": failure_class,
                                }
                                return (sc.name, False, {
                                    "failure_class": failure_class,
                                    "error": result.stderr.strip() or result.stdout.strip(),
                                    "span_data": span_data,
                                })

                with concurrent.futures.ThreadPoolExecutor(max_workers=len(command_stages)) as executor:
                    futures = {
                        executor.submit(_run_one_command_stage, sc): sc
                        for sc in command_stages
                    }
                    for future in concurrent.futures.as_completed(futures):
                        stage_name, success, data = future.result()
                        if success:
                            self._update_stage_status(state, stage_name, "completed",
                                                      state_path=state_path)
                            emit_event(log_path, "stage_completed", stage=stage_name,
                                      duration_s=data.get("duration_s"))
                            # US2: Opik span for successful stage
                            try:
                                span_info = {
                                    "stage_name": stage_name,
                                    "duration_s": data.get("duration_s"),
                                    "model_used": data.get("model_used"),
                                    "failure_class": None,
                                }
                                opik_stage_spans.append(span_info)
                                emit_stage_span(
                                    pipeline_id, stage_name,
                                    model_used=data.get("model_used"),
                                    duration_s=data.get("duration_s"),
                                )
                            except Exception:
                                emit_event(log_path, "opik_unavailable",
                                          pipeline_id=pipeline_id, stage=stage_name)
                        else:
                            fc = data.get("failure_class", FailureClass.CONTENT.value)
                            err = data.get("error", "Stage failed")
                            self._update_stage_status(
                                state, stage_name, "failed",
                                extra={"failure_class": fc, "error": err},
                                state_path=state_path,
                            )
                            emit_event(log_path, "stage_failed", stage=stage_name,
                                      failure_class=fc, error=err)
                            # US2: Opik span for failed stage
                            span_data = data.get("span_data", {})
                            try:
                                span_info = {
                                    "stage_name": stage_name,
                                    "duration_s": span_data.get("duration_s"),
                                    "model_used": span_data.get("model_used"),
                                    "failure_class": fc,
                                }
                                opik_stage_spans.append(span_info)
                                emit_stage_span(
                                    pipeline_id, stage_name,
                                    failure_class=fc,
                                    duration_s=span_data.get("duration_s"),
                                )
                            except Exception:
                                emit_event(log_path, "opik_unavailable",
                                          pipeline_id=pipeline_id, stage=stage_name)

                # Process any non-command stages sequentially after parallel wave
                if non_command_stages:
                    runnable_filtered = non_command_stages
                else:
                    continue

            # Sequential execution path (single runnable or non-command stages)
            stage_cfg = runnable_filtered[0]

            # BEADS pre-stage hook (v0.2.0 T065)
            if stage_cfg.beads_dependency:
                try:
                    from clawpipe.integrations.beads import beads_ready
                    stage_timeout = stage_cfg.timeout or config.defaults.get("timeout", 300)
                    ready = beads_ready(stage_cfg.beads_dependency, timeout=stage_timeout)
                    if ready:
                        emit_event(log_path, "beads_ready", stage=stage_cfg.name,
                                  work_unit=stage_cfg.beads_dependency)
                except TimeoutError:
                    self._update_stage_status(
                        state, stage_cfg.name, "failed",
                        extra={"failure_class": FailureClass.EXTERNAL.value,
                               "error": f"BEADS_TIMEOUT: bd ready {stage_cfg.beads_dependency}"},
                        state_path=state_path,
                    )
                    emit_event(log_path, "stage_failed", stage=stage_cfg.name,
                              failure_class=FailureClass.EXTERNAL.value,
                              error=f"BEADS_TIMEOUT: {stage_cfg.beads_dependency}")
                    continue
                except Exception:
                    pass  # Graceful degradation

            # Model routing (v0.2.0 T045)
            model_route = None
            if stage_cfg.reasoning_mode or config.defaults.get("reasoning_mode"):
                try:
                    from clawpipe.model_router import route_stage
                    from clawpipe.models import ReasoningMode
                    mode_str = (
                        stage_cfg.reasoning_mode.value
                        if stage_cfg.reasoning_mode
                        else config.defaults.get("reasoning_mode", "standard")
                    )
                    mode = ReasoningMode(mode_str)
                    model_route = route_stage(
                        stage_name=stage_cfg.name,
                        reasoning_mode=mode,
                        stage_type=stage_cfg.type.value if stage_cfg.type else "command",
                    )
                    emit_event(log_path, "model_routed", stage=stage_cfg.name,
                              model=model_route.resolved_model,
                              reasoning_mode=mode_str)
                    # Track in state
                    if "model_routes" not in state:
                        state["model_routes"] = []
                    state["model_routes"].append({
                        "stage_name": model_route.stage_name,
                        "reasoning_mode": model_route.reasoning_mode.value,
                        "resolved_model": model_route.resolved_model,
                        "complexity_score": model_route.complexity_score,
                        "cost_estimate": model_route.cost_estimate,
                    })
                except Exception:
                    pass

            # Reflection stage (v0.2.0 T017)
            if stage_cfg.type == StageType.REFLECTION and stage_cfg.reflection:
                # Adversarial isolation invariant (v0.5.1 — Pattern 15/MetaSwarm)
                # Reflection stages with adversarial_review get an isolated message bus
                _original_bus = None
                if stage_cfg.adversarial_review and hasattr(self, '_message_bus') and self._message_bus:
                    try:
                        from clawpipe.protocol import create_isolated_bus
                        _original_bus = self._message_bus
                        self._message_bus = create_isolated_bus(log_path=log_path)
                    except Exception:
                        pass

                try:
                    from clawpipe.reflection import run_reflection_loop
                    self._update_stage_status(state, stage_cfg.name, "running",
                                              state_path=state_path)
                    emit_event(log_path, "stage_started", stage=stage_cfg.name, attempt=1)

                    outcome = run_reflection_loop(
                        stage_cfg=stage_cfg,
                        run_dir=run_dir,
                        log_path=log_path,
                        pipeline_id=pipeline_id,
                        cwd=self._workspace_cwd,
                    )

                    # Track reflection iterations
                    if "reflection_iterations" not in state:
                        state["reflection_iterations"] = {}
                    state["reflection_iterations"][stage_cfg.name] = outcome.iterations

                    if outcome.passed:
                        self._update_stage_status(state, stage_cfg.name, "completed",
                                                  state_path=state_path)
                        emit_event(log_path, "stage_completed", stage=stage_cfg.name,
                                  stdout=outcome.final_result.stdout,
                                  duration_s=outcome.final_result.duration_s)
                    elif outcome.escalated:
                        # Return needs_approval envelope (T020)
                        resume_token = f"rt_{secrets.token_hex(8)}"
                        self._update_stage_status(
                            state, stage_cfg.name, "awaiting_approval",
                            extra={"resume_token": resume_token},
                            state_path=state_path,
                        )
                        return _make_envelope(
                            EnvelopeStatus.NEEDS_APPROVAL.value, pipeline_id,
                            stage=stage_cfg.name,
                            resumeToken=resume_token,
                            preview=f"Reflection exhausted {outcome.iterations} iterations. Review required.",
                            options=["approve", "reject"],
                            reflection_iterations=state.get("reflection_iterations"),
                        )
                    else:
                        # Producer failed
                        self._update_stage_status(
                            state, stage_cfg.name, "failed",
                            extra={"failure_class": FailureClass.CONTENT.value,
                                   "error": outcome.final_result.stderr or "Reflection failed"},
                            state_path=state_path,
                        )
                        emit_event(log_path, "stage_failed", stage=stage_cfg.name,
                                  failure_class=FailureClass.CONTENT.value,
                                  error=outcome.final_result.stderr)
                except Exception as e:
                    self._update_stage_status(
                        state, stage_cfg.name, "failed",
                        extra={"failure_class": FailureClass.ENGINEERING.value,
                               "error": str(e)},
                        state_path=state_path,
                    )
                    emit_event(log_path, "stage_failed", stage=stage_cfg.name,
                              failure_class=FailureClass.ENGINEERING.value,
                              error=str(e))
                finally:
                    # Restore original message bus after adversarial isolation (v0.5.1)
                    if _original_bus is not None:
                        self._message_bus = _original_bus
                continue

            # Agent dispatch stage — needs_dispatch protocol (v0.6.0)
            if stage_cfg.type == StageType.AGENT_DISPATCH:
                _single_paths = _resolve_paths(dict(config.paths), pipeline_id)
                _single_artifacts = _single_paths.get("artifacts", str(run_dir / "artifacts"))
                # Resolve ${run_artifacts} and other template vars in the task command
                _resolved_cmd = _resolve_runtime_command(
                    stage_cfg.command, _single_paths, state.get("args", {}), pipeline_id
                )
                _resolved_stage = stage_cfg.model_copy(update={"command": _resolved_cmd})
                agent_id, task_desc, dispatch_data = self._build_dispatch_data(_resolved_stage, artifacts_path=_single_artifacts)
                self._update_stage_status(state, stage_cfg.name, "running",
                                          state_path=state_path)
                emit_event(log_path, "agent_dispatch_requested", stage=stage_cfg.name,
                          agent_id=agent_id, pipeline_id=pipeline_id)
                save_state(state, state_path)

                return _make_envelope(
                    EnvelopeStatus.NEEDS_DISPATCH.value, pipeline_id,
                    stage=stage_cfg.name,
                    agent_id=agent_id,
                    task=task_desc,
                    dispatches=[dispatch_data],
                    parallel=False,
                    artifacts_path=_single_artifacts,
                )

            # Skill stage — invokes an OpenClaw skill via gateway tool (v0.9.0)
            if stage_cfg.type == StageType.SKILL:
                skill_name = stage_cfg.skill
                _skill_paths = _resolve_paths(dict(config.paths), pipeline_id)
                _skill_artifacts = _skill_paths.get("artifacts", str(run_dir / "artifacts"))
                _resolved_output_contract = _resolve_template_path(
                    stage_cfg.output_contract, _skill_paths, pipeline_id
                )
                # Resolve which agent executes this skill (v0.9.1)
                # Pipeline YAML sets `agent:` on skill stages; fall back to
                # creative-director for the beautify pipeline's design skills.
                _skill_agent = stage_cfg.agent or stage_cfg.agent_id or "creative-director"
                # v0.9.4: Resolve the managed SKILL.md path up front so the
                # agent can open it directly instead of shelling out to `find`,
                # which trips native exec approvals during live gateway runs.
                _skill_md_path = _resolve_skill_md_path(
                    skill_name, workspace_cwd=self._workspace_cwd
                )
                _rule_1 = (
                    f"1. Open and follow this exact SKILL.md directly: {_skill_md_path}.\n"
                    f"   Do not search for it with shell commands.\n"
                    if _skill_md_path
                    else f"1. Find the SKILL.md file for /{skill_name} and follow it directly.\n"
                )
                _skill_task = (
                    f"/{skill_name}\n\n"
                    f"You are executing this skill as part of the beautify pipeline "
                    f"(stage: '{stage_cfg.name}').\n\n"
                    f"EXECUTION RULES:\n"
                    f"{_rule_1}"
                    f"2. You ARE the agent executing this skill. Do not dispatch, delegate, "
                    f"or call any webhook.\n"
                    f"3. Return your output as structured data (JSON for analysis stages, "
                    f"HTML for generate stages).\n"
                    f"4. Do NOT wrap your response in conversational text. Return ONLY "
                    f"the skill output.\n"
                )
                if _is_html_transform_stage(stage_cfg):
                    _pipeline_preamble = (
                        "PIPELINE TRANSFORM MODE — READ THIS FIRST:\n"
                        "You are transforming HTML in an automated pipeline.\n"
                        "The current HTML page is in PRIOR STAGE OUTPUTS below.\n\n"
                        "CRITICAL OVERRIDES:\n"
                        "- SKIP 'MANDATORY PREPARATION' and '/frontend-design' invocation.\n"
                        "- SKIP 'Context Gathering Protocol'. That context is NOT available.\n"
                        "- Apply this skill's design improvements DIRECTLY to the HTML.\n"
                        "- Return the COMPLETE modified HTML page (<!DOCTYPE html> to </html>).\n"
                        "- Do NOT return JSON, analysis, critique, or improvement reports.\n"
                        "- Do NOT wrap output in markdown code blocks or conversational text.\n"
                        "- Do NOT truncate. Return the FULL page with your changes applied.\n"
                        "- If you see 'Don't fix issues — document them', IGNORE that.\n"
                        "  In pipeline mode, you MUST fix issues directly in the HTML.\n\n"
                    )
                    _skill_task = (
                        _pipeline_preamble
                        + f"/{skill_name}\n\n"
                        + f"You are executing this skill as part of the beautify pipeline "
                        + f"(stage: '{stage_cfg.name}').\n\n"
                        + "EXECUTION RULES:\n"
                        + f"{_rule_1}"
                        + "2. You ARE the agent. Do not dispatch or delegate.\n"
                        + "3. Return the COMPLETE modified HTML page. NOT JSON.\n"
                        + "4. Do NOT wrap response in conversational text or code blocks.\n"
                        + "5. Do NOT write files, make git commits, or use shell commands.\n"
                    )
                elif _is_html_generate_stage(stage_cfg):
                    _generate_preamble = (
                        "PIPELINE GENERATE MODE — READ THIS FIRST:\n"
                        "You are generating a complete HTML page in an automated pipeline.\n"
                        "Design context (brand, images, creative brief) is in PRIOR STAGE "
                        "OUTPUTS below.\n\n"
                        "CRITICAL OVERRIDES:\n"
                        "- Return the COMPLETE HTML page (<!DOCTYPE html> to </html>).\n"
                        "- Do NOT return JSON, analysis, critique, or improvement reports.\n"
                        "- Do NOT wrap output in markdown code blocks or conversational text.\n"
                        "- Do NOT truncate. Return the FULL page.\n"
                        "- Do NOT write files, make git commits, or use shell commands.\n\n"
                    )
                    _skill_task = (
                        _generate_preamble
                        + f"/{skill_name}\n\n"
                        + f"You are executing this skill as part of the beautify pipeline "
                        + f"(stage: '{stage_cfg.name}').\n\n"
                        + "EXECUTION RULES:\n"
                        + f"{_rule_1}"
                        + "2. You ARE the agent. Do not dispatch or delegate.\n"
                        + "3. Return the COMPLETE HTML page. NOT JSON.\n"
                        + "4. Do NOT wrap response in conversational text or code blocks.\n"
                        + "5. Do NOT write files, make git commits, or use shell commands.\n"
                    )
                if stage_cfg.prompt:
                    _skill_prompt = _resolve_runtime_command(
                        stage_cfg.prompt,
                        _skill_paths,
                        state.get("args") or {},
                        pipeline_id,
                    )
                    _skill_task += (
                        "\n\nTASK INSTRUCTIONS:\n"
                        f"{_skill_prompt}\n"
                    )
                # v0.9.2: Inline prior stage artifacts into the task message
                # so the gateway agent has context from completed dependencies.
                _dep_artifacts = []
                _total_inline_len = 0
                _num_deps = len(stage_cfg.depends_on or [])
                _max_total_inline, _per_dep_limit = _inline_budget(stage_cfg, _num_deps)
                for dep_name in (stage_cfg.depends_on or []):
                    dep_stage = next(
                        (s for s in state["stages"] if s["name"] == dep_name),
                        None,
                    )
                    if dep_stage and dep_stage.get("status") == "completed":
                        # Try the output_contract path first, then stage_name.json
                        _dep_cfg = next(
                            (s for s in config.stages if s.name == dep_name), None
                        )
                        _candidates = []
                        if _dep_cfg and _dep_cfg.output_contract:
                            _dep_contract = _resolve_template_path(
                                _dep_cfg.output_contract, _skill_paths, pipeline_id
                            )
                            if _dep_contract:
                                _candidates.append(Path(_dep_contract))
                        _candidates.append(
                            Path(_skill_artifacts) / f"{dep_name}.json"
                        )
                        for _cand in _candidates:
                            if _cand.exists():
                                try:
                                    _dep_content = _cand.read_text()
                                    _dep_meaningful = extract_meaningful_content(
                                        _dep_content
                                    )
                                    if len(_dep_meaningful) > _per_dep_limit:
                                        _dep_meaningful = (
                                            _dep_meaningful[:_per_dep_limit]
                                            + "\n[truncated]"
                                        )
                                    remaining_budget = _max_total_inline - _total_inline_len
                                    if remaining_budget <= 0:
                                        break
                                    if len(_dep_meaningful) > remaining_budget:
                                        _dep_meaningful = (
                                            _dep_meaningful[:remaining_budget]
                                            + "\n[truncated]"
                                        )
                                    _dep_artifacts.append(
                                        f"\n### {dep_name} output:\n"
                                        f"{_dep_meaningful}"
                                    )
                                    _total_inline_len += len(_dep_meaningful)
                                except Exception:
                                    pass
                                break
                if _dep_artifacts:
                    _skill_task += (
                        "\n\n--- PRIOR STAGE OUTPUTS ---"
                        + "".join(_dep_artifacts)
                    )
                _thinking_agents = {
                    "creative-director",
                    "frontend-engineer",
                    "brand-designer",
                }
                _thinking_flag = (
                    " --thinking medium" if _skill_agent in _thinking_agents else ""
                )
                # v0.9.5: Isolate each stage into its own session to prevent
                # cross-contamination from prior agent conversations.
                _stage_state = next(
                    (s for s in state["stages"] if s["name"] == stage_cfg.name), {}
                )
                _stage_attempt = _stage_state.get("attempt", 1)
                _session_id = f"clawpipe-{pipeline_id}-{stage_cfg.name}-attempt-{_stage_attempt}"
                skill_command = (
                    f"openclaw agent --agent {_skill_agent} "
                    f"--session-id {shlex.quote(_session_id)} "
                    f"--message {shlex.quote(_skill_task)} "
                    f"--json{_thinking_flag} --timeout {stage_cfg.timeout or 300}"
                )
                if stage_cfg.command:
                    # Allow command override for custom invocation
                    skill_command = _resolve_runtime_command(
                        stage_cfg.command,
                        _skill_paths,
                        state.get("args") or {},
                        pipeline_id,
                    )

                self._update_stage_status(state, stage_cfg.name, "running",
                                          state_path=state_path)
                emit_event(log_path, "stage_started", stage=stage_cfg.name,
                          attempt=1, skill=skill_name)

                result = execute_stage(
                    name=stage_cfg.name,
                    command=skill_command,
                    timeout=stage_cfg.timeout or 300,
                    cwd=self._workspace_cwd,
                    env={"CLAWPIPE_PIPELINE_ID": pipeline_id,
                         "CLAWPIPE_RUN_DIR": str(run_dir),
                         "CLAWPIPE_ARTIFACTS": _skill_artifacts,
                         "CLAWPIPE_SKILL": skill_name,
                         "CLAWPIPE_STAGE_NAME": stage_cfg.name,
                         **(
                             {"CLAWPIPE_OUTPUT_CONTRACT": _resolved_output_contract}
                             if _resolved_output_contract else {}
                         ),
                         **{str(k): _resolve_env_value(
                                str(v), _skill_paths, state.get("args") or {}, pipeline_id
                            ) for k, v in (stage_cfg.env or {}).items()}},
                )

                _ext = "html" if stage_cfg.output_format == OutputFormat.HTML else "json"
                if result.exit_code == 0 and result.stdout.strip():
                    _extracted = extract_meaningful_content(result.stdout)
                    if _extracted:
                        Path(_skill_artifacts).mkdir(parents=True, exist_ok=True)
                        _default_artifact = Path(_skill_artifacts) / f"{stage_cfg.name}.{_ext}"
                        _default_artifact.write_text(_extracted)
                        if (
                            _resolved_output_contract
                            and str(_default_artifact) != _resolved_output_contract
                        ):
                            _contract_path = Path(_resolved_output_contract)
                            _contract_path.parent.mkdir(parents=True, exist_ok=True)
                            _contract_path.write_text(_extracted)
                        emit_event(
                            log_path,
                            "artifact_extracted_from_stdout",
                            stage=stage_cfg.name,
                            length=len(_extracted),
                        )

                # v0.9.6: Verify output format when declared
                if result.exit_code == 0 and stage_cfg.output_format:
                    _verify_path = Path(_skill_artifacts) / f"{stage_cfg.name}.{_ext}"
                    if _verify_path.exists():
                        _format_violations = verify_output_format(
                            _verify_path.read_text(), stage_cfg.output_format.value
                        )
                        if _format_violations:
                            emit_event(
                                log_path,
                                "output_format_mismatch",
                                stage=stage_cfg.name,
                                expected=stage_cfg.output_format.value,
                                violations=_format_violations[:3],
                            )

                # Read structured output artifact if it exists
                _stage_output = None
                _artifact_candidates: list[Path] = []
                if _resolved_output_contract and _resolved_output_contract.endswith(".json"):
                    _artifact_candidates.append(Path(_resolved_output_contract))
                _artifact_candidates.append(Path(_skill_artifacts) / f"{stage_cfg.name}.{_ext}")
                for _artifact_path in _artifact_candidates:
                    if not _artifact_path.exists():
                        continue
                    try:
                        _stage_output = json.loads(_artifact_path.read_text())
                        break
                    except (json.JSONDecodeError, OSError) as _exc:
                        emit_event(
                            log_path,
                            "artifact_parse_error",
                            stage=stage_cfg.name,
                            error=str(_exc)[:200],
                            artifact=str(_artifact_path),
                        )

                if result.exit_code == 0:
                    if (
                        _is_contract_spec_path(stage_cfg.output_contract)
                        and _resolved_output_contract
                        and Path(_resolved_output_contract).exists()
                    ):
                        contract_context = {
                            "artifacts": _skill_artifacts,
                            "base": str(run_dir),
                        }
                        try:
                            run_contract_assertions(stage_cfg.output_contract, contract_context)
                        except ContractViolation as e:
                            self._update_stage_status(
                                state, stage_cfg.name, "failed",
                                extra={
                                    "error": str(e),
                                    "failure_class": FailureClass.CONTENT.value,
                                    **({"output": _stage_output} if _stage_output else {}),
                                },
                                state_path=state_path,
                            )
                            emit_event(log_path, "stage_failed", stage=stage_cfg.name,
                                      error=str(e)[:200])
                            save_state(state, state_path)
                            continue

                    self._update_stage_status(
                        state, stage_cfg.name, "completed",
                        extra={"output": _stage_output} if _stage_output else {},
                        state_path=state_path,
                    )
                    emit_event(log_path, "stage_completed", stage=stage_cfg.name,
                              duration_s=result.duration_s)
                else:
                    fc = classify_failure(result.exit_code, result.stderr or result.stdout)
                    self._update_stage_status(
                        state, stage_cfg.name, "failed",
                        extra={"error": result.stderr[:500], "failure_class": fc,
                               "output": _stage_output} if _stage_output else
                              {"error": result.stderr[:500], "failure_class": fc},
                        state_path=state_path,
                    )
                    emit_event(log_path, "stage_failed", stage=stage_cfg.name,
                              error=result.stderr[:200])
                save_state(state, state_path)
                continue

            # Rubric stage — evaluates quality scores against a rubric (v0.9.0)
            if stage_cfg.type == StageType.RUBRIC:
                from clawpipe.rubric import load_rubric, evaluate_rubric

                self._update_stage_status(state, stage_cfg.name, "running",
                                          state_path=state_path)
                emit_event(log_path, "stage_started", stage=stage_cfg.name, attempt=1)

                try:
                    rubric = load_rubric(stage_cfg.rubric_path)

                    # Read scores from the preceding stage's output artifact
                    scores = {}
                    for dep_name in (stage_cfg.depends_on or []):
                        dep_state = next(
                            (s for s in state["stages"] if s["name"] == dep_name), None
                        )
                        if dep_state and dep_state.get("output"):
                            dep_output = dep_state["output"]
                            # Look for a "dimensions" key with numeric scores
                            if isinstance(dep_output, dict) and "dimensions" in dep_output:
                                scores = dep_output["dimensions"]
                                break

                    if not scores:
                        raise ValueError(
                            f"Rubric stage '{stage_cfg.name}': no scores found in "
                            f"dependency outputs ({stage_cfg.depends_on})"
                        )

                    rubric_result = evaluate_rubric(rubric, scores)

                    self._update_stage_status(
                        state, stage_cfg.name, "completed",
                        extra={
                            "output": {
                                "composite_score": rubric_result.composite_score,
                                "passed": rubric_result.passed,
                                "verdict": "pass" if rubric_result.passed else "fail",
                                "criterion_results": {
                                    cr.name: {"score": cr.score, "passed": cr.passed}
                                    for cr in rubric_result.criteria_results
                                },
                            }
                        },
                        state_path=state_path,
                    )
                    emit_event(log_path, "rubric_evaluated", stage=stage_cfg.name,
                              composite=rubric_result.composite_score,
                              passed=rubric_result.passed)
                except Exception as e:
                    self._update_stage_status(
                        state, stage_cfg.name, "failed",
                        extra={"error": str(e)[:500]},
                        state_path=state_path,
                    )
                    emit_event(log_path, "stage_failed", stage=stage_cfg.name,
                              error=str(e)[:200])
                save_state(state, state_path)
                continue

            # Approval gate
            if stage_cfg.type and stage_cfg.type.value == "approval":
                # Generate preview
                if stage_cfg.preview_template:
                    preview = stage_cfg.preview_template
                else:
                    preview = self._get_preceding_stdout(state, stage_cfg.depends_on or [], run_dir)
                    if not preview:
                        preview = "Ready for review."

                resume_token = f"rt_{secrets.token_hex(8)}"

                # Multi-option approval (v0.3.0)
                if stage_cfg.approval_options:
                    from clawpipe.approval import present_approval_options

                    approval_data = present_approval_options(stage_cfg)
                    option_values = [o["value"] for o in approval_data["options"]]
                    resume_token = f"rt_{secrets.token_hex(8)}"
                    if stage_cfg.knowledge_approval:
                        from clawpipe.approval import create_knowledge_approval_token

                        secret = os.getenv("CLAWPIPE_KNOWLEDGE_APPROVAL_SECRET")
                        bundle_digest = _knowledge_approval_bundle_digest(stage_cfg, state, log_path)
                        if not secret:
                            return _make_envelope(
                                EnvelopeStatus.FAILED.value, pipeline_id,
                                failure_class=FailureClass.VALIDATION.value,
                                error="CLAWPIPE_KNOWLEDGE_APPROVAL_SECRET is required",
                                resumable=False,
                            )
                        if not bundle_digest:
                            return _make_envelope(
                                EnvelopeStatus.FAILED.value, pipeline_id,
                                failure_class=FailureClass.DATA.value,
                                error="knowledge approval bundle digest could not be resolved",
                                resumable=False,
                            )
                        knowledge_cfg = stage_cfg.knowledge_approval
                        resume_token = create_knowledge_approval_token(
                            secret=secret,
                            tenant_id=str(state.get("args", {}).get("tenant_id", "")),
                            run_id=pipeline_id,
                            stage=stage_cfg.name,
                            bundle_digest=bundle_digest,
                            allowed_options=option_values,
                            role=str(knowledge_cfg.get("role", "tenant-knowledge-approver")),
                            ttl_seconds=int(knowledge_cfg.get("ttl_seconds", 3600)),
                        )

                    self._update_stage_status(
                        state, stage_cfg.name, "awaiting_approval",
                        extra={
                            "resume_token": resume_token,
                            "approval_started_at": _now_iso(),
                        },
                        state_path=state_path,
                    )
                    emit_event(log_path, "stage_awaiting_approval", stage=stage_cfg.name,
                              resume_token=resume_token, options=option_values)

                    return _make_envelope(
                        EnvelopeStatus.NEEDS_APPROVAL.value, pipeline_id,
                        stage=stage_cfg.name,
                        resumeToken=resume_token,
                        preview=preview,
                        options=option_values,
                        timeout=approval_data.get("timeout"),
                        default_option=approval_data.get("default_option"),
                    )

                # Simple binary approval (v0.1.0 compat)
                self._update_stage_status(
                    state, stage_cfg.name, "awaiting_approval",
                    extra={"resume_token": resume_token},
                    state_path=state_path,
                )
                emit_event(log_path, "stage_awaiting_approval", stage=stage_cfg.name,
                          resume_token=resume_token)

                return _make_envelope(
                    EnvelopeStatus.NEEDS_APPROVAL.value, pipeline_id,
                    stage=stage_cfg.name,
                    resumeToken=resume_token,
                    preview=preview,
                    options=["approve", "reject"],
                )

            # Command stage
            stage_state = next(s for s in state["stages"] if s["name"] == stage_cfg.name)
            max_retries = stage_state.get("max_retries", 0)
            timeout = stage_state.get("timeout", 300)
            backoff_strategy = stage_state.get("backoff", "none")

            # Input validation (T033): run before retries if schema is configured
            if stage_cfg.input_schema:
                input_data_path = str(run_dir / "input.json")
                input_file = Path(input_data_path)
                if input_file.exists():
                    try:
                        validate_input(input_data_path, stage_cfg.input_schema)
                    except (ValidationError, FileNotFoundError, ValueError) as e:
                        self._update_stage_status(
                            state, stage_cfg.name, "failed",
                            extra={"failure_class": FailureClass.VALIDATION.value, "error": str(e)},
                            state_path=state_path,
                        )
                        emit_event(log_path, "stage_failed", stage=stage_cfg.name,
                                  failure_class=FailureClass.VALIDATION.value, error=str(e),
                                  attempt=0)
                        continue

            # RAG pre-stage retrieval (v0.4.1) + validation (v0.5.0)
            rag_env: dict[str, str] = {}
            if stage_cfg.rag_sources:
                try:
                    from clawpipe.integrations.rag import retrieve_context, validate_retrieval
                    import json as _json
                    _pname = config.pipeline["name"] if isinstance(config.pipeline, dict) else config.pipeline.name
                    chunks = retrieve_context(
                        stage_name=stage_cfg.name,
                        pipeline_name=_pname,
                        sources=stage_cfg.rag_sources,
                        threshold=stage_cfg.rag_threshold,
                        lessons_dir=run_dir.parent,
                    )
                    # v0.5.0: filter stale chunks
                    pre_filter_count = len(chunks)
                    chunks = validate_retrieval(chunks)
                    stale_count = pre_filter_count - len(chunks)
                    emit_event(log_path, "rag_validated", stage=stage_cfg.name,
                              fresh_count=len(chunks), pipeline_id=pipeline_id)
                    if stale_count > 0:
                        emit_event(log_path, "rag_stale_filtered", stage=stage_cfg.name,
                                  stale_count=stale_count, pipeline_id=pipeline_id)
                    if chunks:
                        rag_env["CLAWPIPE_RAG_CONTEXT"] = _json.dumps(
                            [c.model_dump(mode="json") for c in chunks]
                        )
                        emit_event(log_path, "rag_retrieved", stage=stage_cfg.name,
                                  chunk_count=len(chunks), pipeline_id=pipeline_id)
                        state.setdefault("rag_retrievals", []).append(
                            {"stage": stage_cfg.name, "chunks": len(chunks)}
                        )
                    else:
                        emit_event(log_path, "rag_empty", stage=stage_cfg.name,
                                  pipeline_id=pipeline_id)
                except Exception:
                    pass

            # Message injection pre-stage (v0.4.1)
            msg_env: dict[str, str] = {}
            if stage_cfg.subscribes and hasattr(self, '_message_bus'):
                try:
                    from clawpipe.protocol import inject_subscribed_messages
                    msg_env = inject_subscribed_messages(self._message_bus, stage_cfg.subscribes)
                    for _mt in stage_cfg.subscribes:
                        _msgs = self._message_bus.get_messages(_mt)
                        if _msgs:
                            emit_event(log_path, "message_received", stage=stage_cfg.name,
                                      message_type=_mt, count=len(_msgs), pipeline_id=pipeline_id)
                except Exception:
                    pass

            # Merge env overrides — always include pipeline context vars
            _pipeline_env: dict[str, str] = {
                "CLAWPIPE_PIPELINE_ID": pipeline_id,
                "CLAWPIPE_RUN_DIR": str(run_dir),
                "CLAWPIPE_CONFIG_PATH": str(self.config_path or ""),
                "CLAWPIPE_STAGE_NAME": stage_cfg.name,
            }
            # Add resolved path vars
            _seq_paths = _resolve_paths(dict(config.paths), pipeline_id)
            for pk, pv in _seq_paths.items():
                _pipeline_env[f"CLAWPIPE_{pk.upper()}"] = str(pv)
            # Add args as env vars
            for ak, av in (state.get("args") or {}).items():
                _pipeline_env[f"CLAWPIPE_{ak.upper()}"] = str(av)
            for ek, ev in (stage_cfg.env or {}).items():
                _pipeline_env[str(ek)] = _resolve_env_value(
                    str(ev), _seq_paths, state.get("args") or {}, pipeline_id
                )
            _combined_env = {**_pipeline_env, **rag_env, **msg_env}

            # Interview stages require an interactive chat session — skip in CLI/direct runs.
            # skip_behavior: emit_absent means downstream deps treat absent output as ok.
            if stage_cfg.type == StageType.INTERVIEW:
                self._update_stage_status(state, stage_cfg.name, "skipped",
                                          state_path=state_path)
                emit_event(log_path, "stage_skipped", stage=stage_cfg.name,
                          reason="interview stage requires interactive session",
                          pipeline_id=pipeline_id)
                save_state(state, state_path)
                continue

            attempt = 0
            while True:
                attempt += 1
                self._update_stage_status(state, stage_cfg.name, "running",
                                          state_path=state_path)
                emit_event(log_path, "stage_started", stage=stage_cfg.name, attempt=attempt)

                # ReAct reasoning loop (v0.4.1)
                _use_react = (
                    (stage_cfg.reasoning_mode and stage_cfg.reasoning_mode.value == "react")
                    or stage_cfg.react_config is not None
                )
                if _use_react:
                    try:
                        from clawpipe.reasoning import run_react_loop
                        _max_iter = (stage_cfg.react_config or {}).get("max_iterations", 3)
                        result = run_react_loop(
                            stage_cfg=stage_cfg,
                            run_dir=run_dir,
                            log_path=log_path,
                            pipeline_id=pipeline_id,
                            cwd=self._workspace_cwd,
                            max_iterations=_max_iter,
                        )
                    except Exception as _react_err:
                        result = execute_stage(
                            name=stage_cfg.name,
                            command=_resolve_runtime_command(
                                stage_cfg.command,
                                _seq_paths,
                                state.get("args") or {},
                                pipeline_id,
                            ),
                            timeout=timeout,
                            attempt=attempt,
                            cwd=self._workspace_cwd,
                            env=_combined_env,
                        )
                else:
                    result = execute_stage(
                        name=stage_cfg.name,
                        command=_resolve_runtime_command(
                            stage_cfg.command,
                            _seq_paths,
                            state.get("args") or {},
                            pipeline_id,
                        ),
                        timeout=timeout,
                        attempt=attempt,
                        cwd=self._workspace_cwd,
                        env=_combined_env,
                    )

                if result.success:
                    # Output contract enforcement (T034, T039)
                    if _is_contract_spec_path(stage_cfg.output_contract):
                        contract_context = {
                            "artifacts": _seq_paths.get("artifacts", str(run_dir / "artifacts")),
                            "base": _seq_paths.get("base", str(run_dir)),
                        }
                        try:
                            run_contract_assertions(
                                _resolve_template_path(
                                    stage_cfg.output_contract, contract_context, pipeline_id
                                ) or stage_cfg.output_contract,
                                contract_context,
                            )
                        except ContractViolation as e:
                            self._update_stage_status(
                                state, stage_cfg.name, "failed",
                                extra={"failure_class": FailureClass.CONTENT.value, "error": str(e)},
                                state_path=state_path,
                            )
                            emit_event(log_path, "stage_failed", stage=stage_cfg.name,
                                      failure_class=FailureClass.CONTENT.value, error=str(e),
                                      attempt=attempt)
                            break

                    self._update_stage_status(state, stage_cfg.name, "completed",
                                              state_path=state_path)
                    emit_event(log_path, "stage_completed", stage=stage_cfg.name,
                              stdout=result.stdout, duration_s=result.duration_s)

                    # Message publishing post-stage (v0.4.1)
                    if stage_cfg.publishes and hasattr(self, '_message_bus') and self._message_bus:
                        try:
                            from clawpipe.models import StageMessage
                            from datetime import datetime as _dt, timezone as _tz
                            for _mt in stage_cfg.publishes:
                                _msg = StageMessage(
                                    type=_mt,
                                    data={"stdout": (result.stdout or "")[:500]},
                                    publisher=stage_cfg.name,
                                    published_at=_dt.now(_tz.utc).isoformat(),
                                )
                                self._message_bus.publish(_msg)
                                emit_event(log_path, "message_published", stage=stage_cfg.name,
                                          message_type=_mt, pipeline_id=pipeline_id)
                            state.setdefault("messages_published", []).extend(
                                [m.model_dump(mode="json") for m in self._message_bus.all_messages()[-len(stage_cfg.publishes):]]
                            )
                        except Exception:
                            pass

                    # BEADS post-stage hook (v0.2.0 T066)
                    if stage_cfg.beads_prime:
                        try:
                            from clawpipe.integrations.beads import beads_prime
                            beads_prime(result.stdout or "")
                            emit_event(log_path, "beads_primed", stage=stage_cfg.name)
                        except Exception:
                            pass  # Graceful degradation

                    # US2: Opik span for successful command stage
                    try:
                        _model_used = None
                        if model_route:
                            _model_used = model_route.resolved_model
                        span_info = {
                            "stage_name": stage_cfg.name,
                            "duration_s": result.duration_s,
                            "model_used": _model_used,
                            "failure_class": None,
                        }
                        opik_stage_spans.append(span_info)
                        emit_stage_span(
                            pipeline_id, stage_cfg.name,
                            model_used=_model_used,
                            duration_s=result.duration_s,
                        )
                    except Exception:
                        emit_event(log_path, "opik_unavailable",
                                  pipeline_id=pipeline_id, stage=stage_cfg.name)

                    break
                else:
                    failure_class = classify_failure(result.exit_code, result.stderr)
                    retryable = retry_allowed(failure_class, attempt, max_retries)

                    if retryable:
                        total_retries += 1
                        wait = calculate_backoff(backoff_strategy, attempt)
                        emit_event(log_path, "stage_retrying", stage=stage_cfg.name,
                                  attempt=attempt, failure_class=failure_class,
                                  wait_s=wait)
                        if wait > 0:
                            time.sleep(wait)
                        continue
                    else:
                        self._update_stage_status(
                            state, stage_cfg.name, "failed",
                            extra={"failure_class": failure_class, "error": result.stderr.strip() or result.stdout.strip()},
                            state_path=state_path,
                        )
                        emit_event(log_path, "stage_failed", stage=stage_cfg.name,
                                  failure_class=failure_class, error=result.stderr,
                                  attempt=attempt)

                        # US2: Opik span for failed command stage
                        try:
                            _model_used = None
                            if model_route:
                                _model_used = model_route.resolved_model
                            span_info = {
                                "stage_name": stage_cfg.name,
                                "duration_s": result.duration_s,
                                "model_used": _model_used,
                                "failure_class": failure_class,
                            }
                            opik_stage_spans.append(span_info)
                            emit_stage_span(
                                pipeline_id, stage_cfg.name,
                                model_used=_model_used,
                                duration_s=result.duration_s,
                                failure_class=failure_class,
                            )
                        except Exception:
                            emit_event(log_path, "opik_unavailable",
                                      pipeline_id=pipeline_id, stage=stage_cfg.name)

                        break

        # Shouldn't reach here normally, but handle gracefully
        duration = time.monotonic() - start_time
        completed_count = self._count_completed(state["stages"])
        return _make_envelope(
            EnvelopeStatus.OK.value, pipeline_id,
            stages_completed=completed_count,
            stages_remaining=self._count_remaining(state["stages"]),
            duration_s=round(duration, 2),
            total_retries=total_retries,
            lessons_extracted=0,
        )

    def show(self, pipeline_id: str) -> dict:
        """Get compact pipeline status dict."""
        config = load_config(self.config_path)
        run_dir = self._run_dir(config, pipeline_id)
        state_path = self._state_path(run_dir)

        if not state_path.exists():
            return {"status": "error", "error": f"Pipeline {pipeline_id} not found"}

        state = load_state(state_path)
        current_stage = next(
            (s["name"] for s in state["stages"] if s["status"] == "running"), None
        )
        return {
            "status": "ok",
            "state": {
                "pipeline_id": state["pipeline_id"],
                "pipeline_name": state["pipeline_name"],
                "status": state["status"],
                "current_stage": current_stage,
                "stages": [
                    {
                        "name": s["name"],
                        "status": s["status"],
                        "attempt": s.get("attempt", 0),
                        "duration_s": None,  # TODO: calculate
                    }
                    for s in state["stages"]
                ],
            },
        }

    def lessons_summary(self, pipeline_id: str) -> dict:
        """Get aggregated lessons for a pipeline run."""
        config = load_config(self.config_path)
        run_dir = self._run_dir(config, pipeline_id)
        log_path = self._log_path(run_dir)

        if not log_path.exists():
            return {"status": "ok", "lessons": []}

        try:
            from clawpipe.lessons import extract_lessons
            lessons = extract_lessons(log_path)
            return {"status": "ok", "lessons": lessons}
        except Exception as e:
            return {"status": "error", "error": str(e)}
