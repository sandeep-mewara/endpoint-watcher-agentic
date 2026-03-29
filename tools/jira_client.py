"""
tools/jira_client.py
--------------------
Jira tool adapter — creates incident tickets when an endpoint fails.

Design notes:
- Accepts a HealthResult and creates a richly formatted Jira issue
- Returns a JiraTicket dataclass with the key and URL for use in Slack messages
- Dry-run mode: logs the intended action without calling the Jira API
- Retry logic: wraps the API call with up to 3 attempts on transient failures
- Implements BaseTool so it can be swapped for a GitHub Issues client later

Environment variables required:
    JIRA_SERVER       - e.g. https://yourorg.atlassian.net
    JIRA_EMAIL        - the account email for API auth
    JIRA_API_TOKEN    - Jira API token (not password)
    JIRA_PROJECT_KEY  - e.g. OPS, INFRA, EWA
    JIRA_ISSUE_TYPE   - optional, defaults to "Bug"

Usage:
    from tools.jira_client import JiraClient
    client = JiraClient(dry_run=True)
    ticket = client.create_issue(health_result)
    print(ticket.key, ticket.url)
"""

import os
import time
from dataclasses import dataclass
from typing import Optional

from tools.base import BaseTool
from tools.endpoint_checker import HealthResult
from utils.logger import get_logger

log = get_logger(__name__)

_MAX_RETRIES = 3
_RETRY_DELAY = 2.0  # seconds


# ---------------------------------------------------------------------------
# JiraTicket — returned by create_issue()
# ---------------------------------------------------------------------------

@dataclass
class JiraTicket:
    """Represents a created Jira issue."""
    key: str    # e.g. "OPS-42"
    url: str    # e.g. "https://yourorg.atlassian.net/browse/OPS-42"


# ---------------------------------------------------------------------------
# JiraClient tool
# ---------------------------------------------------------------------------

class JiraClient(BaseTool):
    """
    Tool adapter for creating Jira issues.

    The client is lazy-initialised: the Jira SDK connection is only established
    when create_issue() is first called (not at construction time). This allows
    the agent to start up and run in dry-run mode without needing Jira credentials.
    """

    name = "jira_client"
    description = "Creates a Jira incident ticket for a failing endpoint"

    def __init__(self, dry_run: bool = False) -> None:
        self.dry_run = dry_run
        self._client = None  # lazy-initialised on first real API call

    def execute(self, **kwargs) -> dict:
        """
        Execute via the BaseTool interface.

        Kwargs:
            result (HealthResult): The failing endpoint health result.

        Returns:
            dict with 'success' bool and 'ticket' JiraTicket (or None on failure).
        """
        result: HealthResult = kwargs["result"]
        ticket = self.create_issue(result)
        return {"success": ticket is not None, "ticket": ticket}

    def create_issue(self, result: HealthResult) -> Optional[JiraTicket]:
        """
        Create a Jira issue for a failing endpoint.

        Args:
            result: The HealthResult describing the failure.

        Returns:
            A JiraTicket with key and URL, or None if creation failed.
        """
        summary = self._build_summary(result)
        description = self._build_description(result)

        if self.dry_run:
            log.info(
                "[DRY RUN] Would create Jira ticket",
                summary=summary,
                project=os.getenv("JIRA_PROJECT_KEY", "???"),
                endpoint=result.endpoint_name,
            )
            # Return a fake ticket so downstream (Slack) can reference it
            project = os.getenv("JIRA_PROJECT_KEY", "DRY")
            return JiraTicket(key=f"{project}-DRY", url="https://dry-run.example.com/browse/DRY")

        # Real API call with retry
        for attempt in range(1, _MAX_RETRIES + 1):
            try:
                ticket = self._call_jira_api(summary, description)
                log.info(
                    "Jira ticket created",
                    key=ticket.key,
                    url=ticket.url,
                    endpoint=result.endpoint_name,
                )
                return ticket

            except Exception as e:
                log.warning(
                    "Jira API call failed",
                    attempt=attempt,
                    max_retries=_MAX_RETRIES,
                    error=str(e),
                )
                if attempt < _MAX_RETRIES:
                    time.sleep(_RETRY_DELAY * attempt)  # exponential backoff
                else:
                    log.error(
                        "Failed to create Jira ticket after retries",
                        endpoint=result.endpoint_name,
                        error=str(e),
                    )
                    return None

    # -----------------------------------------------------------------------
    # Private helpers
    # -----------------------------------------------------------------------

    def _get_client(self):
        """Lazily initialise and cache the Jira SDK client."""
        if self._client is not None:
            return self._client

        try:
            from jira import JIRA  # type: ignore
        except ImportError:
            raise RuntimeError(
                "The 'jira' package is not installed. Run: pip install jira"
            )

        server = os.environ.get("JIRA_SERVER")
        email = os.environ.get("JIRA_EMAIL")
        token = os.environ.get("JIRA_API_TOKEN")

        if not all([server, email, token]):
            raise RuntimeError(
                "Missing Jira credentials. Set JIRA_SERVER, JIRA_EMAIL, "
                "and JIRA_API_TOKEN environment variables."
            )

        self._client = JIRA(
            server=server,
            basic_auth=(email, token),
        )
        log.debug("Jira client initialised", server=server)
        return self._client

    def _call_jira_api(self, summary: str, description: str) -> JiraTicket:
        """Make the actual Jira API call to create an issue."""
        client = self._get_client()

        project_key = os.environ.get("JIRA_PROJECT_KEY")
        if not project_key:
            raise RuntimeError("JIRA_PROJECT_KEY environment variable is not set")

        issue_type = os.environ.get("JIRA_ISSUE_TYPE", "Bug")

        issue_dict = {
            "project": {"key": project_key},
            "summary": summary,
            "description": description,
            "issuetype": {"name": issue_type},
            "labels": ["ewa-automated", "endpoint-monitor"],
            "priority": {"name": "High"},
        }

        issue = client.create_issue(fields=issue_dict)

        server = os.environ.get("JIRA_SERVER", "").rstrip("/")
        return JiraTicket(
            key=issue.key,
            url=f"{server}/browse/{issue.key}",
        )

    def _build_summary(self, result: HealthResult) -> str:
        """Build a concise Jira issue title."""
        error_label = result.error_type or f"HTTP {result.status_code}"
        return f"[EWA] Endpoint DOWN: {result.endpoint_name} ({error_label})"

    def _build_description(self, result: HealthResult) -> str:
        """Build a detailed Jira issue description in Jira wiki markup."""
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
        """Generate a short plain-English diagnosis."""
        if result.error_type == "timeout":
            return (
                f"The endpoint did not respond within the configured timeout. "
                f"This may indicate the service is overloaded, a network issue, "
                f"or the host is unreachable."
            )
        elif result.error_type == "dns":
            return (
                f"DNS resolution failed for the hostname in {result.url}. "
                f"The domain may not exist, DNS may be misconfigured, "
                f"or the host may have been decommissioned."
            )
        elif result.error_type == "connection_error":
            return (
                f"TCP connection to the endpoint was refused or failed. "
                f"The server may be down, a firewall may be blocking access, "
                f"or the port may not be listening."
            )
        elif result.error_type == "http_error":
            return (
                f"The server responded with HTTP {result.status_code}, "
                f"which is not in the list of expected status codes. "
                f"The service may be in an error state or returning unexpected responses."
            )
        return "The endpoint returned an unexpected result. Manual investigation is recommended."
