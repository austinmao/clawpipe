"""Pipeline Factory — intent-driven pipeline template generation.

US3: Converts natural-language intent into a validated PipelineTemplate
through deterministic keyword extraction, skill catalog lookup, stage
decomposition, and config generation.

v0.5.0 additions:
- validate_stage_paths(): check that script paths referenced in stage commands exist
- refine_with_llm(): optional LLM-driven config refinement via CLAWPIPE_PLANNER_CMD

v0.7.0 additions (US1 MVP):
- IntentData, resolve_intent(), _templates_dir(), select_template()
- evaluate_context(), hydrate_template(), write_yaml(), compile()
"""

from __future__ import annotations

import importlib.resources
import json
import os
import re
import string
import subprocess
import uuid
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from clawpipe.models import (
    CognitionConfig,
    PipelineBlock,
    PipelineConfig,
    PipelineTemplate,
    ReasoningEffort,
    ReasoningMode,
    StageConfig,
    StageType,
    TemplateStatus,
)


# ---------------------------------------------------------------------------
# Intent parsing
# ---------------------------------------------------------------------------

_EXPLORATION_KEYWORDS = frozenset({"explore", "discover", "investigate", "audit"})

_DOMAIN_KEYWORDS: dict[str, str] = {
    "email": "email",
    "newsletter": "email",
    "sequence": "email",
    "website": "website",
    "landing": "website",
    "page": "website",
    "campaign": "campaign",
    "launch": "campaign",
    "funnel": "campaign",
}

_COUNT_PATTERN = re.compile(r"(\d+)[- ]?(email|stage|step|page)", re.IGNORECASE)


def parse_intent(intent: str) -> dict[str, Any]:
    """Extract structured fields from a natural-language intent string.

    Deterministic keyword extraction — no LLM call.

    Returns:
        {"domain": str, "count": int, "target": str, "constraints": []}
    """
    lower = intent.lower()

    # Exploration detection — check before domain keywords
    lower_words = set(lower.split())
    if lower_words & _EXPLORATION_KEYWORDS:
        from clawpipe.exploration import generate_exploration_template
        return {
            "domain": "exploration",
            "count": 1,
            "target": intent,
            "constraints": [],
            "exploration_template": generate_exploration_template(intent),
        }

    # Domain detection — first match wins
    domain = "campaign"  # default fallback
    for keyword, mapped_domain in _DOMAIN_KEYWORDS.items():
        if keyword in lower:
            domain = mapped_domain
            break

    # Count extraction — e.g. "3-email" or "3 email"
    count = 1
    count_match = _COUNT_PATTERN.search(intent)
    if count_match:
        count = int(count_match.group(1))

    # Target extraction — text after "for" or "about" or "targeting"
    # Stop at a period followed by whitespace (sentence boundary) or end of string.
    # Dots within the target (e.g. domain names like "example.com") are preserved.
    target = ""
    target_match = re.search(
        r"\b(?:for|about|targeting|aimed at)\s+(.+?)(?:\.\s|$)", intent, re.IGNORECASE
    )
    if target_match:
        target = target_match.group(1).strip()

    return {
        "domain": domain,
        "count": count,
        "target": target,
        "constraints": [],
    }


# ---------------------------------------------------------------------------
# Skill catalog query
# ---------------------------------------------------------------------------

_FALLBACK_SKILLS: dict[str, list[dict[str, str]]] = {
    "email": [
        {"name": "copywriting", "description": "Write email copy"},
        {"name": "email-sequences", "description": "Design email sequences"},
        {"name": "resend", "description": "Send emails via Resend"},
    ],
    "website": [
        {"name": "frontend", "description": "Build web pages"},
        {"name": "design-system", "description": "Design system tokens"},
    ],
    "campaign": [
        {"name": "campaign-strategy", "description": "Plan campaign strategy"},
        {"name": "email-sequences", "description": "Design email sequences"},
    ],
}


def query_skill_catalog(domain: str) -> list[dict[str, str]]:
    """Look up available skills for a domain.

    Attempts to import the live skill catalog from the compiler engine;
    falls back to a hardcoded map when the compiler is unavailable.
    """
    try:
        from compiler.engine.skill_catalog import search_catalog

        results = search_catalog(domain)
        if results:
            return [
                {"name": r.get("name", ""), "description": r.get("description", "")}
                for r in results
            ]
    except (ImportError, Exception):
        pass

    return list(_FALLBACK_SKILLS.get(domain, _FALLBACK_SKILLS["campaign"]))


# ---------------------------------------------------------------------------
# Stage decomposition
# ---------------------------------------------------------------------------

_EMAIL_BASE_STAGES = [
    {"name": "research", "command": "research-audience", "agent": "strategist"},
    {"name": "write-copy-{i}", "command": "generate-email-copy", "agent": "copywriter"},
    {"name": "review", "command": "review-copy", "agent": "reviewer"},
    {"name": "render-html", "command": "render-email-html", "agent": "engineer"},
    {"name": "send", "command": "send-email-batch", "agent": "dispatcher"},
]

