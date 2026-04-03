"""Interview-inclusive pipeline E2E tests (SC-008: 4 archetypes).

Covers end-to-end scenarios for all four pipeline archetypes that include
an interview stage, verifying that InterviewStageHandler produces correct
Envelope statuses across full start→NEEDS_INPUT→resume→OK flows.

All clawinterview internals are mocked via sys.modules so no hard
dependency on the clawinterview package is required.
"""
from __future__ import annotations

import sys
import pytest
from pathlib import Path
from unittest.mock import MagicMock, patch
from types import ModuleType

from clawpipe.models import EnvelopeStatus, StageConfig, StageType
from clawpipe.interview import InterviewStageHandler


# ---------------------------------------------------------------------------
# Shared helpers — mock clawinterview stubs
# ---------------------------------------------------------------------------


def _make_clawinterview_stubs() -> dict[str, ModuleType]:
    """Return a minimal sys.modules patch for clawinterview sub-packages."""
    clawinterview = ModuleType("clawinterview")

    models_mod = ModuleType("clawinterview.models")
    models_mod.ResolutionContext = MagicMock()  # type: ignore[attr-defined]

    state_mod = ModuleType("clawinterview.state")
    state_mod.load_interview_state = MagicMock(return_value=None)  # type: ignore[attr-defined]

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


def _make_stage_config(name: str = "interview") -> MagicMock:
    cfg = MagicMock()
    cfg.name = name
    return cfg


def _make_complete_state() -> MagicMock:
    state = MagicMock()
    state.status = "COMPLETE"
    state.turns = []
    return state


def _make_awaiting_turn_state(
    question: str = "What is your target?",
    recommendation: str = "Be specific",
    layer: str = "discovery",
    summary: str = "Gathering context",
) -> tuple[MagicMock, MagicMock]:
    turn = MagicMock()
    turn.question = question
    turn.recommendation = recommendation
    turn.options = []
    turn.layer = layer
    turn.summary = summary
    turn.response = None

    state = MagicMock()
    state.status = "AWAITING_INPUT"
    state.turns = [turn]
    return state, turn


def _make_engine_complete() -> MagicMock:
    """Mock engine that immediately completes."""
    engine = MagicMock()
    engine.start.return_value = _make_complete_state()
    engine.is_complete.return_value = True
    return engine


def _make_engine_awaiting(question: str, layer: str = "discovery", summary: str = "") -> tuple[MagicMock, MagicMock]:
    """Mock engine that returns AWAITING_INPUT with given question. Returns (engine, turn)."""
    state, turn = _make_awaiting_turn_state(question=question, layer=layer, summary=summary)
    engine = MagicMock()
    engine.start.return_value = state
    engine.is_complete.return_value = False
    engine.get_current_turn.return_value = turn
    return engine, turn


# ---------------------------------------------------------------------------
# Archetype 1: Campaign — interview → strategy → copy
# ---------------------------------------------------------------------------


