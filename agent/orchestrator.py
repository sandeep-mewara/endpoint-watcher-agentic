"""
agent/orchestrator.py
---------------------
The Orchestrator — the heart of the Endpoint Watch Agent.

This is where the "agentic" behaviour lives. The orchestrator implements a
classic Observe → Reason → Act loop:

  1. OBSERVE   — call the endpoint checker tool to get health signals
  2. REASON    — pass results through the policy engine to decide what to do
  3. ACT       — invoke the right tools (ticket tracker + Slack) based on the decision
  4. REMEMBER  — update the incident state store

The orchestrator doesn't implement HTTP, ticket creation, or Slack formatting —
those live in their respective tools. It only decides *which tools to call and
in what order*. This separation is the essence of a tool-calling agentic pattern.

Issue tracker selection (ISSUE_TRACKER env var):
    ISSUE_TRACKER=github  → GitHubClient  (default)
                            MCP: @modelcontextprotocol/server-github
    ISSUE_TRACKER=jira    → JiraMCPClient
                            MCP: mcp-atlassian (python -m mcp_atlassian)

Usage:
    from agent.orchestrator import Orchestrator
    orchestrator = Orchestrator(config_path="config/endpoints.yaml", dry_run=True)
    orchestrator.run_once()   # check all endpoints once
    orchestrator.run_loop()   # run forever, sleeping between cycles
"""

import os
import time
from typing import Optional

from config.loader import load_config, EndpointConfig
from tools.base import BaseTool
from tools.endpoint_checker import EndpointChecker, HealthResult
from tools.slack_client import SlackClient
from agent.policy import PolicyEngine, PolicyDecision
from state.incident_store import IncidentStore, Incident
from utils.logger import get_logger

log = get_logger(__name__)

# Valid values for the ISSUE_TRACKER env var
_TRACKER_GITHUB = "github"
_TRACKER_JIRA   = "jira"
_VALID_TRACKERS = {_TRACKER_GITHUB, _TRACKER_JIRA}


