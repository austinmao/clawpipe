"""Agent Card module for ClawPipe — Google ADK format.

US8: Provides get_agent_card() for capability discovery and
build_cross_pipeline_envelope() for cross-pipeline communication.
"""

from __future__ import annotations

import uuid
from typing import Any

from clawpipe import __version__
from clawpipe.models import CrossPipelineEnvelope


def get_agent_card() -> dict[str, Any]:
    """Return a Google ADK format Agent Card describing ClawPipe capabilities.

    The card includes identity, supported input/output modes, capabilities,
    and a list of skills (pipeline operations).
    """
    return {
        "name": "ClawPipe",
        "description": "Config-driven pipeline orchestration engine for OpenClaw",
        "version": __version__,
        "url": "http://localhost:18789",
        "defaultInputModes": ["text"],
        "defaultOutputModes": ["text"],
        "capabilities": {"streaming": False},
        "skills": [
            {
                "id": "pipeline-run",
                "name": "Run Pipeline",
                "description": "Execute a pipeline config",
                "tags": ["orchestration"],
            },
            {
                "id": "pipeline-show",
                "name": "Show Status",
                "tags": ["monitoring"],
            },
            {
                "id": "pipeline-factory",
                "name": "Generate Pipeline",
                "tags": ["planning"],
            },
            {
                "id": "pipeline-goals",
                "name": "Check Goals",
                "tags": ["monitoring"],
            },
            {
                "id": "pipeline-resume",
                "name": "Resume Pipeline",
                "tags": ["orchestration"],
            },
        ],
    }


def build_cross_pipeline_envelope(
    pipeline_id: str,
    pipeline_name: str,
    completed_steps: list[str],
    quality_score: float | None = None,
    artifacts: list[str] | None = None,
) -> CrossPipelineEnvelope:
    """Build a CrossPipelineEnvelope for cross-pipeline communication.

    Generates a unique correlation_id and packages pipeline completion
    data into a structured envelope for downstream pipeline triggers.
    """
    return CrossPipelineEnvelope(
        correlation_id=str(uuid.uuid4()),
        source_pipeline=f"{pipeline_id}:{pipeline_name}",
        completed_steps=list(completed_steps),
        quality_score=quality_score,
        artifacts=list(artifacts) if artifacts is not None else [],
    )
