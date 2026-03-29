"""
tools/slack_client.py
---------------------
Slack tool adapter — posts incident and recovery notifications via the Slack MCP server.

Instead of calling the Slack Web API directly with slack-sdk, this adapter
delegates to the official Slack MCP server (@modelcontextprotocol/server-slack)
over stdio. EWA invokes it as a local subprocess via npx.

MCP server: @modelcontextprotocol/server-slack
Tool used:  slack_post_message

Why MCP instead of SDK?
- No Python Slack library to manage; the MCP server is the maintained integration
- Consistent tool-calling pattern across all EWA adapters
- Token scopes and API versioning are handled by the MCP server

Prerequisites:
    node >= 18 and npx must be available (check: npx --version)

Environment variables required:
    SLACK_BOT_TOKEN  - xoxb-... bot token (scopes: chat:write, channels:read)
    SLACK_TEAM_ID    - Workspace/team ID (starts with T, e.g. T012AB3C4)
                       Find it at: https://api.slack.com/methods/auth.test
    SLACK_CHANNEL    - Channel ID to post to (e.g. C0APD1FTPV1)

Usage:
    from tools.slack_client import SlackClient
    client = SlackClient(dry_run=False)
    client.post_alert(health_result, github_ticket)
    client.post_recovery("LearnByInsight", "https://learnbyinsight.com", "15m")
"""

import os
import time
from typing import Optional

from tools.base import BaseTool
from tools.endpoint_checker import HealthResult
from tools.mcp_runner import call_mcp_tool
from utils.logger import get_logger

log = get_logger(__name__)

# MCP server invocation
_MCP_COMMAND = "npx"
_MCP_ARGS = ["-y", "@modelcontextprotocol/server-slack"]

_MAX_RETRIES = 3
_RETRY_DELAY = 2.0