class TestCampaignArchetype:
    """Campaign pipeline: interview collects audience, offer, and channel inputs."""

    def test_all_inputs_resolved_interview_completes(self, tmp_path: Path) -> None:
        """When all campaign inputs are resolved, interview returns OK."""
        stubs = _make_clawinterview_stubs()

        with patch.dict(sys.modules, stubs):
            handler = InterviewStageHandler(
                stage_config=_make_stage_config("campaign-interview"),
                run_dir=tmp_path,
            )
            handler._engine = _make_engine_complete()

            envelope = handler.execute(
                target_contracts=[("campaign-strategy", MagicMock()), ("campaign-copy", MagicMock())],
                context={
                    "audience": "retreat participants aged 25-45",
                    "offer": "7-day breathwork immersion",
                    "channel": "email",
                },
            )

        assert envelope.status == EnvelopeStatus.OK
        assert envelope.stages_completed == 1
        assert envelope.pipeline_id == "campaign-interview"

    def test_unresolved_audience_returns_needs_input(self, tmp_path: Path) -> None:
        """When campaign audience is unresolved, interview asks a campaign-specific question."""
        stubs = _make_clawinterview_stubs()
        engine, turn = _make_engine_awaiting(
            question="Who is the target audience for this campaign?",
            layer="campaign-discovery",
            summary="Resolving campaign audience input",
        )

        with patch.dict(sys.modules, stubs):
            handler = InterviewStageHandler(
                stage_config=_make_stage_config("campaign-interview"),
                run_dir=tmp_path,
            )
            handler._engine = engine

            envelope = handler.execute(
                target_contracts=[("campaign-strategy", MagicMock())],
                context={"offer": "7-day breathwork immersion", "channel": "email"},
            )

        assert envelope.status == EnvelopeStatus.NEEDS_INPUT
        assert envelope.stages_completed == 0
        assert envelope.interview_payload is not None
        assert envelope.interview_payload["prompt"] == "Who is the target audience for this campaign?"
        assert envelope.interview_payload["layer"] == "campaign-discovery"

    def test_resume_with_audience_response_completes(self, tmp_path: Path) -> None:
        """After providing audience, interview resumes and completes."""
        stubs = _make_clawinterview_stubs()
        existing_state = _make_awaiting_turn_state(question="Who is the target audience?")[0]
        complete_state = _make_complete_state()

        mock_engine = MagicMock()
        mock_engine.process_response.return_value = complete_state
        mock_engine.is_complete.return_value = True

        stubs["clawinterview.state"].load_interview_state.return_value = existing_state  # type: ignore[attr-defined]

        with patch.dict(sys.modules, stubs):
            handler = InterviewStageHandler(
                stage_config=_make_stage_config("campaign-interview"),
                run_dir=tmp_path,
            )
            handler._engine = mock_engine

            envelope = handler.resume(response="Retreat alumni and curious seekers aged 28-45")

        assert envelope.status == EnvelopeStatus.OK
        assert envelope.stages_completed == 1


# ---------------------------------------------------------------------------
# Archetype 2: Webinar — interview → slides → rehearsal
# ---------------------------------------------------------------------------


class TestWebinarArchetype:
    """Webinar pipeline: interview collects topic, hook, and format inputs."""

    def test_full_resolution_returns_ok(self, tmp_path: Path) -> None:
        """When webinar topic, hook, and format are resolved, interview completes."""
        stubs = _make_clawinterview_stubs()

        with patch.dict(sys.modules, stubs):
            handler = InterviewStageHandler(
                stage_config=_make_stage_config("webinar-interview"),
                run_dir=tmp_path,
            )
            handler._engine = _make_engine_complete()

            envelope = handler.execute(
                target_contracts=[("webinar-slides", MagicMock()), ("webinar-rehearsal", MagicMock())],
                context={
                    "topic": "The Science of Breathwork",
                    "hook": "What if one breath could change your life?",
                    "format": "60-minute live with Q&A",
                },
            )

        assert envelope.status == EnvelopeStatus.OK
        assert envelope.stages_completed == 1

    def test_unresolved_topic_returns_needs_input(self, tmp_path: Path) -> None:
        """When webinar topic is missing, interview asks for the webinar topic."""
        stubs = _make_clawinterview_stubs()
        engine, _ = _make_engine_awaiting(
            question="What is the core topic or title of this webinar?",
            layer="webinar-discovery",
            summary="Resolving webinar topic",
        )

        with patch.dict(sys.modules, stubs):
            handler = InterviewStageHandler(
                stage_config=_make_stage_config("webinar-interview"),
                run_dir=tmp_path,
            )
            handler._engine = engine

            envelope = handler.execute(
                target_contracts=[("webinar-slides", MagicMock())],
                context={"format": "60-minute live with Q&A"},
            )

        assert envelope.status == EnvelopeStatus.NEEDS_INPUT
        assert envelope.interview_payload is not None
        assert "webinar" in envelope.interview_payload["prompt"].lower()
        assert envelope.interview_payload["layer"] == "webinar-discovery"

    def test_resume_with_topic_completes(self, tmp_path: Path) -> None:
        """Providing webinar topic allows interview to complete."""
        stubs = _make_clawinterview_stubs()
        existing_state = _make_awaiting_turn_state(question="What is the core topic?")[0]
        complete_state = _make_complete_state()

        mock_engine = MagicMock()
        mock_engine.process_response.return_value = complete_state
        mock_engine.is_complete.return_value = True

        stubs["clawinterview.state"].load_interview_state.return_value = existing_state  # type: ignore[attr-defined]

        with patch.dict(sys.modules, stubs):
            handler = InterviewStageHandler(
                stage_config=_make_stage_config("webinar-interview"),
                run_dir=tmp_path,
            )
            handler._engine = mock_engine

            envelope = handler.resume(response="The Science of Breathwork: From Anxiety to Clarity")

        assert envelope.status == EnvelopeStatus.OK
        assert envelope.stages_completed == 1


