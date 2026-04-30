"""Integration tests: beautify pipeline wave-batched dispatch loop.

Tests the PipelineRunner's dispatch loop behavior for beautify-v2.0-style
pipelines with SKILL stages, agent resolution, thoroughness gating, and
condition evaluation. Uses mock execute_stage to avoid real gateway calls.

Wave batches match beautify-v2.0.yaml:
  Wave 0: web-fetch (command)
  Wave 1: brand-extract || image-extract (parallel skills)
  Wave 2: assess || image-classify (parallel skills, conditional strategy)
  Wave 3: image-strategy || image-generate (skills)
  Wave 4: conditional agents (gated by assess dimensions)
  Wave 5: creative-brief (skill)
  Wave 6: generate + variants (tournament at HIGH+)
  Wave 7: taste-gate + iterative improvement
  Wave 8: impeccable passes (sequential skill chain)
  Wave 9: final-taste-gate + approval
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

from clawpipe.runner import PipelineRunner
from clawpipe.stage import StageResult
from clawpipe.state import load_state


def _write_beautify_subset(
    tmp_path: Path,
    *,
    waves: str = "0-2",
    thoroughness: str = "medium",
) -> Path:
    """Build a beautify pipeline subset covering the requested waves.

    Waves:
      "0-2": fetch + extract + assess (5 stages)
      "0-5": through creative-brief (14 stages)
      "0-7": through iterative improvement (25 stages)
      "8":   impeccable passes only (20 stages, depends on prior output)
    """
    stages = []

    # Wave 0: fetch
    stages.append({
        "name": "web-fetch",
        "type": "command",
        "command": "echo '<html><body>test</body></html>'",
        "output_contract": "${artifacts}/raw.html",
        "timeout": 10,
    })

    if waves in ("0-2", "0-5", "0-7"):
        # Wave 1: parallel extract
        stages.extend([
            {
                "name": "brand-extract",
                "type": "skill",
                "skill": "brand-extract",
                "agent": "brand-designer",
                "depends_on": ["web-fetch"],
                "output_contract": "${artifacts}/brand-extract.json",
            },
            {
                "name": "image-extract",
                "type": "skill",
                "skill": "image-extract",
                "agent": "creative-director",
                "depends_on": ["web-fetch"],
                "output_contract": "${artifacts}/image-extract.json",
            },
        ])
        # Wave 2: parallel assess + classify
        stages.extend([
            {
                "name": "image-classify",
                "type": "skill",
                "skill": "image-classify",
                "agent": "creative-director",
                "depends_on": ["image-extract"],
                "output_contract": "${artifacts}/image-classify.json",
            },
            {
                "name": "assess",
                "type": "skill",
                "skill": "creative-director-pipeline",
                "agent": "creative-director",
                "depends_on": ["brand-extract", "web-fetch"],
                "output_contract": "${artifacts}/assess.json",
            },
        ])

    if waves in ("0-5", "0-7"):
        # Wave 3: image pipeline + conditional strategy
        stages.extend([
            {
                "name": "image-strategy",
                "type": "skill",
                "skill": "image-strategy",
                "agent": "creative-director",
                "depends_on": ["image-classify", "brand-extract"],
                "output_contract": "${artifacts}/image-strategy.json",
            },
            {
                "name": "image-generate",
                "type": "skill",
                "skill": "image-generate",
                "agent": "creative-director",
                "depends_on": ["image-strategy", "brand-extract"],
                "output_contract": "${artifacts}/generated-images.yaml",
            },
            {
                "name": "strategy",
                "type": "agent_dispatch",
                "agent": "website/strategist",
                "depends_on": ["assess"],
                "condition": "$assess.output.avg_score < 0.7",
            },
        ])
        # Wave 4: conditional agents
        stages.extend([
            {
                "name": "wireframes",
                "type": "agent_dispatch",
                "agent": "website/ux-designer",
                "depends_on": ["strategy", "assess"],
                "condition": "$assess.output.dimensions.layout_quality < 0.5",
                "thoroughness_min": "medium",
            },
            {
                "name": "copywrite",
                "type": "agent_dispatch",
                "agent": "content/copywriter",
                "depends_on": ["strategy", "assess"],
                "condition": "$assess.output.dimensions.content_quality < 0.5",
                "thoroughness_min": "medium",
            },
        ])
        # Wave 5: creative-brief
        stages.append({
            "name": "creative-brief",
            "type": "skill",
            "skill": "creative-director-pipeline",
            "agent": "creative-director",
            "depends_on": [
                "assess", "brand-extract", "image-strategy",
                "strategy", "wireframes", "copywrite",
            ],
            "output_contract": "${artifacts}/creative-brief.json",
        })

    if waves == "0-7":
        # Wave 6: generate
        stages.append({
            "name": "generate",
            "type": "skill",
            "skill": "demo-generate-v3",
            "agent": "frontend-engineer",
            "depends_on": ["creative-brief", "image-generate"],
            "output_contract": "${artifacts}/generate.json",
            "timeout": 120,
        })
        # Wave 7: taste-gate
        stages.append({
            "name": "taste-gate-1",
            "type": "skill",
            "skill": "taste-gate",
            "agent": "creative-director",
            "depends_on": ["generate"],
            "output_contract": "${artifacts}/taste-gate-1.json",
        })

    config = {
        "pipeline": {"name": f"beautify-wave-{waves}", "version": "2.0.0-test"},
        "defaults": {"timeout": 10, "max_retries": 0, "backoff": "none"},
        "stages": stages,
        "paths": {
            "base": str(tmp_path / "runs" / "${pipeline_id}"),
            "artifacts": "${base}/artifacts",
            "logs": "${base}/logs",
        },
    }
    if thoroughness != "auto":
        config["thoroughness"] = {"default": thoroughness}

    config_path = tmp_path / "pipeline.yaml"
    config_path.write_text(yaml.dump(config))
    return config_path


def _fake_skill_result(name: str, output: dict | None = None) -> StageResult:
    """Create a successful StageResult for a skill stage."""
    stdout = json.dumps(output) if output else '{"status": "ok"}'
    return StageResult(name=name, exit_code=0, stdout=stdout, stderr="", duration_s=1.0)


def _drive_loop(runner, pipeline_id, *, auto_approve=True, max_loops=60):
    """Drive the dispatch/resume loop to terminal state.

    Returns (final_envelope, dispatched_stages, skipped_stages).
    """
    envelope = runner.run(pipeline_id=pipeline_id, args={})
    dispatched = []
    loops = 0
    consecutive_ok = 0

    while loops < max_loops:
        loops += 1
        status = envelope.status if isinstance(envelope.status, str) else envelope.status.value

        if status == "ok":
            consecutive_ok += 1
            if consecutive_ok >= 2:
                break
            envelope = runner.resume(pipeline_id=pipeline_id, stage_result="completed")
            continue
        elif status in ("cancelled", "failed"):
            break

        consecutive_ok = 0

        if status == "needs_dispatch":
            if envelope.dispatches:
                for d in envelope.dispatches:
                    if d["stage"] not in dispatched:
                        dispatched.append(d["stage"])
            elif getattr(envelope, "stage", None) and envelope.stage not in dispatched:
                dispatched.append(envelope.stage)
            envelope = runner.resume(pipeline_id=pipeline_id, stage_result="completed")
        elif status == "needs_approval":
            if auto_approve:
                envelope = runner.resume(pipeline_id=pipeline_id, approved=True)
            else:
                break
        else:
            envelope = runner.resume(pipeline_id=pipeline_id, stage_result="completed")

    # Read final state for skipped stages
    run_dir = runner._run_dir(
        runner._load_config(pipeline_id), pipeline_id
    ) if hasattr(runner, "_load_config") else None
    return envelope, dispatched


class TestWave0To2Fetch:
    """Wave 0-2: web-fetch → brand-extract || image-extract → assess || image-classify."""

    def test_wave_0_2_all_complete(self, tmp_path):
        config_path = _write_beautify_subset(tmp_path, waves="0-2")
        runner = PipelineRunner(str(config_path))

        fake = _fake_skill_result("dummy", {"avg_score": 0.65, "tier": "medium"})

        with patch("clawpipe.runner.execute_stage", return_value=fake):
            envelope = runner.run(pipeline_id="w02-001", args={})

        assert envelope.status in ("ok", "completed") or envelope.status.value == "ok"

    def test_wave_1_parallel_skill_stages_use_correct_agents(self, tmp_path):
        config_path = _write_beautify_subset(tmp_path, waves="0-2")
        runner = PipelineRunner(str(config_path))

        fake = _fake_skill_result("dummy", {"avg_score": 0.65})
        commands_seen = []

        def capture_execute(name, command, **kwargs):
            commands_seen.append((name, command))
            return fake

        with patch("clawpipe.runner.execute_stage", side_effect=capture_execute):
            runner.run(pipeline_id="w02-agents", args={})

        # brand-extract should use brand-designer
        brand_cmd = next((c for n, c in commands_seen if "brand-extract" in c), None)
        assert brand_cmd is not None
        assert "--agent brand-designer" in brand_cmd

        # image-extract should use creative-director
        image_cmd = next((c for n, c in commands_seen if "image-extract" in c), None)
        assert image_cmd is not None
        assert "--agent creative-director" in image_cmd

    def test_assess_output_captured_for_conditions(self, tmp_path):
        """Assess stage output is stored so downstream conditions can read it."""
        config_path = _write_beautify_subset(tmp_path, waves="0-2")
        runner = PipelineRunner(str(config_path))

        assess_output = {
            "avg_score": 0.45,
            "dimensions": {"layout_quality": 0.3, "brand_coherence": 0.4},
            "tier": "medium",
        }

        def route_execute(name, command, **kwargs):
            if "assess" in name:
                # Write artifact file
                env = kwargs.get("env", {})
                artifacts_dir = env.get("CLAWPIPE_ARTIFACTS", "")
                if artifacts_dir:
                    Path(artifacts_dir).mkdir(parents=True, exist_ok=True)
                    (Path(artifacts_dir) / "assess.json").write_text(
                        json.dumps(assess_output)
                    )
            return _fake_skill_result(name, assess_output)

        with patch("clawpipe.runner.execute_stage", side_effect=route_execute):
            envelope = runner.run(pipeline_id="w02-assess", args={})

        assert envelope.status in ("ok",) or envelope.status.value == "ok"


class TestWave0To5WithConditions:
    """Waves 0-5: through creative-brief, with conditional agent dispatch."""

    def test_conditional_agents_fire_on_low_scores(self, tmp_path):
        """When assess scores are low, conditional agents should dispatch."""
        config_path = _write_beautify_subset(tmp_path, waves="0-5")
        runner = PipelineRunner(str(config_path))

        assess_output = {
            "avg_score": 0.45,
            "dimensions": {
                "layout_quality": 0.3,
                "content_quality": 0.35,
            },
        }

        def route_execute(name, command, **kwargs):
            env = kwargs.get("env", {})
            artifacts_dir = env.get("CLAWPIPE_ARTIFACTS", "")
            if artifacts_dir:
                Path(artifacts_dir).mkdir(parents=True, exist_ok=True)
                if "assess" in name:
                    (Path(artifacts_dir) / "assess.json").write_text(
                        json.dumps(assess_output)
                    )
            return _fake_skill_result(name, assess_output)

        with patch("clawpipe.runner.execute_stage", side_effect=route_execute):
            envelope, dispatched = _drive_loop(runner, "w05-low")

        # strategy should dispatch (avg_score 0.45 < 0.7)
        assert "strategy" in dispatched

    def test_conditional_agents_skipped_on_high_scores(self, tmp_path):
        """When assess scores are high, conditional agents don't fire."""
        config_path = _write_beautify_subset(tmp_path, waves="0-5")
        runner = PipelineRunner(str(config_path))

        good_output = {
            "avg_score": 0.85,
            "dimensions": {
                "layout_quality": 0.9,
                "content_quality": 0.88,
            },
        }

        def route_execute(name, command, **kwargs):
            env = kwargs.get("env", {})
            artifacts_dir = env.get("CLAWPIPE_ARTIFACTS", "")
            if artifacts_dir:
                Path(artifacts_dir).mkdir(parents=True, exist_ok=True)
                if "assess" in name:
                    (Path(artifacts_dir) / "assess.json").write_text(
                        json.dumps(good_output)
                    )
            return _fake_skill_result(name, good_output)

        with patch("clawpipe.runner.execute_stage", side_effect=route_execute):
            envelope, dispatched = _drive_loop(runner, "w05-high")

        # strategy should NOT dispatch (avg_score 0.85 >= 0.7)
        assert "strategy" not in dispatched


