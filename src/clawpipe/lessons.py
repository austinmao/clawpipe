"""ClawPipe lessons: failure extraction and priming from pipeline event logs.

v0.1.0: extract_lessons, prime_lessons, normalize_error_signature, _try_write_to_mem0
v0.2.0: evaluate_with_llm_judge, track_error_frequency, check_skill_evolution,
        invalidate_stale_cache, prime_lessons upgraded with Mem0 retrieval
v0.5.0: measure_priming_effectiveness, mine_event_log, transform_to_principle
"""

import json
import os
import re
import subprocess
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from clawpipe.models import LessonType, PrimingEffectiveness, SkillCandidate, SkillCandidateStatus, SkillCandidateType


# MemoryClient is imported from mem0 if available; tests patch this symbol.
try:
    from mem0 import MemoryClient  # type: ignore
except ImportError:
    MemoryClient = None  # type: ignore


def normalize_error_signature(error: str, max_length: int = 150) -> str:
    """Normalize error string for deduplication.

    Rules applied in order:
    1. hex: 0x[a-f0-9]+ -> ADDR
    2. stack traces: at .*:\\d+:\\d+ -> at LOCATION
    3. numbers: \\d+ -> N
    4. quoted strings: ["'][^"']*["'] -> STR
    5. truncate to max_length
    """
    # 1. Replace hex addresses first (before number replacement)
    s = re.sub(r'0x[a-fA-F0-9]+', 'ADDR', error)
    # 2. Replace stack trace locations (before number replacement)
    s = re.sub(r'at [^:]+:\d+:\d+', 'at LOCATION', s)
    # 3. Replace numbers
    s = re.sub(r'\d+', 'N', s)
    # 4. Replace quoted strings
    s = re.sub(r'["\'][^"\']*["\']', 'STR', s)
    # 5. Truncate
    return s[:max_length]


def extract_lessons(log_path: str | Path) -> list[dict]:
    """Extract failure lessons from a .jsonl event log.

    Reads each line as a JSON event. Extracts events with event="stage_failed".

    Returns list of lesson dicts with:
    - error_signature: normalized error string
    - failure_class: classification
    - stage: stage name
    - pipeline_name: pipeline name (from pipeline_type field)
    - pipeline_id: pipeline id
    - count: number of occurrences (1 per event)
    """
    log_path = Path(log_path)
    lessons = []

    if not log_path.exists():
        return lessons

    with log_path.open("r") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue

            if not isinstance(event, dict):
                continue

            if event.get("event") != "stage_failed":
                continue

            error = event.get("error", "")
            error_signature = normalize_error_signature(error)

            lesson = {
                "stage": event.get("stage", ""),
                "failure_class": event.get("failure_class", "content"),
                "error_signature": error_signature,
                "pipeline_id": event.get("pipeline_id", ""),
                "pipeline_name": event.get("pipeline_type", ""),
                "attempt": event.get("attempt", 1),
                "retried": event.get("retried", False),
                "ts": event.get("ts", ""),
                "count": 1,
            }
            lessons.append(lesson)

    return lessons


def prime_lessons(
    runs_dir: str | Path,
    pipeline_type: str,
    max_prior_runs: int = 5,
    mem0_namespace: Optional[str] = None,
) -> list[dict]:
    """Read last N pipeline runs, aggregate failure lessons.

    Scans subdirectories of runs_dir for pipeline.jsonl logs matching
    the given pipeline_type. Takes the last max_prior_runs runs
    (sorted by name for deterministic ordering).

    Sets CLAWPIPE_PRIOR_FAILURES env var to JSON array of top lessons.
    Returns the list of lessons.

    Args:
        runs_dir: directory containing run subdirectories
        pipeline_type: pipeline type to filter runs by
        max_prior_runs: maximum number of prior runs to read
        mem0_namespace: optional Mem0 namespace to write top lessons to

    Returns:
        list of lesson dicts
    """
    runs_dir = Path(runs_dir)
    all_lessons: list[dict] = []

    if runs_dir.exists():
        # Collect all run directories and sort them
        run_dirs = sorted(
            [d for d in runs_dir.iterdir() if d.is_dir()],
            key=lambda d: d.name,
        )

        # Take the last max_prior_runs
        selected_runs = run_dirs[-max_prior_runs:]

        for run_dir in selected_runs:
            log_file = run_dir / "logs" / "pipeline.jsonl"
            if not log_file.exists():
                continue

            lessons = extract_lessons(log_file)
            # Include lessons matching pipeline_type (or all if type not set)
            for lesson in lessons:
                lesson_pipeline_name = lesson.get("pipeline_name", "")
                if not lesson_pipeline_name or lesson_pipeline_name == pipeline_type:
                    all_lessons.append(lesson)

    # Optionally write top lessons to Mem0 (best-effort)
    if mem0_namespace is not None:
        _try_write_to_mem0(all_lessons[:5], mem0_namespace)

    # Set the env var
    env_value = json.dumps(all_lessons)
    os.environ["CLAWPIPE_PRIOR_FAILURES"] = env_value

    # v0.2.0: Also query Mem0 for prior failure context (best-effort)
    mem0_context = _try_read_mem0_context(pipeline_type)
    if mem0_context is not None:
        os.environ["CLAWPIPE_MEM0_CONTEXT"] = mem0_context
    else:
        os.environ["CLAWPIPE_MEM0_CONTEXT"] = "[]"

    return all_lessons