# ---------------------------------------------------------------------------
# Archetype 3: Newsletter — interview → draft → review
# ---------------------------------------------------------------------------


class TestNewsletterArchetype:
    """Newsletter pipeline: interview collects angle, audience segment, and tone inputs."""

    def test_full_resolution_returns_ok(self, tmp_path: Path) -> None:
        """When newsletter angle, segment, and tone are resolved, interview completes."""
        stubs = _make_clawinterview_stubs()

        with patch.dict(sys.modules, stubs):
            handler = InterviewStageHandler(
                stage_config=_make_stage_config("newsletter-interview"),
                run_dir=tmp_path,
            )
            handler._engine = _make_engine_complete()

            envelope = handler.execute(
                target_contracts=[("newsletter-draft", MagicMock()), ("newsletter-review", MagicMock())],
                context={
                    "angle": "How silence became my superpower",
                    "segment": "retreat alumni",
                    "tone": "warm and reflective",
                },
            )

        assert envelope.status == EnvelopeStatus.OK
        assert envelope.stages_completed == 1

    def test_unresolved_angle_returns_needs_input(self, tmp_path: Path) -> None:
        """When newsletter angle is missing, interview asks for the newsletter angle."""
        stubs = _make_clawinterview_stubs()
        engine, _ = _make_engine_awaiting(
            question="What is the core angle or theme for this newsletter?",
            layer="newsletter-discovery",
            summary="Resolving newsletter angle",
        )

        with patch.dict(sys.modules, stubs):
            handler = InterviewStageHandler(
                stage_config=_make_stage_config("newsletter-interview"),
                run_dir=tmp_path,
            )
            handler._engine = engine

            envelope = handler.execute(
                target_contracts=[("newsletter-draft", MagicMock())],
                context={"segment": "retreat alumni", "tone": "warm"},
            )

        assert envelope.status == EnvelopeStatus.NEEDS_INPUT
        assert envelope.interview_payload is not None
        assert "newsletter" in envelope.interview_payload["prompt"].lower()
        assert envelope.interview_payload["layer"] == "newsletter-discovery"

    def test_resume_with_angle_completes(self, tmp_path: Path) -> None:
        """Providing newsletter angle allows interview to complete."""
        stubs = _make_clawinterview_stubs()
        existing_state = _make_awaiting_turn_state(question="What angle?")[0]
        complete_state = _make_complete_state()

        mock_engine = MagicMock()
        mock_engine.process_response.return_value = complete_state
        mock_engine.is_complete.return_value = True

        stubs["clawinterview.state"].load_interview_state.return_value = existing_state  # type: ignore[attr-defined]

        with patch.dict(sys.modules, stubs):
            handler = InterviewStageHandler(
                stage_config=_make_stage_config("newsletter-interview"),
                run_dir=tmp_path,
            )
            handler._engine = mock_engine

            envelope = handler.resume(response="How silence became my superpower")

        assert envelope.status == EnvelopeStatus.OK
        assert envelope.stages_completed == 1


# ---------------------------------------------------------------------------
# Archetype 4: Website — interview → design → build
# ---------------------------------------------------------------------------