class TestWave6To7Generate:
    """Waves 6-7: generate + taste-gate + iterative improvement."""

    def test_generate_uses_frontend_engineer(self, tmp_path):
        config_path = _write_beautify_subset(tmp_path, waves="0-7")
        runner = PipelineRunner(str(config_path))

        commands_seen = []

        def capture_execute(name, command, **kwargs):
            commands_seen.append((name, command))
            env = kwargs.get("env", {})
            artifacts_dir = env.get("CLAWPIPE_ARTIFACTS", "")
            if artifacts_dir:
                Path(artifacts_dir).mkdir(parents=True, exist_ok=True)
                if "assess" in name:
                    (Path(artifacts_dir) / "assess.json").write_text(
                        json.dumps({"avg_score": 0.85, "dimensions": {"layout_quality": 0.9, "content_quality": 0.9}})
                    )
            return _fake_skill_result(name, {"avg_score": 0.85, "composite_score": 0.8})

        with patch("clawpipe.runner.execute_stage", side_effect=capture_execute):
            _drive_loop(runner, "w07-gen")

        gen_cmds = [c for n, c in commands_seen if "demo-generate-v3" in c]
        assert len(gen_cmds) >= 1
        for cmd in gen_cmds:
            assert "--agent frontend-engineer" in cmd


