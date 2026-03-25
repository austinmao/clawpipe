"""Pipeline runner — orchestrates stage execution, approval gates, and resume."""

from __future__ import annotations

import concurrent.futures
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
    PipelineConfig,
    StageStatus,
    StageType,
)
from clawpipe.retry import calculate_backoff, classify_failure, is_retryable, retry_allowed
from clawpipe.stage import StageResult, dispatch_agent, execute_stage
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

            # Find ALL runnable stages (US3: wave-based dispatch)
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

            # --- US3: Wave dispatch — if multiple runnable command stages, run in parallel ---
            # Filter out stages whose conditions are not met first
            runnable_filtered = []
            for rc in runnable:
                if not self._condition_satisfied(rc, state["stages"]):
                    self._update_stage_status(state, rc.name, "skipped",
                                              state_path=state_path)
                    emit_event(log_path, "stage_skipped", stage=rc.name,
                              reason="condition_not_met")
                else:
                    runnable_filtered.append(rc)

            if not runnable_filtered:
                continue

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
                    }
                    for pk, pv in paths.items():
                        _par_env[f"CLAWPIPE_{pk.upper()}"] = str(pv)
                    for ak, av in (state.get("args") or {}).items():
                        _par_env[f"CLAWPIPE_{ak.upper()}"] = str(av)

                    attempt_local = 0
                    while True:
                        attempt_local += 1
                        stage_start = time.monotonic()
                        result = execute_stage(
                            name=sc.name,
                            command=sc.command or "",
                            timeout=timeout_local,
                            attempt=attempt_local,
                            cwd=str(run_dir.parent.parent),
                            env=_par_env,
                        )
                        stage_duration = time.monotonic() - stage_start

                        if result.success:
                            # Output contract enforcement
                            if sc.output_contract:
                                contract_context = {
                                    "artifacts": str(run_dir / "artifacts"),
                                    "base": str(run_dir),
                                }
                                try:
                                    run_contract_assertions(sc.output_contract, contract_context)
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
                finally:
                    # Restore original message bus after adversarial isolation (v0.5.1)
                    if _original_bus is not None:
                        self._message_bus = _original_bus
                continue

            # Agent dispatch stage (v0.5.0 US3)
            if stage_cfg.type == StageType.AGENT_DISPATCH:
                agent_id = stage_cfg.agent_id or stage_cfg.agent or stage_cfg.name
                self._update_stage_status(state, stage_cfg.name, "running",
                                          state_path=state_path)
                emit_event(log_path, "agent_dispatched", stage=stage_cfg.name,
                          agent_id=agent_id, pipeline_id=pipeline_id)

                try:
                    gateway_url = os.environ.get(
                        "CLAWPIPE_GATEWAY_URL", "http://localhost:18789"
                    )
                    agent_timeout = (
                        stage_cfg.timeout
                        or config.defaults.get("timeout", 300)
                    )
                    result = dispatch_agent(
                        agent_id=agent_id,
                        task=stage_cfg.command or f"Execute stage {stage_cfg.name}",
                        pipeline_id=pipeline_id,
                        timeout=agent_timeout,
                        gateway_url=gateway_url,
                    )
                    self._update_stage_status(state, stage_cfg.name, "completed",
                                              state_path=state_path)
                    emit_event(log_path, "agent_completed", stage=stage_cfg.name,
                              agent_id=agent_id,
                              stdout=result.stdout, duration_s=result.duration_s)
                except RuntimeError:
                    # Fallback to command execution
                    emit_event(log_path, "agent_fallback", stage=stage_cfg.name,
                              agent_id=agent_id, pipeline_id=pipeline_id)
                    fallback_cmd = stage_cfg.command or ""
                    if fallback_cmd:
                        fallback_timeout = (
                            stage_cfg.timeout
                            or config.defaults.get("timeout", 300)
                        )
                        result = execute_stage(
                            name=stage_cfg.name,
                            command=fallback_cmd,
                            timeout=fallback_timeout,
                            attempt=1,
                            cwd=str(run_dir.parent.parent),
                        )
                        if result.success:
                            self._update_stage_status(state, stage_cfg.name, "completed",
                                                      state_path=state_path)
                            emit_event(log_path, "stage_completed", stage=stage_cfg.name,
                                      stdout=result.stdout, duration_s=result.duration_s)
                        else:
                            failure_class = classify_failure(result.exit_code, result.stderr)
                            self._update_stage_status(
                                state, stage_cfg.name, "failed",
                                extra={"failure_class": failure_class,
                                       "error": result.stderr.strip() or result.stdout.strip()},
                                state_path=state_path,
                            )
                            emit_event(log_path, "stage_failed", stage=stage_cfg.name,
                                      failure_class=failure_class, error=result.stderr)
                    else:
                        self._update_stage_status(
                            state, stage_cfg.name, "failed",
                            extra={"failure_class": FailureClass.EXTERNAL.value,
                                   "error": "Agent dispatch failed and no fallback command"},
                            state_path=state_path,
                        )
                        emit_event(log_path, "stage_failed", stage=stage_cfg.name,
                                  failure_class=FailureClass.EXTERNAL.value,
                                  error="Agent dispatch failed and no fallback command")
                except Exception as e:
                    # Timeout or other unexpected failure
                    emit_event(log_path, "agent_timeout", stage=stage_cfg.name,
                              agent_id=agent_id, pipeline_id=pipeline_id,
                              error=str(e))
                    self._update_stage_status(
                        state, stage_cfg.name, "failed",
                        extra={"failure_class": FailureClass.EXTERNAL.value,
                               "error": f"Agent dispatch error: {e}"},
                        state_path=state_path,
                    )
                    emit_event(log_path, "stage_failed", stage=stage_cfg.name,
                              failure_class=FailureClass.EXTERNAL.value,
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
                "CLAWPIPE_CONFIG_PATH": str(self._config_path or ""),
            }
            # Add resolved path vars
            for pk, pv in paths.items():
                _pipeline_env[f"CLAWPIPE_{pk.upper()}"] = str(pv)
            # Add args as env vars
            for ak, av in (state.get("args") or {}).items():
                _pipeline_env[f"CLAWPIPE_{ak.upper()}"] = str(av)
            _combined_env = {**_pipeline_env, **rag_env, **msg_env}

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
                            cwd=str(run_dir.parent.parent),
                            max_iterations=_max_iter,
                        )
                    except Exception as _react_err:
                        result = execute_stage(
                            name=stage_cfg.name,
                            command=stage_cfg.command or "",
                            timeout=timeout,
                            attempt=attempt,
                            cwd=str(run_dir.parent.parent),
                            env=_combined_env,
                        )
                else:
                    result = execute_stage(
                        name=stage_cfg.name,
                        command=stage_cfg.command or "",
                        timeout=timeout,
                        attempt=attempt,
                        cwd=str(run_dir.parent.parent),
                        env=_combined_env,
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