class TestWebsiteArchetype:
    """Website pipeline: interview collects page context, goals, and brand inputs."""

    def test_full_resolution_returns_ok(self, tmp_path: Path) -> None:
        """When page context, goals, and brand are resolved, interview completes."""
        stubs = _make_clawinterview_stubs()

        with patch.dict(sys.modules, stubs):
            handler = InterviewStageHandler(
                stage_config=_make_stage_config("website-interview"),
                run_dir=tmp_path,
            )
            handler._engine = _make_engine_complete()

            envelope = handler.execute(
                target_contracts=[("website-design", MagicMock()), ("website-build", MagicMock())],
                context={
                    "page": "retreat landing page",
                    "goal": "increase applications by 30%",
                    "brand": "Ceremonia warm earth tones",
                },
            )

        assert envelope.status == EnvelopeStatus.OK
        assert envelope.stages_completed == 1

    def test_unresolved_page_context_returns_needs_input(self, tmp_path: Path) -> None:
        """When page context is missing, interview asks for the page description."""
        stubs = _make_clawinterview_stubs()
        engine, _ = _make_engine_awaiting(
            question="What page are we building and what is its primary purpose?",
            layer="website-discovery",
            summary="Resolving page context",
        )

        with patch.dict(sys.modules, stubs):
            handler = InterviewStageHandler(
                stage_config=_make_stage_config("website-interview"),
                run_dir=tmp_path,
            )
            handler._engine = engine

            envelope = handler.execute(
                target_contracts=[("website-design", MagicMock())],
                context={"brand": "Ceremonia warm earth tones"},
            )

        assert envelope.status == EnvelopeStatus.NEEDS_INPUT
        assert envelope.interview_payload is not None
        assert "page" in envelope.interview_payload["prompt"].lower()
        assert envelope.interview_payload["layer"] == "website-discovery"

    def test_resume_with_page_context_completes(self, tmp_path: Path) -> None:
        """Providing page context allows interview to complete."""
        stubs = _make_clawinterview_stubs()
        existing_state = _make_awaiting_turn_state(question="What page are we building?")[0]
        complete_state = _make_complete_state()

        mock_engine = MagicMock()
        mock_engine.process_response.return_value = complete_state
        mock_engine.is_complete.return_value = True

        stubs["clawinterview.state"].load_interview_state.return_value = existing_state  # type: ignore[attr-defined]

        with patch.dict(sys.modules, stubs):
            handler = InterviewStageHandler(
                stage_config=_make_stage_config("website-interview"),
                run_dir=tmp_path,
            )
            handler._engine = mock_engine

            envelope = handler.resume(response="Retreat landing page to drive applications for Ceremonia")

        assert envelope.status == EnvelopeStatus.OK
        assert envelope.stages_completed == 1


# ---------------------------------------------------------------------------
# Multi-turn resume across 3 sequential questions
# ---------------------------------------------------------------------------