class TestImpeccablePasses:
    """Wave 8: impeccable pass sequential chain with thoroughness gating."""

    def _write_impeccable_pipeline(self, tmp_path, thoroughness="medium"):
        """Write a pipeline with just the first 5 impeccable passes."""
        stages = [
            {"name": "setup", "type": "command", "command": "echo setup"},
            {
                "name": "imp-critique",
                "type": "skill", "skill": "critique",
                "agent": "creative-director",
                "depends_on": ["setup"],
            },
            {
                "name": "imp-typeset",
                "type": "skill", "skill": "typeset",
                "agent": "creative-director",
                "depends_on": ["imp-critique"],
                "thoroughness_min": "medium",
            },
            {
                "name": "imp-colorize",
                "type": "skill", "skill": "colorize",
                "agent": "creative-director",
                "depends_on": ["imp-typeset"],
                "thoroughness_min": "high",
            },
            {
                "name": "imp-polish",
                "type": "skill", "skill": "polish",
                "agent": "creative-director",
                "depends_on": ["imp-colorize"],
                "thoroughness_min": "medium",
            },
            {
                "name": "imp-delight",
                "type": "skill", "skill": "delight",
                "agent": "creative-director",
                "depends_on": ["imp-polish"],
                "thoroughness_min": "max",
            },
        ]

        config = {
            "pipeline": {"name": "impeccable-test", "version": "1.0"},
            "defaults": {"timeout": 10, "max_retries": 0, "backoff": "none"},
            "stages": stages,
            "paths": {
                "base": str(tmp_path / "runs" / "${pipeline_id}"),
                "artifacts": "${base}/artifacts",
                "logs": "${base}/logs",
            },
        }
        if thoroughness != "auto":
            config["thoroughness"] = {"default": thoroughness}

        config_path = tmp_path / "pipeline.yaml"
        config_path.write_text(yaml.dump(config))
        return config_path

    def test_medium_skips_high_and_max_passes(self, tmp_path):
        """At MEDIUM thoroughness: critique + typeset + polish run; colorize + delight skip."""
        config_path = self._write_impeccable_pipeline(tmp_path, thoroughness="medium")
        runner = PipelineRunner(str(config_path), thoroughness="medium")

        skills_executed = []

        def capture_execute(name, command, **kwargs):
            if "openclaw agent" in command:
                skills_executed.append(name)
            return _fake_skill_result(name)

        with patch("clawpipe.runner.execute_stage", side_effect=capture_execute):
            runner.run(pipeline_id="imp-med", args={})

        state = load_state(tmp_path / "runs" / "imp-med" / "state.yaml")

        # critique (no min) and typeset (medium) and polish (medium) should run
        assert next(s for s in state["stages"] if s["name"] == "imp-critique")["status"] == "completed"
        assert next(s for s in state["stages"] if s["name"] == "imp-typeset")["status"] == "completed"
        assert next(s for s in state["stages"] if s["name"] == "imp-polish")["status"] == "completed"

        # colorize (high) and delight (max) should be skipped
        assert next(s for s in state["stages"] if s["name"] == "imp-colorize")["status"] == "skipped"
        assert next(s for s in state["stages"] if s["name"] == "imp-delight")["status"] == "skipped"

    def test_max_runs_all_passes(self, tmp_path):
        """At MAX thoroughness: all impeccable passes run."""
        config_path = self._write_impeccable_pipeline(tmp_path, thoroughness="max")
        runner = PipelineRunner(str(config_path), thoroughness="max")

        with patch("clawpipe.runner.execute_stage", return_value=_fake_skill_result("dummy")):
            runner.run(pipeline_id="imp-max", args={})

        state = load_state(tmp_path / "runs" / "imp-max" / "state.yaml")
        for stage in state["stages"]:
            if stage["name"] != "setup":
                assert stage["status"] == "completed", f"{stage['name']} should be completed at MAX"

    def test_low_only_runs_critique(self, tmp_path):
        """At LOW thoroughness: only critique (no min) runs."""
        config_path = self._write_impeccable_pipeline(tmp_path, thoroughness="low")
        runner = PipelineRunner(str(config_path), thoroughness="low")

        with patch("clawpipe.runner.execute_stage", return_value=_fake_skill_result("dummy")):
            runner.run(pipeline_id="imp-low", args={})

        state = load_state(tmp_path / "runs" / "imp-low" / "state.yaml")
        assert next(s for s in state["stages"] if s["name"] == "imp-critique")["status"] == "completed"
        assert next(s for s in state["stages"] if s["name"] == "imp-typeset")["status"] == "skipped"
        assert next(s for s in state["stages"] if s["name"] == "imp-colorize")["status"] == "skipped"
        assert next(s for s in state["stages"] if s["name"] == "imp-polish")["status"] == "skipped"
        assert next(s for s in state["stages"] if s["name"] == "imp-delight")["status"] == "skipped"

    def test_impeccable_chain_is_sequential(self, tmp_path):
        """Each impeccable pass depends on the previous one — no parallelism."""
        config_path = self._write_impeccable_pipeline(tmp_path, thoroughness="max")
        runner = PipelineRunner(str(config_path), thoroughness="max")

        execution_order = []

        def capture_execute(name, command, **kwargs):
            execution_order.append(name)
            return _fake_skill_result(name)

        with patch("clawpipe.runner.execute_stage", side_effect=capture_execute):
            runner.run(pipeline_id="imp-seq", args={})

        # Remove the "setup" command stage
        skill_order = [s for s in execution_order if s != "setup"]
        assert skill_order == [
            "imp-critique", "imp-typeset", "imp-colorize",
            "imp-polish", "imp-delight",
        ]