def _try_write_to_mem0(lessons: list[dict], namespace: str) -> None:
    """Attempt to write lessons to Mem0. Silently skips on any error.

    Uses the module-level MemoryClient symbol so unit tests can patch it
    via patch("clawpipe.lessons.MemoryClient", ...).
    """
    import sys
    try:
        # Access the module-level MemoryClient (patchable by tests)
        current_module = sys.modules[__name__]
        mem0_cls = getattr(current_module, "MemoryClient", None)
        if mem0_cls is None:
            return
        client = mem0_cls()
        for lesson in lessons:
            text = (
                f"Pipeline failure: {lesson.get('error_signature', '')} "
                f"in stage {lesson.get('stage', '')} "
                f"(class: {lesson.get('failure_class', '')})"
            )
            client.add(text, user_id=namespace)
    except (ImportError, Exception):
        pass


# ---------------------------------------------------------------------------
# v0.2.0: LLM-as-judge evaluation
# ---------------------------------------------------------------------------

# Keywords that indicate lower quality in stage output
_NEGATIVE_KEYWORDS = frozenset({
    "error", "warning", "fail", "failed", "exception", "timeout",
    "refused", "denied", "invalid", "missing", "broken", "crash",
})

# Keywords that indicate higher quality in stage output
_POSITIVE_KEYWORDS = frozenset({
    "success", "complete", "completed", "valid", "passed", "verified",
    "approved", "resolved", "ready", "done", "generated", "built",
})


def _heuristic_scores(stage_output: str) -> dict[str, float]:
    """Compute heuristic quality scores when no LLM judge is available.

    Scoring approach:
    - Base score starts at 0.5
    - Length: short outputs (<50 chars) get penalty, long (>500) get bonus
    - Keyword analysis: negative keywords lower score, positive raise it
    - Each dimension gets independent adjustments
    """
    words = stage_output.lower().split()
    word_count = len(words)
    char_count = len(stage_output)

    # Length factor: 0.0 to 0.3 bonus
    if char_count < 20:
        length_bonus = -0.3
    elif char_count < 50:
        length_bonus = -0.15
    elif char_count < 200:
        length_bonus = 0.0
    elif char_count < 500:
        length_bonus = 0.1
    else:
        length_bonus = 0.2

    # Keyword analysis
    word_set = set(words)
    negative_count = len(word_set & _NEGATIVE_KEYWORDS)
    positive_count = len(word_set & _POSITIVE_KEYWORDS)
    keyword_adjustment = (positive_count * 0.05) - (negative_count * 0.1)

    base = 0.5

    def _clamp(v: float) -> float:
        return max(0.0, min(1.0, v))

    # Each dimension uses base + length + keywords with slight variation
    accuracy = _clamp(base + length_bonus + keyword_adjustment)
    completeness = _clamp(base + length_bonus * 1.2 + keyword_adjustment * 0.8)
    relevance = _clamp(base + length_bonus * 0.8 + keyword_adjustment)
    coherence = _clamp(base + length_bonus * 0.9 + keyword_adjustment * 0.7)
    helpfulness = _clamp(base + length_bonus + keyword_adjustment * 1.1)

    return {
        "accuracy": round(accuracy, 4),
        "completeness": round(completeness, 4),
        "relevance": round(relevance, 4),
        "coherence": round(coherence, 4),
        "helpfulness": round(helpfulness, 4),
    }