class TestInterviewResumeAcrossTurns:
    """Verify multi-turn interview flow: 3 unresolved → progressively resolves → OK."""

    def test_first_start_returns_needs_input(self, tmp_path: Path) -> None:
        """Starting with 3 unresolved inputs: first question surfaces."""
        stubs = _make_clawinterview_stubs()
        engine, _ = _make_engine_awaiting(
            question="What is the campaign goal?",
            layer="turn-1",
            summary="Turn 1 of 3",
        )

        with patch.dict(sys.modules, stubs):
            handler = InterviewStageHandler(
                stage_config=_make_stage_config("multi-turn-interview"),
                run_dir=tmp_path,
            )
            handler._engine = engine

            envelope = handler.execute(
                target_contracts=[("stage-a", MagicMock())],
                context={},
            )

        assert envelope.status == EnvelopeStatus.NEEDS_INPUT
        assert envelope.interview_payload["prompt"] == "What is the campaign goal?"
        assert envelope.interview_payload["layer"] == "turn-1"
        assert envelope.interview_payload["summary"] == "Turn 1 of 3"

    def test_first_resume_returns_needs_input_turn_2(self, tmp_path: Path) -> None:
        """After answering question 1, question 2 surfaces."""
        stubs = _make_clawinterview_stubs()
        existing_state = _make_awaiting_turn_state(question="What is the campaign goal?")[0]
        next_state, next_turn = _make_awaiting_turn_state(
            question="Who is the primary audience?",
            layer="turn-2",
            summary="Turn 2 of 3",
        )

        mock_engine = MagicMock()
        mock_engine.process_response.return_value = next_state
        mock_engine.is_complete.return_value = False
        mock_engine.get_current_turn.return_value = next_turn

        stubs["clawinterview.state"].load_interview_state.return_value = existing_state  # type: ignore[attr-defined]

        with patch.dict(sys.modules, stubs):
            handler = InterviewStageHandler(
                stage_config=_make_stage_config("multi-turn-interview"),
                run_dir=tmp_path,
            )
            handler._engine = mock_engine

            envelope = handler.resume(response="Increase retreat applications by 40%")

        assert envelope.status == EnvelopeStatus.NEEDS_INPUT
        assert envelope.interview_payload["prompt"] == "Who is the primary audience?"
        assert envelope.interview_payload["layer"] == "turn-2"
        assert envelope.interview_payload["summary"] == "Turn 2 of 3"

    def test_second_resume_returns_needs_input_turn_3(self, tmp_path: Path) -> None:
        """After answering question 2, question 3 surfaces."""
        stubs = _make_clawinterview_stubs()
        existing_state = _make_awaiting_turn_state(question="Who is the primary audience?")[0]
        next_state, next_turn = _make_awaiting_turn_state(
            question="What channels should this campaign use?",
            layer="turn-3",
            summary="Turn 3 of 3",
        )

        mock_engine = MagicMock()
        mock_engine.process_response.return_value = next_state
        mock_engine.is_complete.return_value = False
        mock_engine.get_current_turn.return_value = next_turn

        stubs["clawinterview.state"].load_interview_state.return_value = existing_state  # type: ignore[attr-defined]

        with patch.dict(sys.modules, stubs):
            handler = InterviewStageHandler(
                stage_config=_make_stage_config("multi-turn-interview"),
                run_dir=tmp_path,
            )
            handler._engine = mock_engine

            envelope = handler.resume(response="Retreat alumni and curious seekers aged 28-45")

        assert envelope.status == EnvelopeStatus.NEEDS_INPUT
        assert envelope.interview_payload["prompt"] == "What channels should this campaign use?"
        assert envelope.interview_payload["layer"] == "turn-3"
        assert envelope.interview_payload["summary"] == "Turn 3 of 3"

    def test_final_resume_returns_ok(self, tmp_path: Path) -> None:
        """After answering question 3, interview completes with OK."""
        stubs = _make_clawinterview_stubs()
        existing_state = _make_awaiting_turn_state(question="What channels?")[0]
        complete_state = _make_complete_state()

        mock_engine = MagicMock()
        mock_engine.process_response.return_value = complete_state
        mock_engine.is_complete.return_value = True

        stubs["clawinterview.state"].load_interview_state.return_value = existing_state  # type: ignore[attr-defined]

        with patch.dict(sys.modules, stubs):
            handler = InterviewStageHandler(
                stage_config=_make_stage_config("multi-turn-interview"),
                run_dir=tmp_path,
            )
            handler._engine = mock_engine

            envelope = handler.resume(response="Email and SMS")

        assert envelope.status == EnvelopeStatus.OK
        assert envelope.stages_completed == 1

    def test_full_3_turn_sequence_pipeline_id_stable(self, tmp_path: Path) -> None:
        """Pipeline ID is consistent across all turns in a multi-turn sequence."""
        stubs = _make_clawinterview_stubs()
        pipeline_name = "multi-turn-interview"

        # Turn 1: start
        engine1, _ = _make_engine_awaiting(question="Q1?", layer="turn-1")
        with patch.dict(sys.modules, stubs):
            handler = InterviewStageHandler(
                stage_config=_make_stage_config(pipeline_name),
                run_dir=tmp_path,
            )
            handler._engine = engine1
            envelope1 = handler.execute(target_contracts=[], context={})

        assert envelope1.pipeline_id == pipeline_name

        # Turn 2: resume → still awaiting
        stubs2 = _make_clawinterview_stubs()
        existing_state = _make_awaiting_turn_state(question="Q1?")[0]
        next_state, next_turn = _make_awaiting_turn_state(question="Q2?", layer="turn-2")
        mock_engine2 = MagicMock()
        mock_engine2.process_response.return_value = next_state
        mock_engine2.is_complete.return_value = False
        mock_engine2.get_current_turn.return_value = next_turn
        stubs2["clawinterview.state"].load_interview_state.return_value = existing_state  # type: ignore[attr-defined]

        with patch.dict(sys.modules, stubs2):
            handler2 = InterviewStageHandler(
                stage_config=_make_stage_config(pipeline_name),
                run_dir=tmp_path,
            )
            handler2._engine = mock_engine2
            envelope2 = handler2.resume(response="Answer 1")

        assert envelope2.pipeline_id == pipeline_name

        # Turn 3: resume → complete
        stubs3 = _make_clawinterview_stubs()
        existing_state2 = _make_awaiting_turn_state(question="Q2?")[0]
        complete_state = _make_complete_state()
        mock_engine3 = MagicMock()
        mock_engine3.process_response.return_value = complete_state
        mock_engine3.is_complete.return_value = True
        stubs3["clawinterview.state"].load_interview_state.return_value = existing_state2  # type: ignore[attr-defined]

        with patch.dict(sys.modules, stubs3):
            handler3 = InterviewStageHandler(
                stage_config=_make_stage_config(pipeline_name),
                run_dir=tmp_path,
            )
            handler3._engine = mock_engine3
            envelope3 = handler3.resume(response="Answer 2")

        assert envelope3.pipeline_id == pipeline_name
        assert envelope3.status == EnvelopeStatus.OK


