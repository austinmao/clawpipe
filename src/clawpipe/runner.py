"""Pipeline runner — orchestrates stage execution, approval gates, and resume."""

from __future__ import annotations

import copy
import os
import re
import secrets
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import yaml

from clawpipe.config import load_config
from clawpipe.contracts import ContractViolation, run_contract_assertions
from clawpipe.event_log import emit_event
from clawpipe.models import (
    Envelope,
    EnvelopeStatus,
    FailureClass,
    PipelineConfig,
    StageStatus,
    StageType,
)
from clawpipe.retry import calculate_backoff, classify_failure, is_retryable, retry_allowed
from clawpipe.stage import StageResult, execute_stage
from clawpipe.state import InvalidTransitionError, load_state, save_state
from clawpipe.validation import ValidationError, validate_input


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _resolve_paths(paths: dict, pipeline_id: str) -> dict:
    """Resolve ${pipeline_id} and ${base} references in path templates."""
    resolved: dict[str, str] = {}
    ctx = {"pipeline_id": pipeline_id}
    for key, template in paths.items():
        val = template
        # Resolve in dependency order: use already-resolved keys
        for rk, rv in resolved.items():
            val = val.replace(f"${{{rk}}}", rv)
        val = val.replace("${pipeline_id}", pipeline_id)
        resolved[key] = val
    return resolved


def _evaluate_condition(condition: str, stages: list[dict]) -> bool:
    """Evaluate a dot-path boolean condition like '$review.approved'.

    Supports:
    - '$stage.approved'                      — boolean check (v0.1.0)
    - '$stage.approval.value == option_val'  — multi-option check (v0.3.0)

    Returns True if condition is satisfied, False otherwise.
    """
    if not condition:
        return True

    # v0.3.0: match '$stage.approval.value == literal' pattern
    eq_match = re.match(
        r"\$([a-zA-Z0-9_\-]+)\.approval\.value\s*==\s*(\S+)", condition
    )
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
    # Strip leading $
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


def _make_envelope(status: str, pipeline_id: str, **kwargs) -> Envelope:
    return Envelope(status=status, pipeline_id=pipeline_id, **kwargs)


class PipelineRunner:
    """Orchestrates pipeline execution: init, sequence, approval gates, resume."""

    def __init__(self, config_path: str):
        self.config_path = config_path
        self._config: Optional[PipelineConfig] = None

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

        state = {
            "pipeline_id": pipeline_id,
            "pipeline_name": config.pipeline["name"] if isinstance(config.pipeline, dict) else config.pipeline.name,
            "config_path": self.config_path,
            "status": "running",
            "started_at": _now_iso(),
            "completed_at": None,
            "stages": stages,
            "args": args,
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

    def _depends_satisfied(self, stage_cfg, stage_statuses: dict) -> bool:
        """Return True if all depends_on stages are in a terminal state."""
        for dep in (stage_cfg.depends_on or []):
            dep_status = stage_statuses.get(dep, "pending")
            if dep_status not in ("completed", "skipped", "partial", "failed"):
                return False
        return True

    def _condition_satisfied(self, stage_cfg, stages: list) -> bool:
        """Return True if stage condition is met (or no condition)."""
        if not stage_cfg.condition:
            return True
        return _evaluate_condition(stage_cfg.condition, stages)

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

    def run(self, pipeline_id: Optional[str] = None, args: Optional[dict] = None) -> Envelope:
        """Start a new pipeline run.

        Returns an Envelope:
        - status="ok" if all stages complete
        - status="needs_approval" if paused at an approval gate
        - status="failed" if a stage fails and retries are exhausted
        """
        if pipeline_id is None:
            pipeline_id = str(uuid.uuid4())[:8]
        if args is None:
            args = {}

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

        # Build a stage config map for easy lookup
        stage_cfg_map = {s.name: s for s in config.stages}

        while True:
            # Get current stage statuses
            stage_statuses = {s["name"]: s["status"] for s in state["stages"]}

            # Find next runnable stage
            runnable = []
            for stage_cfg in config.stages:
                st = stage_statuses.get(stage_cfg.name, "pending")
                if st != "pending":
                    continue
                if not self._depends_satisfied(stage_cfg, stage_statuses):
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
                    break

            # Execute next runnable stage
            stage_cfg = runnable[0]

            # Check condition
            if not self._condition_satisfied(stage_cfg, state["stages"]):
                self._update_stage_status(state, stage_cfg.name, "skipped",
                                          state_path=state_path)
                emit_event(log_path, "stage_skipped", stage=stage_cfg.name,
                          reason="condition_not_met")
                continue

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
                        cwd=str(run_dir.parent.parent),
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

            attempt = 0
            while True:
                attempt += 1
                self._update_stage_status(state, stage_cfg.name, "running",
                                          state_path=state_path)
                emit_event(log_path, "stage_started", stage=stage_cfg.name, attempt=attempt)

                result = execute_stage(
                    name=stage_cfg.name,
                    command=stage_cfg.command or "",
                    timeout=timeout,
                    attempt=attempt,
                    cwd=str(run_dir.parent.parent),  # repo root
                )

                if result.success:
                    # Output contract enforcement (T034, T039)
                    if stage_cfg.output_contract:
                        contract_context = {
                            "artifacts": str(run_dir / "artifacts"),
                            "base": str(run_dir),
                        }
                        try:
                            run_contract_assertions(stage_cfg.output_contract, contract_context)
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

                    # BEADS post-stage hook (v0.2.0 T066)
                    if stage_cfg.beads_prime:
                        try:
                            from clawpipe.integrations.beads import beads_prime
                            beads_prime(result.stdout or "")
                            emit_event(log_path, "beads_primed", stage=stage_cfg.name)
                        except Exception:
                            pass  # Graceful degradation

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
