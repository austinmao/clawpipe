"""Pipeline Factory — intent-driven pipeline template generation.

US3: Converts natural-language intent into a validated PipelineTemplate
through deterministic keyword extraction, skill catalog lookup, stage
decomposition, and config generation.

v0.5.0 additions:
- validate_stage_paths(): check that script paths referenced in stage commands exist
- refine_with_llm(): optional LLM-driven config refinement via CLAWPIPE_PLANNER_CMD
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from clawpipe.models import PipelineTemplate, ReasoningMode, TemplateStatus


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
    target = ""
    target_match = re.search(
        r"\b(?:for|about|targeting|aimed at)\s+(.+?)(?:\.|$)", intent, re.IGNORECASE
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