# ---------------------------------------------------------------------------
# Bypass mode
# ---------------------------------------------------------------------------


class TestBypassMode:
    """Verify bypass=True behavior: resolved inputs pass, unresolved inputs fail."""

    def test_bypass_with_all_resolved_returns_ok(self, tmp_path: Path) -> None:
        """When all inputs are resolved and bypass=True, interview completes normally."""
        stubs = _make_clawinterview_stubs()

        with patch.dict(sys.modules, stubs):
            handler = InterviewStageHandler(
                stage_config=_make_stage_config("bypass-interview"),
                run_dir=tmp_path,
            )
            handler._engine = _make_engine_complete()

            envelope = handler.execute(
                target_contracts=[("stage-a", MagicMock())],
                context={"audience": "retreat alumni", "offer": "immersion"},
                bypass=True,
            )

        assert envelope.status == EnvelopeStatus.OK
        assert envelope.stages_completed == 1

    def test_bypass_with_unresolved_inputs_returns_failed(self, tmp_path: Path) -> None:
        """When bypass=True and inputs are unresolved, engine returns FAILED with blocker list."""
        stubs = _make_clawinterview_stubs()

        # In bypass mode, unresolved inputs cause the engine to return a FAILED state
        # rather than prompting. We simulate this by having the engine return a
        # non-complete state where get_current_turn returns None (engine chose not to
        # ask questions in bypass mode, signalling an engineering failure).
        engine = MagicMock()
        failed_state = MagicMock()
        failed_state.status = "FAILED"
        failed_state.blockers = ["audience", "offer"]
        engine.start.return_value = failed_state
        engine.is_complete.return_value = False
        engine.get_current_turn.return_value = None  # no turn = can't recover

        with patch.dict(sys.modules, stubs):
            handler = InterviewStageHandler(
                stage_config=_make_stage_config("bypass-interview"),
                run_dir=tmp_path,
            )
            handler._engine = engine

            envelope = handler.execute(
                target_contracts=[("stage-a", MagicMock())],
                context={},
                bypass=True,
            )

        # Engine returns non-complete + no turn → FAILED (engineering error)
        assert envelope.status == EnvelopeStatus.FAILED
        assert envelope.failure_class is not None

    def test_bypass_flag_is_forwarded_to_engine_start(self, tmp_path: Path) -> None:
        """bypass=True is passed through to engine.start() as bypass_mode=True."""
        stubs = _make_clawinterview_stubs()
        complete_state = _make_complete_state()
        engine = MagicMock()
        engine.start.return_value = complete_state
        engine.is_complete.return_value = True

        with patch.dict(sys.modules, stubs):
            handler = InterviewStageHandler(
                stage_config=_make_stage_config("bypass-interview"),
                run_dir=tmp_path,
            )
            handler._engine = engine

            handler.execute(
                target_contracts=[("stage-a", MagicMock())],
                context={"audience": "alumni"},
                bypass=True,
            )

        call_kwargs = engine.start.call_args.kwargs
        assert call_kwargs.get("bypass_mode") is True

    def test_bypass_false_does_not_set_bypass_mode(self, tmp_path: Path) -> None:
        """bypass=False passes bypass_mode=False to engine.start()."""
        stubs = _make_clawinterview_stubs()
        complete_state = _make_complete_state()
        engine = MagicMock()
        engine.start.return_value = complete_state
        engine.is_complete.return_value = True

        with patch.dict(sys.modules, stubs):
            handler = InterviewStageHandler(
                stage_config=_make_stage_config("bypass-interview"),
                run_dir=tmp_path,
            )
            handler._engine = engine

            handler.execute(
                target_contracts=[("stage-a", MagicMock())],
                context={"audience": "alumni"},
                bypass=False,
            )

        call_kwargs = engine.start.call_args.kwargs
        assert call_kwargs.get("bypass_mode") is False


