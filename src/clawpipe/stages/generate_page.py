"""generate_page — route seam manifest to correct page generator (spec-169 C8).

CLI usage:
  python3 -m clawpipe.stages.generate_page --manifest seam-manifest.json --output-dir /tmp/out

Exit codes:
  0 — artifact written
  1 — dispatch failed
  3 — manifest invalid / missing required fields
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

REQUIRED_FIELDS = ("slug", "lead_url", "generator", "frontend_design_mode",
                   "design_md_path", "dtcg_path", "photo_manifest",
                   "draft", "scratch_dir")

VALID_GENERATORS = {"interim", "frontend-design", "172"}
VALID_FD_MODES = {"constrained", "freestyle"}


def validate_seam_manifest(manifest: dict) -> dict:
    """Validate and normalise a seam manifest dict.

    Returns a (possibly mutated) copy with `draft` corrected based on file presence.
    Raises KeyError for missing required fields.
    """
    for field in ("slug", "lead_url", "generator"):
        if field not in manifest:
            raise KeyError(f"Missing required field: {field}")

    result = dict(manifest)

    design_md = result.get("design_md_path")
    dtcg = result.get("dtcg_path")
    if not design_md or not Path(design_md).exists() or not dtcg or not Path(dtcg).exists():
        result["draft"] = True

    if "photo_manifest" not in result:
        result["photo_manifest"] = []

    return result


def _dispatch_interim(manifest_path: str, output_dir: str) -> dict:
    """Invoke the interim (lobster) wrapper to generate siteHtml."""
    wrapper = os.environ.get("INTERIM_WRAPPER_CMD", "python3 -m clawpipe.stages.interim_wrapper")
    result = subprocess.run(
        [*wrapper.split(), "--manifest", manifest_path, "--output-dir", output_dir],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        print(f"[generate_page] interim wrapper failed: {result.stderr}", file=sys.stderr)
        raise RuntimeError(f"interim wrapper exit {result.returncode}")

    artifact_path = Path(output_dir) / "page-artifact.json"
    if artifact_path.exists():
        return json.loads(artifact_path.read_text())

    site_html = result.stdout.strip() or "<p>(empty interim output)</p>"
    return {"siteHtml": site_html}


def _dispatch_frontend_design(manifest_path: str, brief_mode: str, output_dir: str) -> dict:
    """Dispatch to the frontend-design skill via agent_dispatch."""
    manifest = json.loads(Path(manifest_path).read_text())
    brief = {
        "mode": brief_mode,
        "slug": manifest.get("slug", ""),
        "lead_url": manifest.get("lead_url", ""),
        "design_md_path": manifest.get("design_md_path"),
        "dtcg_path": manifest.get("dtcg_path"),
        "photo_manifest": manifest.get("photo_manifest", []),
        "draft": manifest.get("draft", True),
    }

    dispatch_cmd = os.environ.get(
        "AGENT_DISPATCH_CMD",
        "python3 -m clawpipe.dispatch.agent_dispatch",
    )
    result = subprocess.run(
        [*dispatch_cmd.split(), "--skill", "frontend-design",
         "--brief", json.dumps(brief), "--output-dir", output_dir],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        print(f"[generate_page] agent_dispatch failed: {result.stderr}", file=sys.stderr)
        raise RuntimeError(f"agent_dispatch exit {result.returncode}")

    artifact_path = Path(output_dir) / "page-artifact.json"
    if artifact_path.exists():
        return json.loads(artifact_path.read_text())

    return {"siteHtml": result.stdout.strip() or ""}


def generate_page(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate page from seam manifest (spec-169 C8)")
    parser.add_argument("--manifest", required=True, help="Path to seam-manifest.json")
    parser.add_argument("--output-dir", required=True, help="Directory for page-artifact.json")
    args = parser.parse_args(argv)

    manifest_path = Path(args.manifest)
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    try:
        raw = json.loads(manifest_path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        print(f"[generate_page] Cannot read manifest: {exc}", file=sys.stderr)
        return 3

    try:
        manifest = validate_seam_manifest(raw)
    except (KeyError, ValueError) as exc:
        print(f"[generate_page] Invalid manifest: {exc}", file=sys.stderr)
        return 3

    generator = manifest["generator"]
    if generator not in VALID_GENERATORS:
        print(f"[generate_page] Unknown generator: {generator}", file=sys.stderr)
        return 3

    try:
        if generator == "interim":
            artifact = _dispatch_interim(str(manifest_path), str(output_dir))

        elif generator == "frontend-design":
            brief_mode = manifest.get("frontend_design_mode", "constrained")
            if brief_mode not in VALID_FD_MODES:
                brief_mode = "constrained"
            artifact = _dispatch_frontend_design(str(manifest_path), brief_mode, str(output_dir))

        else:
            print(f"[generate_page] generator=172 not yet wired (spec-172)", file=sys.stderr)
            artifact = {"siteHtml": "", "draft": True, "generator": "172-placeholder"}

    except RuntimeError as exc:
        print(f"[generate_page] Dispatch failed: {exc}", file=sys.stderr)
        return 1

    artifact_path = output_dir / "page-artifact.json"
    artifact_path.write_text(json.dumps({**manifest, **artifact}, indent=2))
    print(json.dumps({"exit_code": 0, "slug": manifest["slug"],
                      "artifact": str(artifact_path)}))
    return 0


def main() -> None:
    sys.exit(generate_page())


if __name__ == "__main__":
    main()