def evaluate_with_llm_judge(
    stage_output: str,
    stage_name: str,
    pipeline_type: str,
) -> dict[str, float]:
    """Perform LLM-as-judge quality assessment on a stage output.

    Returns a dict with 5 dimension scores, each 0.0-1.0:
        accuracy, completeness, relevance, coherence, helpfulness

    Implementation:
    1. If CLAWPIPE_LLM_JUDGE env var is set, execute it as a command
       with stage_output on stdin and parse the JSON output.
    2. Otherwise, fall back to heuristic scoring.
    """
    judge_cmd = os.environ.get("CLAWPIPE_LLM_JUDGE")

    if judge_cmd:
        try:
            result = subprocess.run(
                judge_cmd,
                shell=True,
                input=stage_output,
                capture_output=True,
                text=True,
                timeout=30,
            )
            if result.returncode == 0 and result.stdout.strip():
                scores = json.loads(result.stdout.strip())
                # Validate required keys and ranges
                required_keys = {"accuracy", "completeness", "relevance", "coherence", "helpfulness"}
                if required_keys <= set(scores.keys()):
                    validated = {}
                    for key in required_keys:
                        val = float(scores[key])
                        validated[key] = max(0.0, min(1.0, val))
                    return validated
        except (subprocess.TimeoutExpired, json.JSONDecodeError, ValueError, OSError):
            pass
        # Fall through to heuristic on any failure

    return _heuristic_scores(stage_output)


# ---------------------------------------------------------------------------
# v0.2.0: Error frequency tracking
# ---------------------------------------------------------------------------


def classify_lesson_type(error_content: str) -> LessonType:
    """Classify an error string into a LessonType category.

    Classification rules (first match wins):
    - Contains "timeout" or "connection": PERFORMANCE
    - Contains "permission" or "denied": CONSTRAINT
    - Contains "not found" or "missing": DEPENDENCY
    - Contains "schema" or "validation": CONFIGURATION
    - Contains "error" or "exception": ERROR
    - Default: PATTERN
    """
    lower = error_content.lower()
    if "timeout" in lower or "connection" in lower:
        return LessonType.PERFORMANCE
    if "permission" in lower or "denied" in lower:
        return LessonType.CONSTRAINT
    if "not found" in lower or "missing" in lower:
        return LessonType.DEPENDENCY
    if "schema" in lower or "validation" in lower:
        return LessonType.CONFIGURATION
    if "error" in lower or "exception" in lower:
        return LessonType.ERROR
    return LessonType.PATTERN


def track_error_frequency(
    lessons_dir: Path,
    pipeline_type: str,
    error_signature: str,
) -> int:
    """Track error frequency by appending to error-frequency.jsonl.

    Appends a new entry with auto-classified lesson_type:
        {"signature": sig, "pipeline_type": type, "ts": isoformat, "lesson_type": type}
    Returns the total count of this signature for this pipeline_type.
    """
    lessons_dir = Path(lessons_dir)
    freq_file = lessons_dir / "error-frequency.jsonl"
    lessons_dir.mkdir(parents=True, exist_ok=True)

    # Auto-classify lesson type from error signature
    lesson_type = classify_lesson_type(error_signature)

    # Append new entry
    entry = {
        "signature": error_signature,
        "pipeline_type": pipeline_type,
        "ts": datetime.now(tz=timezone.utc).isoformat(),
        "lesson_type": lesson_type.value,
    }
    with freq_file.open("a") as f:
        f.write(json.dumps(entry) + "\n")

    # Count occurrences of this signature for this pipeline_type
    count = 0
    with freq_file.open("r") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if (
                record.get("signature") == error_signature
                and record.get("pipeline_type") == pipeline_type
            ):
                count += 1

    return count


# ---------------------------------------------------------------------------
# v0.2.0: Skill evolution check
# ---------------------------------------------------------------------------


def _signature_to_slug(signature: str) -> str:
    """Convert an error signature to a filesystem-safe slug."""
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", signature.lower())
    slug = slug.strip("-")
    return slug[:80] if slug else "unknown"


