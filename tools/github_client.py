"""
tools/github_client.py
-----------------------
GitHub Issues tool adapter — creates incident tickets via the GitHub MCP server.

Instead of calling the GitHub REST API directly with PyGithub, this adapter
delegates to the official GitHub MCP server (@modelcontextprotocol/server-github)
over stdio. EWA invokes it as a local subprocess via npx; the MCP server handles
all GitHub API communication.

MCP server: @modelcontextprotocol/server-github
Tool used:  create_issue

Why MCP instead of SDK?
- No Python GitHub library to pin or keep updated
- The MCP server is the canonical, maintained integration maintained by GitHub/Anthropic
- Consistent with the agentic tool-calling pattern: tools are external capabilities,
  not embedded libraries
- Easy to swap for a different issue tracker by changing the MCP server

Prerequisites:
    node >= 18 and npx must be available (check: npx --version)
    The MCP server is downloaded automatically by npx on first use.

Enterprise GitHub (github.intuit.com):
    Set GITHUB_ENTERPRISE_URL=https://github.intuit.com
    The GitHub MCP server reads GITHUB_API_URL (derived automatically from
    GITHUB_ENTERPRISE_URL as <base>/api/v3) to route all API calls to the
    enterprise instance instead of api.github.com.

Environment variables required:
    GITHUB_PERSONAL_ACCESS_TOKEN  - PAT with Issues: Read+Write on the target repo
                                    (this is the name the GitHub MCP server expects)
    GITHUB_REPO                   - "owner/repo", e.g. "smewara/ep-watcher-agentic"
    GITHUB_ENTERPRISE_URL         - Optional. Set to enterprise base URL, e.g.
                                    https://github.intuit.com (leave unset for github.com)
    GITHUB_LABELS                 - Optional comma-separated labels (default: "incident,ewa-automated")

Usage:
    from tools.github_client import GitHubClient
    client = GitHubClient(dry_run=True)
    ticket = client.create_issue(health_result)
    print(ticket.key, ticket.url)
"""

import json
import os
import re
import time
from dataclasses import dataclass
from typing import Optional

from tools.base import BaseTool
from tools.endpoint_checker import HealthResult
from tools.mcp_runner import call_mcp_tool
from utils.logger import get_logger

log = get_logger(__name__)

# MCP server invocation — npx downloads and caches this on first call
_MCP_COMMAND = "npx"
_MCP_ARGS = ["-y", "@modelcontextprotocol/server-github"]

_MAX_RETRIES = 3
_RETRY_DELAY = 2.0  # seconds, doubled on each retry


# ---------------------------------------------------------------------------
# GitHubTicket — returned by create_issue()
# ---------------------------------------------------------------------------

@dataclass
class GitHubTicket:
    """Represents a created GitHub Issue."""
    key: str    # e.g. "#42" — used in Slack messages
    url: str    # e.g. "https://github.com/owner/repo/issues/42"
    number: int  # raw issue number


# ---------------------------------------------------------------------------
# GitHubClient tool
# ---------------------------------------------------------------------------

