"""ClawPipe gateway plugin — thin adapter from OpenClaw tool calls to Python API."""

from __future__ import annotations

from typing import Any

from clawpipe.runner import PipelineRunner
from clawpipe.watchdog import check_stalled

DEFAULT_RUNS_DIR = "/tmp/clawpipe-runs"


def handle_tool_call(payload: dict[str, Any]) -> dict[str, Any]:
    """Handle an OpenClaw tool call and return a JSON-serializable response dict.

    Args:
        payload: Dict with fields:
            - action: "run" | "resume" | "show" | "lessons" | "watch"
            - config_path: path to pipeline YAML (required for most actions)
            - pipeline_id: run identifier (optional for run, required for others)
            - args: dict of template variables forwarded to runner.run() (optional)
            - target_url, url, tenant_id: convenience top-level keys merged into args
            - approved: bool for resume action (optional)

    Returns:
        JSON-serializable dict with at minimum a "status" field.
    """
    try:
        action = payload.get("action")

        if action == "run":
            config_path = payload.get("config_path")
            pipeline_id = payload.get("pipeline_id")
            # Merge nested args dict with top-level convenience keys (caller wins)
            args: dict[str, Any] = dict(payload.get("args") or {})
            for k in ("target_url", "url", "tenant_id"):
                if k in payload and k not in args:
                    args[k] = payload[k]
            runner = PipelineRunner(config_path)
            envelope = runner.run(pipeline_id, args=args if args else None)
            return envelope.model_dump(exclude_none=True)

        elif action == "resume":
            config_path = payload.get("config_path")
            pipeline_id = payload.get("pipeline_id")
            approved = payload.get("approved")
            runner = PipelineRunner(config_path)
            envelope = runner.resume(
                pipeline_id,
                approved=approved,
                stage_result=payload.get("stage_result"),
                stage_error=payload.get("stage_error"),
                cost=payload.get("cost"),
            )
            return envelope.model_dump(exclude_none=True)

        elif action == "show":
            config_path = payload.get("config_path")
            pipeline_id = payload.get("pipeline_id")
            runner = PipelineRunner(config_path)
            return runner.show(pipeline_id)

        elif action == "lessons":
            config_path = payload.get("config_path")
            pipeline_id = payload.get("pipeline_id")
            runner = PipelineRunner(config_path)
            return runner.lessons_summary(pipeline_id)

        elif action == "watch":
            runs_dir = payload.get("runs_dir", DEFAULT_RUNS_DIR)
            reports = check_stalled(runs_dir)
            return {
                "status": "ok",
                "stall_reports": [r.to_dict() for r in reports],
            }

        else:
            return {"status": "error", "error": f"Unknown action: {action}"}

    except KeyboardInterrupt:
        raise
    except BaseException as e:
        return {"status": "error", "error": str(e)}
