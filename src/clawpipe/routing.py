"""Pipeline routing — intent-based config scoring and health-aware selection.

US1: Converts a natural-language intent string into a scored PipelineRoute
by tokenizing and matching against YAML pipeline configs in a directory.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

import yaml

from clawpipe.models import PipelineRoute

try:
    import httpx as _httpx
except ImportError:
    _httpx = None  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# Tokenisation helpers
# ---------------------------------------------------------------------------

_WORD_SPLIT_RE = re.compile(r"[^a-zA-Z0-9]+")
_STOP_WORDS = frozenset({
    "a", "an", "the", "is", "are", "was", "were", "be", "been",
    "for", "of", "to", "in", "on", "at", "by", "and", "or", "with",
    "this", "that", "it", "from", "as", "but", "not", "so",
})


def _tokenize(text: str) -> set[str]:
    """Split text into a lowercase word set, stripping stop-words."""
    words = _WORD_SPLIT_RE.split(text.lower())
    return {w for w in words if w and w not in _STOP_WORDS}


# ---------------------------------------------------------------------------
# US1: score_config
# ---------------------------------------------------------------------------


def score_config(config_path: Path, intent: str) -> PipelineRoute:
    """Score a single pipeline config YAML against an intent string.

    Loads the config file, extracts ``pipeline.name`` and ``pipeline.description``,
    tokenizes both the config metadata and the intent, and returns a
    :class:`PipelineRoute` with ``score`` = |intersection| / max(|intent_words|, 1)
    and the matched keywords.

    Args:
        config_path: Path to a pipeline YAML config file.
        intent: Natural-language intent string.

    Returns:
        PipelineRoute with score, matched_keywords, and health_status="unknown".
    """
    raw = yaml.safe_load(config_path.read_text())
    pipeline_block = raw.get("pipeline", {})
    name = pipeline_block.get("name", "")
    description = pipeline_block.get("description", "")

    config_text = f"{name} {description}"
    config_words = _tokenize(config_text)
    intent_words = _tokenize(intent)

    matched = config_words & intent_words
    score = len(matched) / max(len(intent_words), 1)

    # Extract health_check_url if present on any stage
    health_url = None
    for stage in raw.get("stages", []):
        url = stage.get("health_check_url")
        if url:
            health_url = url
            break

    return PipelineRoute(
        config_path=str(config_path),
        score=score,
        matched_keywords=sorted(matched),
        health_status="unknown",
    )


# ---------------------------------------------------------------------------
# US1: check_health
# ---------------------------------------------------------------------------


def check_health(url: str, timeout: float = 3.0) -> str:
    """Probe a health-check URL and return the status string.

    Returns:
        ``"healthy"`` if HTTP 200, ``"unhealthy"`` for other status codes,
        ``"unknown"`` on any exception (connection error, timeout, missing httpx).
    """
    if _httpx is None:
        return "unknown"

    try:
        resp = _httpx.get(url, timeout=timeout)
        return "healthy" if resp.status_code == 200 else "unhealthy"
    except Exception:
        return "unknown"


# ---------------------------------------------------------------------------
# US1: route_pipeline
# ---------------------------------------------------------------------------


def route_pipeline(
    intent: str,
    config_dir: Path,
    threshold: float = 0.3,
) -> Optional[PipelineRoute]:
    """Select the best pipeline config for an intent from a config directory.

    Scans ``config_dir`` for ``*.yaml`` files, scores each against the intent,
    optionally checks health endpoints, and returns the best match above
    ``threshold`` — or ``None`` if no config qualifies.

    Args:
        intent: Natural-language intent string.
        config_dir: Directory containing pipeline YAML configs.
        threshold: Minimum score to accept (default 0.3).

    Returns:
        The highest-scoring PipelineRoute if score > threshold, else None.
    """
    if not config_dir.is_dir():
        return None

    yaml_files = sorted(config_dir.glob("*.yaml"))
    if not yaml_files:
        return None

    candidates: list[PipelineRoute] = []
    for cfg_path in yaml_files:
        try:
            route = score_config(cfg_path, intent)
            candidates.append(route)
        except Exception:
            continue

    if not candidates:
        return None

    # Sort descending by score
    candidates.sort(key=lambda r: r.score, reverse=True)
    best = candidates[0]

    if best.score <= threshold:
        return None

    # Health check on the best candidate's config
    raw = yaml.safe_load(Path(best.config_path).read_text())
    health_url = None
    for stage in raw.get("stages", []):
        url = stage.get("health_check_url")
        if url:
            health_url = url
            break

    if health_url:
        status = check_health(health_url)
        best = PipelineRoute(
            config_path=best.config_path,
            score=best.score,
            matched_keywords=list(best.matched_keywords),
            health_status=status,
        )
        # Deprioritize unhealthy: if unhealthy and there is a runner-up, prefer it
        if status == "unhealthy" and len(candidates) > 1:
            runner_up = candidates[1]
            if runner_up.score > threshold:
                return PipelineRoute(
                    config_path=runner_up.config_path,
                    score=runner_up.score,
                    matched_keywords=list(runner_up.matched_keywords),
                    health_status="unknown",
                )

    return best
