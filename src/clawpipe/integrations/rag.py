"""RAG (Retrieval-Augmented Generation) integration for ClawPipe.

Retrieves context chunks from Mem0 and local lesson files to enrich
stage execution with historical knowledge.

v0.5.0: validate_retrieval (stale-chunk filter), update_helpfulness (chunk tracking)
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from clawpipe.models import RAGChunk


def retrieve_from_mem0(
    query: str,
    pipeline_name: str,
    threshold: float = 0.5,
) -> list[RAGChunk]:
    """Retrieve context chunks from Mem0 for a given query.

    Calls search_lessons from the mem0 integration, converts results
    to RAGChunk objects with source="mem0", and filters by threshold.
    Returns empty list on failure (graceful degradation).
    """
    try:
        from clawpipe.integrations.mem0 import search_lessons

        results = search_lessons(pipeline_name, query)
        if results is None:
            return []

        chunks: list[RAGChunk] = []
        for result in results:
            score = result.get("score", 0.7)
            if score < threshold:
                continue
            content = result.get("memory", result.get("content", ""))
            metadata: dict[str, Any] = {
                k: v for k, v in result.items() if k not in ("memory", "content", "score")
            }
            chunks.append(
                RAGChunk(
                    source="mem0",
                    content=content,
                    relevance_score=score,
                    metadata=metadata,
                )
            )
        return chunks
    except Exception:
        return []


def retrieve_from_lessons(
    lessons_dir: Path,
    pipeline_type: str,
    threshold: float = 0.5,
    lesson_types: list[str] | None = None,
) -> list[RAGChunk]:
    """Retrieve context chunks from the local error-frequency.jsonl file.

    Reads entries matching the given pipeline_type, assigns relevance_score
    based on frequency count (higher count = higher relevance, capped at 1.0),
    and filters by threshold.
    """
    freq_file = Path(lessons_dir) / "error-frequency.jsonl"
    if not freq_file.exists():
        return []

    # Count occurrences per signature for this pipeline_type
    signature_counts: dict[str, int] = {}
    signature_entries: dict[str, dict[str, Any]] = {}
    try:
        with freq_file.open("r") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if record.get("pipeline_type") != pipeline_type:
                    continue
                # Filter by lesson_type if specified
                if lesson_types is not None:
                    record_type = record.get("lesson_type", "")
                    if record_type not in lesson_types:
                        continue
                sig = record.get("signature", "")
                signature_counts[sig] = signature_counts.get(sig, 0) + 1
                signature_entries[sig] = record
    except Exception:
        return []

    if not signature_counts:
        return []

    max_count = max(signature_counts.values())
    chunks: list[RAGChunk] = []
    for sig, count in signature_counts.items():
        # Normalize score: count / max_count, capped at 1.0
        score = min(count / max_count, 1.0) if max_count > 0 else 0.0
        if score < threshold:
            continue
        entry = signature_entries[sig]
        chunks.append(
            RAGChunk(
                source="lessons",
                content=f"Error pattern: {sig} (occurred {count} times)",
                relevance_score=score,
                metadata={
                    "signature": sig,
                    "pipeline_type": pipeline_type,
                    "count": count,
                    "last_ts": entry.get("ts", ""),
                    "ts": entry.get("ts", ""),
                },
            )
        )
    return chunks


def retrieve_context(
    stage_name: str,
    pipeline_name: str,
    sources: list[str],
    threshold: float = 0.5,
    lessons_dir: Path | None = None,
    max_age_days: int = 30,
) -> list[RAGChunk]:
    """Aggregate context chunks from requested sources.

    Supported sources: "mem0", "lessons".
    After aggregation, filters stale chunks older than *max_age_days*
    using metadata ``ts`` field (via ``validate_retrieval``).
    Returns top 5 chunks sorted by relevance_score descending.
    """
    all_chunks: list[RAGChunk] = []

    for source in sources:
        if source == "mem0":
            chunks = retrieve_from_mem0(
                query=stage_name,
                pipeline_name=pipeline_name,
                threshold=threshold,
            )
            all_chunks.extend(chunks)
        elif source == "lessons":
            if lessons_dir is not None:
                chunks = retrieve_from_lessons(
                    lessons_dir=lessons_dir,
                    pipeline_type=pipeline_name,
                    threshold=threshold,
                )
                all_chunks.extend(chunks)

    # Filter stale chunks by age
    all_chunks = validate_retrieval(all_chunks, max_age_days=max_age_days)

    # Sort by relevance_score descending, return top 5
    all_chunks.sort(key=lambda c: c.relevance_score, reverse=True)
    return all_chunks[:5]


# ---------------------------------------------------------------------------
# v0.5.0: Retrieval validation — filter stale chunks
# ---------------------------------------------------------------------------


def validate_retrieval(
    chunks: list[RAGChunk],
    max_age_days: int = 30,
) -> list[RAGChunk]:
    """Filter out stale chunks whose metadata.ts exceeds *max_age_days*.

    Staleness is determined by parsing the ``ts`` field from each chunk's
    metadata as an ISO 8601 datetime and comparing against UTC now.

    Chunks without a ``ts`` metadata field are kept (never filtered).

    Returns a new list containing only fresh (or undated) chunks.
    """
    now = datetime.now(tz=timezone.utc)
    fresh: list[RAGChunk] = []

    for chunk in chunks:
        ts_raw = chunk.metadata.get("ts")
        if ts_raw is None or ts_raw == "":
            # No timestamp — keep the chunk
            fresh.append(chunk)
            continue

        try:
            ts_dt = datetime.fromisoformat(str(ts_raw))
            # Ensure timezone-aware comparison
            if ts_dt.tzinfo is None:
                ts_dt = ts_dt.replace(tzinfo=timezone.utc)
            age_days = (now - ts_dt).days
            if age_days <= max_age_days:
                fresh.append(chunk)
        except (ValueError, TypeError):
            # Unparseable ts — keep the chunk (don't silently drop data)
            fresh.append(chunk)

    return fresh


# ---------------------------------------------------------------------------
# v0.5.0: Helpfulness tracking
# ---------------------------------------------------------------------------


def update_helpfulness(
    chunk_id: str,
    helpful: bool,
    store_path: Path,
) -> None:
    """Record a helpfulness signal for a retrieved chunk.

    Reads (or creates) ``helpfulness.jsonl`` at *store_path*, finds or
    creates an entry for *chunk_id*, increments ``usage_count`` always
    and ``helpful_count`` when *helpful* is True, then rewrites the file.
    """
    store_path = Path(store_path)
    store_path.mkdir(parents=True, exist_ok=True)
    helpfulness_file = store_path / "helpfulness.jsonl"

    entries: dict[str, dict[str, Any]] = {}
    if helpfulness_file.exists():
        with helpfulness_file.open("r") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                    cid = record.get("chunk_id", "")
                    if cid:
                        entries[cid] = record
                except json.JSONDecodeError:
                    continue

    entry = entries.get(chunk_id, {
        "chunk_id": chunk_id,
        "usage_count": 0,
        "helpful_count": 0,
    })
    entry["usage_count"] = entry.get("usage_count", 0) + 1
    if helpful:
        entry["helpful_count"] = entry.get("helpful_count", 0) + 1
    entry["last_used"] = datetime.now(tz=timezone.utc).isoformat()
    entries[chunk_id] = entry

    with helpfulness_file.open("w") as f:
        for record in entries.values():
            f.write(json.dumps(record) + "\n")
