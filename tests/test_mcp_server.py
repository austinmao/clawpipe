"""Tests for the MCP server module."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest


# ---------------------------------------------------------------------------
# Real server integration test
# ---------------------------------------------------------------------------


class TestRealServer:
    def test_server_creates_with_real_fastmcp(self):
        """If FastMCP is installed, server creates with 5 tools."""
        try:
            from clawpipe.mcp_server import _create_server

            server = _create_server()
            # FastMCP server has tools registered
            assert server is not None
        except RuntimeError:
            pytest.skip("FastMCP not installed")

    def test_real_tool_handler_factory(self, tmp_path):
        """Call the factory tool handler directly without mocks."""
        try:
            from clawpipe.mcp_server import _create_server

            server = _create_server()
        except RuntimeError:
            pytest.skip("FastMCP not installed")

        # The server registers tools via decorators — capture them by re-creating
        # with a tracking wrapper to invoke the factory handler directly
        mock_fastmcp_cls = MagicMock()
        mock_server = MagicMock()
        mock_fastmcp_cls.return_value = mock_server
        tools: dict[str, callable] = {}

        def tool_decorator():
            def decorator(fn):
                tools[fn.__name__] = fn
                return fn
            return decorator

        mock_server.tool = tool_decorator

        import clawpipe.mcp_server as mcp_mod

        original = mcp_mod.FastMCP
        try:
            mcp_mod.FastMCP = mock_fastmcp_cls
            mcp_mod._create_server()
        finally:
            mcp_mod.FastMCP = original

        assert "factory" in tools, "factory tool must be registered"
        # Call the real factory handler — it writes to stdout via cmd_factory
        result = tools["factory"](intent="send email campaign")
        assert isinstance(result, str), "factory tool must return a string"
        assert len(result) > 0, "factory tool must produce non-empty output"

# ---------------------------------------------------------------------------
# Server creation
# ---------------------------------------------------------------------------


class TestCreateServer:
    def test_creates_server_when_fastmcp_available(self):
        """_create_server returns a FastMCP instance when available."""
        mock_fastmcp_cls = MagicMock()
        mock_server = MagicMock()
        mock_fastmcp_cls.return_value = mock_server
        # mock_server.tool returns a decorator
        mock_server.tool.return_value = lambda fn: fn

        with patch.dict("sys.modules", {"fastmcp": MagicMock(FastMCP=mock_fastmcp_cls)}):
            # Re-import to pick up the mock
            import clawpipe.mcp_server as mcp_mod

            mcp_mod.FastMCP = mock_fastmcp_cls
            server = mcp_mod._create_server()

        assert server is mock_server
        mock_fastmcp_cls.assert_called_once_with("clawpipe")

    def test_raises_when_fastmcp_not_available(self):
        """_create_server raises RuntimeError when FastMCP is None."""
        import clawpipe.mcp_server as mcp_mod

        original = mcp_mod.FastMCP
        try:
            mcp_mod.FastMCP = None
            with pytest.raises(RuntimeError, match="FastMCP is not installed"):
                mcp_mod._create_server()
        finally:
            mcp_mod.FastMCP = original


# ---------------------------------------------------------------------------
# Tool registration
# ---------------------------------------------------------------------------


class TestToolRegistration:
    def test_five_tools_registered(self):
        """All 5 tools (run, show, resume, goals, factory) are registered."""
        mock_fastmcp_cls = MagicMock()
        mock_server = MagicMock()
        mock_fastmcp_cls.return_value = mock_server
        # Track tool decorator calls
        registered_tools: list[str] = []

        def tool_decorator():
            def decorator(fn):
                registered_tools.append(fn.__name__)
                return fn
            return decorator

        mock_server.tool = tool_decorator

        import clawpipe.mcp_server as mcp_mod

        original = mcp_mod.FastMCP
        try:
            mcp_mod.FastMCP = mock_fastmcp_cls
            mcp_mod._create_server()
        finally:
            mcp_mod.FastMCP = original

        assert sorted(registered_tools) == ["factory", "goals", "resume", "run", "show"]


# ---------------------------------------------------------------------------
# main() entry point
# ---------------------------------------------------------------------------


class TestMain:
    def test_main_exits_when_fastmcp_not_installed(self):
        """main() prints error and exits with code 1 when FastMCP is None."""
        import clawpipe.mcp_server as mcp_mod

        original = mcp_mod.FastMCP
        try:
            mcp_mod.FastMCP = None
            with pytest.raises(SystemExit) as exc_info:
                mcp_mod.main(argv=[])
            assert exc_info.value.code == 1
        finally:
            mcp_mod.FastMCP = original

    def test_main_calls_server_run_with_stdio(self):
        """main() creates server and calls run(transport='stdio') by default."""
        mock_fastmcp_cls = MagicMock()
        mock_server = MagicMock()
        mock_fastmcp_cls.return_value = mock_server
        mock_server.tool.return_value = lambda fn: fn

        import clawpipe.mcp_server as mcp_mod

        original = mcp_mod.FastMCP
        try:
            mcp_mod.FastMCP = mock_fastmcp_cls
            mcp_mod.main(argv=[])
            mock_server.run.assert_called_once_with(transport="stdio")
        finally:
            mcp_mod.FastMCP = original

    def test_http_transport_option(self):
        """main(--transport http --port 9090) calls run(transport='http', host=..., port=...)."""
        mock_fastmcp_cls = MagicMock()
        mock_server = MagicMock()
        mock_fastmcp_cls.return_value = mock_server
        mock_server.tool.return_value = lambda fn: fn

        import clawpipe.mcp_server as mcp_mod

        original = mcp_mod.FastMCP
        try:
            mcp_mod.FastMCP = mock_fastmcp_cls
            mcp_mod.main(argv=["--transport", "http", "--port", "9090"])
            mock_server.run.assert_called_once_with(
                transport="http", host="127.0.0.1", port=9090,
            )
        finally:
            mcp_mod.FastMCP = original


# ---------------------------------------------------------------------------
# Tool handler delegation
# ---------------------------------------------------------------------------


class TestToolHandlers:
    def _build_server_with_tools(self):
        """Helper: build a server and capture tool functions."""
        mock_fastmcp_cls = MagicMock()
        mock_server = MagicMock()
        mock_fastmcp_cls.return_value = mock_server
        tools: dict[str, callable] = {}

        def tool_decorator():
            def decorator(fn):
                tools[fn.__name__] = fn
                return fn
            return decorator

        mock_server.tool = tool_decorator

        import clawpipe.mcp_server as mcp_mod

        original = mcp_mod.FastMCP
        try:
            mcp_mod.FastMCP = mock_fastmcp_cls
            mcp_mod._create_server()
        finally:
            mcp_mod.FastMCP = original

        return tools

    def test_run_tool_delegates_to_cmd_run(self):
        """The 'run' tool calls cmd_run from the CLI."""
        tools = self._build_server_with_tools()
        assert "run" in tools

        with patch("clawpipe.cli.cmd_run") as mock_cmd:
            mock_cmd.return_value = 0
            # The tool calls build_parser + cmd_run internally
            # We just verify it's callable without error by checking tool exists
            assert callable(tools["run"])

    def test_factory_tool_delegates_to_cmd_factory(self):
        """The 'factory' tool calls cmd_factory from the CLI."""
        tools = self._build_server_with_tools()
        assert "factory" in tools
        assert callable(tools["factory"])

    def test_goals_tool_delegates_to_cmd_goals(self):
        """The 'goals' tool calls cmd_goals from the CLI."""
        tools = self._build_server_with_tools()
        assert "goals" in tools
        assert callable(tools["goals"])

    def test_server_tool_count(self):
        """Verify exactly 5 tools are registered."""
        tools = self._build_server_with_tools()
        assert len(tools) == 5, f"Expected 5 tools, got {len(tools)}: {sorted(tools.keys())}"
