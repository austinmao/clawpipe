from __future__ import annotations

import subprocess
from pathlib import Path

import yaml


REPO_ROOT = Path(__file__).resolve().parents[3]


def test_no_picsum_in_runtime_paths():
    result = subprocess.run(
        [
            "rg",
            "-l",
            "picsum",
            str(REPO_ROOT / "skills"),
            str(REPO_ROOT / "scripts"),
            str(REPO_ROOT / "pipelines"),
            str(REPO_ROOT / "clawpipe" / "src"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert not result.stdout.strip(), f"picsum references remain:\n{result.stdout}"


def test_pipeline_wires_html_preprocess_and_assess_dependency():
    data = yaml.safe_load((REPO_ROOT / "pipelines" / "beautify-v2.0.yaml").read_text())
    stages = {stage["name"]: stage for stage in data["stages"]}

    assert "html-preprocess" in stages
    assert stages["html-preprocess"]["depends_on"] == ["web-fetch"]
    assert stages["assess"]["depends_on"] == ["brand-extract", "html-preprocess"]


def test_impeccable_stages_have_html_output_and_inline_budget():
    data = yaml.safe_load((REPO_ROOT / "pipelines" / "beautify-v2.0.yaml").read_text())
    imp_stages = [stage for stage in data["stages"] if stage["name"].startswith("imp-")]
    assert imp_stages
    for stage in imp_stages:
        assert stage["output_format"] == "html"
        assert stage["inline_limit"] == 150000


def test_final_output_contract_wired_for_low_and_high_paths():
    data = yaml.safe_load((REPO_ROOT / "pipelines" / "beautify-v2.0.yaml").read_text())
    stages = {stage["name"]: stage for stage in data["stages"]}
    assert stages["imp-audit"]["output_contract"] == "${artifacts}/output.html"
    assert stages["imp-frontend-design"]["output_contract"] == "${artifacts}/output.html"


def test_generate_family_declares_html_output():
    data = yaml.safe_load((REPO_ROOT / "pipelines" / "beautify-v2.0.yaml").read_text())
    stages = {stage["name"]: stage for stage in data["stages"]}
    for name in ("generate", "generate-variant-2", "generate-variant-3", "regenerate-1", "regenerate-2"):
        assert stages[name]["output_format"] == "html"
        assert stages[name]["inline_limit"] == 50000


def test_imp_critique_receives_html_stage_dependencies():
    data = yaml.safe_load((REPO_ROOT / "pipelines" / "beautify-v2.0.yaml").read_text())
    stages = {stage["name"]: stage for stage in data["stages"]}
    deps = stages["imp-critique"]["depends_on"]
    for required in ("generate", "regenerate-1", "regenerate-2"):
        assert required in deps
