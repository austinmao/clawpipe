"""Stage env ``${var}`` substitution (spec-176, codex-gate Pass 2 HIGH-1).

Stage ``env:`` values carrying ``${var}`` placeholders must be resolved
from template variables / caller args before the stage process spawns —
previously they were copied verbatim, so ``DESIGN_INTENSITY:
"${design_intensity}"`` reached the stage as the literal placeholder
string and the intensity dial never worked at runtime.

Env values must NOT be shell-quoted (unlike command substitution): a
quoted env value would embed literal quote characters in the payload.
"""
from __future__ import annotations

import pytest

from clawpipe.runner import _resolve_env_value


class TestResolveEnvValue:
    def test_resolves_arg_placeholder(self) -> None:
        out = _resolve_env_value(
            "${design_intensity}", {}, {"design_intensity": "bold"}, "pid-1"
        )
        assert out == "bold"

    def test_caller_arg_value_passes_through_unquoted(self) -> None:
        # No shlex quoting — env values must stay raw even with spaces
        out = _resolve_env_value(
            "${greeting}", {}, {"greeting": "hello world"}, "pid-1"
        )
        assert out == "hello world"
        assert "'" not in out and '"' not in out

    def test_resolves_path_placeholder(self) -> None:
        out = _resolve_env_value(
            "${artifacts}/out.json", {"artifacts": "/tmp/run/artifacts"}, {}, "pid-1"
        )
        assert out == "/tmp/run/artifacts/out.json"

    def test_resolves_pipeline_id(self) -> None:
        out = _resolve_env_value("run-${pipeline_id}", {}, {}, "abc123")
        assert out == "run-abc123"

    def test_plain_value_unchanged(self) -> None:
        assert _resolve_env_value("bold", {}, {"design_intensity": "x"}, "p") == "bold"

    def test_empty_value_unchanged(self) -> None:
        assert _resolve_env_value("", {}, {}, "p") == ""

    def test_unknown_placeholder_left_verbatim(self) -> None:
        # Unknown vars stay literal — downstream contract lint catches them
        out = _resolve_env_value("${nope}", {}, {"other": "x"}, "p")
        assert out == "${nope}"

    def test_paths_and_args_both_applied(self) -> None:
        out = _resolve_env_value(
            "${artifacts}:${design_intensity}",
            {"artifacts": "/a"},
            {"design_intensity": "restrained"},
            "p",
        )
        assert out == "/a:restrained"

    def test_non_string_args_coerced(self) -> None:
        out = _resolve_env_value("${count}", {}, {"count": 3}, "p")
        assert out == "3"


class TestEnvMergeUsesSubstitution:
    """The three runner env-merge sites must route through _resolve_env_value."""

    def test_all_env_merge_sites_call_resolver(self) -> None:
        import inspect

        import clawpipe.runner as runner_mod

        src = inspect.getsource(runner_mod)
        # Definition + three stage-env merge sites (sequential, parallel, skill)
        assert src.count("_resolve_env_value(") >= 4, (
            "Expected the env resolver to be defined and used at the three "
            "stage-env merge sites (sequential, parallel, skill)."
        )


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
