"""Template integration tests — photo-upload-pipeline.yaml (spec-179, T034).

Covers: (a) live-flag guard fires on safe-mode batch runs (DX #10);
(b) stage ordering; (c) FakeTaggingBackend end-to-end chain;
(d) large-batch partial failure isolation (SC-006).
"""
from __future__ import annotations

import json
import shlex
import subprocess
from pathlib import Path

import pytest
import yaml

from clawpipe.stages import register_r2, vision_tag

TEMPLATE = Path(__file__).parents[2] / "src/clawpipe/templates/photo-upload-pipeline.yaml"


@pytest.fixture(scope="module")
def template() -> dict:
    return yaml.safe_load(TEMPLATE.read_text(encoding="utf-8"))


def guard_exit(batch_id: str, dry_run: str, itb: str, template: dict) -> int:
    """Run the template's assert-live-flags command with substituted vars.

    Substitution mirrors the REAL clawpipe runner (runner.py), which replaces
    every ${var} with shlex.quote(value) — NOT a naive string replace. This is
    load-bearing: a prior naive-replace version of this helper masked a bug where
    an empty dry_run (the live-batch path) was rendered by shlex.quote as '' and,
    when the template interpolated it inside Python single quotes, produced ''''
    → SyntaxError. The guard crashed on every live batch and no stage ever ran.
    Surfaced by the spec-179 live staging e2e (2026-06-12); the guard now reads
    sys.argv so shlex.quote stays in its correct (shell-arg) context.
    """
    cmd = template["phases"]["guard"]["stages"][0]["command"]
    cmd = (
        cmd.replace("${batch_id}", shlex.quote(batch_id))
        .replace("${dry_run}", shlex.quote(dry_run))
        .replace("${index_to_brain}", shlex.quote(itb))
    )
    proc = subprocess.run(
        cmd, shell=True, capture_output=True, text=True, check=False,
        executable="/bin/bash",
    )
    return proc.returncode


class TestLiveFlagGuard:
    def test_batch_run_with_safe_defaults_fails_loudly(self, template):
        assert guard_exit("b-123", "--dry-run", "true", template) == 1

    def test_batch_run_without_index_fails(self, template):
        assert guard_exit("b-123", "", "false", template) == 1

    def test_batch_run_live_flags_passes(self, template):
        assert guard_exit("b-123", "", "true", template) == 0

    def test_adhoc_cli_run_allows_safe_defaults(self, template):
        assert guard_exit("", "--dry-run", "true", template) == 0


class TestStageOrdering:
    def test_dag_order(self, template):
        phases = template["phases"]
        assert list(phases) == ["guard", "describe", "register", "index"]
        vt = phases["describe"]["stages"][0]
        rr = phases["register"]["stages"][0]
        gi = phases["index"]["stages"][0]
        assert vt["name"] == "vision-tag"
        assert rr["depends_on"] == ["vision-tag"]
        assert gi["depends_on"] == ["register-r2"]
        # Stages chain via DETERMINISTIC ${run_artifacts}/<file> paths, NOT
        # ${stage.output_key} cross-references — the clawpipe command runner only
        # substitutes pipeline args/paths/${pipeline_id}, so a ${vision-tag.tagged_path}
        # ref is passed literally and the stage dies "not found: ${vision-tag.tagged_path}"
        # (codex-gate). vision-tag writes ${run_artifacts}/vision-tagged.json and
        # register-r2 writes ${run_artifacts}/photo-metadata.json. depends_on still
        # enforces ordering. Guard against regressing to the broken cross-ref form.
        assert "${run_artifacts}/vision-tagged.json" in rr["command"]
        assert "${vision-tag.tagged_path}" not in rr["command"]
        assert "${run_artifacts}/photo-metadata.json" in gi["command"]
        assert "${register-r2.metadata_path}" not in gi["command"]
        assert gi["prune_when"] == "intent.index_to_brain == false"

    def test_stage_outputs_use_resolvable_run_dir_var(self, template):
        """Stages must target ${run_artifacts} (a var the runner injects), NOT
        ${run_dir} (undefined → left literal → vision-tag wrote to a directory
        named '${run_dir}' and the worker never found vision-tagged.json).
        Regression for the spec-179 live staging e2e (2026-06-12)."""
        phases = template["phases"]
        cmds = [
            phases["describe"]["stages"][0]["command"],
            phases["register"]["stages"][0]["command"],
            phases["index"]["stages"][0]["command"],
        ]
        for cmd in cmds:
            assert "${run_dir}" not in cmd, f"undefined ${{run_dir}} in: {cmd}"
            assert "${run_artifacts}" in cmd, f"missing ${{run_artifacts}} in: {cmd}"


def run_chain(tmp_path: Path, items: list[dict], capsys) -> dict:
    """Drive vision-tag -> register-r2 the way the template wires them."""
    manifest = tmp_path / "batch-input.json"
    manifest.write_text(json.dumps(items), encoding="utf-8")
    run_dir = tmp_path / "run"
    run_dir.mkdir(exist_ok=True)

    rc1 = vision_tag.main(
        ["--input", str(manifest), "--source-id", "ceremonia",
         "--backend", "fake", "--run-dir", str(run_dir)],
    )
    vt_out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert rc1 == 0

    rc2 = register_r2.main(
        ["--tagged", vt_out["tagged_path"], "--input", str(manifest),
         "--source-id", "ceremonia", "--run-dir", str(run_dir)],
    )
    rr_out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert rc2 == 0
    return {"vt": vt_out, "rr": rr_out}


