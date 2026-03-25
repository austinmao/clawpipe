"""ClawPipe CLI — argparse-based entry point for pipeline orchestration."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Optional


def _output(data: dict, as_json: bool) -> None:
    """Print data as JSON or human-readable text."""
    if as_json:
        print(json.dumps(data))
    else:
        status = data.get("status", "unknown")
        if status == "error":
            print(f"Error: {data.get('error', 'unknown error')}", file=sys.stderr)
        else:
            print(json.dumps(data, indent=2))


def _error_json(error: str, code: Optional[str] = None) -> dict:
    d: dict = {"status": "error", "error": error}
    if code:
        d["code"] = code
    return d


def cmd_run(args: argparse.Namespace) -> int:
    """Execute: clawpipe run --config <path> [--pipeline-id <id>] [--json]"""
    from pathlib import Path

    config_path = args.config

    # Validate config exists
    if not Path(config_path).exists():
        data = _error_json(f"Config file not found: {config_path}", "CONFIG_NOT_FOUND")
        if args.json:
            print(json.dumps(data))
        else:
            print(f"Error: Config file not found: {config_path}", file=sys.stderr)
        return 1

    from clawpipe.runner import PipelineRunner

    runner = PipelineRunner(config_path)
    try:
        envelope = runner.run(
            pipeline_id=args.pipeline_id,
            args={},
        )
        data = envelope.model_dump(exclude_none=True)
        _output(data, args.json)
        return 0 if envelope.status in ("ok", "needs_approval") else 1
    except Exception as e:
        data = _error_json(str(e))
        _output(data, args.json)
        return 1


def cmd_show(args: argparse.Namespace) -> int:
    """Execute: clawpipe show --pipeline-id <id> [--config <path>] [--json]"""
    config_path = getattr(args, "config", None)
    pipeline_id = args.pipeline_id

    if not config_path:
        data = _error_json("No config specified. Use --config to specify the pipeline config file.")
        _output(data, args.json)
        return 1

    from pathlib import Path

    if not Path(config_path).exists():
        data = _error_json(f"Config file not found: {config_path}", "CONFIG_NOT_FOUND")
        _output(data, args.json)
        return 1

    from clawpipe.runner import PipelineRunner

    runner = PipelineRunner(config_path)
    try:
        data = runner.show(pipeline_id)
        _output(data, args.json)
        return 0 if data.get("status") == "ok" else 1
    except Exception as e:
        data = _error_json(str(e))
        _output(data, args.json)
        return 1


def cmd_resume(args: argparse.Namespace) -> int:
    """Execute: clawpipe resume --pipeline-id <id> [--config <path>] [--approved|--rejected] [--json]"""
    config_path = getattr(args, "config", None)
    pipeline_id = args.pipeline_id

    if not config_path:
        data = _error_json("No config specified. Use --config to specify the pipeline config file.")
        _output(data, args.json)
        return 1

    from pathlib import Path

    if not Path(config_path).exists():
        data = _error_json(f"Config file not found: {config_path}", "CONFIG_NOT_FOUND")
        _output(data, args.json)
        return 1

    from clawpipe.runner import PipelineRunner

    approved: Optional[bool] = None
    if getattr(args, "approved", False):
        approved = True
    elif getattr(args, "rejected", False):
        approved = False

    runner = PipelineRunner(config_path)
    try:
        envelope = runner.resume(pipeline_id, approved=approved)
        data = envelope.model_dump(exclude_none=True)
        _output(data, args.json)
        return 0 if envelope.status in ("ok", "needs_approval") else 1
    except Exception as e:
        data = _error_json(str(e))
        _output(data, args.json)
        return 1


def cmd_watch(args: argparse.Namespace) -> int:
    """Execute: clawpipe watch [--runs-dir <dir>] [--json]"""
    runs_dir = getattr(args, "runs_dir", None) or "/tmp/clawpipe-runs"

    from clawpipe.watchdog import check_stalled

    try:
        reports = check_stalled(runs_dir)
        data = {
            "status": "ok",
            "stalled_count": len(reports),
            "stalled": [r.to_dict() for r in reports],
        }
        _output(data, args.json)
        return 0
    except Exception as e:
        data = _error_json(str(e))
        _output(data, args.json)
        return 1


def cmd_lessons(args: argparse.Namespace) -> int:
    """Execute: clawpipe lessons --pipeline-id <id> [--config <path>] [--json]"""
    config_path = getattr(args, "config", None)
    pipeline_id = args.pipeline_id

    if not config_path:
        data = _error_json("No config specified. Use --config to specify the pipeline config file.")
        _output(data, args.json)
        return 1

    from pathlib import Path

    if not Path(config_path).exists():
        data = _error_json(f"Config file not found: {config_path}", "CONFIG_NOT_FOUND")
        _output(data, args.json)
        return 1

    from clawpipe.runner import PipelineRunner

    runner = PipelineRunner(config_path)
    try:
        data = runner.lessons_summary(pipeline_id)
        _output(data, args.json)
        return 0
    except Exception as e:
        data = _error_json(str(e))
        _output(data, args.json)
        return 1


def cmd_factory(args: argparse.Namespace) -> int:
    """Execute: clawpipe factory --intent <text> [--modify <text>] [--json]"""
    from clawpipe.factory import generate_config, parse_intent, query_skill_catalog, decompose_stages
    try:
        parsed = parse_intent(args.intent)
        skills = query_skill_catalog(parsed.get("domain", "general"))
        stages = decompose_stages(parsed, skills)
        config = generate_config(args.intent, stages, skills)
        data = {"status": "ok", "config": config, "stages": len(stages)}
        _output(data, args.json)
        return 0
    except Exception as e:
        _output(_error_json(str(e)), args.json)
        return 1


def cmd_goals(args: argparse.Namespace) -> int:
    """Execute: clawpipe goals --config <path> [--last-n N] [--json]"""
    from pathlib import Path
    if not Path(args.config).exists():
        _output(_error_json(f"Config not found: {args.config}", "CONFIG_NOT_FOUND"), args.json)
        return 1
    from clawpipe.config import load_config
    from clawpipe.goals import load_goals
    try:
        config = load_config(args.config)
        goals = load_goals(config)
        data = {"status": "ok", "goals": [g.model_dump() for g in goals], "count": len(goals)}
        _output(data, args.json)
        return 0
    except Exception as e:
        _output(_error_json(str(e)), args.json)
        return 1


def cmd_trigger(args: argparse.Namespace) -> int:
    """Execute: clawpipe trigger --action <action> [--config <path>] [--json]"""
    action = args.action
    try:
        if action == "list":
            if not args.config:
                _output(_error_json("--config required for list"), args.json)
                return 1
            from pathlib import Path
            from clawpipe.config import load_config
            config = load_config(args.config)
            trigger = config.trigger
            data = {"status": "ok", "trigger": trigger.model_dump() if trigger else None}
            _output(data, args.json)
        elif action == "fire":
            import json as json_mod
            event_data = json_mod.loads(args.event_data) if args.event_data else {}
            data = {"status": "ok", "action": "fire", "event_data": event_data}
            _output(data, args.json)
        else:
            data = {"status": "ok", "action": action}
            _output(data, args.json)
        return 0
    except Exception as e:
        _output(_error_json(str(e)), args.json)
        return 1


def cmd_rubric_gen(args: argparse.Namespace) -> int:
    """Execute: clawpipe rubric-gen --config <path> [--stage <name>] [--json]"""
    from pathlib import Path
    if not Path(args.config).exists():
        _output(_error_json(f"Config not found: {args.config}", "CONFIG_NOT_FOUND"), args.json)
        return 1
    from clawpipe.config import load_config
    from clawpipe.rubric_gen import generate_rubric_candidate
    try:
        config = load_config(args.config)
        stage_name = args.stage or config.stages[0].name
        candidate = generate_rubric_candidate(
            pipeline_name=config.pipeline.name,
            stage_name=stage_name,
            description=f"Auto-generated rubric for stage {stage_name}",
        )
        data = {"status": "ok", "candidate": candidate.model_dump()}
        _output(data, args.json)
        return 0
    except Exception as e:
        _output(_error_json(str(e)), args.json)
        return 1


def cmd_agent_card(args: argparse.Namespace) -> int:
    """Execute: clawpipe agent-card [--json]"""
    from clawpipe.agent_card import get_agent_card
    try:
        card = get_agent_card()
        _output(card, args.json)
        return 0
    except Exception as e:
        _output(_error_json(str(e)), args.json)
        return 1


def cmd_learning(args: argparse.Namespace) -> int:
    """Execute: clawpipe learning --effectiveness --pipeline-type <name> [--json]"""
    from pathlib import Path

    if args.effectiveness:
        from clawpipe.lessons import measure_priming_effectiveness

        runs_dir = Path(args.runs_dir)
        result = measure_priming_effectiveness(runs_dir, args.pipeline_type)
        data = {"status": "ok", **result.model_dump()}
        _output(data, args.json)
        return 0

    data = _error_json("No action specified. Use --effectiveness.")
    _output(data, args.json)
    return 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="clawpipe",
        description="Config-driven pipeline orchestration engine for OpenClaw.",
    )
    parser.add_argument(
        "--version", "-v",
        action="version",
        version="%(prog)s 0.5.0",
    )

    subparsers = parser.add_subparsers(dest="subcommand")

    # ── run ──────────────────────────────────────────────────────────────────
    run_p = subparsers.add_parser("run", help="Execute a pipeline")
    run_p.add_argument("--config", "-c", required=True, help="Path to pipeline YAML config")
    run_p.add_argument("--pipeline-id", default=None, help="Unique run identifier (auto-generated if omitted)")
    run_p.add_argument("--json", action="store_true", help="Output result as JSON")
    run_p.add_argument("--reasoning-mode", default=None, choices=["simple", "standard", "extended", "auto"],
                       help="Override default reasoning mode for all stages (v0.2.0)")
    run_p.set_defaults(func=cmd_run)

    # ── show ─────────────────────────────────────────────────────────────────
    show_p = subparsers.add_parser("show", help="Show pipeline run status")
    show_p.add_argument("--pipeline-id", required=True, help="Pipeline run identifier")
    show_p.add_argument("--config", "-c", default=None, help="Path to pipeline YAML config")
    show_p.add_argument("--json", action="store_true", help="Output result as JSON")
    show_p.set_defaults(func=cmd_show)

    # ── resume ───────────────────────────────────────────────────────────────
    resume_p = subparsers.add_parser("resume", help="Resume a paused or failed pipeline")
    resume_p.add_argument("--pipeline-id", required=True, help="Pipeline run identifier")
    resume_p.add_argument("--config", "-c", default=None, help="Path to pipeline YAML config")
    resume_p.add_argument("--approved", action="store_true", help="Approve a pending approval gate")
    resume_p.add_argument("--rejected", action="store_true", help="Reject a pending approval gate")
    resume_p.add_argument("--json", action="store_true", help="Output result as JSON")
    resume_p.set_defaults(func=cmd_resume)

    # ── watch ────────────────────────────────────────────────────────────────
    watch_p = subparsers.add_parser("watch", help="Watch for stalled pipelines")
    watch_p.add_argument("--runs-dir", default="/tmp/clawpipe-runs", help="Directory of pipeline runs")
    watch_p.add_argument("--json", action="store_true", help="Output result as JSON")
    watch_p.set_defaults(func=cmd_watch)

    # ── lessons ──────────────────────────────────────────────────────────────
    lessons_p = subparsers.add_parser("lessons", help="Show lessons extracted from a pipeline run")
    lessons_p.add_argument("--pipeline-id", required=True, help="Pipeline run identifier")
    lessons_p.add_argument("--config", "-c", default=None, help="Path to pipeline YAML config")
    lessons_p.add_argument("--json", action="store_true", help="Output result as JSON")
    lessons_p.set_defaults(func=cmd_lessons)

    # ── factory (v0.3.0) ────────────────────────────────────────────────────
    factory_p = subparsers.add_parser("factory", help="Generate pipeline config from intent")
    factory_p.add_argument("--intent", required=True, help="Natural language intent description")
    factory_p.add_argument("--modify", default=None, help="Modification to apply to existing template")
    factory_p.add_argument("--template-id", default=None, help="Existing template to modify")
    factory_p.add_argument("--json", action="store_true", help="Output result as JSON")
    factory_p.set_defaults(func=cmd_factory)

    # ── goals (v0.3.0) ─────────────────────────────────────────────────────
    goals_p = subparsers.add_parser("goals", help="Query goal achievement for a pipeline type")
    goals_p.add_argument("--config", "-c", required=True, help="Path to pipeline YAML config")
    goals_p.add_argument("--last-n", type=int, default=10, help="Number of recent runs to analyze")
    goals_p.add_argument("--json", action="store_true", help="Output result as JSON")
    goals_p.set_defaults(func=cmd_goals)

    # ── trigger (v0.3.0) ───────────────────────────────────────────────────
    trigger_p = subparsers.add_parser("trigger", help="Manage event-driven triggers")
    trigger_p.add_argument("--action", required=True, choices=["list", "enable", "disable", "fire"],
                           help="Trigger management action")
    trigger_p.add_argument("--config", "-c", default=None, help="Path to pipeline YAML config")
    trigger_p.add_argument("--event-data", default=None, help="JSON event payload for fire action")
    trigger_p.add_argument("--json", action="store_true", help="Output result as JSON")
    trigger_p.set_defaults(func=cmd_trigger)

    # ── rubric-gen (v0.3.0) ────────────────────────────────────────────────
    rubric_gen_p = subparsers.add_parser("rubric-gen", help="Auto-generate rubric from pipeline config")
    rubric_gen_p.add_argument("--config", "-c", required=True, help="Path to pipeline YAML config")
    rubric_gen_p.add_argument("--stage", default=None, help="Stage name to generate rubric for")
    rubric_gen_p.add_argument("--json", action="store_true", help="Output result as JSON")
    rubric_gen_p.set_defaults(func=cmd_rubric_gen)

    # ── agent-card (v0.5.0) ────────────────────────────────────────────────
    agent_card_p = subparsers.add_parser("agent-card", help="Display Agent Card (Google ADK format)")
    agent_card_p.add_argument("--json", action="store_true", help="Output result as JSON")
    agent_card_p.set_defaults(func=cmd_agent_card)

    # ── learning (v0.5.0) ─────────────────────────────────────────────────
    learning_p = subparsers.add_parser("learning", help="Learning effectiveness analysis")
    learning_p.add_argument("--effectiveness", action="store_true", help="Measure priming effectiveness")
    learning_p.add_argument("--pipeline-type", required=True, help="Pipeline type to analyze")
    learning_p.add_argument("--runs-dir", default="/tmp/clawpipe-runs", help="Directory of pipeline runs")
    learning_p.add_argument("--json", action="store_true", help="Output result as JSON")
    learning_p.set_defaults(func=cmd_learning)

    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.subcommand is None:
        parser.print_help()
        return 0

    if not hasattr(args, "func"):
        parser.print_help(sys.stderr)
        return 1

    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
