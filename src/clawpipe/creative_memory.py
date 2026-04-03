"""Creative Memory — cross-client learning for the beautify pipeline.

NOT the same as lessons.py (which tracks operational error patterns).
This module stores and retrieves creative quality insights:
what layout/palette/typography combinations scored highest for
similar brand archetypes.

Storage: JSONL append file at CLAWPIPE_HOME/creative-memory.jsonl
Query: simple scan + filter (no vector search in V1.1; V2 may use RAG).
"""

from __future__ import annotations

import json
import logging
import os
from collections import Counter
from pathlib import Path
from typing import Any, Optional

from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


class CreativeInsight(BaseModel):
    """A single creative quality observation from a beautify pipeline run."""

    timestamp: str
    pipeline_id: str
    url: str = ""
    brand_archetype: str = ""  # e.g., "warm-authority", "minimal-luxury", "bold-playful"
    layout_type: str = ""  # e.g., "editorial", "grid", "minimal"
    palette_mood: str = ""  # e.g., "dark-warm", "light-cool", "monochrome"
    heading_font: str = ""
    body_font: str = ""
    assessment_avg: float = 0.0  # input quality (0.0-1.0)
    taste_composite: float = 0.0  # output quality (0.0-1.0)
    tier: str = ""  # "high", "medium", "low"
    delta: float = 0.0  # taste_composite - assessment_avg (quality improvement)
    anti_patterns_detected: list[str] = Field(default_factory=list)
    top_improvements: list[str] = Field(default_factory=list)


def _memory_path() -> Path:
    """Resolve the creative memory file path."""
    home = os.environ.get("CLAWPIPE_HOME", os.path.expanduser("~/.clawpipe"))
    return Path(home) / "creative-memory.jsonl"


def store_insight(insight: CreativeInsight) -> Path:
    """Append a creative insight to the memory file. Returns the file path."""
    path = _memory_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as f:
        f.write(insight.model_dump_json() + "\n")
    return path


def query_insights(
    brand_archetype: Optional[str] = None,
    layout_type: Optional[str] = None,
    palette_mood: Optional[str] = None,
    min_taste_score: float = 0.0,
    limit: int = 10,
) -> list[CreativeInsight]:
    """Query creative memory for matching insights.

    Filters are AND-combined. Returns most recent first, up to limit.
    """
    path = _memory_path()
    if not path.exists():
        return []

    results = []
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                data = json.loads(line)
                insight = CreativeInsight(**data)

                # Apply filters
                if brand_archetype and insight.brand_archetype != brand_archetype:
                    continue
                if layout_type and insight.layout_type != layout_type:
                    continue
                if palette_mood and insight.palette_mood != palette_mood:
                    continue
                if insight.taste_composite < min_taste_score:
                    continue

                results.append(insight)
            except json.JSONDecodeError as exc:
                logger.warning("Skipping malformed creative memory line: %s", exc)
                continue
            except Exception as exc:
                logger.warning("Skipping unreadable creative memory entry: %s", exc)
                continue

    # Most recent first
    results.reverse()
    return results[:limit]


def best_combination(brand_archetype: str, limit: int = 5) -> dict[str, Any]:
    """Find the layout + palette + font combination that scored highest
    for a given brand archetype.

    Returns a dict with recommended settings, or empty dict if no data.
    """
    insights = query_insights(brand_archetype=brand_archetype, limit=50)
    if not insights:
        return {}

    # Sort by taste_composite descending
    insights.sort(key=lambda i: i.taste_composite, reverse=True)
    best = insights[:limit]

    # Find most common layout and palette among top scorers

    layouts = Counter(i.layout_type for i in best if i.layout_type)
    palettes = Counter(i.palette_mood for i in best if i.palette_mood)
    fonts = Counter(i.heading_font for i in best if i.heading_font)

    return {
        "brand_archetype": brand_archetype,
        "sample_size": len(insights),
        "top_scorers": limit,
        "recommended_layout": layouts.most_common(1)[0][0] if layouts else "",
        "recommended_palette": palettes.most_common(1)[0][0] if palettes else "",
        "recommended_heading_font": fonts.most_common(1)[0][0] if fonts else "",
        "avg_taste_score": sum(i.taste_composite for i in best) / len(best),
        "avg_delta": sum(i.delta for i in best) / len(best),
    }
