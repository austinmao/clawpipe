"""Pydantic v2 models for ClawPipe data entities.

Covers: PipelineConfig, StageConfig, RunState, StageState, Lesson, Envelope.
"""

from __future__ import annotations

import re
from enum import Enum
from pathlib import Path
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, field_validator, model_validator


# ---------------------------------------------------------------------------
# Enumerations
# ---------------------------------------------------------------------------


class BackoffStrategy(str, Enum):
    EXPONENTIAL = "exponential"
    LINEAR = "linear"
    NONE = "none"


class StageType(str, Enum):
    COMMAND = "command"
    APPROVAL = "approval"
    REFLECTION = "reflection"
    AGENT_DISPATCH = "agent_dispatch"
    INTERVIEW = "interview"
    SKILL = "skill"
    RUBRIC = "rubric"


class ReasoningMode(str, Enum):
    SIMPLE = "simple"
    STANDARD = "standard"
    EXTENDED = "extended"
    AUTO = "auto"
    REACT = "react"


class ReasoningEffort(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    XHIGH = "xhigh"


class ThoroughnessLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    MAX = "max"
    AUTO = "auto"


class CognitionConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    profile: str = "standard"
    reasoning_effort: ReasoningEffort = ReasoningEffort.MEDIUM


class ReviewerIsolation(str, Enum):
    FRESH = "fresh"
    SHARED = "shared"


class SkillCandidateStatus(str, Enum):
    DRAFT = "draft"
    REVIEWED = "reviewed"
    APPLIED = "applied"
    REJECTED = "rejected"


class SkillCandidateType(str, Enum):
    SKILL = "skill"
    CONTRACT = "contract"


class DispatchMode(str, Enum):
    PARALLEL = "parallel"
    SEQUENTIAL_FALLBACK = "sequential_fallback"


class GuardrailOnFail(str, Enum):
    BLOCK = "block"
    REQUIRE_APPROVAL = "require_approval"
    WARN = "warn"


class GuardrailScope(str, Enum):
    PRE_RUN = "pre_run"
    PER_STAGE = "per_stage"
    PRE_SEND = "pre_send"


class GuardrailSeverity(str, Enum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class TriggerType(str, Enum):
    WEBHOOK = "webhook"
    PIPELINE_COMPLETE = "pipeline_complete"
    SCHEDULE = "schedule"
    FILE_CHANGE = "file_change"


class GoalTrend(str, Enum):
    IMPROVING = "improving"
    DECLINING = "declining"
    STABLE = "stable"


class GoalEvaluationFrequency(str, Enum):
    PER_RUN = "per_run"
    HOURLY = "hourly"
    DAILY = "daily"


class TemplateStatus(str, Enum):
    DRAFT = "draft"
    REVIEWED = "reviewed"
    APPROVED = "approved"
    REJECTED = "rejected"


class RubricCandidateStatus(str, Enum):
    DRAFT = "draft"
    REVIEWED = "reviewed"
    ACTIVE = "active"
    REJECTED = "rejected"


class RubricCandidateSource(str, Enum):
    CONTRACT = "contract"
    DESCRIPTION = "description"
    HYBRID = "hybrid"


class OutputFormat(str, Enum):
    """Declared output format for agent_dispatch stages (v0.8.0)."""

    YAML = "yaml"
    JSON = "json"
    TEXT = "text"
    TSX = "tsx"
    HTML = "html"


class LessonType(str, Enum):
    ERROR = "error"
    RESOLUTION = "resolution"
    OPTIMIZATION = "optimization"
    PATTERN = "pattern"
    CONSTRAINT = "constraint"
    DEPENDENCY = "dependency"
    PERFORMANCE = "performance"
    CONFIGURATION = "configuration"


class StageStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    STALLED = "stalled"
    AWAITING_APPROVAL = "awaiting_approval"
    AWAITING_INPUT = "awaiting_input"
    PARTIAL = "partial"
    SKIPPED = "skipped"


class FailureClass(str, Enum):
    PERMISSIONS = "permissions"
    RATE_LIMIT = "rate_limit"
    EXTERNAL = "external"
    ENGINEERING = "engineering"
    VALIDATION = "validation"
    DATA = "data"
    CONTENT = "content"


class PipelineStatus(str, Enum):
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class QualityVerdictType(str, Enum):
    PASS = "pass"
    PASS_WITH_WARNINGS = "pass_with_warnings"
    REVISE = "revise"
    FAIL = "fail"


class EnvelopeStatus(str, Enum):
    OK = "ok"
    NEEDS_APPROVAL = "needs_approval"
    NEEDS_DISPATCH = "needs_dispatch"
    NEEDS_REPLAN = "needs_replan"
    NEEDS_COMPENSATION = "needs_compensation"
    NEEDS_INPUT = "needs_input"
    FAILED = "failed"
    CANCELLED = "cancelled"


# ---------------------------------------------------------------------------
# PipelineBlock (nested model for the pipeline: section)
# ---------------------------------------------------------------------------


class PipelineBlock(BaseModel):
    """Nested model for the `pipeline:` block in a pipeline.yaml.

    Supports dict-style access (e.g., config.pipeline["name"]) for
    compatibility with YAML-loading patterns.
    """

    model_config = ConfigDict(extra="allow")

    name: str
    version: str
    description: Optional[str] = None

    def __getitem__(self, key: str) -> Any:
        return getattr(self, key)

    def get(self, key: str, default: Any = None) -> Any:
        try:
            return getattr(self, key)
        except AttributeError:
            return default


# ---------------------------------------------------------------------------
# StageConfig
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# v0.2.0 nested models
# ---------------------------------------------------------------------------


class ReflectionConfig(BaseModel):
    """Stage-level configuration for produce-critique-revise loops."""

    rubric_path: str
    max_iterations: int = 3
    reviewer_isolation: ReviewerIsolation = ReviewerIsolation.FRESH
    critic_agent: Optional[str] = None
    critic_model: Optional[str] = None


class RubricCriterion(BaseModel):
    """Single evaluation criterion within a rubric."""

    name: str
    description: str
    weight: float
    threshold: float

    @field_validator("weight")
    @classmethod
    def validate_weight_range(cls, v: float) -> float:
        if not 0.0 <= v <= 1.0:
            raise ValueError(f"weight must be between 0.0 and 1.0, got {v}")
        return v

    @field_validator("threshold")
    @classmethod
    def validate_threshold_range(cls, v: float) -> float:
        if not 0.0 <= v <= 1.0:
            raise ValueError(f"threshold must be between 0.0 and 1.0, got {v}")
        return v


class Rubric(BaseModel):
    """YAML file defining pass/fail criteria for evaluating stage output."""

    name: str
    version: Optional[str] = None
    description: Optional[str] = None
    criteria: list[RubricCriterion]

    @model_validator(mode="after")
    def validate_weights_sum(self) -> "Rubric":
        total = sum(c.weight for c in self.criteria)
        if abs(total - 1.0) > 0.01:
            raise ValueError(
                f"Rubric '{self.name}': criteria weights must sum to 1.0 (got {total:.4f})"
            )
        return self


class CriterionResult(BaseModel):
    """Evaluation result for a single rubric criterion."""

    name: str
    score: float
    threshold: float
    weight: float
    weighted_score: float
    passed: bool


class RubricVerdict(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"


class RubricResult(BaseModel):
    """Aggregated evaluation result for an entire rubric."""

    rubric_name: str
    passed: bool
    verdict: RubricVerdict
    composite_score: float
    criterion_results: list[CriterionResult]


# ---------------------------------------------------------------------------
# v0.8.0 models — Agentic Foundation
# ---------------------------------------------------------------------------


class RubricDimension(BaseModel):
    """Single dimension in an inline output contract rubric (v0.8.0)."""

    model_config = ConfigDict(frozen=True)

    weight: float
    description: str

    @field_validator("weight")
    @classmethod
    def validate_weight(cls, v: float) -> float:
        if not 0.0 <= v <= 1.0:
            raise ValueError(f"weight must be between 0.0 and 1.0, got {v}")
        return v


class OutputContractInline(BaseModel):
    """Inline output contract with required keys, rubric, and pass threshold (v0.8.0).

    Used by agent_dispatch stages for output verification on resume.
    Lighter-weight than file-based Rubric model used by reflection stages.
    """

    model_config = ConfigDict(frozen=True)

    required_keys: list[str] = []
    rubric: dict[str, RubricDimension] = {}
    pass_score: float = 80.0

    @model_validator(mode="after")
    def validate_rubric_weights(self) -> "OutputContractInline":
        if self.rubric:
            total = sum(d.weight for d in self.rubric.values())
            if abs(total - 1.0) > 0.01:
                raise ValueError(
                    f"Rubric dimension weights must sum to 1.0 (got {total:.4f})"
                )
        return self


class RubricScore(BaseModel):
    """Computed rubric evaluation result (v0.8.0)."""

    dimension_scores: dict[str, float] = {}
    composite: float = 0.0
    passed: bool = False
    pass_score: float = 80.0


class QualityScore(BaseModel):
    """Per-run 5-dimension quality assessment."""

    pipeline_id: str
    confidence: float
    cost: float
    completeness: float
    feedback: float
    speed: float
    composite: float
    scored_at: str
    model_used: str

    @field_validator("confidence", "cost", "completeness", "feedback", "speed", "composite")
    @classmethod
    def validate_score_range(cls, v: float) -> float:
        if not 0.0 <= v <= 1.0:
            raise ValueError(f"Score must be between 0.0 and 1.0, got {v}")
        return v


class QualityBaseline(BaseModel):
    """Rolling aggregate of quality scores per pipeline type."""

    pipeline_name: str
    window_size: int = 5
    scores: list[QualityScore] = []
    composite_average: float = 0.0
    dimension_averages: dict[str, float] = {}
    last_updated: str = ""
    regression_active: bool = False


class SkillCandidate(BaseModel):
    """Auto-generated skill or contract update from repeated error patterns."""

    error_signature: str
    occurrence_count: int
    pipeline_type: str
    candidate_type: SkillCandidateType
    candidate_path: str
    status: SkillCandidateStatus = SkillCandidateStatus.DRAFT
    generated_at: str = ""
    generation_id: int = 0


class ExecutionWave(BaseModel):
    """Group of stages that can run in parallel."""

    wave_index: int
    stage_names: list[str]
    dispatch_mode: DispatchMode = DispatchMode.PARALLEL


class ModelRoute(BaseModel):
    """Per-stage model assignment decision."""

    stage_name: str
    reasoning_mode: ReasoningMode
    complexity_score: Optional[float] = None
    resolved_model: str
    cost_estimate: Optional[float] = None


class ThoroughnessLevelConfig(BaseModel):
    """Per-level execution controls for pipeline thoroughness."""

    model_config = ConfigDict(frozen=True)

    max_iterations: int = 1
    quality_threshold: float = 0.5
    tournament_variants: int = 0
    impeccable_passes: list[str] | str = "all"


class ThoroughnessConfig(BaseModel):
    """Pipeline-level thoroughness defaults and per-level settings."""

    model_config = ConfigDict(frozen=True)

    default: ThoroughnessLevel = ThoroughnessLevel.AUTO
    low: Optional[ThoroughnessLevelConfig] = None
    medium: Optional[ThoroughnessLevelConfig] = None
    high: Optional[ThoroughnessLevelConfig] = None
    max: Optional[ThoroughnessLevelConfig] = None


# ---------------------------------------------------------------------------
# v0.3.0 models
# ---------------------------------------------------------------------------


class ApprovalOption(BaseModel):
    """A structured approval choice for multi-option gates."""

    value: str
    label: str
    description: Optional[str] = None
    is_default: bool = False
    metadata_schema: Optional[dict[str, Any]] = None


class ApprovalResponse(BaseModel):
    """Captured response from an approval gate."""

    option_value: str
    operator_id: Optional[str] = None
    timestamp: str = ""
    channel: Optional[str] = None
    reasoning: Optional[str] = None
    metadata: dict[str, Any] = {}
    auto_selected: bool = False


class Goal(BaseModel):
    """Measurable pipeline objective with KPI tracking."""

    name: str
    description: Optional[str] = None
    metric_ref: str
    target: str
    alert_threshold: Optional[float] = None
    evaluation_frequency: GoalEvaluationFrequency = GoalEvaluationFrequency.PER_RUN


class GoalEvaluation(BaseModel):
    """Result of evaluating a goal against a pipeline run."""

    goal_name: str
    measured_value: Optional[float] = None
    target_value: float = 0.0
    passed: bool = False
    trend: GoalTrend = GoalTrend.STABLE
    evaluated_at: str = ""


class EventTrigger(BaseModel):
    """Event-driven pipeline trigger configuration."""

    type: TriggerType
    config: dict[str, Any] = {}
    queue_depth: int = 10
    dedup_window_ms: int = 5000
    enabled: bool = True


class Guardrail(BaseModel):
    """Pre-execution safety check."""

    name: str
    check: str
    on_fail: GuardrailOnFail = GuardrailOnFail.BLOCK
    description: Optional[str] = None
    severity: GuardrailSeverity = GuardrailSeverity.HIGH
    scope: GuardrailScope = GuardrailScope.PRE_RUN


class AuditEntry(BaseModel):
    """Structured per-run audit record."""

    pipeline_id: str
    pipeline_name: str
    operator_id: Optional[str] = None
    started_at: str = ""
    completed_at: str = ""
    outcome: str = ""
    stages_summary: list[dict[str, Any]] = []
    total_cost: Optional[float] = None
    guardrails_evaluated: list[dict[str, Any]] = []
    goals_evaluated: list[dict[str, Any]] = []
    approvals: list[dict[str, Any]] = []


class PipelineTemplate(BaseModel):
    """Factory-generated pipeline template from intent."""

    intent_description: str
    generated_stages: list[dict[str, Any]] = []
    agent_assignments: dict[str, str] = {}
    estimated_duration: Optional[float] = None
    estimated_cost: Optional[float] = None
    confidence_score: float = 0.0
    status: TemplateStatus = TemplateStatus.DRAFT
    modifications: list[str] = []


class RubricCandidate(BaseModel):
    """Auto-generated rubric candidate for human review."""

    source_type: RubricCandidateSource
    pipeline_name: str
    stage_name: str
    criteria: list[dict[str, Any]] = []
    confidence_per_criterion: dict[str, float] = {}
    overall_confidence: float = 0.0
    status: RubricCandidateStatus = RubricCandidateStatus.DRAFT
    generated_at: str = ""
    reviewed_by: Optional[str] = None


# ---------------------------------------------------------------------------
# v0.4.0 models
# ---------------------------------------------------------------------------


class PriorityEvent(BaseModel):
    """Event wrapper with priority scoring for the priority queue."""

    event_type: str
    payload: dict[str, Any] = {}
    priority_score: float = 0.0
    urgency_weight: float = 50.0
    pipeline_importance: float = 50.0
    time_decay_bonus: float = 0.0
    enqueued_at: str = ""
    event_id: str = ""


class ReActStep(BaseModel):
    """Single thought-action-observation cycle in a ReAct loop."""

    iteration: int
    thought: str
    action_result: str = ""
    observation: str = ""
    passed: bool = False
    duration_s: float = 0.0


class RAGChunk(BaseModel):
    """Retrieved context chunk from a knowledge source."""

    source: str
    content: str
    relevance_score: float = 0.0
    metadata: dict[str, Any] = {}


class StageMessage(BaseModel):
    """Typed message published by a stage for downstream consumption."""

    type: str
    data: dict[str, Any] = {}
    publisher: str = ""
    published_at: str = ""


# ---------------------------------------------------------------------------
# v0.5.0 models
# ---------------------------------------------------------------------------


class PipelineRoute(BaseModel):
    """Scored match between intent and pipeline config."""

    config_path: str
    score: float = 0.0
    health_status: str = "unknown"
    matched_keywords: list[str] = []


class FactHelpfulness(BaseModel):
    """Tracked helpfulness per retrieved memory chunk."""

    chunk_id: str
    usage_count: int = 0
    helpful_count: int = 0
    last_used: str = ""


class PrimingEffectiveness(BaseModel):
    """Comparison of primed vs unprimed failure rates."""

    pipeline_type: str
    primed_failure_rate: float = 0.0
    unprimed_failure_rate: float = 0.0
    improvement_pct: float = 0.0
    primed_runs: int = 0
    unprimed_runs: int = 0


class CrossPipelineEnvelope(BaseModel):
    """Structured trigger data for cross-pipeline communication."""

    correlation_id: str
    source_pipeline: str
    completed_steps: list[str] = []
    quality_score: Optional[float] = None
    artifacts: list[str] = []


class ExplorationFinding(BaseModel):
    """Advisory finding from exploration pipeline."""

    finding_type: str
    description: str
    severity: str = "info"
    goal_mapping: Optional[str] = None
    suggested_action: Optional[str] = None


# ---------------------------------------------------------------------------
# v0.6.0 models — Native Agent Dispatch
# ---------------------------------------------------------------------------


class HandoffContract(BaseModel):
    """Binding constraints + delegated creativity + verification assertions."""

    binding: dict[str, Any] = {}
    delegated: dict[str, bool] = {}
    verification: list[dict[str, Any]] = []


class DispatchRequest(BaseModel):
    """Single agent dispatch in a needs_dispatch envelope."""

    agent_id: str
    task: str
    stage: str
    timeout: Optional[int] = None
    handoff_contract: Optional[HandoffContract] = None
    publishes: Optional[list[str]] = None


class ReplanContext(BaseModel):
    """Failure context for adaptive replanning."""

    failed_stage: str
    error: str
    failure_class: str = ""
    remaining_stages: list[str] = []
    completed_artifacts: list[str] = []
    suggestion: Optional[str] = None


class StageResumePayload(BaseModel):
    """Agent's response to a dispatched stage."""

    stage_result: Optional[str] = None
    stage_error: Optional[str] = None
    cost: Optional[float] = None


class CompensationAction(BaseModel):
    """Rollback action for completed stage on pipeline failure."""

    stage: str
    agent_id: str
    task: str
    order: int = 0


class HeartbeatUpdate(BaseModel):
    """In-flight progress from dispatched agent."""

    pipeline_id: str
    stage: str
    progress: str = ""
    timestamp: str = ""


class QualityVerdict(BaseModel):
    """Structured quality evaluation with actionable feedback."""

    verdict: QualityVerdictType
    score: float = 0.0
    feedback: list[str] = []


class DispatchEffectiveness(BaseModel):
    """Per-agent success/failure tracking."""

    agent_id: str
    pipeline_type: str = ""
    total_dispatches: int = 0
    successes: int = 0
    failures: int = 0
    avg_quality: float = 0.0
    avg_cost: float = 0.0


# ---------------------------------------------------------------------------
# StageConfig (extended with v0.2.0 + v0.3.0 + v0.4.0 + v0.5.0 + v0.6.0 fields)
# ---------------------------------------------------------------------------


class StageConfig(BaseModel):
    name: str
    command: Optional[str] = None
    type: StageType = StageType.COMMAND
    depends_on: list[str] = []
    env: Optional[dict[str, str]] = None
    input_schema: Optional[str] = None
    output_schema: Optional[str] = None
    output_contract: Optional[Any] = None
    timeout: Optional[int] = None
    max_retries: Optional[int] = None
    backoff: Optional[BackoffStrategy] = None
    parallel: bool = False
    agent: Optional[str] = None
    condition: Optional[str] = None
    preview_template: Optional[str] = None
    # v0.2.0 fields
    reasoning_mode: Optional[ReasoningMode] = None
    # v0.7.0 fields — factory
    cognition: Optional[CognitionConfig] = None
    reflection: Optional[ReflectionConfig] = None
    beads_dependency: Optional[str] = None
    beads_prime: bool = False
    # v0.3.0 fields
    approval_options: Optional[list[ApprovalOption]] = None
    approval_timeout: Optional[str] = None
    knowledge_approval: Optional[dict[str, Any]] = None
    adversarial_review: Optional[dict[str, Any]] = None
    guardrails: Optional[list[Guardrail]] = None
    # v0.4.0 fields
    rag_sources: Optional[list[str]] = None
    rag_threshold: float = 0.5
    publishes: Optional[list[str]] = None
    subscribes: Optional[list[str]] = None
    react_config: Optional[dict[str, Any]] = None
    # v0.5.0 fields
    agent_id: Optional[str] = None
    health_check_url: Optional[str] = None
    # v0.6.0 fields — native dispatch
    handoff_contract: Optional[HandoffContract] = None
    fallback_agent_id: Optional[str] = None
    min_quality: Optional[float] = None
    max_quality_retries: int = 3
    compensation: Optional[CompensationAction] = None
    # v0.8.0 fields — agentic foundation
    output_format: Optional[OutputFormat] = None
    # v0.9.0 fields — beautify pipeline
    skill: Optional[str] = None  # skill name for type=skill stages
    rubric_path: Optional[str] = None  # path to rubric YAML for type=rubric stages
    thoroughness_min: Optional[ThoroughnessLevel] = None
    # v0.10.0 fields — HTML transform pipeline
    inline_limit: Optional[int] = None  # Override the default inline artifact budget
    prompt: Optional[str] = None  # Extra task instructions for type=skill stages
    optional: bool = False  # When True, a failed dependency does not block downstream stages

    @model_validator(mode="after")
    def validate_skill_constraints(self) -> "StageConfig":
        if self.type == StageType.SKILL and not self.skill:
            raise ValueError(
                f"Stage '{self.name}': type=skill requires a 'skill' field"
            )
        if self.skill and not re.match(r'^[a-zA-Z0-9][a-zA-Z0-9_-]*$', self.skill):
            raise ValueError(
                f"Stage '{self.name}': skill name '{self.skill}' contains invalid characters "
                "(only alphanumeric, hyphens, underscores allowed)"
            )
        return self

    @model_validator(mode="after")
    def validate_rubric_constraints(self) -> "StageConfig":
        if self.type == StageType.RUBRIC and not self.rubric_path:
            raise ValueError(
                f"Stage '{self.name}': type=rubric requires a 'rubric_path' field"
            )
        if self.rubric_path and ".." in Path(self.rubric_path).parts:
            raise ValueError(
                f"Stage '{self.name}': rubric_path must not contain '..'"
            )
        return self

    @model_validator(mode="after")
    def validate_approval_constraints(self) -> "StageConfig":
        if self.type == StageType.APPROVAL and self.parallel:
            raise ValueError(
                f"Stage '{self.name}': type=approval cannot be combined with parallel=True"
            )
        return self

    @model_validator(mode="after")
    def validate_reflection_constraints(self) -> "StageConfig":
        if self.type == StageType.REFLECTION and not self.reflection:
            raise ValueError(
                f"Stage '{self.name}': type=reflection requires a 'reflection' config block"
            )
        return self


# ---------------------------------------------------------------------------
# PipelineConfig
# ---------------------------------------------------------------------------

_CONDITION_STAGE_REF_RE = re.compile(r"\$([a-zA-Z0-9_\-]+)")


class QualityConfig(BaseModel):
    """Quality scoring configuration at pipeline level."""

    weights: dict[str, float] = {
        "confidence": 0.25,
        "cost": 0.15,
        "completeness": 0.25,
        "feedback": 0.20,
        "speed": 0.15,
    }
    regression_threshold: float = 0.2
    baseline_window: int = 5

    @model_validator(mode="after")
    def validate_quality_weights(self) -> "QualityConfig":
        total = sum(self.weights.values())
        if abs(total - 1.0) > 0.01:
            raise ValueError(f"Quality weights must sum to 1.0 (got {total:.4f})")
        return self


class PipelineConfig(BaseModel):
    """Top-level pipeline configuration."""

    pipeline: PipelineBlock
    defaults: dict[str, Any] = {}
    stages: list[StageConfig]
    paths: dict[str, str]
    integrations: Optional[dict[str, Any]] = None
    # v0.2.0
    quality: Optional[QualityConfig] = None
    # v0.3.0
    goals: Optional[list[Goal]] = None
    trigger: Optional[EventTrigger] = None
    guardrails: Optional[list[Guardrail]] = None
    audit: Optional[dict[str, Any]] = None
    # v0.7.0 fields — factory
    variables: Optional[dict[str, str]] = None
    thoroughness: Optional[ThoroughnessConfig] = None

    @model_validator(mode="after")
    def validate_stages(self) -> "PipelineConfig":
        names: list[str] = []
        for stage in self.stages:
            if stage.name in names:
                raise ValueError(f"Duplicate stage name: '{stage.name}'")
            names.append(stage.name)

        # Forward reference check for conditions
        known_names: set[str] = set()
        for stage in self.stages:
            if stage.condition:
                refs = _CONDITION_STAGE_REF_RE.findall(stage.condition)
                for ref in refs:
                    if ref not in known_names:
                        raise ValueError(
                            f"Stage '{stage.name}': condition references unknown or forward-referenced stage '{ref}'"
                        )
            known_names.add(stage.name)

        return self


# ---------------------------------------------------------------------------
# StageState
# ---------------------------------------------------------------------------


class StageState(BaseModel):
    name: str
    status: str
    attempt: int
    started_at: Optional[str] = None
    completed_at: Optional[str] = None
    failure_class: Optional[str] = None
    error: Optional[str] = None
    approval: Optional[dict[str, Any]] = None
    parallel_results: Optional[list[dict[str, Any]]] = None


# ---------------------------------------------------------------------------
# RunState
# ---------------------------------------------------------------------------


class RunState(BaseModel):
    pipeline_id: str
    pipeline_name: str
    config_path: str
    status: str
    started_at: Optional[str] = None
    completed_at: Optional[str] = None
    stages: list[StageState] = []
    args: dict[str, Any] = {}
    audit: list[Any] = []
    # v0.2.0
    quality_score: Optional[QualityScore] = None
    model_routes: list[ModelRoute] = []
    execution_waves: list[ExecutionWave] = []
    reflection_iterations: dict[str, int] = {}
    # v0.3.0
    approvals: list[dict[str, Any]] = []
    goal_evaluations: list[dict[str, Any]] = []
    guardrails_checked: list[dict[str, Any]] = []
    triggered_by: Optional[dict[str, Any]] = None
    # v0.4.0
    reasoning_steps: dict[str, list[dict[str, Any]]] = {}
    messages_published: list[dict[str, Any]] = []
    rag_retrievals: list[dict[str, Any]] = []


# ---------------------------------------------------------------------------
# Lesson
# ---------------------------------------------------------------------------


class Lesson(BaseModel):
    stage: str
    failure_class: str
    error_signature: str
    attempt: int
    pipeline: str
    pipeline_type: str
    ts: str
    retried: bool

    @field_validator("error_signature")
    @classmethod
    def validate_error_signature_length(cls, v: str) -> str:
        if len(v) > 150:
            raise ValueError("error_signature must be at most 150 characters")
        return v


# ---------------------------------------------------------------------------
# Envelope
# ---------------------------------------------------------------------------


class Envelope(BaseModel):
    status: EnvelopeStatus
    pipeline_id: str
    # ok / cancelled fields
    stages_completed: Optional[int] = None
    stages_remaining: Optional[int] = None
    duration_s: Optional[float] = None
    total_retries: Optional[int] = None
    lessons_extracted: Optional[int] = None
    # needs_approval fields
    stage: Optional[str] = None
    resumeToken: Optional[str] = None
    preview: Optional[str] = None
    options: Optional[list[str]] = None
    # failed fields
    failure_class: Optional[FailureClass] = None
    error: Optional[str] = None
    resumable: Optional[bool] = None
    # v0.2.0 fields
    quality_score: Optional[QualityScore] = None
    execution_waves: Optional[int] = None
    model_routes: Optional[list[ModelRoute]] = None
    reflection_iterations: Optional[dict[str, int]] = None
    regression_detected: Optional[bool] = None
    # v0.3.0 fields
    goal_results: Optional[list[dict[str, Any]]] = None
    audit_entry_path: Optional[str] = None
    guardrails_checked: Optional[list[dict[str, Any]]] = None
    timeout: Optional[str] = None
    default_option: Optional[str] = None
    recommendation: Optional[str] = None
    knowledge_approval: Optional[dict[str, Any]] = None
    # v0.6.0 — native dispatch fields
    agent_id: Optional[str] = None
    task: Optional[str] = None
    dispatches: Optional[list[dict[str, Any]]] = None
    parallel: Optional[bool] = None
    failure_context: Optional[dict[str, Any]] = None
    compensations: Optional[list[dict[str, Any]]] = None
    # v0.7.0 — interview stage fields
    interview_payload: Optional[dict[str, Any]] = None
    # v0.7.0 — artifact path for agent dispatch callers
    artifacts_path: Optional[str] = None

    @model_validator(mode="after")
    def validate_envelope(self) -> "Envelope":
        if self.status == EnvelopeStatus.NEEDS_APPROVAL:
            if not self.resumeToken or not self.preview:
                raise ValueError(
                    "needs_approval envelope requires both resumeToken and preview"
                )
        if self.status == EnvelopeStatus.FAILED:
            if not self.failure_class:
                raise ValueError("failed envelope requires failure_class")
        return self


class InterviewEnvelopePayload(BaseModel):
    """Payload for interview stage envelopes (v0.7.0)."""

    model_config = ConfigDict(extra="allow")

    prompt: str = ""
    recommendation: str = ""
    options: list[dict[str, Any]] = []
    layer: str = ""
    provenance: dict[str, Any] = {}
    artifacts: list[str] = []
    summary: str = ""
