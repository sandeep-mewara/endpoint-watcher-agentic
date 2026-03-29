"""
tools/jira_mcp_client.py
-------------------------
Jira issue tracker adapter — creates incident tickets via the mcp-atlassian MCP server.

Uses the community `mcp-atlassian` package (sooperset/mcp-atlassian) which exposes
Jira Cloud and Jira Data Center as MCP tools. EWA runs it as a subprocess
(python -m mcp_atlassian) and calls `jira_create_issue` via the stdio transport.

MCP server : mcp-atlassian  (pip install mcp-atlassian)
Tool used  : jira_create_issue

Why MCP instead of the Jira SDK?
- Same tool-calling pattern as every other EWA adapter
- mcp-atlassian is actively maintained and handles auth, API versioning, and
  both Jira Cloud / Data Center variants
- Swapping to a different project tracker means changing one env var (ISSUE_TRACKER)

Prerequisites:
    mcp-atlassian must be installed in the same Python environment:
        pip install mcp-atlassian

Enterprise Jira (Intuit):
    Set JIRA_URL=https://jira.cloud.intuit.com
    The mcp-atlassian server will talk to that instance's REST API.

Environment variables required:
    JIRA_URL         - Base URL of the Jira instance (e.g. https://jira.cloud.intuit.com)
    JIRA_USERNAME    - Your Atlassian account email (e.g. you@intuit.com)
    JIRA_API_TOKEN   - API token (Jira Cloud: https://id.atlassian.com/manage-profile/security/api-tokens)
    JIRA_PROJECT_KEY - Project where issues are filed (e.g. OPS, INFRA)
    JIRA_ISSUE_TYPE  - Optional, default "Bug"

Usage:
    from tools.jira_mcp_client import JiraMCPClient
    client = JiraMCPClient(dry_run=True)
    ticket = client.create_issue(health_result)
    print(ticket.key, ticket.url)   # e.g. "OPS-42", "https://jira.cloud.intuit.com/browse/OPS-42"
"""

import os
import re
import sys
import time
from dataclasses import dataclass
from typing import Optional

from tools.base import BaseTool
from tools.endpoint_checker import HealthResult
from tools.mcp_runner import call_mcp_tool
from utils.logger import get_logger

log = get_logger(__name__)

# mcp-atlassian is installed as a Python package — run it with the same interpreter
# so it picks up the same virtualenv and JIRA_* env vars.
_MCP_COMMAND = sys.executable
_MCP_ARGS = ["-m", "mcp_atlassian"]

_MAX_RETRIES = 3
_RETRY_DELAY = 2.0


# ---------------------------------------------------------------------------
# JiraMCPTicket — returned by create_issue()
# ---------------------------------------------------------------------------

@dataclass
class JiraMCPTicket:
    """Represents a created Jira issue. Same interface as GitHubTicket."""
    key: str   # e.g. "OPS-42"
    url: str   # e.g. "https://jira.cloud.intuit.com/browse/OPS-42"


# ---------------------------------------------------------------------------
# JiraMCPClient tool
# ---------------------------------------------------------------------------

