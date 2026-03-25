"""DAG analysis and parallel execution wave computation for ClawPipe.

Implements modified Kahn's algorithm to partition pipeline stages into
execution waves — groups of stages that can run in parallel because all
their dependencies have been satisfied in earlier waves.
"""

from __future__ import annotations

from clawpipe.models import DispatchMode, ExecutionWave, StageConfig


def compute_execution_waves(stages: list[StageConfig]) -> list[ExecutionWave]:
    """Partition stages into parallel execution waves via modified Kahn's algorithm.

    Wave 0 contains stages with no dependencies.  Wave N contains stages
    whose *all* dependencies appear in waves 0..N-1.

    Returns:
        Ordered list of ``ExecutionWave`` objects.

    Raises:
        ValueError: If a dependency cycle is detected (message contains "cycle").
    """
    # in_degree: how many unresolved deps each stage has
    in_degree: dict[str, int] = {s.name: len(s.depends_on) for s in stages}

    # adjacency: dep -> list of stages that depend on it
    adj: dict[str, list[str]] = {s.name: [] for s in stages}
    for s in stages:
        for dep in s.depends_on:
            if dep in adj:
                adj[dep].append(s.name)

    # Seed: stages with zero in-degree
    queue: list[str] = sorted(
        [name for name, deg in in_degree.items() if deg == 0]
    )

    waves: list[ExecutionWave] = []
    processed_count = 0

    while queue:
        dispatch_mode = (
            DispatchMode.PARALLEL if len(queue) > 1 else DispatchMode.SEQUENTIAL_FALLBACK
        )
        wave = ExecutionWave(
            wave_index=len(waves),
            stage_names=list(queue),
            dispatch_mode=dispatch_mode,
        )
        waves.append(wave)
        processed_count += len(queue)

        next_queue: list[str] = []
        for stage_name in queue:
            for dependent in adj[stage_name]:
                in_degree[dependent] -= 1
                if in_degree[dependent] == 0:
                    next_queue.append(dependent)

        queue = sorted(next_queue)

    if processed_count != len(stages):
        raise ValueError("Dependency cycle detected")

    return waves


def detect_shared_outputs(
    stages: list[StageConfig], paths: dict[str, str]
) -> list[str]:
    """Check for output_contract collisions among stages in the same wave.

    Two stages that share the same ``output_contract`` path within a
    parallel wave represent a write conflict.

    Returns:
        List of conflict description strings (empty if no conflicts).
    """
    waves = compute_execution_waves(stages)
    stage_map: dict[str, StageConfig] = {s.name: s for s in stages}
    conflicts: list[str] = []

    for wave in waves:
        if len(wave.stage_names) < 2:
            continue

        # Map output_contract -> list of stage names that share it
        output_map: dict[str, list[str]] = {}
        for stage_name in wave.stage_names:
            stage = stage_map[stage_name]
            if stage.output_contract:
                output_map.setdefault(stage.output_contract, []).append(stage_name)

        for output_path, writers in output_map.items():
            if len(writers) > 1:
                conflicts.append(
                    f"Wave {wave.wave_index}: stages {writers} share "
                    f"output_contract '{output_path}'"
                )

    return conflicts


def validate_dag(
    stages: list[StageConfig], paths: dict[str, str]
) -> list[ExecutionWave]:
    """Compute execution waves and reject DAGs with shared-output conflicts.

    Returns:
        List of ``ExecutionWave`` objects if the DAG is valid.

    Raises:
        ValueError: If a cycle is detected (from ``compute_execution_waves``).
        ValueError: If shared outputs are found in parallel waves
                    (message prefixed with ``DAG_SHARED_OUTPUT:``).
    """
    waves = compute_execution_waves(stages)
    conflicts = detect_shared_outputs(stages, paths)

    if conflicts:
        detail = "; ".join(conflicts)
        raise ValueError(f"DAG_SHARED_OUTPUT: {detail}")

    return waves