class SlackClient(BaseTool):
    """
    Tool adapter for posting Slack messages via the Slack MCP server.

    Formats alert and recovery messages as clean, readable text with all
    relevant incident context, then delegates the actual API call to the
    Slack MCP server over stdio.
    """

    name = "slack_client"
    description = "Posts incident and recovery notifications to Slack via the Slack MCP server"

    def __init__(self, dry_run: bool = False) -> None:
        self.dry_run = dry_run

    def execute(self, **kwargs) -> dict:
        """
        Execute via BaseTool interface.

        Kwargs:
            action (str): "alert" or "recovery"
            result (HealthResult): required for "alert"
            ticket: optional GitHubTicket — included in alert text
            endpoint_name (str): required for "recovery"
            url (str): required for "recovery"
            duration (str): required for "recovery"
        """
        action = kwargs.get("action", "alert")
        if action == "alert":
            result: HealthResult = kwargs["result"]
            ticket = kwargs.get("ticket")
            success = self.post_alert(result, ticket)
        else:
            success = self.post_recovery(
                kwargs["endpoint_name"],
                kwargs["url"],
                kwargs.get("duration", "unknown"),
            )
        return {"success": success}

    def post_alert(self, result: HealthResult, ticket=None) -> bool:
        """
        Post an incident alert to Slack.

        Args:
            result: The HealthResult describing the failure.
            ticket: Optional GitHubTicket (or any object with .key and .url).

        Returns:
            True if the message was sent (or dry_run), False on error.
        """
        text = self._format_alert(result, ticket)
        return self._send(text, context=f"alert for {result.endpoint_name}")

    def post_recovery(self, endpoint_name: str, url: str, duration: str) -> bool:
        """
        Post a recovery notification to Slack.

        Args:
            endpoint_name: Name of the recovered endpoint.
            url: URL of the endpoint.
            duration: Human-readable outage duration (e.g. "42m").

        Returns:
            True if the message was sent (or dry_run), False on error.
        """
        text = self._format_recovery(endpoint_name, url, duration)
        return self._send(text, context=f"recovery for {endpoint_name}")

    # -----------------------------------------------------------------------
    # Private — message formatting
    # -----------------------------------------------------------------------

    def _format_alert(self, result: HealthResult, ticket=None) -> str:
        """Format a failure alert as a plain-text Slack message."""
        ts = result.checked_at.strftime("%Y-%m-%d %H:%M:%S UTC")
        error_label = result.error_type or f"HTTP {result.status_code}"

        lines = [
            f":red_circle: *Endpoint DOWN: {result.endpoint_name}*",
            "",
            f"*URL:* {result.url}",
            f"*Error:* `{error_label}`",
            f"*Detected:* {ts}",
        ]

        if result.status_code is not None:
            lines.append(f"*Status Code:* `{result.status_code}`")
        if result.response_time_ms is not None:
            lines.append(f"*Response Time:* {result.response_time_ms:.0f}ms")
        if result.error_message:
            # Truncate long error messages
            msg = result.error_message[:200]
            lines.append(f"*Details:* {msg}")

        if ticket:
            lines.append(f"*GitHub Issue:* <{ticket.url}|{ticket.key}>")

        lines.append("")
        lines.append("_Posted by Endpoint Watch Agent (EWA)_")
        return "\n".join(lines)

    def _format_recovery(self, endpoint_name: str, url: str, duration: str) -> str:
        """Format a recovery notification as a plain-text Slack message."""
        from datetime import datetime, timezone
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

        lines = [
            f":large_green_circle: *Endpoint RECOVERED: {endpoint_name}*",
            "",
            f"*URL:* {url}",
            f"*Outage Duration:* {duration}",
            f"*Recovered At:* {ts}",
            "",
            "_Posted by Endpoint Watch Agent (EWA)_",
        ]
        return "\n".join(lines)

    # -----------------------------------------------------------------------
    # Private — MCP call with retry
    # -----------------------------------------------------------------------

    def _send(self, text: str, context: str = "") -> bool:
        """Send a message via the Slack MCP server, with retry logic."""
        channel = os.getenv("SLACK_CHANNEL")
        if not channel:
            log.error("SLACK_CHANNEL is not set — cannot send Slack message")
            return False

        if self.dry_run:
            log.info(
                "[DRY RUN] Would post Slack message via MCP",
                channel=channel,
                mcp_server=_MCP_ARGS[-1],
                context=context,
            )
            print("\n" + "=" * 60)
            print(f"[DRY RUN] Slack message ({context}):")
            print(f"  Channel : {channel}")
            print(f"  Message :\n{text}")
            print("=" * 60 + "\n")
            return True

        token = os.getenv("SLACK_BOT_TOKEN")
        team_id = os.getenv("SLACK_TEAM_ID")

        if not token:
            log.error("SLACK_BOT_TOKEN is not set — cannot authenticate to Slack MCP server")
            return False
        if not team_id:
            log.error("SLACK_TEAM_ID is not set — required by the Slack MCP server")
            return False

        tool_args = {
            "channel_id": channel,
            "text": text,
        }
        mcp_env = {
            "SLACK_BOT_TOKEN": token,
            "SLACK_TEAM_ID": team_id,
        }

        for attempt in range(1, _MAX_RETRIES + 1):
            try:
                log.info(
                    "Calling Slack MCP server",
                    tool="slack_post_message",
                    channel=channel,
                    attempt=attempt,
                )
                call_mcp_tool(
                    command=_MCP_COMMAND,
                    args=_MCP_ARGS,
                    env=mcp_env,
                    tool_name="slack_post_message",
                    tool_args=tool_args,
                )
                log.info("Slack message sent via MCP", channel=channel, context=context)
                return True

            except Exception as e:
                log.warning(
                    "Slack MCP call failed",
                    attempt=attempt,
                    max_retries=_MAX_RETRIES,
                    error=str(e),
                )
                if attempt < _MAX_RETRIES:
                    time.sleep(_RETRY_DELAY * attempt)
                else:
                    log.error(
                        "Failed to send Slack message after retries",
                        context=context,
                        error=str(e),
                    )
                    return False
        return False
