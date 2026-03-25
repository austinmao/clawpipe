"""Tests for DAG analysis and parallel execution wave computation.

Covers: compute_execution_waves, detect_shared_outputs, validate_dag.
"""

import pytest
import yaml

from clawpipe.dag import compute_execution_waves, detect_shared_outputs, validate_dag
from clawpipe.models import DispatchMode, StageConfig

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _stage(name: str, depends_on: list[str] | None = None, **kwargs) -> StageConfig:
    """Build a minimal StageConfig for testing."""
    return StageConfig(
        name=name,
        command=f"echo {name}",
        depends_on=depends_on or [],
        **kwargs,
    )


# ---------------------------------------------------------------------------
# compute_execution_waves
# ---------------------------------------------------------------------------


class TestComputeExecutionWaves:
    def test_compute_waves_linear_pipeline(self):
        """A->B->C produces 3 waves of 1 stage each."""
        stages = [
            _stage("A"),
            _stage("B", depends_on=["A"]),
            _stage("C", depends_on=["B"]),
        ]
        waves = compute_execution_waves(stages)

        assert len(waves) == 3
        assert waves[0].wave_index == 0
        assert waves[0].stage_names == ["A"]
        assert waves[1].wave_index == 1
        assert waves[1].stage_names == ["B"]
        assert waves[2].wave_index == 2
        assert waves[2].stage_names == ["C"]

        # Single-stage waves get sequential_fallback dispatch
        for wave in waves:
            assert wave.dispatch_mode == DispatchMode.SEQUENTIAL_FALLBACK

    def test_compute_waves_diamond(self):
        """A->B, A->C, B->D, C->D produces 3 waves: [A], [B,C], [D]."""
        stages = [
            _stage("A"),
            _stage("B", depends_on=["A"]),
            _stage("C", depends_on=["A"]),
            _stage("D", depends_on=["B", "C"]),
        ]
        waves = compute_execution_waves(stages)

        assert len(waves) == 3
        assert waves[0].stage_names == ["A"]
        assert sorted(waves[1].stage_names) == ["B", "C"]
        assert waves[2].stage_names == ["D"]

        # Wave 1 has 2 stages -> parallel dispatch
        assert waves[1].dispatch_mode == DispatchMode.PARALLEL

    def test_compute_waves_no_deps(self):
        """A, B, C with no deps -> 1 wave with all 3."""
        stages = [_stage("A"), _stage("B"), _stage("C")]
        waves = compute_execution_waves(stages)

        assert len(waves) == 1
        assert sorted(waves[0].stage_names) == ["A", "B", "C"]
        assert waves[0].dispatch_mode == DispatchMode.PARALLEL

    def test_compute_waves_complex_dag(self, fixtures_dir):
        """The with-dag.yaml fixture: fetch->[images,text]->html->deploy."""
        config_path = fixtures_dir / "pipelines" / "with-dag.yaml"
        raw = yaml.safe_load(config_path.read_text())
        stages = [StageConfig(**s) for s in raw["stages"]]

        waves = compute_execution_waves(stages)

        assert len(waves) == 4

        # Wave 0: fetch-data (no deps)
        assert waves[0].stage_names == ["fetch-data"]

        # Wave 1: process-images, process-text (both depend on fetch-data)
        assert sorted(waves[1].stage_names) == ["process-images", "process-text"]
        assert waves[1].dispatch_mode == DispatchMode.PARALLEL

        # Wave 2: generate-html (depends on both processors)
        assert waves[2].stage_names == ["generate-html"]

        # Wave 3: deploy (depends on generate-html)
        assert waves[3].stage_names == ["deploy"]

    def test_compute_waves_cycle_detection(self):
        """A->B->A raises ValueError with 'cycle' in message."""
        stages = [
            _stage("A", depends_on=["B"]),
            _stage("B", depends_on=["A"]),
        ]
        with pytest.raises(ValueError, match="cycle"):
            compute_execution_waves(stages)


# ---------------------------------------------------------------------------
# detect_shared_outputs
# ---------------------------------------------------------------------------


class TestDetectSharedOutputs:
    def test_detect_shared_outputs_no_conflict(self):
        """Different output paths in same wave -> empty conflict list."""
        stages = [
            _stage("A", output_contract="contracts/a.yaml"),
            _stage("B", output_contract="contracts/b.yaml"),
        ]
        conflicts = detect_shared_outputs(stages, paths={})

        assert conflicts == []

    def test_detect_shared_outputs_conflict(self):
        """Two parallel stages with same output_contract -> conflict found."""
        stages = [
            _stage("A", output_contract="contracts/shared.yaml"),
            _stage("B", output_contract="contracts/shared.yaml"),
        ]
        conflicts = detect_shared_outputs(stages, paths={})

        assert len(conflicts) == 1
        assert "shared.yaml" in conflicts[0]
        assert "A" in conflicts[0]
        assert "B" in conflicts[0]


# ---------------------------------------------------------------------------
# validate_dag
# ---------------------------------------------------------------------------


class TestValidateDag:
    def test_validate_dag_valid(self):
        """Valid DAG with no shared outputs passes validation."""
        stages = [
            _stage("A", output_contract="contracts/a.yaml"),
            _stage("B", depends_on=["A"], output_contract="contracts/b.yaml"),
        ]
        waves = validate_dag(stages, paths={})

        assert len(waves) == 2
        assert waves[0].stage_names == ["A"]
        assert waves[1].stage_names == ["B"]

    def test_validate_dag_shared_output_rejected(self):
        """Shared output in parallel wave raises ValueError with DAG_SHARED_OUTPUT."""
        stages = [
            _stage("A", output_contract="contracts/shared.yaml"),
            _stage("B", output_contract="contracts/shared.yaml"),
        ]
        with pytest.raises(ValueError, match="DAG_SHARED_OUTPUT"):
            validate_dag(stages, paths={})