class JiraMCPClient(BaseTool):
    """
    Tool adapter that creates Jira issues via the mcp-atlassian MCP server.

    Exposes the same interface as GitHubClient: create_issue() returns an
    object with .key and .url so the orchestrator and Slack client treat
    both trackers identically.
    """

    name = "jira_mcp_client"
    description = "Creates a Jira issue via the mcp-atlassian MCP server"

    def __init__(self, dry_run: bool = False) -> None:
        self.dry_run = dry_run

    def execute(self, **kwargs) -> dict:
        """
        Execute via the BaseTool interface.

        Kwargs:
            result (HealthResult): The failing endpoint health result.

        Returns:
            dict with 'success' bool and 'ticket' JiraMCPTicket (or None on failure).
        """
        result: HealthResult = kwargs["result"]
        ticket = self.create_issue(result)
        return {"success": ticket is not None, "ticket": ticket}

    def create_issue(self, result: HealthResult) -> Optional[JiraMCPTicket]:
        """
        Create a Jira issue for a failing endpoint via the MCP server.

        Args:
            result: The HealthResult describing the failure.

        Returns:
            A JiraMCPTicket with key and browse URL, or None on failure.
        """
        project_key = os.getenv("JIRA_PROJECT_KEY")
        jira_url = os.getenv("JIRA_URL", "").rstrip("/")

        if not project_key and not self.dry_run:
            log.error("JIRA_PROJECT_KEY is not set — cannot create Jira issue")
            return None

        summary = self._build_summary(result)
        description = self._build_description(result)
        issue_type = os.getenv("JIRA_ISSUE_TYPE", "Bug")
        labels = ["ewa-automated", "endpoint-monitor"]

        if self.dry_run:
            log.info(
                "[DRY RUN] Would create Jira issue via mcp-atlassian MCP server",
                summary=summary,
                project=project_key or "JIRA_PROJECT_KEY not set",
                jira_url=jira_url or "JIRA_URL not set",
                issue_type=issue_type,
                endpoint=result.endpoint_name,
            )
            return JiraMCPTicket(
                key=f"{project_key or 'DRY'}-0",
                url=f"{jira_url}/browse/{project_key or 'DRY'}-0",
            )

        # Validate required credentials before attempting
        if not os.getenv("JIRA_USERNAME") or not os.getenv("JIRA_API_TOKEN"):
            log.error(
                "JIRA_USERNAME or JIRA_API_TOKEN not set — cannot authenticate to Jira MCP server"
            )
            return None

        tool_args = {
            "project_key": project_key,
            "summary": summary,
            "issue_type": issue_type,
            "description": description,
            "labels": labels,
        }

        # Pass Jira credentials via env to the mcp-atlassian subprocess
        mcp_env = {
            "JIRA_URL": jira_url,
            "JIRA_USERNAME": os.environ["JIRA_USERNAME"],
            "JIRA_API_TOKEN": os.environ["JIRA_API_TOKEN"],
        }

        for attempt in range(1, _MAX_RETRIES + 1):
            try:
                log.info(
                    "Calling Jira MCP server (mcp-atlassian)",
                    tool="jira_create_issue",
                    project=project_key,
                    attempt=attempt,
                )
                response_text = call_mcp_tool(
                    command=_MCP_COMMAND,
                    args=_MCP_ARGS,
                    env=mcp_env,
                    tool_name="jira_create_issue",
                    tool_args=tool_args,
                )
                ticket = self._parse_response(response_text, jira_url)
                log.info(
                    "Jira issue created via MCP",
                    key=ticket.key,
                    url=ticket.url,
                    endpoint=result.endpoint_name,
                )
                return ticket

            except Exception as e:
                log.warning(
                    "Jira MCP call failed",
                    attempt=attempt,
                    max_retries=_MAX_RETRIES,
                    error=str(e),
                )
                if attempt < _MAX_RETRIES:
                    time.sleep(_RETRY_DELAY * attempt)
                else:
                    log.error(
                        "Failed to create Jira issue after retries",
                        endpoint=result.endpoint_name,
                        error=str(e),
                    )
                    return None

    # -----------------------------------------------------------------------
    # Private helpers
    # -----------------------------------------------------------------------

    def _parse_response(self, response_text: str, jira_url: str) -> JiraMCPTicket:
        """
        Parse mcp-atlassian's jira_create_issue response to get the issue key and URL.

        mcp-atlassian returns a human-readable string like:
            Successfully created issue OPS-42
            ...
            URL: https://jira.cloud.intuit.com/browse/OPS-42

        We try to extract the URL first, then fall back to extracting the key
        and constructing the browse URL from JIRA_URL.
        """
        # 1. Try to find a full browse URL in the response
        url_match = re.search(
            r"https?://[^\s]+/browse/([A-Z][A-Z0-9_]+-\d+)", response_text
        )
        if url_match:
            issue_key = url_match.group(1)
            return JiraMCPTicket(key=issue_key, url=url_match.group(0))

        # 2. Try to find just the issue key (e.g. OPS-42, INFRA-123)
        key_match = re.search(r"\b([A-Z][A-Z0-9_]+-\d+)\b", response_text)
        if key_match:
            issue_key = key_match.group(1)
            url = f"{jira_url}/browse/{issue_key}" if jira_url else f"jira://{issue_key}"
            return JiraMCPTicket(key=issue_key, url=url)

        # 3. Fallback — issue may have been created but we can't parse the key
        log.warning(
            "Could not parse issue key from Jira MCP response",
            response_preview=response_text[:200],
        )
        return JiraMCPTicket(
            key="UNKNOWN",
            url=f"{jira_url}/issues" if jira_url else "https://jira.cloud.intuit.com/issues",
        )

    def _build_summary(self, result: HealthResult) -> str:
        error_label = result.error_type or f"HTTP {result.status_code}"
        return f"[EWA] Endpoint DOWN: {result.endpoint_name} ({error_label})"

    def _build_description(self, result: HealthResult) -> str:
        """Build issue description in Jira wiki markup."""
        ts = result.checked_at.strftime("%Y-%m-%d %H:%M:%S UTC")
        lines = [
            "h2. Endpoint Health Alert",
            "",
            f"*Detected at:* {ts}",
            f"*Endpoint:* {result.endpoint_name}",
            f"*URL:* {result.url}",
            "",
            "h3. Failure Details",
            f"*Error Type:* {result.error_type or 'N/A'}",
            f"*Error Message:* {result.error_message or 'N/A'}",
        ]
        if result.status_code is not None:
            lines.append(f"*HTTP Status Code:* {result.status_code}")
        if result.response_time_ms is not None:
            lines.append(f"*Response Time:* {result.response_time_ms:.0f}ms")
        lines += [
            "",
            "h3. Diagnostic Summary",
            self._diagnostic_summary(result),
            "",
            "----",
            "_This issue was automatically created by the Endpoint Watch Agent (EWA)._",
            "_Do not edit the summary line — EWA uses it for deduplication._",
        ]
        return "\n".join(lines)

    def _diagnostic_summary(self, result: HealthResult) -> str:
        if result.error_type == "timeout":
            return (
                "The endpoint did not respond within the configured timeout. "
                "This may indicate the service is overloaded, network issues, "
                "or the host is unreachable."
            )
        elif result.error_type == "dns":
            return (
                f"DNS resolution failed for the hostname in {result.url}. "
                "The domain may not exist or DNS may be misconfigured."
            )
        elif result.error_type == "connection_error":
            return (
                "TCP connection to the endpoint was refused or failed. "
                "The server may be down or a firewall may be blocking access."
            )
        elif result.error_type == "http_error":
            return (
                f"The server responded with HTTP {result.status_code}, "
                "which is not in the list of expected status codes."
            )
        return "The endpoint returned an unexpected result. Manual investigation is recommended."