class GitHubClient(BaseTool):
    """
    Tool adapter for creating GitHub Issues via the GitHub MCP server.

    Dry-run mode: logs the intended action without spawning the MCP server.
    Retry logic: retries up to 3 times with exponential backoff on failure.
    """

    name = "github_client"
    description = "Creates a GitHub Issue as an incident ticket via the GitHub MCP server"

    def __init__(self, dry_run: bool = False) -> None:
        self.dry_run = dry_run

    def execute(self, **kwargs) -> dict:
        """
        Execute via the BaseTool interface.

        Kwargs:
            result (HealthResult): The failing endpoint health result.

        Returns:
            dict with 'success' bool and 'ticket' GitHubTicket (or None on failure).
        """
        result: HealthResult = kwargs["result"]
        ticket = self.create_issue(result)
        return {"success": ticket is not None, "ticket": ticket}

    def create_issue(self, result: HealthResult) -> Optional[GitHubTicket]:
        """
        Open a GitHub Issue for a failing endpoint via the MCP server.

        Args:
            result: The HealthResult describing the failure.

        Returns:
            A GitHubTicket with key and URL, or None if creation failed.
        """
        repo = os.getenv("GITHUB_REPO", "")
        if not repo and not self.dry_run:
            log.error("GITHUB_REPO is not set — cannot create GitHub Issue")
            return None

        owner, repo_name = (repo.split("/", 1) + [""])[:2]

        title = self._build_title(result)
        body = self._build_body(result)
        labels = self._get_labels()

        if self.dry_run:
            enterprise_url = os.getenv("GITHUB_ENTERPRISE_URL", "").rstrip("/")
            gh_base = enterprise_url or "https://github.com"
            log.info(
                "[DRY RUN] Would create GitHub Issue via MCP",
                title=title,
                repo=repo or "GITHUB_REPO not set",
                labels=labels,
                endpoint=result.endpoint_name,
                mcp_server=_MCP_ARGS[-1],
                github_base=gh_base,
            )
            return GitHubTicket(
                key="#DRY",
                url=f"{gh_base}/{repo}/issues/0",
                number=0,
            )

        token = os.getenv("GITHUB_PERSONAL_ACCESS_TOKEN")
        if not token:
            log.error(
                "GITHUB_PERSONAL_ACCESS_TOKEN is not set — cannot authenticate to GitHub MCP server"
            )
            return None

        # Build MCP server env — include enterprise API URL if configured.
        # The GitHub MCP server reads GITHUB_API_URL to route calls; for
        # github.intuit.com the REST API lives at <base>/api/v3.
        mcp_env: dict[str, str] = {"GITHUB_PERSONAL_ACCESS_TOKEN": token}
        enterprise_url = os.getenv("GITHUB_ENTERPRISE_URL", "").rstrip("/")
        if enterprise_url:
            mcp_env["GITHUB_API_URL"] = f"{enterprise_url}/api/v3"
            log.debug("Using enterprise GitHub API", api_url=mcp_env["GITHUB_API_URL"])

        tool_args: dict = {
            "owner": owner,
            "repo": repo_name,
            "title": title,
            "body": body,
        }
        if labels:
            tool_args["labels"] = labels

        # Retry with exponential backoff
        for attempt in range(1, _MAX_RETRIES + 1):
            try:
                log.info(
                    "Calling GitHub MCP server",
                    tool="create_issue",
                    repo=repo,
                    enterprise=bool(enterprise_url),
                    attempt=attempt,
                )
                response_text = call_mcp_tool(
                    command=_MCP_COMMAND,
                    args=_MCP_ARGS,
                    env=mcp_env,
                    tool_name="create_issue",
                    tool_args=tool_args,
                )
                ticket = self._parse_response(response_text, repo)
                log.info(
                    "GitHub Issue created via MCP",
                    key=ticket.key,
                    url=ticket.url,
                    endpoint=result.endpoint_name,
                )
                return ticket

            except Exception as e:
                log.warning(
                    "GitHub MCP call failed",
                    attempt=attempt,
                    max_retries=_MAX_RETRIES,
                    error=str(e),
                )
                if attempt < _MAX_RETRIES:
                    time.sleep(_RETRY_DELAY * attempt)
                else:
                    log.error(
                        "Failed to create GitHub Issue after retries",
                        endpoint=result.endpoint_name,
                        error=str(e),
                    )
                    return None

    # -----------------------------------------------------------------------
    # Private helpers
    # -----------------------------------------------------------------------

    def _parse_response(self, response_text: str, repo: str) -> GitHubTicket:
        """
        Parse the MCP tool response to extract issue number and URL.

        The GitHub MCP server returns JSON for create_issue. We try JSON first,
        then fall back to regex on the raw text.
        """
        # Try JSON parse first
        try:
            data = json.loads(response_text)
            number = int(data["number"])
            url = data.get("html_url") or data.get("url") or f"https://github.com/{repo}/issues/{number}"
            return GitHubTicket(key=f"#{number}", url=url, number=number)
        except (json.JSONDecodeError, KeyError, ValueError, TypeError):
            pass

        # Fallback: extract issue number from a URL pattern in the response text
        match = re.search(r"https://github\.com/[^/]+/[^/]+/issues/(\d+)", response_text)
        if match:
            number = int(match.group(1))
            url = match.group(0)
            return GitHubTicket(key=f"#{number}", url=url, number=number)

        # Last resort: return a partial ticket so the alert can still be sent
        log.warning(
            "Could not parse issue number from GitHub MCP response — using partial ticket",
            response_preview=response_text[:200],
        )
        return GitHubTicket(key="#?", url=f"https://github.com/{repo}/issues", number=0)

    def _get_labels(self) -> list[str]:
        """Return the list of labels to apply to new issues."""
        raw = os.getenv("GITHUB_LABELS", "incident,ewa-automated")
        return [lbl.strip() for lbl in raw.split(",") if lbl.strip()]

    def _build_title(self, result: HealthResult) -> str:
        """Build a concise GitHub issue title."""
        error_label = result.error_type or f"HTTP {result.status_code}"
        return f"[EWA] Endpoint DOWN: {result.endpoint_name} ({error_label})"

    def _build_body(self, result: HealthResult) -> str:
        """Build a detailed GitHub issue body in Markdown."""
        ts = result.checked_at.strftime("%Y-%m-%d %H:%M:%S UTC")

        lines = [
            "## Endpoint Health Alert",
            "",
            "| Field | Value |",
            "|-------|-------|",
            f"| **Endpoint** | {result.endpoint_name} |",
            f"| **URL** | {result.url} |",
            f"| **Detected At** | {ts} |",
            f"| **Error Type** | `{result.error_type or 'N/A'}` |",
        ]

        if result.status_code is not None:
            lines.append(f"| **HTTP Status** | `{result.status_code}` |")
        if result.response_time_ms is not None:
            lines.append(f"| **Response Time** | {result.response_time_ms:.0f}ms |")

        lines += [
            "",
            "## Error Details",
            "",
            "```",
            result.error_message or "No additional details.",
            "```",
            "",
            "## Diagnostic Summary",
            "",
            self._diagnostic_summary(result),
            "",
            "---",
            "",
            "> _This issue was automatically created by the [Endpoint Watch Agent (EWA)](https://github.com/smewara/ep-watcher-agentic)._",
            "> _Do not edit the title line — EWA uses it for deduplication._",
        ]
        return "\n".join(lines)

    def _diagnostic_summary(self, result: HealthResult) -> str:
        """Generate a short plain-English diagnosis."""
        if result.error_type == "timeout":
            return (
                "The endpoint did not respond within the configured timeout. "
                "This may indicate the service is overloaded, a network issue, "
                "or the host is unreachable."
            )
        elif result.error_type == "dns":
            return (
                f"DNS resolution failed for the hostname in `{result.url}`. "
                "The domain may not exist, DNS may be misconfigured, "
                "or the host may have been decommissioned."
            )
        elif result.error_type == "connection_error":
            return (
                "TCP connection to the endpoint was refused or failed. "
                "The server may be down, a firewall may be blocking access, "
                "or the port may not be listening."
            )
        elif result.error_type == "http_error":
            return (
                f"The server responded with HTTP `{result.status_code}`, "
                "which is not in the list of expected status codes. "
                "The service may be in an error state or returning unexpected responses."
            )
        return "The endpoint returned an unexpected result. Manual investigation is recommended."