# ---------------------------------------------------------------------------
# Cross-archetype: pipeline_id consistency and interview_payload structure
# ---------------------------------------------------------------------------


class TestInterviewPayloadStructure:
    """Verify interview_payload dict structure is consistent across all archetypes."""

    @pytest.mark.parametrize(
        "archetype,question,layer,summary",
        [
            (
                "campaign-interview",
                "Who is the target audience for this campaign?",
                "campaign-discovery",
                "Resolving campaign audience",
            ),
            (
                "webinar-interview",
                "What is the core topic or title of this webinar?",
                "webinar-discovery",
                "Resolving webinar topic",
            ),
            (
                "newsletter-interview",
                "What is the core angle or theme for this newsletter?",
                "newsletter-discovery",
                "Resolving newsletter angle",
            ),
            (
                "website-interview",
                "What page are we building and what is its primary purpose?",
                "website-discovery",
                "Resolving page context",
            ),
        ],
    )
    def test_needs_input_payload_has_required_fields(
        self,
        tmp_path: Path,
        archetype: str,
        question: str,
        layer: str,
        summary: str,
    ) -> None:
        """Every archetype NEEDS_INPUT envelope exposes prompt, layer, and summary."""
        stubs = _make_clawinterview_stubs()
        engine, _ = _make_engine_awaiting(question=question, layer=layer, summary=summary)

        with patch.dict(sys.modules, stubs):
            handler = InterviewStageHandler(
                stage_config=_make_stage_config(archetype),
                run_dir=tmp_path,
            )
            handler._engine = engine

            envelope = handler.execute(
                target_contracts=[("stage", MagicMock())],
                context={},
            )

        assert envelope.status == EnvelopeStatus.NEEDS_INPUT
        payload = envelope.interview_payload
        assert payload is not None
        assert payload["prompt"] == question
        assert payload["layer"] == layer
        assert payload["summary"] == summary
        assert "options" in payload
        assert isinstance(payload["options"], list)
        assert envelope.pipeline_id == archetype