class TestEndToEndChain:
    def test_three_items_chain(self, tmp_path, capsys, monkeypatch):
        monkeypatch.setenv("R2_PHOTOS_PUBLIC_URL", "https://media.example.com")
        items = [
            {"key": f"ceremonia/{i:012x}-{n}", "filename": n, "isPrivate": False}
            for i, n in enumerate(["a.heic", "c.jpg", "e.png"])
        ]
        out = run_chain(tmp_path, items, capsys)
        assert out["vt"]["count"] == 3
        assert out["rr"]["registered"] == 3
        meta = json.loads(Path(out["rr"]["metadata_path"]).read_text())
        assert len(meta["records"]) == 3

    def test_large_batch_partial_failure_isolated(self, tmp_path, capsys, monkeypatch):
        """(d) 50 items with 3 poisoned -> 47 registered + 3 failed, no abort.
        (50 stands in for the 500-photo staging case — same chunk math.)"""
        monkeypatch.setenv("R2_PHOTOS_PUBLIC_URL", "https://media.example.com")
        items = [
            {"key": f"ceremonia/{i:012x}-p{i}.jpg", "filename": f"p{i}.jpg", "isPrivate": False}
            for i in range(47)
        ] + [
            {
                "key": f"ceremonia/{900 + i:012x}-err_refused.heic",
                "filename": "err_refused.heic",
                "isPrivate": False,
            }
            for i in range(3)
        ]
        out = run_chain(tmp_path, items, capsys)
        # NOTE: 3 poisoned share a filename -> they collapse in the failed list
        # by key, all 3 distinct keys present:
        assert len(out["vt"]["failed"]) == 3
        assert all(f["error"] == "vision_refused" for f in out["vt"]["failed"])
        assert out["vt"]["count"] == 47
        assert out["rr"]["registered"] == 47


class TestRunnerEndToEnd:
    """Drive the WHOLE template through the actual clawpipe runner (subprocess).

    The run_chain tests above call the stage functions directly, so they never
    exercised the runner's command substitution — which is exactly where the
    pipeline broke: the runner does NOT resolve ${vision-tag.tagged_path} /
    ${register-r2.metadata_path} cross-stage refs, so register-r2 received a
    literal placeholder and died, and index never ran (the worker's own
    status-mirror masked it as 'complete'). These tests cover the gap (codex-gate).
    """

    def test_full_pipeline_completes_all_stages_via_runner(self, tmp_path):
        import os
        import sys

        manifest = tmp_path / "batch-input.json"
        manifest.write_text(
            json.dumps([{"key": "ceremonia/9f86d081884c-a.jpg", "filename": "a.jpg", "isPrivate": False}]),
            encoding="utf-8",
        )
        pid = "pytest-e2e-179-runner"
        run_dir = Path("/tmp/clawpipe-runs") / pid
        env = {
            **os.environ,
            "R2_PHOTOS_PUBLIC_URL": "https://media.example.test",
            "GBRAIN_HOME": str(tmp_path / "gbrain"),
            "PYTHONPATH": str(Path(__file__).parents[2] / "src"),
        }
        try:
            # Ad-hoc (empty batch_id) + --dry-run so the live-flag guard passes and
            # the index stage runs WITHOUT touching a real gbrain. index_to_brain=true
            # so the index stage is NOT pruned — it must actually execute.
            proc = subprocess.run(
                [
                    sys.executable, "-m", "clawpipe", "run",
                    "--config", str(TEMPLATE), "--pipeline-id", pid,
                    "--arg", f"input={manifest}", "--arg", "source_id=ceremonia",
                    "--arg", "bucket=tb", "--arg", "prefix=ceremonia/",
                    "--arg", "backend=fake", "--arg", "batch_id=",
                    "--arg", "dry_run=--dry-run", "--arg", "index_to_brain=true",
                ],
                env=env, capture_output=True, text=True, timeout=120, check=False,
            )
            state = yaml.safe_load((run_dir / "state.yaml").read_text(encoding="utf-8"))
            by_name = {s["name"]: s["status"] for s in state["stages"]}
            # Every stage must reach 'completed' — the prior bug left register-r2
            # 'failed' and photo-gbrain-index 'pending'.
            assert by_name.get("vision-tag") == "completed", proc.stderr[-800:]
            assert by_name.get("register-r2") == "completed", proc.stderr[-800:]
            assert by_name.get("photo-gbrain-index") == "completed", proc.stderr[-800:]
            # register-r2 actually produced its metadata (proves it ran, not skipped).
            assert (run_dir / "photo-metadata.json").exists()
        finally:
            import shutil
            shutil.rmtree(run_dir, ignore_errors=True)


class TestStageDirectEmptyToken:
    def test_empty_token_is_filtered(self, tmp_path, capsys):
        """An empty ${dry_run} renders to a quoted '' token in the command; the
        stage-direct dispatcher must strip it or argparse fails 'unrecognized
        arguments'. Mirrors the runtime path where the index stage received a
        stray '' (codex-gate)."""
        from clawpipe.cli import _run_stage_direct

        meta = tmp_path / "photo-metadata.json"
        meta.write_text(json.dumps({"records": []}), encoding="utf-8")
        out = tmp_path / "pages"
        rc = _run_stage_direct(
            "photo-gbrain-index",
            ["", "--metadata", str(meta), "--source-id", "ceremonia",
             "--out", str(out), "--dry-run"],
        )
        assert rc == 0
        payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
        assert payload["page_count"] == 0
