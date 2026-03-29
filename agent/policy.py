"""
agent/policy.py
---------------
The Incident Policy Engine — the agent's reasoning layer.

This module answers the question: "Given what just happened at this endpoint
and what we already know about its incident history, what should we do?"

It is a pure decision-making component with NO side effects:
- Takes a HealthResult + optional current Incident + EndpointConfig
- Returns a PolicyDecision (action + reasoning + flags)
- Never calls Jira, Slack, or the state store directly

This separation is important: it keeps the reasoning layer easy to test,
read, and modify without touching infrastructure code.

Policy rules (applied in order):
1. If the endpoint is healthy and there's an open incident → RECOVER
2. If the endpoint is healthy and no open incident → IGNORE
3. If the endpoint is failing and failure_count < threshold → MONITOR (accumulate)
4. If the endpoint is failing and failure_count >= threshold, no open incident → ESCALATE (create ticket)
5. If the endpoint is failing and there's already an open incident → ESCALATE (update only, no new ticket)

Usage:
    from agent.policy import PolicyEngine
    engine = PolicyEngine()
    decision = engine.evaluate(result, incident, endpoint_config)
    print(decision.action)  # "ignore" | "monitor" | "escalate" | "recover"
"""

from dataclasses import dataclass
from typing import Optional

from tools.endpoint_checker import HealthResult
from state.incident_store import Incident
from config.loader import EndpointConfig
from utils.logger import get_logger

log = get_logger(__name__)


# ---------------------------------------------------------------------------
# PolicyDecision — the output of the policy engine
# ---------------------------------------------------------------------------

@dataclass
class PolicyDecision:
    """
    The result of policy evaluation for one endpoint check.

    The orchestrator reads this and dispatches to the right tools.
    """
    action: str
    """
    What the orchestrator should do:
    - "ignore"   : endpoint is healthy and there's no open incident; do nothing
    - "monitor"  : endpoint is failing but below the escalation threshold; just log
    - "escalate" : endpoint has crossed the failure threshold; create Jira + Slack
    - "recover"  : endpoint was failing but is now healthy; close incident + notify
    """

    reason: str
    """Human-readable explanation of why this decision was made (for logs)."""

    should_create_ticket: bool = False
    """True only when a NEW Jira ticket should be created (first escalation)."""

    should_notify_slack: bool = False
    """True when a Slack notification should be sent."""


# ---------------------------------------------------------------------------
# PolicyEngine
# ---------------------------------------------------------------------------

class PolicyEngine:
    """
    Stateless reasoning engine for incident policy decisions.

    All state is passed in as arguments — the engine itself holds no mutable state.
    This makes it deterministic and trivially testable.
    """

    def evaluate(
        self,
        result: HealthResult,
        incident: Optional[Incident],
        config: EndpointConfig,
    ) -> PolicyDecision:
        """
        Evaluate what action to take for an endpoint health check result.

        This is the core "reasoning" step in the agentic loop. The logic
        below reads almost like a decision tree — intentionally so, to make
        the agent's behaviour transparent and auditable.

        Args:
            result:   The latest health check result.
            incident: The current incident state for this endpoint (may be None).
            config:   The endpoint's configuration (thresholds etc.)

        Returns:
            A PolicyDecision describing what the orchestrator should do next.
        """

        # ----------------------------------------------------------------
        # CASE 1: Endpoint is HEALTHY
        # ----------------------------------------------------------------
        if result.success:
            if incident and incident.is_open:
                # The endpoint was down but is now back up — declare recovery
                decision = PolicyDecision(
                    action="recover",
                    reason=(
                        f"Endpoint is now healthy after {incident.failure_count} "
                        f"consecutive failure(s). Incident has been open for "
                        f"{incident.duration_str()}."
                    ),
                    should_create_ticket=False,
                    should_notify_slack=True,
                )
                log.info(
                    "[POLICY] Recovery detected",
                    endpoint=result.endpoint_name,
                    failures=incident.failure_count,
                    duration=incident.duration_str(),
                )
                return decision

            # Healthy, no open incident — nothing to do
            decision = PolicyDecision(
                action="ignore",
                reason="Endpoint is healthy. No action required.",
                should_create_ticket=False,
                should_notify_slack=False,
            )
            log.debug("[POLICY] Healthy, ignoring", endpoint=result.endpoint_name)
            return decision

        # ----------------------------------------------------------------
        # CASE 2: Endpoint is FAILING
        # ----------------------------------------------------------------

        # Determine current failure count (from existing incident or this is the first)
        current_failure_count = (incident.failure_count if incident else 0) + 1
        threshold = config.failure_threshold

        # ---- Sub-case 2a: Still below the escalation threshold ----
        if current_failure_count < threshold:
            decision = PolicyDecision(
                action="monitor",
                reason=(
                    f"Failure #{current_failure_count} of {threshold} required to escalate. "
                    f"Error: {result.error_type or 'http_error'} — {result.error_message or ''}"
                ),
                should_create_ticket=False,
                should_notify_slack=False,
            )
            log.info(
                "[POLICY] Failure below threshold, monitoring",
                endpoint=result.endpoint_name,
                failure_count=current_failure_count,
                threshold=threshold,
                error_type=result.error_type,
            )
            return decision

        # ---- Sub-case 2b: At or above threshold, existing open incident ----
        if incident and incident.is_open:
            # We already filed a ticket for this outage — don't create a duplicate
            decision = PolicyDecision(
                action="escalate",
                reason=(
                    f"Endpoint continues to fail (failure #{current_failure_count}). "
                    f"Existing incident open (Jira: {incident.jira_key or 'pending'}). "
                    f"No new ticket — deduplication active."
                ),
                should_create_ticket=False,   # <-- deduplication: ticket already exists
                should_notify_slack=False,    # don't spam Slack on every check
            )
            log.warning(
                "[POLICY] Ongoing outage, skipping duplicate ticket",
                endpoint=result.endpoint_name,
                failure_count=current_failure_count,
                jira_key=incident.jira_key,
            )
            return decision

        # ---- Sub-case 2c: At or above threshold, NO existing open incident ----
        # This is the first escalation — create a ticket and notify Slack
        decision = PolicyDecision(
            action="escalate",
            reason=(
                f"Failure threshold reached ({current_failure_count}/{threshold}). "
                f"Error: {result.error_type or 'http_error'} — {result.error_message or ''}. "
                f"Escalating to Jira and Slack."
            ),
            should_create_ticket=True,   # <-- create new Jira ticket
            should_notify_slack=True,    # <-- notify Slack
        )
        log.warning(
            "[POLICY] Threshold crossed — escalating",
            endpoint=result.endpoint_name,
            failure_count=current_failure_count,
            threshold=threshold,
            error_type=result.error_type,
        )
        return decision
