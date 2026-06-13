"""YAML config loader for ClawPipe pipelines.

Handles: file loading, Pydantic validation, cycle detection, template sanitization.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Optional

import yaml

from clawpipe.models import PipelineConfig

# ---------------------------------------------------------------------------
# Template / path sanitization
# ---------------------------------------------------------------------------

# Characters allowed in resolved template variable values and in literal path segments
_SAFE_PATH_CHARS_RE = re.compile(r"^[a-zA-Z0-9/_.\-]*$")

# Detect shell metacharacters that must be rejected anywhere in a path value
_SHELL_METACHAR_RE = re.compile(r"[;|&`$]")

# Matches ${varname} references in template strings
_TEMPLATE_VAR_RE = re.compile(r"\$\{([^}]+)\}")


def _sanitize_path_value(value: str, context: str = "") -> None:
    """Raise ValueError if the path value contains shell metacharacters."""
    if _SHELL_METACHAR_RE.search(value):
        raise ValueError(
            f"Forbidden metacharacter in path value{' for ' + context if context else ''}: {value!r}. "
            "Path values must not contain shell metacharacters (;, |, &, `, $)."
        )


def _resolve_template(template: str, vars: dict[str, str]) -> str:
    """Resolve ${varname} references in a template string.

    Substitutions happen in a single pass; unresolved references are left as-is.
    """
    def _replace(match: re.Match) -> str:
        var_name = match.group(1)
        return vars.get(var_name, match.group(0))

    return _TEMPLATE_VAR_RE.sub(_replace, template)


def _resolve_paths(
    paths: dict[str, str],
    pipeline_id: Optional[str],
    args: Optional[dict[str, Any]] = None,
) -> dict[str, str]:
    """Resolve path templates in-order.

    Paths may reference ${pipeline_id} and earlier-defined path keys via ${key}.
    Returns a new dict with all resolvable templates substituted.
    Raises ValueError if any resolved value contains shell metacharacters.
    """
    # First pass: reject raw metacharacters in the original (unresolved) values
    for key, raw_value in paths.items():
        # Strip out valid ${...} references before checking for bare metacharacters
        stripped = _TEMPLATE_VAR_RE.sub("", raw_value)
        if _SHELL_METACHAR_RE.search(stripped):
            raise ValueError(
                f"Sanitization error: forbidden metacharacter in path '{key}' value: {raw_value!r}. "
                "Values must not contain shell metacharacters (;, |, &, `, $)."
            )
        # Bare $ not inside ${...} is also forbidden
        if "$" in stripped:
            raise ValueError(
                f"Sanitization error: bare '$' in path '{key}' value: {raw_value!r}. "
                "Only ${varname} template references are permitted."
            )

    # Build resolution context: earlier keys + pipeline_id
    resolved: dict[str, str] = {}
    base_vars: dict[str, str] = {}
    if pipeline_id:
        base_vars["pipeline_id"] = pipeline_id
    if args:
        for key, value in args.items():
            if isinstance(value, (str, int, float)):
                base_vars[key] = str(value)

    for key, raw_value in paths.items():
        resolve_vars = {**base_vars, **resolved}
        value = _resolve_template(raw_value, resolve_vars)
        resolved[key] = value

    return resolved


# ---------------------------------------------------------------------------
# Cycle detection
# ---------------------------------------------------------------------------


def _detect_cycles(stages: list) -> None:
    """DFS-based topological sort to detect dependency cycles.

    Raises ValueError with 'cycle' in the message if a cycle is found.
    """
    stage_names = {s.name for s in stages}
    adj: dict[str, list[str]] = {s.name: list(s.depends_on) for s in stages}

    # Validate that all depends_on references exist
    for stage in stages:
        for dep in stage.depends_on:
            if dep not in stage_names:
                raise ValueError(
                    f"Stage '{stage.name}' depends_on unknown stage '{dep}'"
                )

    # Three-color DFS: 0=unvisited, 1=in-progress, 2=done
    color: dict[str, int] = {name: 0 for name in stage_names}
    path: list[str] = []

    def dfs(node: str) -> None:
        color[node] = 1
        path.append(node)
        for neighbor in adj[node]:
            if color[neighbor] == 1:
                # Found a back edge — cycle detected
                cycle_start = path.index(neighbor)
                cycle_nodes = " → ".join(path[cycle_start:] + [neighbor])
                raise ValueError(f"Dependency cycle detected: {cycle_nodes}")
            if color[neighbor] == 0:
                dfs(neighbor)
        path.pop()
        color[node] = 2

    for name in stage_names:
        if color[name] == 0:
            dfs(name)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def load_config(
    config_path: str | Path,
    pipeline_id: Optional[str] = None,
    args: Optional[dict[str, Any]] = None,
) -> PipelineConfig:
    """Load, validate, and return a PipelineConfig from a YAML file.

    Args:
        config_path: Path to the pipeline.yaml file.
        pipeline_id: Optional run ID; used to resolve ${pipeline_id} in path templates.
        args: Optional additional template variables (currently unused, reserved).

    Raises:
        FileNotFoundError: If the config file does not exist.
        ValueError: If the config is empty, missing required keys, has duplicate stages,
                    contains dependency cycles, or path values contain shell metacharacters.
        pydantic.ValidationError: If the config fails Pydantic schema validation.
    """
    path = Path(config_path)
    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {config_path}")

    with open(path) as f:
        raw: Any = yaml.safe_load(f)

    if not raw:
        raise ValueError(f"Empty pipeline config: {config_path}")

    if not isinstance(raw, dict):
        raise ValueError(f"Invalid pipeline config (expected mapping): {config_path}")

    if "pipeline" not in raw:
        raise ValueError(
            f"Config missing required 'pipeline' key: {config_path}"
        )

    args = args or {}

    # Backward-compat: old templates use phases:{name:{stages:[]}} format.
    # Flatten to top-level stages list if present and stages key absent.
    if "phases" in raw and "stages" not in raw:
        raw = dict(raw)
        flat_stages: list = []
        for _phase_name, phase_body in (raw.get("phases") or {}).items():
            if isinstance(phase_body, dict):
                for stage in phase_body.get("stages", []):
                    flat_stages.append(stage)
        raw["stages"] = flat_stages
    # Backward-compat: pipeline.version was not required before 0.6.0
    if isinstance(raw.get("pipeline"), dict) and "version" not in raw["pipeline"]:
        raw = dict(raw)
        raw["pipeline"] = dict(raw["pipeline"], version="1.0")
    # Backward-compat: paths was implicit empty dict
    if "paths" not in raw:
        raw = dict(raw)
        raw["paths"] = {}

    # Normalize skill names: slashes not allowed, replace with hyphens.
    #
    # NOTE: output_contract is intentionally left untouched. StageConfig.output_contract
    # is Optional[Any], so an inline contract dict ({required_keys, rubric, pass_score})
    # is preserved and enforced by the runner's _verify_output_contract. Earlier code
    # flattened the dict to a comma-joined string here, which silently disabled
    # required_keys enforcement (the runner then mis-read the string as a file path).
    if "stages" in raw:
        migrated: list = []
        for stage in raw["stages"]:
            if isinstance(stage, dict):
                stage = dict(stage)
                # Drop an empty inline contract so it doesn't masquerade as a file path.
                oc = stage.get("output_contract")
                if isinstance(oc, dict) and not (
                    oc.get("required_keys") or oc.get("rubric") or oc.get("pass_score")
                ):
                    stage["output_contract"] = None
                if isinstance(stage.get("skill"), str) and "/" in stage["skill"]:
                    stage["skill"] = stage["skill"].replace("/", "-")
            migrated.append(stage)
        raw = dict(raw)
        raw["stages"] = migrated

    full_dag = raw.get("full_dag")
    wants_full_dag = (
        isinstance(full_dag, dict)
        and (
            args.get("mode") == "full_dag"
            or ("tenant_root" in args and "slug" not in args)
        )
    )
    if wants_full_dag:
        full_dag_stages = full_dag.get("stages")
        if not isinstance(full_dag_stages, list) or not full_dag_stages:
            raise ValueError("full_dag selected but full_dag.stages is empty")
        raw = dict(raw)
        raw["stages"] = full_dag_stages

    # Transform phases → flat stages if the template uses the phases-grouped format.
    # Templates may organize stages under named phases (discovery, extraction, etc.)
    # for readability; the runner only needs a flat ordered list.
    if "phases" in raw and "stages" not in raw:
        raw = dict(raw)
        all_stages: list[Any] = []
        for phase_data in raw["phases"].values():
            if isinstance(phase_data, dict):
                all_stages.extend(phase_data.get("stages", []))
        raw["stages"] = all_stages

    # Add defaults for fields that templates commonly omit.
    if "paths" not in raw:
        raw = dict(raw)
        raw["paths"] = {}

    # Ensure pipeline block has a version (required by PipelineBlock).
    pipeline_block = raw.get("pipeline")
    if isinstance(pipeline_block, dict) and "version" not in pipeline_block:
        raw = dict(raw)
        raw["pipeline"] = {**pipeline_block, "version": "1.0.0"}

    # Build the Pydantic model — this runs StageConfig and PipelineConfig validators
    config = PipelineConfig(**raw)

    # Cycle detection on the validated stage graph
    _detect_cycles(config.stages)

    # Path template resolution + sanitization
    resolved_paths = _resolve_paths(config.paths, pipeline_id, args)
    # Return a new config with resolved paths (model_copy for immutability)
    config = config.model_copy(update={"paths": resolved_paths})

    return config