def _generate_skill_template(error_signature: str, pipeline_type: str, count: int) -> str:
    """Generate a draft SKILL.md template for a recurring error pattern."""
    slug = _signature_to_slug(error_signature)
    return f"""---
name: auto-fix-{slug}
description: "Auto-generated fix for recurring error: {error_signature[:80]}"
version: "0.1.0"
permissions:
  filesystem: read
  network: false
triggers:
  - command: /auto-fix-{slug}
metadata:
  openclaw:
    source: clawpipe-learning-engine
    pipeline_type: {pipeline_type}
    occurrence_count: {count}
---

# Auto-Fix: {error_signature[:80]}

## Context

This skill was auto-generated by the ClawPipe learning engine after detecting
the following error pattern **{count} times** in `{pipeline_type}` pipelines:

```
{error_signature}
```

## Remediation Steps

1. Investigate the root cause of this error pattern
2. Apply the appropriate fix based on the failure class
3. Verify the fix resolves the error

## Status

**DRAFT** — This candidate requires human review before activation.
"""


def check_skill_evolution(
    lessons_dir: Path,
    pipeline_type: str,
    error_signature: str,
    threshold: int = 5,
) -> Optional[SkillCandidate]:
    """Check if an error has occurred enough times to warrant a skill candidate.

    Calls track_error_frequency. If count >= threshold, generates a SkillCandidate
    draft and writes a candidate SKILL.md file.

    Returns SkillCandidate if threshold met, None otherwise.
    """
    lessons_dir = Path(lessons_dir)
    count = track_error_frequency(lessons_dir, pipeline_type, error_signature)

    if count < threshold:
        return None

    slug = _signature_to_slug(error_signature)
    candidate_dir = lessons_dir / "skill-candidates" / pipeline_type
    candidate_dir.mkdir(parents=True, exist_ok=True)
    candidate_path = candidate_dir / f"{slug}.md"

    # Write the skill template
    template = _generate_skill_template(error_signature, pipeline_type, count)
    candidate_path.write_text(template)

    return SkillCandidate(
        error_signature=error_signature,
        occurrence_count=count,
        pipeline_type=pipeline_type,
        candidate_type=SkillCandidateType.SKILL,
        candidate_path=str(candidate_path),
        status=SkillCandidateStatus.DRAFT,
        generated_at=datetime.now(tz=timezone.utc).isoformat(),
    )


# ---------------------------------------------------------------------------
# v0.2.0: MAML cache invalidation
# ---------------------------------------------------------------------------


def invalidate_stale_cache(
    lessons_dir: Path,
    generation_id: int,
) -> int:
    """Remove stale entries from error-frequency.jsonl.

    MAML pattern: removes entries that have generation_id < current.
    For v0.2.0 simplified: removes all entries that have a generation_id
    field with value less than the provided generation_id. Entries without
    a generation_id field are also considered stale and removed.

    Returns count of removed entries.
    """
    lessons_dir = Path(lessons_dir)
    freq_file = lessons_dir / "error-frequency.jsonl"

    if not freq_file.exists():
        return 0

    kept: list[str] = []
    removed_count = 0

    with freq_file.open("r") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                removed_count += 1
                continue

            entry_gen = record.get("generation_id")
            if entry_gen is not None and entry_gen >= generation_id:
                kept.append(json.dumps(record))
            else:
                removed_count += 1

    # Rewrite the file with only kept entries
    with freq_file.open("w") as f:
        for entry_line in kept:
            f.write(entry_line + "\n")

    return removed_count


# ---------------------------------------------------------------------------
# v0.2.0: Mem0 retrieval helper for prime_lessons
# ---------------------------------------------------------------------------


def _try_read_mem0_context(pipeline_type: str) -> Optional[str]:
    """Attempt to query Mem0 for prior failure context via the integrations module.

    Returns a JSON string of results, or None on failure/unavailability.
    """
    try:
        from clawpipe.integrations.mem0 import search_lessons

        results = search_lessons(
            pipeline_name=pipeline_type,
            query=f"pipeline failures for {pipeline_type}",
        )
        if results:
            return json.dumps(results)
    except (ImportError, Exception):
        pass
    return None


# ---------------------------------------------------------------------------
# v0.5.0: Priming effectiveness measurement
# ---------------------------------------------------------------------------


