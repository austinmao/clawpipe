"""MCP server for ClawPipe — exposes pipeline tools via FastMCP.

If FastMCP is not installed, main() prints an error and exits.
"""

from __future__ import annotations

import sys

try:
    from fastmcp import FastMCP
except ImportError:
    FastMCP = None  # type: ignore[assignment,misc]


def _create_server() -> FastMCP:
    """Create and configure the ClawPipe MCP server with all tools registered."""
    if FastMCP is None:
        raise RuntimeError("FastMCP is not installed. Install with: pip install 'clawpipe[mcp]'")

    mcp = FastMCP("clawpipe")

    @mcp.tool()
    def run(config: str, pipeline_id: str | None = None, json_output: bool = True) -> str:
        """Execute a pipeline from a YAML config file."""
        from clawpipe.cli import build_parser, cmd_run

        parser = build_parser()
        argv = ["run", "--config", config, "--json"]
        if pipeline_id:
            argv.extend(["--pipeline-id", pipeline_id])
        args = parser.parse_args(argv)
        import contextlib
        import io

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cmd_run(args)
        return buf.getvalue()

    @mcp.tool()
    def show(pipeline_id: str, config: str) -> str:
        """Show the status of a pipeline run."""
        from clawpipe.cli import build_parser, cmd_show

        parser = build_parser()
        argv = ["show", "--pipeline-id", pipeline_id, "--config", config, "--json"]
        args = parser.parse_args(argv)
        import contextlib
        import io

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cmd_show(args)
        return buf.getvalue()

    @mcp.tool()
    def resume(pipeline_id: str, config: str, approved: bool = False) -> str:
        """Resume a paused or failed pipeline run."""
        from clawpipe.cli import build_parser, cmd_resume

        parser = build_parser()
        argv = ["resume", "--pipeline-id", pipeline_id, "--config", config, "--json"]
        if approved:
            argv.append("--approved")
        args = parser.parse_args(argv)
        import contextlib
        import io

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cmd_resume(args)
        return buf.getvalue()

    @mcp.tool()
    def goals(config: str, last_n: int = 10) -> str:
        """Query goal achievement for a pipeline type."""
        from clawpipe.cli import build_parser, cmd_goals

        parser = build_parser()
        argv = ["goals", "--config", config, "--last-n", str(last_n), "--json"]
        args = parser.parse_args(argv)
        import contextlib
        import io

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cmd_goals(args)
        return buf.getvalue()

    @mcp.tool()
    def factory(intent: str) -> str:
        """Generate a pipeline config from natural language intent."""
        from clawpipe.cli import build_parser, cmd_factory

        parser = build_parser()
        argv = ["factory", "--intent", intent, "--json"]
        args = parser.parse_args(argv)
        import contextlib
        import io

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cmd_factory(args)
        return buf.getvalue()

    return mcp


def main(argv: list[str] | None = None) -> None:
    """Entry point for the clawpipe-mcp console script.

    Supports ``--transport http`` with ``--port <N>`` for HTTP mode.
    Default transport is STDIO.
    """
    import argparse

    parser = argparse.ArgumentParser(
        prog="clawpipe-mcp",
        description="ClawPipe MCP server — exposes pipeline tools via FastMCP.",
    )
    parser.add_argument(
        "--transport",
        choices=["stdio", "http"],
        default="stdio",
        help="Transport mode (default: stdio)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8000,
        help="Port for HTTP transport (default: 8000)",
    )
    args = parser.parse_args(argv)

    if FastMCP is None:
        print(
            "Error: FastMCP is not installed. "
            "Install with: pip install 'clawpipe[mcp]'",
            file=sys.stderr,
        )
        sys.exit(1)

    server = _create_server()
    if args.transport == "http":
        server.run(transport="http", host="127.0.0.1", port=args.port)
    else:
        server.run(transport="stdio")


if __name__ == "__main__":
    main()