_WEBSITE_BASE_STAGES = [
    {"name": "research", "command": "research-audience", "agent": "strategist"},
    {"name": "design", "command": "generate-design", "agent": "designer"},
    {"name": "build", "command": "build-page", "agent": "engineer"},
    {"name": "review", "command": "review-page", "agent": "reviewer"},
    {"name": "deploy", "command": "deploy-preview", "agent": "devops"},
]

_CAMPAIGN_BASE_STAGES = [
    {"name": "plan", "command": "plan-campaign", "agent": "strategist"},
    {"name": "create-assets", "command": "generate-assets", "agent": "copywriter"},
    {"name": "review", "command": "review-assets", "agent": "reviewer"},
    {"name": "schedule", "command": "schedule-campaign", "agent": "orchestrator"},
    {"name": "send", "command": "send-campaign", "agent": "dispatcher"},
]


def decompose_stages(
    parsed_intent: dict[str, Any],
    available_skills: list[dict[str, str]],
) -> list[dict[str, Any]]:
    """Map a parsed intent to a list of stage template dicts.

    For email domain, write-copy stages are multiplied by ``count``.

    Returns:
        List of {"name": str, "command": str, "agent": str, "depends_on": []}
    """
    domain = parsed_intent.get("domain", "campaign")
    count = parsed_intent.get("count", 1)

    if domain == "email":
        stages = _build_email_stages(count)
    elif domain == "website":
        stages = _build_website_stages()
    else:
        stages = _build_campaign_stages()

    # Wire up depends_on as a linear chain
    for idx, stage in enumerate(stages):
        stage["depends_on"] = [stages[idx - 1]["name"]] if idx > 0 else []

    return stages


def _build_email_stages(count: int) -> list[dict[str, Any]]:
    """Build email pipeline stages, multiplying write stages by count."""
    stages: list[dict[str, Any]] = []

    # Research
    stages.append(
        {"name": "research", "command": "research-audience", "agent": "strategist"}
    )

    # Write-copy stages (one per email)
    for i in range(1, count + 1):
        stages.append(
            {
                "name": f"write-copy-{i}",
                "command": "generate-email-copy",
                "agent": "copywriter",
            }
        )

    # Review, render, send
    stages.append({"name": "review", "command": "review-copy", "agent": "reviewer"})
    stages.append(
        {"name": "render-html", "command": "render-email-html", "agent": "engineer"}
    )
    stages.append(
        {"name": "send", "command": "send-email-batch", "agent": "dispatcher"}
    )

    return stages


def _build_website_stages() -> list[dict[str, Any]]:
    """Build website pipeline stages."""
    return [
        {"name": s["name"], "command": s["command"], "agent": s["agent"]}
        for s in _WEBSITE_BASE_STAGES
    ]


def _build_campaign_stages() -> list[dict[str, Any]]:
    """Build campaign pipeline stages."""
    return [
        {"name": s["name"], "command": s["command"], "agent": s["agent"]}
        for s in _CAMPAIGN_BASE_STAGES
    ]


# ---------------------------------------------------------------------------
# Config generation
# ---------------------------------------------------------------------------

# Stages that involve creative/review work get higher reasoning modes
_REASONING_MODE_MAP: dict[str, str] = {
    "research": "standard",
    "write": "extended",
    "review": "extended",
    "design": "extended",
    "build": "standard",
    "render": "simple",
    "send": "simple",
    "deploy": "simple",
    "plan": "standard",
    "create": "standard",
    "schedule": "simple",
}


def generate_config(
    intent: str,
    stages: list[dict[str, Any]],
    skills: list[dict[str, str]],
) -> dict[str, Any]:
    """Produce a valid pipeline config dict from intent, stages, and skills.

    Adds depends_on chains, sets reasoning_mode per stage type, and
    inserts an approval gate before the final "send"/"deploy" stage.
    """
    config_stages: list[dict[str, Any]] = []

    for stage in stages:
        stage_name = stage["name"]
        reasoning = _infer_reasoning_mode(stage_name)

        config_stage: dict[str, Any] = {
            "name": stage_name,
            "command": stage.get("command", ""),
            "agent": stage.get("agent", ""),
            "depends_on": list(stage.get("depends_on", [])),
            "reasoning_mode": reasoning,
        }
        config_stages.append(config_stage)

    # Insert approval gate before final send/deploy stage
    config_stages = _insert_approval_gate(config_stages)

    result = {
        "pipeline": {
            "name": f"generated-{_slugify(intent)[:40]}",
            "version": "0.1.0",
            "description": intent,
        },
        "stages": config_stages,
        "paths": {
            "runs": "memory/pipelines/runs",
            "state": "memory/pipelines/state",
        },
        "skills_used": [s["name"] for s in skills],
    }

    # v0.5.0: Validate that script paths referenced in commands exist
    missing = validate_stage_paths(result)
    if missing:
        raise ValueError(
            f"Pipeline config references missing script paths: {', '.join(missing)}"
        )

    return result


