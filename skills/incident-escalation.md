# Skill: Incident Escalation

**Files:** `agent/policy.py`, `tools/github_client.py`, `tools/jira_mcp_client.py`, `tools/slack_client.py`
**Classes:** `PolicyEngine`, `GitHubClient`, `JiraMCPClient`, `SlackClient`

> **Role perspectives:**
> - [Incident Commander](role-commander.md) — decides when to escalate and whether to deduplicate
> - [Technical Writer](role-author.md) — formats the ticket and Slack message content

---

## What This Skill Does

The incident escalation skill is the agent's decision-making and response layer.
When an endpoint has failed enough consecutive times, the agent escalates by:

1. Evaluating whether the failure meets the escalation threshold (Policy Engine)
2. Creating a Jira ticket with full diagnostic context (Jira Client)
3. Posting a rich Slack alert with the ticket link (Slack Client)
4. Persisting the incident state to prevent duplicates (Incident Store)

---

## Decision Logic (Policy Engine)

The `PolicyEngine.evaluate()` method applies these rules in order:

```
if endpoint is HEALTHY:
    if open incident exists → RECOVER (see recovery-detection.md)
    else                    → IGNORE

if endpoint is FAILING:
    if failure_count < threshold         → MONITOR (log only)
    if failure_count >= threshold:
        if open incident exists          → ESCALATE (no new ticket — dedup)
        if no open incident              → ESCALATE (create ticket + notify)
```

### Key Parameters

| Parameter | Config Field | Default | Description |
|-----------|-------------|---------|-------------|
| Failure threshold | `failure_threshold` | 3 | Consecutive failures before escalation |
| Check interval | `check_interval_seconds` | 60 | How often to check (affects time-to-escalate) |

---

## Deduplication

**This is the most important property of the escalation skill.**

Once a Jira ticket is created for an endpoint outage, the agent will NOT create
another ticket for the same endpoint until that incident is closed (recovered).

The deduplication logic works like this:

1. When an incident is first escalated, `should_create_ticket=True` is set in the
   `PolicyDecision` and a Jira ticket is created.
2. The ticket key and URL are stored in `data/incidents.json` under the endpoint name.
3. On subsequent check cycles, the policy engine sees `incident.is_open = True` and
   sets `should_create_ticket=False` — no new ticket is created.
4. When the endpoint recovers, the incident is closed (`status="closed"`).
5. If the endpoint fails again after recovery, a NEW incident is opened and a NEW
   ticket is created.

---

## Jira Ticket Contents

Each ticket includes:
- **Summary:** `[EWA] Endpoint DOWN: {name} ({error_type})`
- **Description:** Structured Jira wiki markup with:
  - Endpoint name and URL
  - Detection timestamp
  - Error type and message
  - HTTP status code (if available)
  - Response time (if available)
  - Plain-English diagnostic summary
  - EWA attribution footer
- **Labels:** `ewa-automated`, `endpoint-monitor`
- **Priority:** High
- **Issue Type:** Configurable via `JIRA_ISSUE_TYPE` (default: Bug)

---

## Slack Alert Contents (Block Kit)

The Slack message uses rich Block Kit formatting:
- **Header:** `:red_circle: Endpoint Down: {name}`
- **Fields:**
  - Endpoint name
  - URL
  - Error type
  - Detection timestamp
  - Status code (if available)
  - Response time (if available)
- **Error details:** Code block with truncated error message
- **Jira link:** If a ticket was created, a clickable link appears
- **Footer:** EWA attribution

---

## Escalation Timeline Example

```
T+0s   : Endpoint returns HTTP 503
T+0s   : PolicyDecision → "monitor" (failure 1 of 3)
T+60s  : Endpoint still returns HTTP 503
T+60s  : PolicyDecision → "monitor" (failure 2 of 3)
T+120s : Endpoint still returns HTTP 503
T+120s : PolicyDecision → "escalate" (threshold crossed!)
           → JiraClient.create_issue() → OPS-42
           → IncidentStore.open_incident() + set_jira_info(OPS-42)
           → SlackClient.post_alert(ticket=OPS-42)
T+180s : Endpoint still returns HTTP 503
T+180s : PolicyDecision → "escalate" (incident open, skip ticket — dedup)
T+240s : Endpoint returns HTTP 200
T+240s : PolicyDecision → "recover" (see recovery-detection.md)
```

---

## Extending the Escalation Skill

### Add a new notification channel (e.g. PagerDuty)

1. Create `tools/pagerduty_client.py` extending `BaseTool`
2. Instantiate it in `agent/orchestrator.py`
3. In `_handle_escalate()`, call it alongside the Slack client
4. Add `PAGERDUTY_API_KEY` to `.env.example` and `CLAUDE.md`

### Add severity levels

In `agent/policy.py`, compute severity from the error type:
```python
severity = "P1" if result.error_type == "dns" else "P2"
```
Then pass `severity` to `JiraClient.create_issue()` to set the Jira priority field.
