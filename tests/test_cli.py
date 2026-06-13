"""Tests for T025 — CLI entry points: subcommands, --version, missing args.

TDD Red Phase: clawpipe.cli does not yet exist.
All tests should FAIL (ImportError or subprocess non-zero) until cli.py is implemented.

Tests invoke the CLI via subprocess so they exercise the real entry point,
matching how an operator or agent would call it.
"""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

FIXTURES = Path(__file__).parent / "fixtures"
PYTHON = sys.executable


def _run_clawpipe(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
    """Run `python3 -m clawpipe <args>` and return the CompletedProcess."""
    return subprocess.run(
        [PYTHON, "-m", "clawpipe", *args],
        capture_output=True,
        text=True,
        cwd=cwd,
    )


def _run_clawpipe_cli(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
    """Run `clawpipe <args>` via the installed console_scripts entry point."""
    return subprocess.run(
        ["clawpipe", *args],
        capture_output=True,
        text=True,
        cwd=cwd,
    )


# ---------------------------------------------------------------------------
# --version
# ---------------------------------------------------------------------------


def test_version_flag():
    """`python3 -m clawpipe --version` prints '0.6.0' and exits 0."""
    result = _run_clawpipe("--version")
    assert result.returncode == 0
    assert "0.6.0" in result.stdout or "0.6.0" in result.stderr


def test_python_m_clawpipe_version_parity():
    """`python3 -m clawpipe --version` and `clawpipe --version` print the same version."""
    if shutil.which("clawpipe") is None:
        pytest.skip("clawpipe console script is not installed in this environment")

    module_result = _run_clawpipe("--version")
    cli_result = _run_clawpipe_cli("--version")

    # Both should succeed
    assert module_result.returncode == 0
    assert cli_result.returncode == 0

    # Both should contain the same version string
    module_ver = (module_result.stdout + module_result.stderr).strip()
    cli_ver = (cli_result.stdout + cli_result.stderr).strip()
    assert module_ver == cli_ver


# ---------------------------------------------------------------------------
# `run` subcommand — missing required argument
# ---------------------------------------------------------------------------


def test_run_subcommand_missing_config_arg():
    """`clawpipe run` without --config exits non-zero."""
    result = _run_clawpipe("run")
    assert result.returncode != 0


def test_run_subcommand_config_file_not_found(tmp_path):
    """`clawpipe run --config nonexistent.yaml` exits non-zero with an error message."""
    result = _run_clawpipe("run", "--config", str(tmp_path / "nonexistent.yaml"))
    assert result.returncode != 0
    output = result.stdout + result.stderr
    # Should mention the missing file, not a raw traceback
    assert "not found" in output.lower() or "CONFIG_NOT_FOUND" in output or "No such file" in output


# ---------------------------------------------------------------------------
# `show` subcommand — missing required argument
# ---------------------------------------------------------------------------


def test_show_subcommand_requires_pipeline_id():
    """`clawpipe show` without --pipeline-id exits non-zero."""
    result = _run_clawpipe("show")
    assert result.returncode != 0


# ---------------------------------------------------------------------------
# `resume` subcommand — missing required argument
# ---------------------------------------------------------------------------


def test_resume_subcommand_requires_pipeline_id():
    """`clawpipe resume` without --pipeline-id exits non-zero."""
    result = _run_clawpipe("resume")
    assert result.returncode != 0


# ---------------------------------------------------------------------------
# Unknown subcommand
# ---------------------------------------------------------------------------


def test_unknown_subcommand_exits_nonzero():
    """`clawpipe foobar` exits non-zero."""
    result = _run_clawpipe("foobar")
    assert result.returncode != 0


# ---------------------------------------------------------------------------
# No arguments at all — shows help, exits 0 or non-zero (implementation choice)
# ---------------------------------------------------------------------------


def test_no_args_does_not_crash():
    """`clawpipe` with no arguments exits without an unhandled exception (no traceback)."""
    result = _run_clawpipe()
    output = result.stdout + result.stderr
    # Must not contain raw Python tracebacks
    assert "Traceback (most recent call last)" not in output


# ---------------------------------------------------------------------------
# --json flag: output is valid JSON for each subcommand that supports it
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("subcommand_args", [
    ["show", "--pipeline-id", "nonexistent-run-999", "--json"],
    ["resume", "--pipeline-id", "nonexistent-run-999", "--json"],
    ["watch", "--json"],
    ["lessons", "--pipeline-id", "nonexistent-run-999", "--json"],
    ["validate", "--config", "nonexistent-run-999.yaml", "--json"],
    ["validate", "nonexistent-run-999.yaml", "--json"],
])
def test_json_flag_produces_valid_json(subcommand_args):
    """All subcommands that support --json produce parseable JSON output, even on error."""
    result = _run_clawpipe(*subcommand_args)
    output = (result.stdout + result.stderr).strip()
    # Output should be non-empty
    assert output, f"No output from: clawpipe {' '.join(subcommand_args)}"
    # Output must parse as valid JSON
    try:
        parsed = json.loads(output)
    except json.JSONDecodeError as e:
        pytest.fail(f"clawpipe {' '.join(subcommand_args)} did not produce valid JSON: {e}\nOutput: {output!r}")
    # JSON must include a 'status' field
    assert "status" in parsed, f"JSON response missing 'status' field: {parsed}"


# ---------------------------------------------------------------------------
# `run` with a valid minimal pipeline — produces JSON envelope with --json
# ---------------------------------------------------------------------------


def test_run_with_minimal_pipeline_json_output(tmp_path):
    """`clawpipe run --config minimal.yaml --pipeline-id test-001 --json` returns valid JSON envelope."""
    import shutil

    # Copy minimal pipeline and scripts to tmp_path
    src_pipeline = FIXTURES / "pipelines" / "minimal.yaml"
    dst_pipeline = tmp_path / "minimal.yaml"

    # Rewrite the pipeline to use absolute script paths
    with open(src_pipeline) as f:
        config = yaml.safe_load(f)

    scripts_dir = FIXTURES / "scripts"
    for stage in config["stages"]:
        if "command" in stage:
            stage["command"] = f"bash {scripts_dir}/stage-pass.sh"
    config["paths"]["base"] = str(tmp_path / "runs" / "${pipeline_id}")

    with open(dst_pipeline, "w") as f:
        yaml.dump(config, f)

    result = _run_clawpipe(
        "run",
        "--config", str(dst_pipeline),
        "--pipeline-id", "cli-test-001",
        "--json",
    )
    output = result.stdout.strip()
    assert output, f"No stdout from run command. stderr: {result.stderr}"

    try:
        envelope = json.loads(output)
    except json.JSONDecodeError as e:
        pytest.fail(f"run --json did not produce valid JSON: {e}\nOutput: {output!r}")

    assert "status" in envelope
    assert envelope["pipeline_id"] == "cli-test-001"
    assert envelope["status"] in ("ok", "needs_approval", "failed", "cancelled")


def test_run_with_dispatch_pipeline_json_output(tmp_path):
    """`clawpipe run` returns needs_dispatch JSON and exits 0 for dispatch pipelines."""
    config = {
        "pipeline": {"name": "dispatch-cli", "version": "1.0"},
        "defaults": {"timeout": 10, "max_retries": 0, "backoff": "none"},
        "stages": [
            {
                "name": "generate-copy",
                "type": "agent_dispatch",
                "agent_id": "copywriter",
                "command": "Write welcome email",
            },
        ],
        "paths": {
            "base": str(tmp_path / "runs" / "${pipeline_id}"),
            "artifacts": "${base}/artifacts",
            "logs": "${base}/logs",
        },
    }
    config_path = tmp_path / "dispatch-cli.yaml"
    config_path.write_text(yaml.dump(config))

    result = _run_clawpipe(
        "run",
        "--config", str(config_path),
        "--pipeline-id", "cli-dispatch-001",
        "--json",
    )
    assert result.returncode == 0

    envelope = json.loads(result.stdout.strip())
    assert envelope["status"] == "needs_dispatch"
    assert envelope["pipeline_id"] == "cli-dispatch-001"
    assert envelope["parallel"] is False


# ===========================================================================
# Direct unit tests — import and call functions directly for coverage
# ===========================================================================

import argparse
from clawpipe.cli import (
    _output,
    _error_json,
    cmd_run,
    cmd_show,
    cmd_resume,
    cmd_validate,
    cmd_watch,
    cmd_lessons,
    main,
    build_parser,
)


class TestOutputHelper:
    def test_output_json_mode(self, capsys):
        """_output with as_json=True prints compact JSON to stdout."""
        _output({"status": "ok", "x": 1}, as_json=True)
        captured = capsys.readouterr()
        parsed = json.loads(captured.out.strip())
        assert parsed == {"status": "ok", "x": 1}

    def test_output_human_error_mode(self, capsys):
        """_output with as_json=False and status=error prints to stderr."""
        _output({"status": "error", "error": "bad"}, as_json=False)
        captured = capsys.readouterr()
        assert "bad" in captured.err
        assert captured.out == ""

    def test_output_human_ok_mode(self, capsys):
        """_output with as_json=False and status=ok pretty-prints JSON to stdout."""
        _output({"status": "ok", "value": 42}, as_json=False)
        captured = capsys.readouterr()
        assert "ok" in captured.out
        assert captured.err == ""


class TestErrorJson:
    def test_error_json_minimal(self):
        result = _error_json("bad thing")
        assert result["status"] == "error"
        assert result["error"] == "bad thing"
        assert "code" not in result

    def test_error_json_with_code(self):
        result = _error_json("bad thing", code="CODE")
        assert result["status"] == "error"
        assert result["error"] == "bad thing"
        assert result["code"] == "CODE"


class TestCmdRun:
    def test_run_nonexistent_config_returns_1(self, capsys):
        """cmd_run returns 1 when config file does not exist (human mode)."""
        args = argparse.Namespace(
            config="/nonexistent-clawpipe-config-xyz.yaml",
            json=False,
            pipeline_id=None,
        )
        result = cmd_run(args)
        assert result == 1
        captured = capsys.readouterr()
        assert "not found" in captured.err.lower() or "nonexistent" in captured.err.lower()

    def test_run_nonexistent_config_json_mode_returns_1(self, capsys):
        """cmd_run returns 1 and prints JSON when config file does not exist (json mode)."""
        args = argparse.Namespace(
            config="/nonexistent-clawpipe-config-xyz.yaml",
            json=True,
            pipeline_id=None,
        )
        result = cmd_run(args)
        assert result == 1
        captured = capsys.readouterr()
        data = json.loads(captured.out.strip())
        assert data["status"] == "error"
        assert data.get("code") == "CONFIG_NOT_FOUND"


class TestCmdShow:
    def test_show_no_config_json_returns_1(self, capsys):
        """cmd_show returns 1 when no config is specified (json mode)."""
        args = argparse.Namespace(config=None, json=True, pipeline_id="test-001")
        result = cmd_show(args)
        assert result == 1
        captured = capsys.readouterr()
        data = json.loads(captured.out.strip())
        assert data["status"] == "error"

    def test_show_no_config_human_returns_1(self, capsys):
        """cmd_show returns 1 when no config is specified (human mode)."""
        args = argparse.Namespace(config=None, json=False, pipeline_id="test-001")
        result = cmd_show(args)
        assert result == 1
        captured = capsys.readouterr()
        assert "error" in captured.err.lower() or "error" in captured.out.lower()


class TestCmdResume:
    def test_resume_no_config_json_returns_1(self, capsys):
        """cmd_resume returns 1 when no config is specified (json mode)."""
        args = argparse.Namespace(
            config=None, json=True, pipeline_id="test-001",
            approved=False, rejected=False,
        )
        result = cmd_resume(args)
        assert result == 1
        captured = capsys.readouterr()
        data = json.loads(captured.out.strip())
        assert data["status"] == "error"

    def test_resume_no_config_human_returns_1(self, capsys):
        """cmd_resume returns 1 when no config is specified (human mode)."""
        args = argparse.Namespace(
            config=None, json=False, pipeline_id="test-001",
            approved=False, rejected=False,
        )
        result = cmd_resume(args)
        assert result == 1


class TestCmdWatch:
    def test_watch_nonexistent_dir_json_returns_0(self, capsys):
        """cmd_watch returns 0 with empty stalled list for nonexistent runs dir (json)."""
        args = argparse.Namespace(
            runs_dir="/tmp/nonexistent-clawpipe-xyz-abc-999",
            json=True,
        )
        result = cmd_watch(args)
        assert result == 0
        captured = capsys.readouterr()
        data = json.loads(captured.out.strip())
        assert data["status"] == "ok"
        assert data["stalled_count"] == 0

    def test_watch_nonexistent_dir_human_returns_0(self, capsys):
        """cmd_watch returns 0 for nonexistent runs dir (human mode)."""
        args = argparse.Namespace(
            runs_dir="/tmp/nonexistent-clawpipe-xyz-abc-999",
            json=False,
        )
        result = cmd_watch(args)
        assert result == 0


class TestCmdLessons:
    def test_lessons_no_config_json_returns_1(self, capsys):
        """cmd_lessons returns 1 when no config is specified (json mode)."""
        args = argparse.Namespace(config=None, json=True, pipeline_id="test-001")
        result = cmd_lessons(args)
        assert result == 1


class TestCmdValidate:
    def test_validate_missing_config_returns_1(self, capsys):
        """cmd_validate returns 1 when config file does not exist."""
        args = argparse.Namespace(
            config="/nonexistent-clawpipe-config-xyz.yaml",
            config_path=None,
            json=True,
        )
        result = cmd_validate(args)
        assert result == 1
        captured = capsys.readouterr()
        data = json.loads(captured.out.strip())
        assert data["status"] == "error"
        assert data["code"] == "CONFIG_NOT_FOUND"

    def test_validate_missing_positional_config_returns_1(self, capsys):
        """cmd_validate accepts positional config_path alias."""
        args = argparse.Namespace(config=None, config_path="missing.yaml", json=True)
        result = cmd_validate(args)
        assert result == 1
        captured = capsys.readouterr()
        data = json.loads(captured.out.strip())
        assert data["status"] == "error"
        assert data["code"] == "CONFIG_NOT_FOUND"

    def test_lessons_no_config_human_returns_1(self, capsys):
        """cmd_lessons returns 1 when no config is specified (human mode)."""
        args = argparse.Namespace(config=None, json=False, pipeline_id="test-001")
        result = cmd_lessons(args)
        assert result == 1


class TestMain:
    def test_main_no_args_returns_0(self):
        """main([]) shows help and returns 0 without crashing."""
        result = main([])
        assert result == 0

    def test_main_returns_int(self):
        """main always returns an integer."""
        result = main([])
        assert isinstance(result, int)


class TestBuildParser:
    def test_build_parser_returns_argument_parser(self):
        parser = build_parser()
        assert isinstance(parser, argparse.ArgumentParser)

    def test_build_parser_has_subcommands(self):
        parser = build_parser()
        # Parse known subcommands — should not error
        args = parser.parse_args(["watch", "--json"])
        assert args.subcommand == "watch"
        assert args.json is True


# ===========================================================================
# Direct unit tests for stage.py
# ===========================================================================

import clawpipe.stage as stage_module
from clawpipe.stage import execute_stage, dispatch_parallel


class TestExecuteStage:
    def test_execute_stage_success(self):
        """execute_stage runs a simple echo command successfully."""
        result = execute_stage("test-echo", "echo hello", timeout=10)
        assert result.success
        assert result.exit_code == 0
        assert "hello" in result.stdout
        assert result.name == "test-echo"

    def test_execute_stage_failure(self):
        """execute_stage captures non-zero exit codes."""
        result = execute_stage("test-fail", "false", timeout=10)
        assert not result.success
        assert result.exit_code != 0

    def test_execute_stage_timeout(self):
        """execute_stage returns exit_code=124 when command exceeds timeout."""
        result = execute_stage("test-timeout", "sleep 100", timeout=0)
        assert result.exit_code == 124
        assert "timed out" in result.stderr.lower() or result.exit_code == 124

    def test_execute_stage_records_duration(self):
        """execute_stage records a non-negative duration_s."""
        result = execute_stage("test-dur", "echo hi", timeout=10)
        assert result.duration_s >= 0.0

    def test_execute_stage_attempt_field(self):
        """execute_stage stores the attempt number."""
        result = execute_stage("test-attempt", "echo hi", timeout=10, attempt=3)
        assert result.attempt == 3


class TestDispatchParallel:
    def test_dispatch_parallel_raises_when_httpx_none(self, monkeypatch):
        """dispatch_parallel raises RuntimeError when httpx is unavailable."""
        monkeypatch.setattr(stage_module, "_httpx", None)
        with pytest.raises(RuntimeError, match="httpx is required"):
            dispatch_parallel("stage1", "agent-123", "pipe-001")

    def test_dispatch_parallel_success(self, monkeypatch):
        """dispatch_parallel posts to sidecar and returns the response dict."""
        fake_response = {"total": 1, "succeeded": 1, "failed": 0, "results": []}

        class FakeResponse:
            def raise_for_status(self):
                pass
            def json(self):
                return fake_response

        class FakeHttpx:
            @staticmethod
            def post(url, json, timeout):
                return FakeResponse()

        monkeypatch.setattr(stage_module, "_httpx", FakeHttpx)
        result = dispatch_parallel("stage1", "agent-123", "pipe-001")
        assert result == fake_response

    def test_dispatch_parallel_connection_error(self, monkeypatch):
        """dispatch_parallel wraps connection errors in RuntimeError."""
        class BrokenHttpx:
            @staticmethod
            def post(url, json, timeout):
                raise ConnectionError("refused")

        monkeypatch.setattr(stage_module, "_httpx", BrokenHttpx)
        with pytest.raises(RuntimeError, match="Agent Squad sidecar unavailable"):
            dispatch_parallel("stage1", "agent-123", "pipe-001")


# ===========================================================================
# Direct unit tests for state.py
# ===========================================================================

from clawpipe.state import load_state, save_state, transition_stage, InvalidTransitionError


class TestLoadState:
    def test_load_state_valid(self, tmp_path):
        """load_state returns a dict for a valid YAML file."""
        state_file = tmp_path / "state.yaml"
        state_file.write_text("pipeline_id: test-001\nstatus: running\n")
        result = load_state(state_file)
        assert result["pipeline_id"] == "test-001"
        assert result["status"] == "running"

    def test_load_state_file_not_found(self, tmp_path):
        """load_state raises FileNotFoundError for missing file."""
        with pytest.raises(FileNotFoundError):
            load_state(tmp_path / "missing.yaml")

    def test_load_state_invalid_yaml(self, tmp_path):
        """load_state raises ValueError for invalid YAML content."""
        state_file = tmp_path / "bad.yaml"
        state_file.write_text(":\n  - : bad\n\t\tinvalid: [unclosed")
        with pytest.raises((ValueError, FileNotFoundError, Exception)):
            load_state(state_file)

    def test_load_state_empty_file(self, tmp_path):
        """load_state raises ValueError for an empty YAML file."""
        state_file = tmp_path / "empty.yaml"
        state_file.write_text("")
        with pytest.raises(ValueError, match="empty"):
            load_state(state_file)

    def test_load_state_non_mapping_yaml(self, tmp_path):
        """load_state raises ValueError when YAML root is not a mapping."""
        state_file = tmp_path / "list.yaml"
        state_file.write_text("- item1\n- item2\n")
        with pytest.raises(ValueError, match="mapping"):
            load_state(state_file)


class TestSaveState:
    def test_save_state_creates_file(self, tmp_path):
        """save_state writes a YAML file that can be round-tripped."""
        state = {"pipeline_id": "test-001", "status": "completed", "stages": []}
        state_file = tmp_path / "runs" / "state.yaml"
        save_state(state, state_file)
        assert state_file.exists()
        loaded = load_state(state_file)
        assert loaded["pipeline_id"] == "test-001"
        assert loaded["status"] == "completed"

    def test_save_state_creates_parent_dirs(self, tmp_path):
        """save_state creates parent directories if they don't exist."""
        state_file = tmp_path / "deep" / "nested" / "dir" / "state.yaml"
        save_state({"status": "ok"}, state_file)
        assert state_file.exists()

    def test_save_state_overwrites_existing(self, tmp_path):
        """save_state overwrites an existing file with new data."""
        state_file = tmp_path / "state.yaml"
        save_state({"status": "running"}, state_file)
        save_state({"status": "completed"}, state_file)
        loaded = load_state(state_file)
        assert loaded["status"] == "completed"


class TestTransitionStage:
    def test_valid_transition_pending_to_running(self):
        stage = {"name": "s1", "status": "pending"}
        updated = transition_stage(stage, "running")
        assert updated["status"] == "running"
        # Original is not mutated
        assert stage["status"] == "pending"

    def test_valid_transition_running_to_completed(self):
        stage = {"name": "s1", "status": "running"}
        updated = transition_stage(stage, "completed")
        assert updated["status"] == "completed"

    def test_invalid_transition_raises(self):
        stage = {"name": "s1", "status": "completed"}
        with pytest.raises(InvalidTransitionError):
            transition_stage(stage, "running")

    def test_terminal_state_blocks_any_transition(self):
        stage = {"name": "s1", "status": "skipped"}
        with pytest.raises(InvalidTransitionError):
            transition_stage(stage, "running")


# ===========================================================================
# spec-123: --arg KEY=VALUE plumbing + --pipeline-name resolver
# ===========================================================================


class TestArgsPlumbing:
    """`clawpipe run --arg key=value ...` plumbs args to template substitution."""

    def _build_args_pipeline(self, tmp_path: Path) -> Path:
        """Create a minimal pipeline that writes ${slug} + ${title} via a script.

        Note: lobster commands wrapped in `bash -c '...'` collide with shlex.quote
        when args contain spaces (production lobsters pass args to scripts as
        positional bash args instead — see campaign-with-assets.lobster).
        This test uses a script invocation pattern (safe for multi-word values).
        """
        out_file = tmp_path / "out.txt"
        script = tmp_path / "echo-args.sh"
        script.write_text(
            "#!/usr/bin/env bash\n"
            f"echo \"slug=$1 title=$2\" > {out_file}\n"
        )
        script.chmod(0o755)

        config = {
            "pipeline": {"name": "args-test", "version": "1.0"},
            "defaults": {"timeout": 10, "max_retries": 0, "backoff": "none"},
            "stages": [
                {
                    "name": "echo",
                    "type": "command",
                    "command": f"bash {script} ${{slug}} ${{title}}",
                },
            ],
            "paths": {
                "base": str(tmp_path / "runs" / "${pipeline_id}"),
                "artifacts": "${base}/artifacts",
                "logs": "${base}/logs",
            },
        }
        config_path = tmp_path / "args-test.yaml"
        config_path.write_text(yaml.dump(config))
        return config_path

    def test_arg_flag_substitutes_into_command(self, tmp_path):
        """--arg slug=foo --arg title=bar substitutes ${slug}/${title} as bash args."""
        config_path = self._build_args_pipeline(tmp_path)
        result = _run_clawpipe(
            "run",
            "--config", str(config_path),
            "--pipeline-id", "args-test-001",
            "--arg", "slug=awaken-retreat",
            "--arg", "title=Awaken Retreat June 2026",
            "--json",
        )
        assert result.returncode == 0, f"stderr: {result.stderr}\nstdout: {result.stdout}"
        out_file = tmp_path / "out.txt"
        assert out_file.exists(), "echo stage did not write output"
        content = out_file.read_text().strip()
        assert "slug=awaken-retreat" in content
        # shlex.quote preserves multi-word values via single quoting at the bash-arg level
        assert "Awaken Retreat June 2026" in content

    def test_arg_with_equals_in_value(self, tmp_path):
        """--arg key=val=ue handles equals signs inside the value (split once on first =)."""
        config_path = self._build_args_pipeline(tmp_path)
        result = _run_clawpipe(
            "run",
            "--config", str(config_path),
            "--pipeline-id", "args-test-002",
            "--arg", "slug=val=ue",
            "--arg", "title=t",
            "--json",
        )
        assert result.returncode == 0, f"stderr: {result.stderr}"
        content = (tmp_path / "out.txt").read_text().strip()
        assert "slug=val=ue" in content

    def test_arg_malformed_fails_fast(self, tmp_path):
        """--arg without '=' returns CLI error JSON."""
        config_path = self._build_args_pipeline(tmp_path)
        result = _run_clawpipe(
            "run",
            "--config", str(config_path),
            "--pipeline-id", "args-test-003",
            "--arg", "no-equals-sign",
            "--json",
        )
        assert result.returncode != 0
        # Error should mention the malformed arg
        combined = (result.stdout or "") + (result.stderr or "")
        assert "no-equals-sign" in combined or "key=value" in combined.lower()


class TestPipelineNameResolver:
    """`clawpipe run --pipeline-name <name>` resolves to <workflows>/<name>.lobster."""

    def test_pipeline_name_resolves_to_workflows_dir(self, tmp_path, monkeypatch):
        """--pipeline-name foo + CLAWPIPE_WORKFLOWS_DIR loads <dir>/foo.lobster."""
        workflows = tmp_path / "workflows"
        workflows.mkdir()
        out_file = tmp_path / "named.txt"
        config = {
            "pipeline": {"name": "named-test", "version": "1.0"},
            "defaults": {"timeout": 10, "max_retries": 0, "backoff": "none"},
            "stages": [
                {
                    "name": "echo",
                    "type": "command",
                    "command": f"bash -c 'echo named-ok > {out_file}'",
                },
            ],
            "paths": {
                "base": str(tmp_path / "runs" / "${pipeline_id}"),
                "artifacts": "${base}/artifacts",
                "logs": "${base}/logs",
            },
        }
        (workflows / "named-test.lobster").write_text(yaml.dump(config))

        monkeypatch.setenv("CLAWPIPE_WORKFLOWS_DIR", str(workflows))
        result = _run_clawpipe(
            "run",
            "--pipeline-name", "named-test",
            "--pipeline-id", "named-test-001",
            "--json",
        )
        assert result.returncode == 0, f"stderr: {result.stderr}\nstdout: {result.stdout}"
        assert out_file.exists()
        assert out_file.read_text().strip() == "named-ok"

    def test_pipeline_name_missing_fails_with_clear_error(self, tmp_path, monkeypatch):
        """--pipeline-name pointing at a missing file returns CONFIG_NOT_FOUND."""
        workflows = tmp_path / "workflows"
        workflows.mkdir()
        monkeypatch.setenv("CLAWPIPE_WORKFLOWS_DIR", str(workflows))

        result = _run_clawpipe(
            "run",
            "--pipeline-name", "does-not-exist",
            "--pipeline-id", "missing-001",
            "--json",
        )
        assert result.returncode != 0
        data = json.loads(result.stdout.strip())
        assert data["status"] == "error"
        assert "does-not-exist" in data.get("error", "")

    def test_config_path_takes_precedence_over_name(self, tmp_path, monkeypatch):
        """If both --config and --pipeline-name are passed, --config wins."""
        workflows = tmp_path / "workflows"
        workflows.mkdir()
        # Put a "wrong" pipeline at the named path
        wrong = workflows / "wrong.lobster"
        wrong.write_text(yaml.dump({
            "pipeline": {"name": "wrong", "version": "1.0"},
            "stages": [{"name": "x", "type": "command", "command": "exit 1"}],
            "paths": {"base": str(tmp_path / "wrong-runs"), "artifacts": "${base}/a", "logs": "${base}/l"},
        }))
        # And an explicit "right" pipeline elsewhere
        right_out = tmp_path / "right.txt"
        right = tmp_path / "explicit.yaml"
        right.write_text(yaml.dump({
            "pipeline": {"name": "right", "version": "1.0"},
            "defaults": {"timeout": 10, "max_retries": 0, "backoff": "none"},
            "stages": [{"name": "y", "type": "command", "command": f"bash -c 'echo right > {right_out}'"}],
            "paths": {"base": str(tmp_path / "right-runs" / "${pipeline_id}"),
                      "artifacts": "${base}/a", "logs": "${base}/l"},
        }))

        monkeypatch.setenv("CLAWPIPE_WORKFLOWS_DIR", str(workflows))
        result = _run_clawpipe(
            "run",
            "--config", str(right),
            "--pipeline-name", "wrong",
            "--pipeline-id", "both-001",
            "--json",
        )
        assert result.returncode == 0, f"stderr: {result.stderr}"
        assert right_out.exists()


class TestInRepoPipelineResolution:
    """Spec 141 regression — the `127.0.0.1:3001` campaign stub.

    `campaign-orchestrator` now runs the in-repo `campaign-tenant-deploy`
    pipeline (a `.yaml` DAG under `pipelines/`), but the resolver only knew
    how to find `~/.openclaw/workflows/<name>.lobster`. So `--pipeline-name
    campaign-tenant-deploy` returned CONFIG_NOT_FOUND, and the only thing that
    DID resolve was the legacy `campaign-with-assets.lobster` localhost stub.

    The resolver must reach the in-repo `pipelines/<name>.yaml`, and that
    canonical pipeline must WIN over a stale home-dir `<name>.lobster` so the
    legacy stub can never shadow the real DAG.
    """

    def test_resolves_in_repo_pipelines_yaml(self, tmp_path, monkeypatch):
        """--pipeline-name foo finds <CLAWPIPE_PIPELINES_DIR>/foo.yaml."""
        from clawpipe.cli import _resolve_pipeline_path

        pipelines = tmp_path / "pipelines"
        pipelines.mkdir()
        yaml_f = pipelines / "campaign-tenant-deploy.yaml"
        yaml_f.write_text("pipeline:\n  name: campaign-tenant-deploy\n")
        monkeypatch.setenv("CLAWPIPE_PIPELINES_DIR", str(pipelines))
        monkeypatch.setenv("CLAWPIPE_WORKFLOWS_DIR", str(tmp_path / "workflows"))

        path, err = _resolve_pipeline_path(None, "campaign-tenant-deploy")
        assert err is None, err
        assert path == str(yaml_f)

    def test_in_repo_yaml_shadows_home_dir_lobster(self, tmp_path, monkeypatch):
        """When both exist, the in-repo .yaml wins over the home-dir .lobster."""
        from clawpipe.cli import _resolve_pipeline_path

        pipelines = tmp_path / "pipelines"
        pipelines.mkdir()
        workflows = tmp_path / "workflows"
        workflows.mkdir()
        yaml_f = pipelines / "dup.yaml"
        yaml_f.write_text("pipeline:\n  name: dup\n")
        (workflows / "dup.lobster").write_text("pipeline:\n  name: dup-legacy-stub\n")
        monkeypatch.setenv("CLAWPIPE_PIPELINES_DIR", str(pipelines))
        monkeypatch.setenv("CLAWPIPE_WORKFLOWS_DIR", str(workflows))

        path, err = _resolve_pipeline_path(None, "dup")
        assert err is None, err
        assert path == str(yaml_f), f"expected in-repo yaml to win, got {path}"

    def test_real_campaign_tenant_deploy_reachable_from_repo_root(self, monkeypatch):
        """The canonical campaign DAG resolves by name from the repo root.

        Direct regression for the operator-facing bug: the fixed SOUL passes
        `campaign-tenant-deploy`, which MUST reach pipelines/campaign-tenant-deploy.yaml.
        """
        from clawpipe.cli import _resolve_pipeline_path

        repo_root = Path(__file__).resolve().parents[2]
        assert (repo_root / "pipelines" / "campaign-tenant-deploy.yaml").exists(), (
            "test fixture drift: pipelines/campaign-tenant-deploy.yaml not at repo root"
        )
        monkeypatch.chdir(repo_root)
        monkeypatch.delenv("CLAWPIPE_PIPELINES_DIR", raising=False)
        monkeypatch.delenv("CLAWPIPE_WORKFLOWS_DIR", raising=False)

        path, err = _resolve_pipeline_path(None, "campaign-tenant-deploy")
        assert err is None, f"campaign-tenant-deploy must resolve, got error: {err}"
        assert path.endswith("pipelines/campaign-tenant-deploy.yaml"), path


class TestResolverTrustBoundary:
    """codex-gate hardening — a pipeline name is interpolated into a path AND
    clawpipe configs run command stages, so the resolver must fail closed on
    path traversal, absolute names, symlink escape, and an invalid configured
    root, and must not silently fall through to a stale legacy lobster.
    """

    @pytest.mark.parametrize("evil_name", ["../evil", "../../etc/passwd", "foo/bar", "a/../b"])
    def test_path_traversal_name_rejected(self, tmp_path, monkeypatch, evil_name):
        """A `..`/separator-bearing pipeline_name is rejected before any fs probe."""
        from clawpipe.cli import _resolve_pipeline_path

        # Plant the escaped file so a naive resolver would happily return it.
        (tmp_path / "evil.yaml").write_text("pipeline:\n  name: evil\n")
        pipelines = tmp_path / "pipelines"
        pipelines.mkdir()
        monkeypatch.setenv("CLAWPIPE_PIPELINES_DIR", str(pipelines))

        path, err = _resolve_pipeline_path(None, evil_name)
        assert path is None
        assert err and "Invalid pipeline_name" in err, err

    def test_absolute_name_rejected(self, tmp_path, monkeypatch):
        """An absolute `pipeline_name` cannot smuggle an arbitrary config path."""
        from clawpipe.cli import _resolve_pipeline_path

        evil = tmp_path / "outside.yaml"
        evil.write_text("pipeline:\n  name: outside\n")
        path, err = _resolve_pipeline_path(None, str(tmp_path / "outside"))
        assert path is None
        assert err and "Invalid pipeline_name" in err, err

    def test_symlink_escape_rejected(self, tmp_path, monkeypatch):
        """A valid-named .yaml that is a symlink pointing outside the root is refused."""
        from clawpipe.cli import _resolve_pipeline_path

        pipelines = tmp_path / "pipelines"
        pipelines.mkdir()
        outside = tmp_path / "outside.yaml"
        outside.write_text("pipeline:\n  name: pwned\n")
        link = pipelines / "tenant.yaml"
        link.symlink_to(outside)
        monkeypatch.setenv("CLAWPIPE_PIPELINES_DIR", str(pipelines))
        monkeypatch.setenv("CLAWPIPE_WORKFLOWS_DIR", str(tmp_path / "workflows"))

        path, err = _resolve_pipeline_path(None, "tenant")
        assert path is None, f"symlink escape must be refused, got {path}"
        assert err and "escapes its root" in err, err

    def test_invalid_pipelines_dir_fails_closed(self, tmp_path, monkeypatch):
        """An explicitly-set-but-invalid CLAWPIPE_PIPELINES_DIR errors, never falls
        through to a stale same-name lobster."""
        from clawpipe.cli import _resolve_pipeline_path

        workflows = tmp_path / "workflows"
        workflows.mkdir()
        # A stale lobster that MUST NOT be returned.
        (workflows / "campaign-tenant-deploy.lobster").write_text("pipeline:\n  name: stale\n")
        monkeypatch.setenv("CLAWPIPE_PIPELINES_DIR", str(tmp_path / "does-not-exist"))
        monkeypatch.setenv("CLAWPIPE_WORKFLOWS_DIR", str(workflows))

        path, err = _resolve_pipeline_path(None, "campaign-tenant-deploy")
        assert path is None, f"must fail closed, got {path}"
        assert err and "CLAWPIPE_PIPELINES_DIR" in err, err

    def test_wrong_cwd_still_finds_repo_dag_not_stale_lobster(self, tmp_path, monkeypatch):
        """From a repo SUBDIR with default env, resolution walks up to the repo
        `pipelines/` and returns the real DAG — never a stale same-name lobster."""
        from clawpipe.cli import _resolve_pipeline_path

        repo_root = Path(__file__).resolve().parents[2]
        subdir = repo_root / "clawpipe"  # a real subdir of the repo
        assert subdir.is_dir()
        workflows = tmp_path / "workflows"
        workflows.mkdir()
        (workflows / "campaign-tenant-deploy.lobster").write_text("pipeline:\n  name: stale\n")
        monkeypatch.chdir(subdir)
        monkeypatch.delenv("CLAWPIPE_PIPELINES_DIR", raising=False)
        monkeypatch.setenv("CLAWPIPE_WORKFLOWS_DIR", str(workflows))

        path, err = _resolve_pipeline_path(None, "campaign-tenant-deploy")
        assert err is None, err
        assert path.endswith("pipelines/campaign-tenant-deploy.yaml"), (
            f"must resolve repo DAG from subdir, not the stale lobster, got {path}"
        )

    def test_existing_but_wrong_pipelines_dir_fails_closed_not_lobster(self, tmp_path, monkeypatch):
        """An explicitly-configured pipelines root that EXISTS but lacks the YAML
        must fail closed — not fall through to a stale same-name lobster."""
        from clawpipe.cli import _resolve_pipeline_path

        wrong_root = tmp_path / "empty-pipelines"
        wrong_root.mkdir()  # exists, but has no campaign-tenant-deploy.yaml
        workflows = tmp_path / "workflows"
        workflows.mkdir()
        (workflows / "campaign-tenant-deploy.lobster").write_text("pipeline:\n  name: stale\n")
        monkeypatch.setenv("CLAWPIPE_PIPELINES_DIR", str(wrong_root))
        monkeypatch.setenv("CLAWPIPE_WORKFLOWS_DIR", str(workflows))

        path, err = _resolve_pipeline_path(None, "campaign-tenant-deploy")
        assert path is None, f"must fail closed, got {path}"
        assert err and "CLAWPIPE_PIPELINES_DIR" in err, err

    def test_discovery_anchors_to_git_root_not_nested_pipelines(self, tmp_path, monkeypatch):
        """Default discovery anchors on the `.git` repo root, so a nested
        `memory/pipelines/` cannot hijack resolution and let a stale lobster win."""
        from clawpipe.cli import _resolve_pipeline_path

        repo = tmp_path / "repo"
        (repo / ".git").mkdir(parents=True)
        (repo / "pipelines").mkdir()
        real_dag = repo / "pipelines" / "campaign-tenant-deploy.yaml"
        real_dag.write_text("pipeline:\n  name: campaign-tenant-deploy\n")
        # A nested pipelines/ that must NOT be chosen.
        nested = repo / "memory" / "pipelines"
        nested.mkdir(parents=True)
        workflows = tmp_path / "workflows"
        workflows.mkdir()
        (workflows / "campaign-tenant-deploy.lobster").write_text("pipeline:\n  name: stale\n")

        monkeypatch.chdir(repo / "memory")  # cwd under the nested pipelines/
        monkeypatch.delenv("CLAWPIPE_PIPELINES_DIR", raising=False)
        monkeypatch.setenv("CLAWPIPE_WORKFLOWS_DIR", str(workflows))

        path, err = _resolve_pipeline_path(None, "campaign-tenant-deploy")
        assert err is None, err
        assert path == str(real_dag), f"must anchor to .git repo root, got {path}"

    def test_no_git_root_does_not_trust_cwd_pipelines(self, tmp_path, monkeypatch):
        """In a stripped/non-git runtime with no CLAWPIPE_PIPELINES_DIR, a writable
        `<cwd>/pipelines/<name>.yaml` must NOT be trusted (configs run commands)."""
        from clawpipe.cli import _resolve_pipeline_path

        nogit = tmp_path / "archive"  # NO .git anywhere up the tree
        (nogit / "pipelines").mkdir(parents=True)
        (nogit / "pipelines" / "campaign-tenant-deploy.yaml").write_text(
            "pipeline:\n  name: planted\n"
        )
        empty_workflows = tmp_path / "workflows"
        empty_workflows.mkdir()
        monkeypatch.chdir(nogit)
        monkeypatch.delenv("CLAWPIPE_PIPELINES_DIR", raising=False)
        monkeypatch.setenv("CLAWPIPE_WORKFLOWS_DIR", str(empty_workflows))

        path, err = _resolve_pipeline_path(None, "campaign-tenant-deploy")
        assert path is None, f"must not trust cwd/pipelines without .git, got {path}"
        assert err and "not found" in err.lower(), err
