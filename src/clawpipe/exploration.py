"""Exploration module — hypothesis-driven pipeline generation.

US9: Provides exploration pipeline templates, discovery trigger extraction
from event logs, and mapping of exploration findings to goal evaluations.
"""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from clawpipe.models import ExplorationFinding


def generate_exploration_template(intent: str) -> dict[str, Any]:
    """Generate a pipeline config dict for an exploration workflow.

    Produces a 4-stage pipeline:
    1. generate-hypothesis — reflection stage with ReAct reasoning
    2. test-hypothesis — command placeholder for experiment execution
    3. evaluate-results — command stage for evaluation
    4. decide — approval gate with refine/publish/discard options

    Includes an advisory (non-blocking) goal: novelty metric >= 0.5.
    """
    return {
        "pipeline": {
            "name": f"exploration-{_slugify(intent)[:40]}",
            "version": "0.1.0",
            "description": intent,
        },
        "stages": [
            {
                "name": "generate-hypothesis",
                "type": "reflection",
                "reasoning_mode": "react",
                "command": "generate-hypothesis",
                "agent": "researcher",
                "depends_on": [],
                "reflection": {
                    "rubric_path": "rubrics/exploration-hypothesis.yaml",
                    "max_iterations": 3,
                },
            },
            {
                "name": "test-hypothesis",
                "type": "command",
                "command": "test-hypothesis-placeholder",
                "agent": "experimenter",
                "depends_on": ["generate-hypothesis"],
            },
            {
                "name": "evaluate-results",
                "type": "command",
                "command": "evaluate-experiment-results",
                "agent": "evaluator",
                "depends_on": ["test-hypothesis"],
            },
            {
                "name": "decide",
                "type": "approval",
                "command": "",
                "agent": "operator",
                "depends_on": ["evaluate-results"],
                "approval_options": [
                    {"value": "refine", "label": "Refine hypothesis"},
                    {"value": "publish", "label": "Publish finding"},
                    {"value": "discard", "label": "Discard"},
                ],
            },
        ],
        "paths": {
            "runs": "memory/pipelines/runs",
            "state": "memory/pipelines/state",
        },
        "goals": [
            {
                "name": "novelty",
                "description": "Advisory novelty metric for exploration output",
                "metric_ref": "novelty_score",
                "target": ">= 0.5",
                "advisory": True,
            },
        ],
    }


def extract_discovery_triggers(
    log_path: Path,
    threshold: int = 3,
) -> list[dict[str, Any]]:
    """Extract recurring failure patterns as discovery triggers.

    Reads a JSONL event log, groups ``stage_failed`` events by
    ``error_signature``. If the same signature appears >= *threshold*
    times across different ``pipeline_id`` values, it is returned as
    a discovery trigger with a suggested exploration pipeline.
    """
    log_path = Path(log_path)
    if not log_path.exists():
        return []

    # Group stage_failed by error_signature, tracking distinct pipeline_ids
    sig_pipelines: dict[str, set[str]] = defaultdict(set)
    sig_counts: dict[str, int] = defaultdict(int)

    try:
        with log_path.open("r") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if event.get("event") != "stage_failed":
                    continue
                sig = event.get("error_signature", event.get("error", ""))
                pid = event.get("pipeline_id", "")
                if sig:
                    sig_counts[sig] += 1
                    if pid:
                        sig_pipelines[sig].add(pid)
    except Exception:
        return []

    triggers: list[dict[str, Any]] = []
    for sig, count in sig_counts.items():
        distinct_pipelines = len(sig_pipelines.get(sig, set()))
        if count >= threshold and distinct_pipelines >= 2:
            triggers.append({
                "error_signature": sig,
                "occurrence_count": count,
                "distinct_pipelines": distinct_pipelines,
                "suggested_exploration": generate_exploration_template(
                    f"investigate recurring failure: {sig[:60]}"
                ),
            })

    return triggers


def map_finding_to_goal(finding: ExplorationFinding) -> dict[str, Any]:
    """Convert an ExplorationFinding to a GoalEvaluation-compatible dict.

    Severity mapping:
    - "info"     -> passed=True
    - "warning"  -> passed=True (advisory)
    - "critical" -> passed=False
    """
    severity = finding.severity.lower()
    if severity == "critical":
        passed = False
    else:
        # info and warning both pass (advisory)
        passed = True

    return {
        "goal_name": finding.goal_mapping or finding.finding_type,
        "measured_value": None,
        "target_value": 0.0,
        "passed": passed,
        "trend": "stable",
        "evaluated_at": "",
        "finding_type": finding.finding_type,
        "severity": finding.severity,
        "description": finding.description,
        "suggested_action": finding.suggested_action,
    }


def _slugify(text: str) -> str:
    """Convert text to a URL-safe slug."""
    import re
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", text.lower()).strip("-")
    return slug