class TestPerThoroughnessExecution:
    """Verify exactly the right stages run at each thoroughness level
    using the real beautify-v2.0.yaml pipeline config."""

    REAL_PIPELINE = Path(__file__).parents[3] / "pipelines" / "beautify-v2.0.yaml"

    @pytest.mark.parametrize("level,expected_impeccable", [
        ("low", [
            "imp-critique", "imp-polish", "imp-audit",
        ]),
        ("medium", [
            "imp-critique", "imp-typeset", "imp-polish",
            "imp-adapt", "imp-normalize", "imp-distill", "imp-audit",
        ]),
        ("high", [
            "imp-critique", "imp-typeset", "imp-colorize", "imp-arrange",
            "imp-polish", "imp-bolder", "imp-adapt", "imp-normalize",
            "imp-optimize", "imp-distill", "imp-audit", "imp-frontend-design",
        ]),
    ])
    def test_impeccable_passes_match_thoroughness(
        self, tmp_path, level, expected_impeccable
    ):
        """Verify exactly the right impeccable passes run at each level."""
        if not self.REAL_PIPELINE.exists():
            pytest.skip("Real pipeline YAML not found")

        runner = PipelineRunner(str(self.REAL_PIPELINE), thoroughness=level)
        executed = []

        def mock_execute(name, command, **kwargs):
            executed.append(name)
            env = kwargs.get("env", {})
            artifacts_dir = env.get("CLAWPIPE_ARTIFACTS", "")
            if artifacts_dir:
                Path(artifacts_dir).mkdir(parents=True, exist_ok=True)
                if "assess" in name:
                    (Path(artifacts_dir) / "assess.json").write_text(
                        json.dumps({
                            "avg_score": 0.85,
                            "dimensions": {
                                "design_tokens": 0.9,
                                "image_quality": 0.9,
                                "typography": 0.9,
                                "layout_quality": 0.9,
                                "brand_coherence": 0.9,
                                "content_quality": 0.9,
                                "technical_quality": 0.9,
                            },
                        })
                    )
                if "taste" in name:
                    (Path(artifacts_dir) / f"{name}.json").write_text(
                        json.dumps({"composite_score": 0.9})
                    )
            return _fake_skill_result(
                name, {"avg_score": 0.85, "composite_score": 0.9}
            )

        with patch("clawpipe.runner.execute_stage", side_effect=mock_execute):
            runner.run(pipeline_id=f"imp-{level}", args={"url": "https://test.example"})

        # Filter to only impeccable pass stages
        imp_stages = [s for s in executed if s.startswith("imp-")]
        assert imp_stages == expected_impeccable, (
            f"At {level}: expected {expected_impeccable}, got {imp_stages}"
        )

    def test_low_runs_image_pipeline(self, tmp_path):
        """Image stages have no thoroughness_min, they run even at LOW."""
        if not self.REAL_PIPELINE.exists():
            pytest.skip("Real pipeline YAML not found")

        runner = PipelineRunner(str(self.REAL_PIPELINE), thoroughness="low")
        executed = []

        def mock_execute(name, command, **kwargs):
            executed.append(name)
            env = kwargs.get("env", {})
            artifacts_dir = env.get("CLAWPIPE_ARTIFACTS", "")
            if artifacts_dir:
                Path(artifacts_dir).mkdir(parents=True, exist_ok=True)
                if "assess" in name:
                    (Path(artifacts_dir) / "assess.json").write_text(
                        json.dumps({
                            "avg_score": 0.85,
                            "dimensions": {k: 0.9 for k in [
                                "design_tokens", "image_quality", "typography",
                                "layout_quality", "brand_coherence",
                                "content_quality", "technical_quality",
                            ]},
                        })
                    )
                if "taste" in name:
                    (Path(artifacts_dir) / f"{name}.json").write_text(
                        json.dumps({"composite_score": 0.9})
                    )
            return _fake_skill_result(
                name, {"avg_score": 0.85, "composite_score": 0.9}
            )

        with patch("clawpipe.runner.execute_stage", side_effect=mock_execute):
            runner.run(pipeline_id="img-low", args={"url": "https://test.example"})

        # All image pipeline stages should run even at LOW
        assert "image-extract" in executed
        assert "image-classify" in executed
        assert "image-strategy" in executed
        assert "image-generate" in executed
