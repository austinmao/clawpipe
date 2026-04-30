"""E2E: Newsletter pipeline compile -> PipelineRunner dispatch loop."""
import pytest
import yaml
from pathlib import Path

FIXTURES = Path(__file__).parent.parent / "fixtures"

NEWSLETTER_STAGES = [
    "write-copy", "extract-brand", "build-email-html",
    "brand-gate", "approval", "record-create", "batch-copy",
]
PARALLEL_WAVE_STAGES = {"write-copy", "extract-brand"}
CONDITIONAL_STAGES = {"record-create", "batch-copy"}


def _compile_newsletter(tmp_path):
    from clawpipe.factory import compile as factory_compile
    return factory_compile(
        FIXTURES / "interview-output-newsletter.yaml",
        output_dir=tmp_path,
    )


def _drive_dispatch_loop(runner, pipeline_id, max_loops=50, auto_approve=True):
    """Drive the needs_dispatch/needs_approval loop to terminal state.

    The runner returns ``ok`` after completing a parallel wave even when
    stages remain.  Call ``resume()`` again with no args to advance to the
    next wave.  A true terminal ``ok`` is detected when ``resume()`` also
    returns ``ok`` (no further stages to process).
    """
    envelope = runner.run(pipeline_id=pipeline_id)
    dispatched_stages: list[str] = []
    loops = 0
    consecutive_ok = 0  # track repeated ok to detect true completion

    while loops < max_loops:
        loops += 1
        status = envelope.status.value

        if status == "ok":
            consecutive_ok += 1
            if consecutive_ok >= 2:
                break  # true terminal ok
            # Might be mid-pipeline wave-complete — try resume to advance
            envelope = runner.resume(pipeline_id=pipeline_id, stage_result="completed")
            continue
        elif status in ("cancelled", "failed"):
            break

        consecutive_ok = 0

        if status == "needs_dispatch":
            if envelope.dispatches:
                for d in envelope.dispatches:
                    if d["stage"] not in dispatched_stages:
                        dispatched_stages.append(d["stage"])
            elif envelope.stage and envelope.stage not in dispatched_stages:
                dispatched_stages.append(envelope.stage)
            envelope = runner.resume(pipeline_id=pipeline_id, stage_result="completed")
        elif status == "needs_approval":
            envelope = runner.resume(pipeline_id=pipeline_id, approved=auto_approve)
        else:
            break

    return envelope, dispatched_stages, loops


class TestNewsletterRunnerE2E:

    def test_compile_produces_valid_yaml(self, tmp_path):
        config_path = _compile_newsletter(tmp_path)
        assert config_path.exists()
        with open(config_path) as f:
            data = yaml.safe_load(f)
        stage_names = [s["name"] for s in data["stages"]]
        for expected in NEWSLETTER_STAGES:
            assert expected in stage_names

    def test_run_returns_needs_dispatch(self, tmp_path):
        from clawpipe.runner import PipelineRunner
        runner = PipelineRunner(config_path=str(_compile_newsletter(tmp_path)))
        envelope = runner.run(pipeline_id="newsletter-run-001")
        assert envelope.status.value == "needs_dispatch"

    def test_first_dispatch_is_parallel_wave(self, tmp_path):
        from clawpipe.runner import PipelineRunner
        runner = PipelineRunner(config_path=str(_compile_newsletter(tmp_path)))
        envelope = runner.run(pipeline_id="newsletter-parallel-001")
        assert envelope.status.value == "needs_dispatch"
        assert envelope.parallel is True
        dispatched_names = {d["stage"] for d in (envelope.dispatches or [])}
        assert dispatched_names == PARALLEL_WAVE_STAGES

    def test_approve_full_pipeline_reaches_ok(self, tmp_path):
        from clawpipe.runner import PipelineRunner
        runner = PipelineRunner(config_path=str(_compile_newsletter(tmp_path)))
        final, _, loops = _drive_dispatch_loop(runner, "newsletter-approve-001", auto_approve=True)
        assert final.status.value == "ok"

    def test_reject_completes_without_conditional_stages(self, tmp_path):
        """Rejection skips conditional stages; pipeline still completes ok."""
        from clawpipe.runner import PipelineRunner
        runner = PipelineRunner(config_path=str(_compile_newsletter(tmp_path)))
        final, dispatched, _ = _drive_dispatch_loop(runner, "newsletter-reject-001", auto_approve=False)
        # Pipeline completes (conditional stages skipped, not failed)
        assert final.status.value in ("ok", "cancelled")
        assert "record-create" not in dispatched
        assert "batch-copy" not in dispatched

    def test_approve_dispatches_conditional_stages(self, tmp_path):
        from clawpipe.runner import PipelineRunner
        runner = PipelineRunner(config_path=str(_compile_newsletter(tmp_path)))
        final, dispatched, _ = _drive_dispatch_loop(runner, "newsletter-approve-cond-001", auto_approve=True)
        assert final.status.value == "ok"
        assert "record-create" in dispatched
        assert "batch-copy" in dispatched

    def test_reject_skips_conditional_stages(self, tmp_path):
        from clawpipe.runner import PipelineRunner
        runner = PipelineRunner(config_path=str(_compile_newsletter(tmp_path)))
        final, dispatched, _ = _drive_dispatch_loop(runner, "newsletter-reject-cond-001", auto_approve=False)
        assert "record-create" not in dispatched
        assert "batch-copy" not in dispatched

    def test_all_pre_approval_stages_dispatched(self, tmp_path):
        from clawpipe.runner import PipelineRunner
        runner = PipelineRunner(config_path=str(_compile_newsletter(tmp_path)))
        _, dispatched, _ = _drive_dispatch_loop(runner, "newsletter-pre-001", auto_approve=True)
        for name in ["write-copy", "extract-brand", "build-email-html", "brand-gate"]:
            assert name in dispatched

    def test_state_file_written(self, tmp_path):
        from clawpipe.runner import PipelineRunner
        runner = PipelineRunner(config_path=str(_compile_newsletter(tmp_path)))
        pid = "newsletter-state-001"
        _drive_dispatch_loop(runner, pid, auto_approve=True)
        run_dir = tmp_path / "runs" / pid
        assert (run_dir / "state.yaml").exists()

    def test_loop_terminates_within_bounds(self, tmp_path):
        from clawpipe.runner import PipelineRunner
        runner = PipelineRunner(config_path=str(_compile_newsletter(tmp_path)))
        final, _, loops = _drive_dispatch_loop(runner, "newsletter-loops-001", auto_approve=True)
        assert loops < 20
        assert final.status.value == "ok"