class Orchestrator:
    """
    The top-level agent that coordinates all EWA components.

    Lifecycle:
    - __init__: wire up all components; select issue tracker from ISSUE_TRACKER env var
    - run_once: execute one full check cycle across all endpoints
    - run_loop: run forever (calls run_once in a loop with sleep)
    """

    def __init__(
        self,
        config_path: Optional[str] = None,
        state_path: Optional[str] = None,
        dry_run: bool = False,
    ) -> None:
        """
        Initialise the orchestrator and all its tools.

        Args:
            config_path: Path to the endpoints YAML config. Defaults to
                         EWA_CONFIG_PATH env var or 'config/endpoints.yaml'.
            state_path:  Path to the incident state JSON file. Defaults to
                         EWA_STATE_PATH env var or 'data/incidents.json'.
            dry_run:     If True, no real ticket or Slack calls will be made.
        """
        self.dry_run = dry_run

        # Load configuration (endpoints + global settings)
        self.settings, self.endpoints = load_config(config_path)

        # ── Issue tracker ──────────────────────────────────────────────────
        # Determined at startup from ISSUE_TRACKER env var.
        # All tracker clients expose the same interface: create_issue(result)
        # returns an object with .key and .url — the orchestrator never cares
        # which tracker it is.
        self.ticket_client: BaseTool = self._build_ticket_client(dry_run)

        # ── Other tools ────────────────────────────────────────────────────
        self.endpoint_checker = EndpointChecker()
        self.slack_client = SlackClient(dry_run=dry_run)

        # State store — persists incident history across runs
        self.incident_store = IncidentStore(path=state_path)

        # Policy engine — pure reasoning, no side effects
        self.policy_engine = PolicyEngine()

        tracker_name = os.getenv("ISSUE_TRACKER", _TRACKER_GITHUB).lower()
        if dry_run:
            log.info(
                "Orchestrator initialised in DRY RUN mode",
                issue_tracker=tracker_name,
            )
        else:
            log.info(
                "Orchestrator initialised",
                endpoint_count=len(self.endpoints),
                issue_tracker=tracker_name,
            )

    # -----------------------------------------------------------------------
    # Public API
    # -----------------------------------------------------------------------

    def run_once(self) -> None:
        """
        Execute one full monitoring cycle across all configured endpoints.

        This is the main agentic loop body. For each endpoint it:
        1. Calls the endpoint checker tool (OBSERVE)
        2. Fetches current incident state (RECALL)
        3. Asks the policy engine for a decision (REASON)
        4. Dispatches to the appropriate tools (ACT)
        5. Updates the incident store (REMEMBER)
        """
        log.info("=== Starting check cycle ===", endpoint_count=len(self.endpoints))
        for config in self.endpoints:
            self._check_endpoint(config)
        log.info("=== Check cycle complete ===")

    def run_loop(self) -> None:
        """
        Run the monitoring loop indefinitely.

        Sleeps for the global check_interval_seconds between cycles.
        Handles KeyboardInterrupt gracefully.
        """
        interval = self.settings.check_interval_seconds
        log.info("Starting monitoring loop", interval_seconds=interval)
        try:
            while True:
                self.run_once()
                log.info(f"Sleeping for {interval}s until next cycle...")
                time.sleep(interval)
        except KeyboardInterrupt:
            log.info("Monitoring loop stopped by user (KeyboardInterrupt)")

    # -----------------------------------------------------------------------
    # Private — issue tracker factory
    # -----------------------------------------------------------------------

    def _build_ticket_client(self, dry_run: bool) -> BaseTool:
        """
        Instantiate the configured issue tracker client.

        Reads ISSUE_TRACKER env var (default: "github").
        The returned client implements BaseTool with execute(result=...) and
        create_issue(result) that returns an object with .key and .url.
        """
        tracker = os.getenv("ISSUE_TRACKER", _TRACKER_GITHUB).strip().lower()

        if tracker not in _VALID_TRACKERS:
            log.warning(
                f"Unknown ISSUE_TRACKER value '{tracker}' — falling back to 'github'",
                valid_values=list(_VALID_TRACKERS),
            )
            tracker = _TRACKER_GITHUB

        if tracker == _TRACKER_JIRA:
            from tools.jira_mcp_client import JiraMCPClient
            log.info("Issue tracker selected: Jira (mcp-atlassian MCP server)")
            return JiraMCPClient(dry_run=dry_run)
        else:
            from tools.github_client import GitHubClient
            log.info("Issue tracker selected: GitHub (@modelcontextprotocol/server-github)")
            return GitHubClient(dry_run=dry_run)

    # -----------------------------------------------------------------------
    # Private — per-endpoint orchestration
    # -----------------------------------------------------------------------

    def _check_endpoint(self, config: EndpointConfig) -> None:
        """
        Run the full observe-reason-act cycle for a single endpoint.

        Each step is explicitly labelled with its role in the agentic architecture
        so the code reads like a decision log.
        """
        log.info("Checking endpoint", endpoint=config.name, url=config.url)

        # ==================================================================
        # STEP 1: OBSERVE — call the endpoint checker tool
        # ==================================================================
        result: HealthResult = self.endpoint_checker.check(config)
        log.info("Health check result", endpoint=config.name, summary=result.summary())

        # ==================================================================
        # STEP 2: RECALL — fetch current incident state from the store
        # ==================================================================
        current_incident: Optional[Incident] = self.incident_store.get(config.name)

        # ==================================================================
        # STEP 3: REASON — ask the policy engine what to do
        # ==================================================================
        decision: PolicyDecision = self.policy_engine.evaluate(
            result=result,
            incident=current_incident,
            config=config,
        )
        log.info(
            "Policy decision",
            endpoint=config.name,
            action=decision.action,
            reason=decision.reason,
        )

        # ==================================================================
        # STEP 4: ACT — dispatch to tools based on the policy decision
        # ==================================================================
        if decision.action == "ignore":
            self._handle_ignore(config, result)
        elif decision.action == "monitor":
            self._handle_monitor(config, result)
        elif decision.action == "escalate":
            self._handle_escalate(config, result, decision, current_incident)
        elif decision.action == "recover":
            self._handle_recover(config, result, current_incident)
        else:
            log.error("Unknown policy action", action=decision.action, endpoint=config.name)

    # -----------------------------------------------------------------------
    # Action handlers — one method per decision type
    # -----------------------------------------------------------------------

    def _handle_ignore(self, config: EndpointConfig, result: HealthResult) -> None:
        """Endpoint is healthy, no incident. Log and move on."""
        log.debug(
            "Endpoint healthy — no action",
            endpoint=config.name,
            latency_ms=result.response_time_ms,
        )

    def _handle_monitor(self, config: EndpointConfig, result: HealthResult) -> None:
        """Endpoint is failing below threshold. Record failure, do not alert yet."""
        updated = self.incident_store.increment_failure(config.name, config.url)
        log.info(
            "Failure recorded, below threshold",
            endpoint=config.name,
            failure_count=updated.failure_count,
            threshold=config.failure_threshold,
            error=result.error_type,
        )

    def _handle_escalate(
        self,
        config: EndpointConfig,
        result: HealthResult,
        decision: PolicyDecision,
        current_incident: Optional[Incident],
    ) -> None:
        """
        Endpoint has crossed the failure threshold.

        First escalation  (should_create_ticket=True):
          1. Open incident in state store
          2. [TOOL CALL] ticket_client.create_issue() → GitHub or Jira
          3. Persist ticket key
          4. [TOOL CALL] slack_client.post_alert()

        Ongoing outage (deduplication — ticket already open):
          1. Increment failure count only
        """
        ticket = None

        # Update incident state
        if current_incident and current_incident.is_open:
            self.incident_store.increment_failure(config.name, config.url)
        else:
            self.incident_store.open_incident(config.name, config.url)

        # Create a ticket on first escalation
        if decision.should_create_ticket:
            # [TOOL CALL] — routed to GitHub or Jira based on ISSUE_TRACKER
            log.info(
                "Creating incident ticket",
                tracker=self.ticket_client.name,
                endpoint=config.name,
            )
            tool_result = self.ticket_client.execute(result=result)
            ticket = tool_result.get("ticket")

            if ticket:
                self.incident_store.set_jira_info(config.name, ticket.key, ticket.url)
            else:
                log.error(
                    "Ticket creation failed — continuing without ticket reference",
                    tracker=self.ticket_client.name,
                    endpoint=config.name,
                )

        # Post Slack alert
        if decision.should_notify_slack:
            # [TOOL CALL] Slack — ticket.key and ticket.url are tracker-agnostic
            log.info("Posting Slack alert", endpoint=config.name)
            self.slack_client.execute(action="alert", result=result, ticket=ticket)

    def _handle_recover(
        self,
        config: EndpointConfig,
        result: HealthResult,
        current_incident: Optional[Incident],
    ) -> None:
        """
        Endpoint was failing but is now healthy.

        1. Close the incident in the state store
        2. [TOOL CALL] slack_client.post_recovery()
        """
        closed_incident = self.incident_store.close_incident(config.name)
        duration = closed_incident.duration_str() if closed_incident else "unknown"

        log.info(
            "Endpoint recovered — closing incident",
            endpoint=config.name,
            duration=duration,
            ticket_key=closed_incident.jira_key if closed_incident else None,
        )

        # [TOOL CALL] Slack
        self.slack_client.execute(
            action="recovery",
            endpoint_name=config.name,
            url=config.url,
            duration=duration,
        )
