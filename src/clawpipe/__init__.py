"""ClawPipe — config-driven pipeline orchestration engine for OpenClaw."""

__version__ = "0.3.0"

from clawpipe.config import load_config
from clawpipe.event_log import emit_event, filter_events, tail_events
from clawpipe.models import (
    BackoffStrategy,
    CriterionResult,
    Envelope,
    EnvelopeStatus,
    FailureClass,
    Lesson,
    PipelineConfig,
    PipelineStatus,
    Rubric,
    RubricCriterion,
    RubricResult,
    RubricVerdict,
    RunState,
    StageConfig,
    StageState,
    StageStatus,
    StageType,
)
from clawpipe.rubric import evaluate_rubric, load_rubric
from clawpipe.state import InvalidTransitionError, load_state, save_state, transition_stage

__all__ = [
    "__version__",
    # config
    "load_config",
    # event_log
    "emit_event",
    "filter_events",
    "tail_events",
    # models
    "BackoffStrategy",
    "CriterionResult",
    "Envelope",
    "EnvelopeStatus",
    "FailureClass",
    "Lesson",
    "PipelineConfig",
    "PipelineStatus",
    "Rubric",
    "RubricCriterion",
    "RubricResult",
    "RubricVerdict",
    "RunState",
    "StageConfig",
    "StageState",
    "StageStatus",
    "StageType",
    # rubric
    "evaluate_rubric",
    "load_rubric",
    # state
    "InvalidTransitionError",
    "load_state",
    "save_state",
    "transition_stage",
]
