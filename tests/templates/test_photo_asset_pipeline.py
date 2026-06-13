"""Template + runner-substitution tests — photo-asset-pipeline.yaml (spec-169).

WHY THIS FILE EXISTS (codex-gate follow-up, surfaced by spec-179):
  The clawpipe command runner (`runner._resolve_runtime_command`) substitutes ONLY
  ${pipeline_id}, ${<path_key>}, and ${<arg/var_key>} (incl. the auto-injected
  ${run_artifacts}). It does NOT resolve ${<stage-name>.<output_key>} cross-stage
  references — those are passed to the shell verbatim. The 169 template chained
  stages via ${photo-extract.image_dir} / ${photo-semantic-tag.metadata_path} /
  ${photo-r2-upload.metadata_path} AND used an undefined ${run_dir}, so every stage
  after photo-extract received literal "${...}" path args and operated on a
  nonexistent path — the same silent-empty-output failure mode spec-179 fixed in
  photo-upload-pipeline.yaml. 169 had ZERO runner-level tests, so it was never
  caught. These tests lock the deterministic-${run_artifacts} contract and assert
  the runner leaves no literal ${ in any resolved command.
"""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from clawpipe.runner import _resolve_runtime_command

TEMPLATE = Path(__file__).parents[2] / "src/clawpipe/templates/photo-asset-pipeline.yaml"


@pytest.fixture(scope="module")
def template() -> dict:
    return yaml.safe_load(TEMPLATE.read_text(encoding="utf-8"))


def _all_stage_commands(template: dict) -> list[tuple[str, str]]:
    """Return [(stage_name, command), ...] across every phase, in declared order."""
    out: list[tuple[str, str]] = []
    for phase in template["phases"].values():
        for stage in phase["stages"]:
            out.append((stage["name"], stage["command"]))
    return out


class TestStageOrdering:
    def test_dag_order(self, template):
        phases = template["phases"]
        assert list(phases) == ["acquire", "enrich", "publish"]
        acquire = phases["acquire"]["stages"][0]
        enrich = phases["enrich"]["stages"][0]
        publish = phases["publish"]["stages"]
        assert acquire["name"] == "photo-extract"
        assert enrich["name"] == "photo-semantic-tag"
        assert enrich["depends_on"] == ["photo-extract"]
        assert publish[0]["name"] == "photo-r2-upload"
        assert publish[0]["depends_on"] == ["photo-semantic-tag"]
        assert publish[1]["name"] == "photo-gbrain-index"
        assert publish[1]["depends_on"] == ["photo-r2-upload"]
        assert publish[1]["prune_when"] == "intent.index_to_brain == false"

    def test_no_cross_stage_output_refs(self, template):
        """Stages must NOT chain via ${<stage>.<output>} — the runner never
        resolves those. Guard against regressing to the broken cross-ref form."""
        broken = ("${photo-extract.", "${photo-semantic-tag.", "${photo-r2-upload.")
        for name, cmd in _all_stage_commands(template):
            for ref in broken:
                assert ref not in cmd, f"{name}: cross-stage ref {ref} in: {cmd}"

    def test_no_undefined_run_dir_var(self, template):
        """${run_dir} is never injected (only ${run_artifacts} is) — it would be
        left literal. All stage outputs must target ${run_artifacts}."""
        for name, cmd in _all_stage_commands(template):
            assert "${run_dir}" not in cmd, f"{name}: undefined ${{run_dir}} in: {cmd}"
            assert "${run_artifacts}" in cmd, f"{name}: missing ${{run_artifacts}} in: {cmd}"

    def test_deterministic_paths_present(self, template):
        """The agreed deterministic contract: photo-extract writes images under
        ${run_artifacts}/extract (image_dir = <out>/image-library), semantic-tag
        + r2-upload share ${run_artifacts}/photo_metadata.json (r2-upload mutates
        in place and re-emits the same path), index reads that same file."""
        cmds = {name: cmd for name, cmd in _all_stage_commands(template)}
        assert "--out-dir ${run_artifacts}/extract" in cmds["photo-extract"]
        assert "--input-dir ${run_artifacts}/extract/image-library" in cmds["photo-semantic-tag"]
        assert "--output ${run_artifacts}/photo_metadata.json" in cmds["photo-semantic-tag"]
        assert "--source ${run_artifacts}/extract/image-library" in cmds["photo-r2-upload"]
        assert "--metadata ${run_artifacts}/photo_metadata.json" in cmds["photo-r2-upload"]
        assert "--metadata ${run_artifacts}/photo_metadata.json" in cmds["photo-gbrain-index"]
        assert "--out ${run_artifacts}/photo-asset-pages" in cmds["photo-gbrain-index"]


class TestRunnerSubstitution:
    """Drive the REAL runner substitution against every 169 stage command and
    assert no literal ${ token survives — the precise regression for the bug."""

    # The full var set the template references (pipeline variables + caller args +
    # the runner-auto-injected run_artifacts). Mirrors what Runner.run assembles.
    ARGS = {
        "source": "https://example.test/page",
        "source_id": "ceremonia",
        "bucket": "lumina-photos-public",
        "prefix": "ceremonia/",
        "dry_run": "--dry-run",
        "index_to_brain": "true",
        "run_artifacts": "/tmp/clawpipe-runs/pytest-169/artifacts",
    }
    PIPELINE_ID = "pytest-169"

    def test_no_literal_placeholder_after_resolution(self, template):
        for name, cmd in _all_stage_commands(template):
            resolved = _resolve_runtime_command(cmd, {}, self.ARGS, self.PIPELINE_ID)
            assert "${" not in resolved, (
                f"{name}: unresolved placeholder(s) remain after runner "
                f"substitution: {resolved}"
            )

    def test_empty_dry_run_resolves_clean(self, template):
        """Live runs pass dry_run='' — must still resolve with no literal ${ and
        no stray placeholder (the empty-token class spec-179 also hit)."""
        live_args = {**self.ARGS, "dry_run": ""}
        for name, cmd in _all_stage_commands(template):
            resolved = _resolve_runtime_command(cmd, {}, live_args, self.PIPELINE_ID)
            assert "${" not in resolved, f"{name}: unresolved after live resolution: {resolved}"

    def test_resolved_paths_chain_consistently(self, template):
        """The path semantic-tag writes must equal what r2-upload + index read."""
        cmds = {name: cmd for name, cmd in _all_stage_commands(template)}
        rs = {n: _resolve_runtime_command(c, {}, self.ARGS, self.PIPELINE_ID) for n, c in cmds.items()}
        meta = f"{self.ARGS['run_artifacts']}/photo_metadata.json"
        images = f"{self.ARGS['run_artifacts']}/extract/image-library"
        assert f"--output {meta}" in rs["photo-semantic-tag"]
        assert f"--metadata {meta}" in rs["photo-r2-upload"]
        assert f"--metadata {meta}" in rs["photo-gbrain-index"]
        assert f"--input-dir {images}" in rs["photo-semantic-tag"]
        assert f"--source {images}" in rs["photo-r2-upload"]