def measure_priming_effectiveness(
    runs_dir: Path,
    pipeline_type: str,
) -> PrimingEffectiveness:
    """Measure whether failure-priming improves pipeline outcomes.

    Scans run directories under *runs_dir* for ``state.yaml`` files whose
    ``pipeline_name`` matches *pipeline_type*.  Each run is classified as
    *primed* if its ``args`` dict contains ``CLAWPIPE_PRIOR_FAILURES`` or
    if the env var was set at run time (recorded in state).

    Returns a :class:`PrimingEffectiveness` model comparing failure rates
    of primed vs. unprimed runs.
    """
    import yaml

    runs_dir = Path(runs_dir)
    primed_total = 0
    primed_failed = 0
    unprimed_total = 0
    unprimed_failed = 0

    if not runs_dir.exists():
        return PrimingEffectiveness(pipeline_type=pipeline_type)

    for run_dir in sorted(runs_dir.iterdir()):
        if not run_dir.is_dir():
            continue
        state_file = run_dir / "state.yaml"
        if not state_file.exists():
            continue

        try:
            state = yaml.safe_load(state_file.read_text())
        except Exception:
            continue

        if not isinstance(state, dict):
            continue

        if state.get("pipeline_name") != pipeline_type:
            continue

        # Determine if this run was primed
        args = state.get("args", {})
        is_primed = bool(args.get("CLAWPIPE_PRIOR_FAILURES"))
        is_failed = state.get("status") == "failed"

        if is_primed:
            primed_total += 1
            if is_failed:
                primed_failed += 1
        else:
            unprimed_total += 1
            if is_failed:
                unprimed_failed += 1

    primed_rate = (primed_failed / primed_total) if primed_total > 0 else 0.0
    unprimed_rate = (unprimed_failed / unprimed_total) if unprimed_total > 0 else 0.0
    improvement = (unprimed_rate - primed_rate) * 100.0 if (primed_total + unprimed_total) > 0 else 0.0

    return PrimingEffectiveness(
        pipeline_type=pipeline_type,
        primed_failure_rate=round(primed_rate, 4),
        unprimed_failure_rate=round(unprimed_rate, 4),
        improvement_pct=round(improvement, 2),
        primed_runs=primed_total,
        unprimed_runs=unprimed_total,
    )


# ---------------------------------------------------------------------------
# v0.5.0: Event log mining
# ---------------------------------------------------------------------------


def mine_event_log(log_path: Path) -> list[dict]:
    """Mine a JSONL event log for recurring error patterns.

    Groups ``stage_failed`` events by their normalized error signature.
    Returns entries whose count >= 3 as candidate patterns, sorted by
    descending count.
    """
    log_path = Path(log_path)
    if not log_path.exists():
        return []

    sig_counter: Counter[str] = Counter()
    sig_details: dict[str, dict] = {}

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

            error = event.get("error", "")
            sig = normalize_error_signature(error)
            sig_counter[sig] += 1
            sig_details[sig] = {
                "error_signature": sig,
                "stage": event.get("stage", ""),
                "pipeline_type": event.get("pipeline_type", ""),
                "failure_class": event.get("failure_class", ""),
            }

    results = []
    for sig, count in sig_counter.most_common():
        if count < 3:
            break
        entry = dict(sig_details[sig])
        entry["count"] = count
        results.append(entry)

    return results


# ---------------------------------------------------------------------------
# v0.5.0: Pattern-to-principle transformation
# ---------------------------------------------------------------------------


def transform_to_principle(pattern: dict) -> dict:
    """Convert a recurring error pattern into an actionable principle.

    Args:
        pattern: Dict with at least ``error_signature``, ``count``, and
            optionally ``stage``, ``pipeline_type``, ``failure_class``.

    Returns:
        Dict with ``principle`` (str), ``confidence`` (float 0-1), and
        ``source_count`` (int).
    """
    sig = pattern.get("error_signature", "unknown")
    stage = pattern.get("stage", "unknown")
    failure_class = pattern.get("failure_class", "")
    count = pattern.get("count", 0)

    # Build suggested action based on failure class
    action_map = {
        "external": "add a retry with exponential backoff",
        "rate_limit": "implement rate-limit throttling or request batching",
        "validation": "add pre-stage input validation or schema enforcement",
        "data": "verify data availability and format before processing",
        "permissions": "check file/API permissions during pre-flight",
        "content": "add content quality checks before proceeding",
        "engineering": "review the implementation for logical errors",
    }
    suggested_action = action_map.get(failure_class, "investigate and add a defensive check")

    principle = (
        f"When '{sig}' occurs in {stage} stages, "
        f"consider: {suggested_action}"
    )

    # Confidence scales with occurrence count (5->0.5, 10->0.75, 20+->0.9)
    if count >= 20:
        confidence = 0.9
    elif count >= 10:
        confidence = 0.75
    elif count >= 5:
        confidence = 0.5
    else:
        confidence = 0.3

    return {
        "principle": principle,
        "confidence": confidence,
        "source_count": count,
    }