def _infer_reasoning_mode(stage_name: str) -> str:
    """Infer reasoning mode from stage name prefix."""
    lower = stage_name.lower()
    for prefix, mode in _REASONING_MODE_MAP.items():
        if lower.startswith(prefix):
            return mode
    return "standard"


def _insert_approval_gate(stages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Insert an approval gate before the last send/deploy stage."""
    if not stages:
        return stages

    last = stages[-1]
    last_name = last["name"].lower()

    if any(keyword in last_name for keyword in ("send", "deploy")):
        gate = {
            "name": "approval-gate",
            "command": "",
            "type": "approval",
            "depends_on": list(last.get("depends_on", [])),
            "reasoning_mode": "simple",
        }
        # Update last stage to depend on approval gate
        last = dict(last)
        last["depends_on"] = ["approval-gate"]
        return stages[:-1] + [gate, last]

    return stages


def _slugify(text: str) -> str:
    """Convert text to a URL-safe slug."""
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", text.lower()).strip("-")
    return slug


# ---------------------------------------------------------------------------
# v0.5.0: Stage path validation
# ---------------------------------------------------------------------------

# Interpreters that precede a script path in a command string
_INTERPRETER_PREFIXES = frozenset({"bash", "sh", "python3", "python", "node", "ruby", "perl"})


def validate_stage_paths(config: dict) -> list[str]:
    """Check that script paths referenced in stage commands exist on disk.

    For each stage, the ``command`` field is split into tokens.  If the first
    token is a known interpreter (bash, python3, etc.), the *second* token is
    treated as the script path; otherwise the first token is used.  Only
    tokens that look like file paths (contain ``/`` or ``.``) are validated.

    Args:
        config: A pipeline config dict (as returned by :func:`generate_config`).

    Returns:
        List of missing file paths (empty if all valid).
    """
    missing: list[str] = []
    for stage in config.get("stages", []):
        command = stage.get("command", "")
        if not command:
            continue
        parts = command.split()
        if not parts:
            continue

        # Determine the candidate script path
        if parts[0] in _INTERPRETER_PREFIXES and len(parts) > 1:
            candidate = parts[1]
        else:
            candidate = parts[0]

        # Only validate tokens that look like file paths
        if "/" in candidate or "." in candidate:
            if not Path(candidate).exists():
                missing.append(candidate)

    return missing


# ---------------------------------------------------------------------------
# v0.5.0: LLM-based config refinement
# ---------------------------------------------------------------------------


def refine_with_llm(config: dict, intent: str) -> dict | None:
    """Optionally refine a pipeline config via an external planner command.

    If the ``CLAWPIPE_PLANNER_CMD`` environment variable is set, the command
    is invoked as a subprocess.  The JSON-encoded config is passed on stdin
    and the command is expected to return a refined config as JSON on stdout.

    Args:
        config: The template pipeline config dict.
        intent: The original intent string (unused by default, available for
            planner commands that accept it via env or stdin wrapper).

    Returns:
        The refined config dict, or ``None`` if the env var is unset or the
        command fails (graceful degradation — the caller uses the original
        template config).
    """
    planner_cmd = os.environ.get("CLAWPIPE_PLANNER_CMD")
    if not planner_cmd:
        return None

    try:
        proc = subprocess.run(
            planner_cmd.split(),
            input=json.dumps(config),
            capture_output=True,
            text=True,
            timeout=30,
            shell=False,
        )
        if proc.returncode != 0:
            return None
        return json.loads(proc.stdout)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Review summary
# ---------------------------------------------------------------------------


def build_review_summary(template: PipelineTemplate) -> dict[str, Any]:
    """Build a human-readable summary of a pipeline template.

    Returns:
        Dict with stages, agents, estimated_duration, and confidence.
    """
    stage_names = [s.get("name", "") for s in template.generated_stages]
    agents = list(template.agent_assignments.values()) if template.agent_assignments else []
    unique_agents = sorted(set(agents)) if agents else []

    return {
        "stages": stage_names,
        "stage_count": len(stage_names),
        "agents": unique_agents,
        "estimated_duration": template.estimated_duration,
        "estimated_cost": template.estimated_cost,
        "confidence": template.confidence_score,
        "status": template.status.value,
    }


# ---------------------------------------------------------------------------
# Modification handling
# ---------------------------------------------------------------------------


def handle_modification(
    template: PipelineTemplate,
    modification: str,
) -> PipelineTemplate:
    """Parse a modification request and update the template accordingly.

    Supported modification patterns:
    - "add <stage_name>" — append a new stage
    - "remove <stage_name>" — remove a stage by name
    - "change <stage_name> to <new_command>" — update a stage's command

    Returns a new PipelineTemplate (immutable update).
    """
    lower = modification.lower().strip()
    new_stages = list(template.generated_stages)
    new_modifications = list(template.modifications) + [modification]

    if lower.startswith("add "):
        stage_name = modification[4:].strip()
        new_stages.append({
            "name": stage_name,
            "command": stage_name,
            "agent": "default",
            "depends_on": [],
        })
    elif lower.startswith("remove "):
        stage_name = modification[7:].strip().lower()
        new_stages = [
            s for s in new_stages if s.get("name", "").lower() != stage_name
        ]
    elif lower.startswith("change "):
        match = re.match(r"change\s+(\S+)\s+to\s+(.+)", modification, re.IGNORECASE)
        if match:
            target_name = match.group(1).strip().lower()
            new_command = match.group(2).strip()
            new_stages = [
                {**s, "command": new_command}
                if s.get("name", "").lower() == target_name
                else s
                for s in new_stages
            ]

    return PipelineTemplate(
        intent_description=template.intent_description,
        generated_stages=new_stages,
        agent_assignments=dict(template.agent_assignments),
        estimated_duration=template.estimated_duration,
        estimated_cost=template.estimated_cost,
        confidence_score=template.confidence_score,
        status=TemplateStatus.DRAFT,
        modifications=new_modifications,
    )


# ---------------------------------------------------------------------------
# v0.7.0 — ClawPipe Factory MVP (US1)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class IntentData:
    """Normalised intent extracted from any input form."""

    type: str
    target: str | None
    constraints: dict[str, Any]
    interview_answers: dict[str, Any]
    source_mode: str  # "interview" | "eval_artifacts" | "nl_string" | "dict"


def resolve_intent(intent: str | Path | dict) -> IntentData:
    """Detect the input form and return a normalised IntentData.

    Supported forms:
    - ``dict``   — raw mapping with at least a ``type`` key
    - ``Path`` pointing to a YAML file — ClawInterview output
    - ``Path`` pointing to a directory — scan *.yaml eval artifacts
    - ``str``    — natural-language string, parsed via :func:`parse_intent`
    """
    if isinstance(intent, dict):
        return IntentData(
            type=intent.get("type", "campaign"),
            target=intent.get("target_url") or intent.get("target"),
            constraints=dict(intent.get("constraints", {})),
            interview_answers=dict(intent.get("answers", {})),
            source_mode="dict",
        )

    if isinstance(intent, Path):
        if intent.is_file():
            with intent.open() as fh:
                data = yaml.safe_load(fh) or {}
            answers = dict(data.get("answers", {}))
            # Preserve interview_template at top level so select_template can find it
            if "interview_template" in data:
                answers["interview_template"] = data["interview_template"]
            return IntentData(
                type=data.get("type", "campaign"),
                target=data.get("target_url") or data.get("target"),
                constraints=answers,
                interview_answers=answers,
                source_mode="interview",
            )

        if intent.is_dir():
            merged: dict[str, Any] = {}
            for yaml_file in sorted(intent.glob("*.yaml")):
                with yaml_file.open() as fh:
                    chunk = yaml.safe_load(fh) or {}
                merged.update(chunk)
            # In eval_artifacts mode the top-level keys ARE the answers;
            # there is no nested "answers" sub-key like in interview YAML files.
            # Spread the entire merged dict as interview_answers so that variables
            # such as brand_name, primary_color, etc. are available for substitution.
            answers = {k: v for k, v in merged.items() if k not in ("type", "answers")}
            constraints = dict(merged.get("answers", {}))
            return IntentData(
                type=merged.get("type", "campaign"),
                target=merged.get("target_url") or merged.get("target"),
                constraints=constraints,
                interview_answers=answers,
                source_mode="eval_artifacts",
            )

        raise FileNotFoundError(f"Intent path does not exist: {intent}")

    # Treat as natural-language string
    if isinstance(intent, str):
        parsed = parse_intent(intent)
        return IntentData(
            type=parsed.get("domain", "campaign"),
            target=parsed.get("target") or None,
            constraints={},
            interview_answers={},
            source_mode="nl_string",
        )

    raise TypeError(f"Unsupported intent type: {type(intent)}")


def _templates_dir() -> Path:
    """Return the path to the bundled templates directory."""
    try:
        pkg = importlib.resources.files("clawpipe") / "templates"
        # importlib.resources returns a Traversable; convert to Path if possible
        templates_path = Path(str(pkg))
        if templates_path.is_dir():
            return templates_path
    except (TypeError, AttributeError):
        pass
    return Path(__file__).parent / "templates"


def select_template(
    intent_data: IntentData,
    template: str | Path | None = None,
) -> Path:
    """Resolve a template YAML path from an explicit name, interview answers, or type.

    Resolution order:
    1. Explicit ``template`` argument (filename or full path)
    2. ``interview_template`` key in ``intent_data.interview_answers``
    3. ``{type}-single-page.yaml`` derived from ``intent_data.type``

    Raises:
        FileNotFoundError: If no matching template file is found.
    """
    tdir = _templates_dir()

    if template is not None:
        candidate = Path(template)
        if candidate.is_absolute() and candidate.exists():
            return candidate
        # Treat as filename relative to templates dir
        resolved = tdir / (str(template) if not str(template).endswith(".yaml") else str(template))
        if not str(resolved).endswith(".yaml"):
            resolved = Path(str(resolved) + ".yaml")
        if resolved.exists():
            return resolved
        raise FileNotFoundError(f"Template not found: {resolved}")

    # Check interview_answers for an explicit template name
    tmpl_name: str | None = intent_data.interview_answers.get("interview_template")
    if tmpl_name:
        candidate = tdir / f"{tmpl_name}.yaml"
        if candidate.exists():
            return candidate

    # Fall back to type-based naming
    fallback = tdir / f"{intent_data.type}-single-page.yaml"
    if fallback.exists():
        return fallback

    raise FileNotFoundError(
        f"No template found for type '{intent_data.type}' in {tdir}"
    )


def evaluate_context(
    intent_data: IntentData,
    pipeline_id: str,
    extra_vars: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the substitution context dict for template hydration.

    Merges intent fields, pipeline_id, interview answers, and any
    caller-supplied extra_vars (highest priority).
    """
    ctx: dict[str, Any] = {
        "pipeline_id": pipeline_id,
        "type": intent_data.type,
        "target_url": intent_data.target or "",
        "target": intent_data.target or "",
    }
    # Spread interview_answers into context (brand_name, primary_color, etc.)
    ctx.update(intent_data.interview_answers)
    # Spread constraints
    ctx.update(intent_data.constraints)
    # Caller overrides win
    if extra_vars:
        ctx.update(extra_vars)
    return ctx


def _apply_substitutions(value: str, context: dict[str, Any]) -> str:
    """Apply ${variable} substitutions using string.Template safe_substitute."""
    # string.Template uses $var or ${var} syntax
    tmpl = string.Template(value)
    # Convert all context values to strings for substitution
    str_ctx = {k: str(v) for k, v in context.items()}
    return tmpl.safe_substitute(str_ctx)


def hydrate_template(
    template_path: Path,
    context: dict[str, Any],
) -> tuple[PipelineConfig, dict[str, dict[str, Any]], dict[str, str]]:
    """Load a phase-structured template YAML and produce a flat PipelineConfig.

    - Flattens phases into a flat list of StageConfig objects.
    - Applies ${variable} substitutions in command fields.
    - Propagates per-phase cognition onto stages that lack their own.
    - Inline output_contract dicts (not accepted by StageConfig) are extracted
      and returned as the second element of the tuple so write_yaml() can
      serialise them to separate contract files.
    - prune_when expressions are extracted and returned as the third element
      so prune_stages() can evaluate them against intent constraints.

    Returns:
        Tuple of (PipelineConfig, inline_contracts, prune_conditions) where:
        - inline_contracts maps stage_name -> output_contract dict
        - prune_conditions maps stage_name -> prune_when expression string
    """
    with template_path.open() as fh:
        raw = yaml.safe_load(fh) or {}

    # --- pipeline block ---
    pipeline_raw = raw.get("pipeline", {})
    pipeline_name = _apply_substitutions(
        pipeline_raw.get("name", f"pipeline-{context.get('pipeline_id', '')}"),
        context,
    )
    pipeline_block = PipelineBlock(
        name=pipeline_name,
        version=pipeline_raw.get("version", "0.1.0"),
        description=pipeline_raw.get("description", ""),
    )

    # --- variables block (from template, not yet overridden) ---
    template_vars: dict[str, str] = {
        k: str(v) for k, v in raw.get("variables", {}).items()
    }

    # --- top-level cognition default ---
    top_cognition_raw = raw.get("cognition", {})

    # --- flatten phases → stages ---
    stages: list[StageConfig] = []
    # Inline output_contract dicts keyed by stage name; StageConfig only accepts str paths
    inline_contracts: dict[str, dict[str, Any]] = {}
    # prune_when expressions keyed by stage name; preserved for prune_stages()
    prune_conditions: dict[str, str] = {}
    phases_raw: dict[str, Any] = raw.get("phases", {})

    for _phase_name, phase_data in phases_raw.items():
        phase_cognition_raw = phase_data.get("cognition", top_cognition_raw)

        for stage_raw in phase_data.get("stages", []):
            stage_dict = dict(stage_raw)

            # Apply variable substitution to command
            if "command" in stage_dict and stage_dict["command"]:
                stage_dict["command"] = _apply_substitutions(
                    stage_dict["command"], context
                )

            # Normalise type field
            stage_type_val = stage_dict.pop("type", "command")
            try:
                stage_type = StageType(stage_type_val)
            except ValueError:
                stage_type = StageType.COMMAND

            # Attach phase cognition if stage doesn't have its own
            if "cognition" not in stage_dict and phase_cognition_raw:
                effort_val = phase_cognition_raw.get("reasoning_effort", "medium")
                try:
                    effort = ReasoningEffort(effort_val)
                except ValueError:
                    effort = ReasoningEffort.MEDIUM
                stage_dict["cognition"] = CognitionConfig(
                    profile=phase_cognition_raw.get("profile", "standard"),
                    reasoning_effort=effort,
                )

            # Extract prune_when before removing it from stage_dict
            prune_expr = stage_dict.pop("prune_when", None)
            if prune_expr:
                stage_name = stage_dict.get("name", "")
                prune_conditions[stage_name] = prune_expr

            # Extract inline output_contract dict before constructing StageConfig
            # (StageConfig.output_contract only accepts Optional[str])
            oc = stage_dict.get("output_contract")
            if isinstance(oc, dict):
                stage_name = stage_dict.get("name", "")
                inline_contracts[stage_name] = oc
                # Remove from stage_dict so Pydantic doesn't reject it
                del stage_dict["output_contract"]

            stages.append(
                StageConfig(
                    type=stage_type,
                    **stage_dict,
                )
            )

    paths: dict[str, str] = {
        "base": "${output_dir}/runs/${pipeline_id}",
        "artifacts": "${base}/artifacts",
    }

    config = PipelineConfig(
        pipeline=pipeline_block,
        stages=stages,
        paths=paths,
        defaults={"timeout": 300, "max_retries": 0, "backoff": "none"},
        variables=template_vars,
    )
    return config, inline_contracts, prune_conditions


# ---------------------------------------------------------------------------
# US5: Stage pruning from intent constraints
# ---------------------------------------------------------------------------

# Pattern: "intent.<key> == <value>" where value is true, false, or a quoted string
# Single clause: ``intent.<key> == <value>`` or bare ``<key> == <value>``.
# The ``intent.`` prefix is optional so compound expressions can reference both
# intent constraints and plain variables (e.g. ``skip_seo``).
_PRUNE_EXPR_PATTERN = re.compile(
    r"^\s*(?:intent\.)?(\w+)\s*==\s*(true|false|\"[^\"]*\"|'[^']*')\s*$",
    re.IGNORECASE,
)


def _evaluate_single_prune_clause(clause: str, constraints: dict[str, Any]) -> bool | None:
    """Evaluate one ``<key> == <value>`` clause. Returns None if unparseable."""
    match = _PRUNE_EXPR_PATTERN.match(clause)
    if not match:
        return None

    key = match.group(1)
    raw_value = match.group(2).lower()

    if raw_value == "true":
        expected: Any = True
    elif raw_value == "false":
        expected = False
    else:
        expected = raw_value.strip("\"'")

    # Look up the actual constraint value; if not present, this clause does not prune.
    if key not in constraints:
        return False

    actual = constraints[key]

    if isinstance(expected, bool):
        if isinstance(actual, bool):
            return actual == expected
        if isinstance(actual, str):
            return actual.lower() == str(expected).lower()
        return False

    return str(actual).lower() == str(expected).lower()


def _evaluate_prune_expr(expression: str, constraints: dict[str, Any]) -> bool:
    """Evaluate a prune_when expression against the given constraints.

    Supported format: one or more ``[intent.]<key> == <value>`` clauses joined by
    ``or`` (the stage is pruned if ANY clause matches), where ``<value>`` is
    ``true``, ``false``, or a quoted string.

    Uses only string parsing — no eval()/exec().

    Returns:
        True if the stage should be pruned (any clause matches), False otherwise.
    """
    clauses = re.split(r"\s+or\s+", expression, flags=re.IGNORECASE)
    results = [_evaluate_single_prune_clause(c, constraints) for c in clauses]
    if any(r is None for r in results):
        # At least one clause is unparseable: warn and do not prune (fail-open keeps the stage).
        warnings.warn(
            f"Unrecognised prune_when expression (stage kept): {expression!r}",
            UserWarning,
            stacklevel=3,
        )
        return False
    return any(results)


def prune_stages(
    config: PipelineConfig,
    constraints: dict[str, Any],
    prune_conditions: dict[str, str],
) -> PipelineConfig:
    """Remove stages whose prune_when condition matches the constraints.

    prune_when expressions use the format: ``intent.<key> == <value>``
    where ``<value>`` is ``true``, ``false``, or a quoted string.
    Evaluation uses simple string parsing — NO eval()/exec().

    After removing pruned stages, any ``depends_on`` references that point
    to a pruned stage are also removed (a warning is logged for each cleanup).

    Args:
        config:           The pipeline configuration whose stages will be filtered.
        constraints:      The intent constraints dict (from IntentData.constraints).
        prune_conditions: Mapping of stage_name -> prune_when expression string,
                          as returned by hydrate_template().

    Returns:
        A new PipelineConfig with pruned stages and cleaned depends_on lists.
    """
    if not prune_conditions:
        return config

    # Determine which stages should be pruned
    pruned_names: set[str] = set()
    for stage in config.stages:
        expr = prune_conditions.get(stage.name)
        if expr and _evaluate_prune_expr(expr, constraints):
            pruned_names.add(stage.name)

    if not pruned_names:
        return config

    # Build the filtered stage list with dangling depends_on references cleaned
    new_stages: list[StageConfig] = []
    for stage in config.stages:
        if stage.name in pruned_names:
            continue

        # Remove any depends_on references to pruned stages
        cleaned_deps: list[str] = []
        for dep in stage.depends_on or []:
            if dep in pruned_names:
                warnings.warn(
                    f"Stage '{stage.name}': removed dangling depends_on reference "
                    f"to pruned stage '{dep}'.",
                    UserWarning,
                    stacklevel=2,
                )
            else:
                cleaned_deps.append(dep)

        if cleaned_deps != list(stage.depends_on or []):
            stage = stage.model_copy(update={"depends_on": cleaned_deps})

        new_stages.append(stage)

    return config.model_copy(update={"stages": new_stages})


def write_yaml(
    config: PipelineConfig,
    output_dir: Path,
    inline_contracts: dict[str, dict[str, Any]] | None = None,
    model_overrides: dict[str, str] | None = None,
) -> Path:
    """Serialise a PipelineConfig to pipeline.yaml in output_dir.

    Stages whose names appear in ``inline_contracts`` have their contracts
    written to separate ``contracts/{stage_name}-contract.yaml`` files and
    the stage's output_contract field is set to that relative path.

    Stages whose names appear in ``model_overrides`` have a ``model`` field
    injected into their serialised dict, preserving the cognition-resolved
    model identifier in the output YAML.

    Args:
        config:           The pipeline configuration to serialise.
        output_dir:       Directory to write pipeline.yaml (and contracts/).
        inline_contracts: Optional mapping of stage_name → contract dict.
        model_overrides:  Optional mapping of stage_name → resolved model string.

    Returns:
        Path to the written pipeline.yaml file.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    contracts_dir = output_dir / "contracts"
    _inline = inline_contracts or {}
    _overrides = model_overrides or {}

    # Build a serialisable list of stage dicts
    stage_dicts: list[dict[str, Any]] = []
    for stage in config.stages:
        # mode='json' ensures all enums and nested models are converted to
        # JSON-primitive types (str, dict, list) — no Python object YAML tags.
        sd = stage.model_dump(mode="json", exclude_none=True)

        # Inject cognition-resolved model override if present
        override_model = _overrides.get(stage.name)
        if override_model is not None:
            sd["model"] = override_model

        # Serialise inline output_contract dicts to separate contract files
        inline_oc = _inline.get(stage.name)
        if inline_oc is not None:
            contracts_dir.mkdir(parents=True, exist_ok=True)
            contract_path = contracts_dir / f"{stage.name}-contract.yaml"
            with contract_path.open("w") as fh:
                yaml.dump(inline_oc, fh, default_flow_style=False, sort_keys=False)
            sd["output_contract"] = str(contract_path.relative_to(output_dir))

        # Drop empty lists to keep output clean
        for key in ("depends_on", "approval_options", "guardrails", "rag_sources", "publishes", "subscribes"):
            if key in sd and sd[key] == []:
                del sd[key]

        stage_dicts.append(sd)

    # Build the top-level dict
    pipeline_dict = config.pipeline.model_dump(mode="json", exclude_none=True)

    # Resolve ${output_dir} in paths at compile time; leave ${pipeline_id} and
    # ${base} as runtime placeholders for the runner's _resolve_paths().
    resolved_paths = {
        k: v.replace("${output_dir}", str(output_dir))
        for k, v in config.paths.items()
    }

    # Ensure defaults are runner-compatible
    defaults = dict(config.defaults)
    if not defaults:
        defaults = {"timeout": 300, "max_retries": 0, "backoff": "none"}

    output_data: dict[str, Any] = {
        "pipeline": pipeline_dict,
        "stages": stage_dicts,
        "paths": resolved_paths,
        "defaults": defaults,
    }
    if config.variables:
        output_data["variables"] = config.variables

    pipeline_yaml_path = output_dir / "pipeline.yaml"
    with pipeline_yaml_path.open("w") as fh:
        yaml.dump(output_data, fh, default_flow_style=False, sort_keys=False)

    return pipeline_yaml_path


def _apply_cognition_resolution(
    config: PipelineConfig,
    cognition_registry: dict[str, dict[str, str]] | None,
) -> tuple[PipelineConfig, dict[str, str]]:
    """Resolve cognition profiles to concrete model settings for each stage.

    For each stage that has a cognition config, calls resolve_cognition() with
    the provided registry.  If the result contains a "model" key, that model
    override is recorded in the returned model_overrides dict keyed by stage name.

    When a stage has BOTH cognition and reasoning_mode set, a DeprecationWarning
    is emitted — cognition takes precedence.

    Args:
        config:             The pipeline configuration whose stages will be examined.
        cognition_registry: Optional mapping of profile name → concrete model settings.

    Returns:
        Tuple of (unchanged PipelineConfig, dict[stage_name, model_string]).
        The model_overrides dict is empty when cognition_registry is None.
    """
    model_overrides: dict[str, str] = {}

    if not cognition_registry:
        return config, model_overrides

    from clawpipe.model_router import resolve_cognition

    for stage in config.stages:
        if stage.cognition is not None and stage.reasoning_mode is not None:
            warnings.warn(
                f"Stage '{stage.name}' has both 'cognition' and 'reasoning_mode' set. "
                "'cognition' takes precedence; 'reasoning_mode' is deprecated when "
                "'cognition' is present.",
                DeprecationWarning,
                stacklevel=4,
            )

        resolved = resolve_cognition(stage.cognition, None, None, cognition_registry)
        if resolved is not None and "model" in resolved:
            model_overrides[stage.name] = resolved["model"]

    return config, model_overrides


def compute_parallelism(config: PipelineConfig) -> PipelineConfig:
    """Annotate stages with parallel=True based on DAG execution waves.

    Stages that appear in a wave with more than one member (i.e., they can
    run concurrently) are marked ``parallel=True``.  All other stages retain
    ``parallel=False`` (the default).

    Args:
        config: The pipeline configuration whose stages will be annotated.

    Returns:
        A new PipelineConfig with updated stage parallel flags.
    """
    from clawpipe.dag import compute_execution_waves

    waves = compute_execution_waves(config.stages)

    parallel_names: set[str] = set()
    for wave in waves:
        if len(wave.stage_names) > 1:
            parallel_names.update(wave.stage_names)

    new_stages = []
    for stage in config.stages:
        if stage.name in parallel_names:
            new_stages.append(stage.model_copy(update={"parallel": True}))
        else:
            new_stages.append(stage)

    return config.model_copy(update={"stages": new_stages})


def compile(  # noqa: A001
    intent: str | Path | dict,
    *,
    template: str | Path | None = None,
    pipeline_id: str | None = None,
    output_dir: str | Path | None = None,
    variables: dict[str, str] | None = None,
    cognition_registry: dict[str, dict[str, str]] | None = None,
) -> Path:
    """Transform an intent (interview YAML, dict, or NL string) into a pipeline YAML.

    Pipeline:
        1. resolve_intent()              — normalise input to IntentData
        2. select_template()             — find the template YAML
        3. evaluate_context()            — build variable substitution context
        4. hydrate_template()            — load + flatten + substitute
        4b. prune_stages()              — remove stages whose prune_when matches constraints
        4c. compute_parallelism()        — annotate parallel stages
        4d. _apply_cognition_resolution() — resolve cognition profiles to models
        5. validate_dag()                — reject cycles / shared-output conflicts
        6. write_yaml()                  — serialise to disk
        7. return output path

    Args:
        intent:             Interview YAML path, dict, or NL string.
        template:           Optional explicit template filename or path.
        pipeline_id:        Optional pipeline ID; auto-generated if omitted.
        output_dir:         Output directory; defaults to .clawpipe/<pipeline_id>.
        variables:          Extra variable overrides (highest priority).
        cognition_registry: Optional mapping of profile name → model settings dict.
                            When provided, stages with cognition configs are resolved
                            to concrete model identifiers in the output YAML.

    Returns:
        Path to the written pipeline.yaml file.
    """
    from clawpipe.dag import validate_dag

    # 1. Resolve intent
    intent_data = resolve_intent(Path(intent) if isinstance(intent, str) and Path(intent).exists() else intent)

    # 2. Select template
    template_path = select_template(intent_data, template)

    # 3. Evaluate context
    resolved_pipeline_id = pipeline_id or str(uuid.uuid4())[:8]
    context = evaluate_context(intent_data, resolved_pipeline_id, variables)

    # 4. Hydrate template
    config, inline_contracts, prune_conditions = hydrate_template(template_path, context)

    # 4a. Warn about any unresolved ${...} placeholders in stage commands
    _UNRESOLVED_PATTERN = re.compile(r"\$\{[^}]+\}")
    for stage in config.stages:
        if stage.command and _UNRESOLVED_PATTERN.search(stage.command):
            unresolved = _UNRESOLVED_PATTERN.findall(stage.command)
            warnings.warn(
                f"Stage '{stage.name}' has unresolved placeholders: {unresolved}. "
                "Check that all required variables are provided in interview_answers or variables.",
                UserWarning,
                stacklevel=2,
            )

    # 4b. Prune stages whose prune_when conditions match the effective intent.
    # Template defaults establish authoritative opt-out defaults such as
    # include_presentation=false; explicit intent/variables override them.
    prune_context = {
        **dict(config.variables or {}),
        **context,
        **intent_data.constraints,
    }
    config = prune_stages(config, prune_context, prune_conditions)

    # 4c. Annotate parallel stages from DAG waves
    config = compute_parallelism(config)

    # 4d. Resolve cognition profiles to concrete model settings
    config, model_overrides = _apply_cognition_resolution(config, cognition_registry)

    # 5. Validate DAG
    validate_dag(config.stages, config.paths)

    # 6. Write to disk
    resolved_output_dir = (
        Path(output_dir) if output_dir is not None
        else Path.cwd() / ".clawpipe" / resolved_pipeline_id
    )
    return write_yaml(config, resolved_output_dir, inline_contracts, model_overrides)
