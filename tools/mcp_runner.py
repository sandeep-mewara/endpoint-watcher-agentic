"""
tools/mcp_runner.py
--------------------
Async→sync bridge for calling MCP (Model Context Protocol) server tools.

EWA's orchestrator and tool adapters are fully synchronous. The MCP Python SDK
is async-native. This module bridges that gap with a single helper that:
  1. Spawns a local MCP server process over stdio (e.g. npx @modelcontextprotocol/server-github)
  2. Initialises a ClientSession
  3. Calls the requested tool
  4. Returns the result text
  5. Tears down the session and process — all in one `asyncio.run()` call

Because EWA tools are only invoked when an escalation or recovery occurs
(not on every health-check tick), the per-call overhead of spawning an MCP
server process is acceptable. On the first call, npx downloads and caches the
package; subsequent calls use the local cache and start in ~1–2 seconds.

Usage:
    from tools.mcp_runner import call_mcp_tool

    result_text = call_mcp_tool(
        command="npx",
        args=["-y", "@modelcontextprotocol/server-github"],
        env={"GITHUB_PERSONAL_ACCESS_TOKEN": "ghp_..."},
        tool_name="create_issue",
        tool_args={"owner": "smewara", "repo": "ep-watcher-agentic", "title": "..."},
    )
"""

import asyncio
import os
from typing import Any, Optional

from utils.logger import get_logger

log = get_logger(__name__)


def call_mcp_tool(
    command: str,
    args: list[str],
    env: Optional[dict[str, str]],
    tool_name: str,
    tool_args: dict[str, Any],
) -> str:
    """
    Spawn an MCP server via stdio, call one tool, and return the result text.

    This is a synchronous wrapper around the async MCP SDK. It uses
    asyncio.run() which creates a fresh event loop per call — safe for the
    single-threaded EWA monitoring loop.

    Args:
        command:    Executable to start the MCP server (e.g. "npx")
        args:       Arguments for the command (e.g. ["-y", "@mcp/server-github"])
        env:        Environment variables for the server process. If None,
                    inherits the current process environment.
        tool_name:  Name of the MCP tool to call (e.g. "create_issue")
        tool_args:  Arguments to pass to the tool (dict)

    Returns:
        The text content of the first content block in the tool result.

    Raises:
        RuntimeError: If the tool call reports an error or returns no content.
    """
    # Build the server environment: current env + any overrides
    server_env = dict(os.environ)
    if env:
        server_env.update(env)

    return asyncio.run(_async_call(command, args, server_env, tool_name, tool_args))


async def _async_call(
    command: str,
    args: list[str],
    env: dict[str, str],
    tool_name: str,
    tool_args: dict[str, Any],
) -> str:
    """Async implementation — spawns the server, calls the tool, returns text."""
    from mcp import ClientSession                         # type: ignore
    from mcp.client.stdio import stdio_client, StdioServerParameters  # type: ignore

    server_params = StdioServerParameters(
        command=command,
        args=args,
        env=env,
    )

    log.debug(
        "Spawning MCP server",
        command=command,
        args=" ".join(args),
        tool=tool_name,
    )

    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool(tool_name, tool_args)

    # Surface errors returned by the tool
    if getattr(result, "isError", False):
        content_text = _extract_text(result)
        raise RuntimeError(f"MCP tool '{tool_name}' returned an error: {content_text}")

    text = _extract_text(result)
    log.debug("MCP tool call succeeded", tool=tool_name, response_length=len(text))
    return text


def _extract_text(result: Any) -> str:
    """Extract the text from the first content block of a CallToolResult."""
    content = getattr(result, "content", [])
    if not content:
        return ""
    first = content[0]
    return getattr(first, "text", str(first))
