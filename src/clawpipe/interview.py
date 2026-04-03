"""Interview stage handler for ClawPipe.

Delegates to ClawInterview engine for contract compilation,
input resolution, and turn-by-turn brainstorming interviews.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable

from clawpipe.models import (
    Envelope,
    EnvelopeStatus,
    FailureClass,
    InterviewEnvelopePayload,
    StageConfig,
)

logger = logging.getLogger("clawpipe.interview")


# ---------------------------------------------------------------------------
# Custom exceptions
# ---------------------------------------------------------------------------


class MissingContractError(Exception):
    """Raised when a participating target is missing its interview contract."""


# ---------------------------------------------------------------------------
# Stage handler
# ---------------------------------------------------------------------------


class InterviewStageHandler:
    """Handles interview stage execution by delegating to ClawInterview."""

    def __init__(self, stage_config: StageConfig, run_dir: Path) -> None:
        self._config = stage_config
        self._run_dir = run_dir
        self._engine = None  # Lazy import to avoid hard dep

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _pipeline_id(self) -> str:
        """Return a stable pipeline identifier for Envelope construction."""
        return self._config.name if hasattr(self._config, "name") else "unknown"

    def _get_engine(self):
        """Lazy import of ClawInterview engine."""
        if self._engine is None:
            try:
                from clawinterview.engine import InterviewEngine

                self._engine = InterviewEngine()
            except ImportError:
                logger.error("clawinterview package not installed")
                raise
        return self._engine

    def _build_needs_input_envelope(self, turn: Any) -> Envelope:
        """Build a NEEDS_INPUT envelope from a pending interview turn."""
        payload = InterviewEnvelopePayload(
            prompt=turn.question,
            recommendation=turn.recommendation or "",
            options=[opt.model_dump() for opt in turn.options],
            layer=turn.layer,
            summary=turn.summary,
        )
        return Envelope(
            status=EnvelopeStatus.NEEDS_INPUT,
            pipeline_id=self._pipeline_id(),
            stages_completed=0,
            interview_payload=payload.model_dump(),
        )

    def _execute_with_engine(
        self,
        engine: Any,
        target_contracts: Any,
        context: Any,
        bypass: bool = False,
    ) -> Envelope:
        """Core execution logic shared by execute() and execute_with_repair()."""
        from clawinterview.models import ResolutionContext

        state = engine.start(
            pipeline_id=self._pipeline_id(),
            run_id=str(self._run_dir.name),
            target_contracts=target_contracts,
            context=ResolutionContext(**context) if isinstance(context, dict) else context,
            bypass_mode=bypass,
            run_dir=self._run_dir,
        )

        if engine.is_complete(state):
            return Envelope(
                status=EnvelopeStatus.OK,
                pipeline_id=self._pipeline_id(),
                stages_completed=1,
            )

        current_turn = engine.get_current_turn(state)
        if current_turn is None:
            return Envelope(
                status=EnvelopeStatus.FAILED,
                pipeline_id=self._pipeline_id(),
                failure_class=FailureClass.ENGINEERING,
                error="No turn planned but interview incomplete",
            )

        return self._build_needs_input_envelope(current_turn)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def execute(self, target_contracts: Any, context: Any, bypass: bool = False) -> Envelope:
        """Execute the interview stage. Returns an Envelope."""
        engine = self._get_engine()
        return self._execute_with_engine(engine, target_contracts, context, bypass)

    def resume(self, response: str, context: Any = None) -> Envelope:
        """Resume interview with operator response. Returns an Envelope."""
        engine = self._get_engine()
        from clawinterview.models import ResolutionContext
        from clawinterview.state import load_interview_state

        state = load_interview_state(self._run_dir)
        if state is None:
            return Envelope(
                status=EnvelopeStatus.FAILED,
                pipeline_id=self._pipeline_id(),
                failure_class=FailureClass.DATA,
                error="No interview state to resume",
            )

        ctx = (
            ResolutionContext(**context)
            if isinstance(context, dict)
            else (context or ResolutionContext())
        )
        state = engine.process_response(state, response, context=ctx, run_dir=self._run_dir)

        if engine.is_complete(state):
            return Envelope(
                status=EnvelopeStatus.OK,
                pipeline_id=self._pipeline_id(),
                stages_completed=1,
            )

        current_turn = engine.get_current_turn(state)
        if current_turn is None:
            return Envelope(
                status=EnvelopeStatus.OK,
                pipeline_id=self._pipeline_id(),
                stages_completed=1,
            )

        return self._build_needs_input_envelope(current_turn)

    def execute_with_repair(
        self,
        target_contracts: Any,
        context: Any,
        bypass: bool = False,
        repair_fn: Callable[[Any], Any] | None = None,
    ) -> Envelope:
        """Execute with self-repair: if a contract is missing, invoke repair_fn and retry.

        Parameters
        ----------
        target_contracts:
            List of ``(target_id, contract)`` pairs. May be empty or incomplete
            when a repair is expected.
        context:
            Resolution context dict or ``ResolutionContext`` instance.
        bypass:
            When ``True``, bypass interactive turns and fail on unresolved inputs.
        repair_fn:
            Optional callable that receives the original ``target_contracts`` and
            returns a repaired version, or ``None`` if repair is impossible.
            When ``None`` and a missing-contract error occurs, the original
            exception is re-raised.
        """
        try:
            return self.execute(target_contracts, context, bypass)
        except Exception as e:
            if repair_fn is None or "No target contracts" not in str(e):
                raise

            logger.info("Missing contract detected, attempting self-repair")
            repaired = repair_fn(target_contracts)
            if repaired is None:
                return Envelope(
                    status=EnvelopeStatus.FAILED,
                    pipeline_id=self._pipeline_id(),
                    failure_class=FailureClass.DATA,
                    error=f"Self-repair failed: {e}",
                )

            # Retry with repaired contracts
            return self.execute(repaired, context, bypass)
