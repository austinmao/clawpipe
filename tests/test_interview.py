"""Tests for the ClawPipe interview stage handler.

Covers T035 (interview stage tests) and T040+T041 (self-repair).
All clawinterview internals are mocked via sys.modules so no hard
dependency on the clawinterview package is required.
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock, patch

import pytest

from clawpipe.models import EnvelopeStatus, InterviewEnvelopePayload
from clawpipe.interview import InterviewStageHandler, MissingContractError


# ---------------------------------------------------------------------------
# Helpers — fake clawinterview module stubs
# ---------------------------------------------------------------------------


def _make_clawinterview_stubs() -> dict[str, ModuleType]:
    """Return a minimal sys.modules patch for clawinterview sub-packages."""
    # Top-level package stub
    clawinterview = ModuleType("clawinterview")

    # clawinterview.models stub
    models_mod = ModuleType("clawinterview.models")
    models_mod.ResolutionContext = MagicMock()  # type: ignore[attr-defined]

    # clawinterview.state stub
    state_mod = ModuleType("clawinterview.state")
    state_mod.load_interview_state = MagicMock(return_value=None)  # type: ignore[attr-defined]

    # clawinterview.engine stub (not strictly needed but avoids import errors)
    engine_mod = ModuleType("clawinterview.engine")
    engine_mod.InterviewEngine = MagicMock()  # type: ignore[attr-defined]

    clawinterview.models = models_mod  # type: ignore[attr-defined]
    clawinterview.state = state_mod  # type: ignore[attr-defined]
    clawinterview.engine = engine_mod  # type: ignore[attr-defined]

    return {
        "clawinterview": clawinterview,
        "clawinterview.models": models_mod,
        "clawinterview.state": state_mod,
        "clawinterview.engine": engine_mod,
    }


def _make_stage_config(name: str = "interview-stage") -> MagicMock:
    cfg = MagicMock()
    cfg.name = name
    return cfg


def _make_complete_state() -> MagicMock:
    """Return a mock InterviewState that looks complete."""
    state = MagicMock()
    state.status = "COMPLETE"
    state.turns = []
    return state


def _make_awaiting_turn_state(
    question: str = "What is your target audience?",
) -> tuple[MagicMock, MagicMock]:
    """Return (state, turn) for an interview waiting for operator input."""
    turn = MagicMock()
    turn.question = question
    turn.recommendation = "Focus on retreat participants"
    turn.options = []
    turn.layer = "discovery"
    turn.summary = "Gathering audience details"
    turn.response = None

    state = MagicMock()
    state.status = "AWAITING_INPUT"
    state.turns = [turn]
    return state, turn


# ---------------------------------------------------------------------------
# T035 — interview stage handler tests
# ---------------------------------------------------------------------------


class TestExecuteCompletesWhenAllResolved:
    """engine.start() returns COMPLETE state → Envelope.status == OK."""

    def test_execute_completes_when_all_resolved(self, tmp_path: Path) -> None:
        stubs = _make_clawinterview_stubs()

        with patch.dict(sys.modules, stubs):
            handler = InterviewStageHandler(
                stage_config=_make_stage_config(),
                run_dir=tmp_path,
            )

            complete_state = _make_complete_state()
            mock_engine = MagicMock()
            mock_engine.start.return_value = complete_state
            mock_engine.is_complete.return_value = True
            handler._engine = mock_engine  # inject without triggering lazy import

            envelope = handler.execute(
                target_contracts=[("target-a", MagicMock())],
                context={"key": "value"},
            )

        assert envelope.status == EnvelopeStatus.OK
        assert envelope.stages_completed == 1


class TestExecuteReturnsNeedsInputWhenQuestionsRemain:
    """engine.start() returns AWAITING_INPUT → NEEDS_INPUT envelope with payload."""

    def test_execute_returns_needs_input_when_questions_remain(self, tmp_path: Path) -> None:
        stubs = _make_clawinterview_stubs()

        with patch.dict(sys.modules, stubs):
            handler = InterviewStageHandler(
                stage_config=_make_stage_config(),
                run_dir=tmp_path,
            )

            state, turn = _make_awaiting_turn_state("What is your target audience?")
            mock_engine = MagicMock()
            mock_engine.start.return_value = state
            mock_engine.is_complete.return_value = False
            mock_engine.get_current_turn.return_value = turn
            handler._engine = mock_engine

            envelope = handler.execute(
                target_contracts=[("target-b", MagicMock())],
                context={},
            )

        assert envelope.status == EnvelopeStatus.NEEDS_INPUT
        assert envelope.stages_completed == 0
        assert envelope.interview_payload is not None
        payload = envelope.interview_payload
        assert payload["prompt"] == "What is your target audience?"
        assert payload["layer"] == "discovery"
        assert payload["summary"] == "Gathering audience details"


class TestResumeProcessesResponse:
    """resume() with a valid response advances the interview."""

    def test_resume_returns_ok_when_complete_after_response(self, tmp_path: Path) -> None:
        stubs = _make_clawinterview_stubs()
        existing_state = _make_awaiting_turn_state()[0]
        complete_state = _make_complete_state()

        mock_engine = MagicMock()
        mock_engine.process_response.return_value = complete_state
        mock_engine.is_complete.return_value = True

        stubs["clawinterview.state"].load_interview_state.return_value = existing_state  # type: ignore[attr-defined]

        with patch.dict(sys.modules, stubs):
            handler = InterviewStageHandler(
                stage_config=_make_stage_config(),
                run_dir=tmp_path,
            )
            handler._engine = mock_engine

            envelope = handler.resume(response="Retreat participants aged 25-45")

        assert envelope.status == EnvelopeStatus.OK
        assert envelope.stages_completed == 1

    def test_resume_returns_needs_input_when_more_questions_remain(self, tmp_path: Path) -> None:
        stubs = _make_clawinterview_stubs()
        existing_state = _make_awaiting_turn_state()[0]
        next_state, next_turn = _make_awaiting_turn_state("What is your pricing model?")

        mock_engine = MagicMock()
        mock_engine.process_response.return_value = next_state
        mock_engine.is_complete.return_value = False
        mock_engine.get_current_turn.return_value = next_turn

        stubs["clawinterview.state"].load_interview_state.return_value = existing_state  # type: ignore[attr-defined]

        with patch.dict(sys.modules, stubs):
            handler = InterviewStageHandler(
                stage_config=_make_stage_config(),
                run_dir=tmp_path,
            )
            handler._engine = mock_engine

            envelope = handler.resume(response="Retreat participants aged 25-45")

        assert envelope.status == EnvelopeStatus.NEEDS_INPUT
        assert envelope.interview_payload is not None
        assert envelope.interview_payload["prompt"] == "What is your pricing model?"


class TestResumeFailsWhenNoState:
    """resume() with no persisted state returns a FAILED envelope."""

    def test_resume_fails_when_no_state(self, tmp_path: Path) -> None:
        stubs = _make_clawinterview_stubs()
        # load_interview_state already returns None by default from helper

        with patch.dict(sys.modules, stubs):
            handler = InterviewStageHandler(
                stage_config=_make_stage_config(),
                run_dir=tmp_path,
            )
            handler._engine = MagicMock()

            envelope = handler.resume(response="some response")

        assert envelope.status == EnvelopeStatus.FAILED
        assert "No interview state" in (envelope.error or "")


class TestInterviewPayloadHasExpectedFields:
    """InterviewEnvelopePayload can be constructed with all documented fields."""

    def test_interview_payload_has_expected_fields(self) -> None:
        payload = InterviewEnvelopePayload(
            prompt="What is your target audience?",
            recommendation="Focus on retreat participants",
            options=[{"label": "Option A", "value": "a"}],
            layer="discovery",
            summary="Gathering audience details",
            provenance={"source": "operator"},
            artifacts=["brief.md"],
        )

        assert payload.prompt == "What is your target audience?"
        assert payload.recommendation == "Focus on retreat participants"
        assert len(payload.options) == 1
        assert payload.layer == "discovery"
        assert payload.summary == "Gathering audience details"
        assert payload.provenance == {"source": "operator"}
        assert payload.artifacts == ["brief.md"]

    def test_interview_payload_defaults_are_safe(self) -> None:
        payload = InterviewEnvelopePayload()
        assert payload.prompt == ""
        assert payload.options == []
        assert payload.artifacts == []

    def test_interview_payload_model_dump_round_trip(self) -> None:
        original = InterviewEnvelopePayload(
            prompt="Test prompt",
            layer="layer-1",
            summary="Test summary",
        )
        dumped = original.model_dump()
        assert dumped["prompt"] == "Test prompt"
        assert dumped["layer"] == "layer-1"
        assert dumped["summary"] == "Test summary"


class TestLazyImportError:
    """When clawinterview is not installed, execute() raises ImportError gracefully."""

    def test_lazy_import_error_propagates_on_execute(self, tmp_path: Path) -> None:
        handler = InterviewStageHandler(
            stage_config=_make_stage_config(),
            run_dir=tmp_path,
        )
        # Ensure _engine is None so _get_engine() runs the import
        handler._engine = None

        with patch(
            "clawpipe.interview.InterviewStageHandler._get_engine",
            side_effect=ImportError("clawinterview package not installed"),
        ):
            with pytest.raises(ImportError, match="clawinterview"):
                handler.execute(
                    target_contracts=[],
                    context={},
                )

    def test_lazy_import_error_propagates_on_resume(self, tmp_path: Path) -> None:
        handler = InterviewStageHandler(
            stage_config=_make_stage_config(),
            run_dir=tmp_path,
        )
        handler._engine = None

        with patch(
            "clawpipe.interview.InterviewStageHandler._get_engine",
            side_effect=ImportError("clawinterview package not installed"),
        ):
            with pytest.raises(ImportError, match="clawinterview"):
                handler.resume(response="any response")


# ---------------------------------------------------------------------------
# T040+T041 — self-repair tests
# ---------------------------------------------------------------------------


class TestSelfRepairInvokesRepairFn:
    """execute_with_repair() calls repair_fn on missing contracts and retries."""

    def test_self_repair_invokes_repair_fn(self, tmp_path: Path) -> None:
        stubs = _make_clawinterview_stubs()
        complete_state = _make_complete_state()

        mock_engine = MagicMock()
        mock_engine.start.return_value = complete_state
        mock_engine.is_complete.return_value = True

        repaired_contracts = [("repaired-target", MagicMock())]
        repair_fn = MagicMock(return_value=repaired_contracts)

        call_count = {"n": 0}

        def execute_side_effect(target_contracts, context, bypass=False):
            call_count["n"] += 1
            if call_count["n"] == 1:
                # Simulate missing contracts on first attempt
                raise ValueError("No target contracts provided")
            # Second call returns OK
            from clawpipe.models import Envelope
            return Envelope(
                status=EnvelopeStatus.OK,
                pipeline_id="interview-stage",
                stages_completed=1,
            )

        with patch.dict(sys.modules, stubs):
            handler = InterviewStageHandler(
                stage_config=_make_stage_config(),
                run_dir=tmp_path,
            )
            handler._engine = mock_engine

            with patch.object(handler, "execute", side_effect=execute_side_effect):
                envelope = handler.execute_with_repair(
                    target_contracts=[],
                    context={},
                    repair_fn=repair_fn,
                )

        repair_fn.assert_called_once_with([])
        assert call_count["n"] == 2
        assert envelope.status == EnvelopeStatus.OK

    def test_self_repair_retries_with_repaired_contracts(self, tmp_path: Path) -> None:
        """Repair fn is called exactly once; retry produces OK envelope."""
        stubs = _make_clawinterview_stubs()
        complete_state = _make_complete_state()

        mock_engine = MagicMock()
        mock_engine.start.return_value = complete_state
        mock_engine.is_complete.return_value = True

        repaired = [("target-repaired", MagicMock())]
        call_count = {"n": 0}

        def execute_side_effect(target_contracts, context, bypass=False):
            call_count["n"] += 1
            if call_count["n"] == 1:
                raise ValueError("No target contracts provided")
            from clawpipe.models import Envelope
            return Envelope(
                status=EnvelopeStatus.OK,
                pipeline_id="interview-stage",
                stages_completed=1,
            )

        with patch.dict(sys.modules, stubs):
            handler = InterviewStageHandler(
                stage_config=_make_stage_config(),
                run_dir=tmp_path,
            )
            handler._engine = mock_engine

            with patch.object(handler, "execute", side_effect=execute_side_effect):
                envelope = handler.execute_with_repair(
                    target_contracts=[],
                    context={},
                    repair_fn=lambda _: repaired,
                )

        assert call_count["n"] == 2
        assert envelope.status == EnvelopeStatus.OK


class TestSelfRepairFailsWhenRepairFnReturnsNone:
    """execute_with_repair() returns FAILED envelope when repair_fn returns None."""

    def test_self_repair_fails_when_repair_fn_returns_none(self, tmp_path: Path) -> None:
        stubs = _make_clawinterview_stubs()

        def execute_side_effect(target_contracts, context, bypass=False):
            raise ValueError("No target contracts provided")

        repair_fn = MagicMock(return_value=None)

        with patch.dict(sys.modules, stubs):
            handler = InterviewStageHandler(
                stage_config=_make_stage_config(),
                run_dir=tmp_path,
            )
            handler._engine = MagicMock()

            with patch.object(handler, "execute", side_effect=execute_side_effect):
                envelope = handler.execute_with_repair(
                    target_contracts=[],
                    context={},
                    repair_fn=repair_fn,
                )

        assert envelope.status == EnvelopeStatus.FAILED
        assert "Self-repair failed" in (envelope.error or "")

    def test_repair_fn_called_with_original_contracts(self, tmp_path: Path) -> None:
        """repair_fn receives the original (broken) target_contracts."""
        stubs = _make_clawinterview_stubs()
        original_contracts = [("bad-target", MagicMock())]

        def execute_side_effect(target_contracts, context, bypass=False):
            raise ValueError("No target contracts provided")

        repair_fn = MagicMock(return_value=None)

        with patch.dict(sys.modules, stubs):
            handler = InterviewStageHandler(
                stage_config=_make_stage_config(),
                run_dir=tmp_path,
            )
            handler._engine = MagicMock()

            with patch.object(handler, "execute", side_effect=execute_side_effect):
                handler.execute_with_repair(
                    target_contracts=original_contracts,
                    context={},
                    repair_fn=repair_fn,
                )

        repair_fn.assert_called_once_with(original_contracts)


class TestNoRepairFnRaisesOriginalError:
    """execute_with_repair() without repair_fn re-raises the original exception."""

    def test_no_repair_fn_raises_original_error(self, tmp_path: Path) -> None:
        stubs = _make_clawinterview_stubs()

        def execute_side_effect(target_contracts, context, bypass=False):
            raise ValueError("No target contracts provided")

        with patch.dict(sys.modules, stubs):
            handler = InterviewStageHandler(
                stage_config=_make_stage_config(),
                run_dir=tmp_path,
            )
            handler._engine = MagicMock()

            with patch.object(handler, "execute", side_effect=execute_side_effect):
                with pytest.raises(ValueError, match="No target contracts provided"):
                    handler.execute_with_repair(
                        target_contracts=[],
                        context={},
                        repair_fn=None,
                    )

    def test_non_contract_error_always_raises_regardless_of_repair_fn(self, tmp_path: Path) -> None:
        """Errors not related to missing contracts propagate unchanged."""
        stubs = _make_clawinterview_stubs()

        def execute_side_effect(target_contracts, context, bypass=False):
            raise RuntimeError("Unexpected network error")

        repair_fn = MagicMock(return_value=[("t", MagicMock())])

        with patch.dict(sys.modules, stubs):
            handler = InterviewStageHandler(
                stage_config=_make_stage_config(),
                run_dir=tmp_path,
            )
            handler._engine = MagicMock()

            with patch.object(handler, "execute", side_effect=execute_side_effect):
                with pytest.raises(RuntimeError, match="Unexpected network error"):
                    handler.execute_with_repair(
                        target_contracts=[("t", MagicMock())],
                        context={},
                        repair_fn=repair_fn,
                    )


class TestMissingContractError:
    """MissingContractError is a proper exception subclass."""

    def test_missing_contract_error_is_exception(self) -> None:
        err = MissingContractError("target-xyz is missing contract")
        assert isinstance(err, Exception)
        assert "target-xyz" in str(err)

    def test_missing_contract_error_can_be_caught_as_exception(self) -> None:
        with pytest.raises(MissingContractError):
            raise MissingContractError("contract missing")

    def test_missing_contract_error_is_not_value_error(self) -> None:
        """MissingContractError is its own type, not a subclass of ValueError."""
        err = MissingContractError("test")
        assert not isinstance(err, ValueError)
