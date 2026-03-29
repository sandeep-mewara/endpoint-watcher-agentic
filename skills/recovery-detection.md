# Skill: Recovery Detection

**Files:** `agent/policy.py`, `state/incident_store.py`, `tools/slack_client.py`
**Classes:** `PolicyEngine`, `IncidentStore`, `SlackClient`

> **Role perspective:** This skill is orchestrated by the [Recovery Validator](role-validator.md) role.
> The Validator confirms recovery, computes outage impact, and communicates the all-clear.

---

## What This Skill Does

The recovery detection skill closes the loop on incident management. When a
previously failing endpoint starts returning healthy responses again, the agent:

1. Detects the transition from failure → healthy (Policy Engine)
2. Closes the incident in the state store (Incident Store)
3. Calculates the total outage duration
4. Posts a recovery notification to Slack (Slack Client)

---

## How Recovery Is Detected

Recovery is detected when **all three** of these conditions are true:
1. The latest health check returned `success=True`
2. There is a currently open incident for this endpoint (`incident.status == "open"`)
3. The policy engine's `evaluate()` is called (i.e., the agent is running)

There is no "recovery threshold" — one successful check is enough to close the
incident. This is intentional: we want fast recovery detection.

If you want a more conservative approach (e.g., 2 consecutive successes before
closing), add a `recovery_threshold` field to `EndpointConfig` and track a
`success_count` in the incident store.

---

## Recovery Flow

```
Normal operation:
  T+0   : Endpoint was DOWN, incident OPS-42 is open
  T+60  : Endpoint check → HTTP 200 ✓
  T+60  : PolicyEngine → action="recover" (success=True, incident is open)
  T+60  : Orchestrator calls _handle_recover()
  T+60  : IncidentStore.close_incident("Production API")
            → sets status="closed", recovered_at=now
            → calculates duration from first_failure_at to now
  T+60  : SlackClient.post_recovery(name, url, duration="42m")
            → green Slack message posted
```

---

## Outage Duration Calculation

The `Incident.duration_str()` method computes the time from `first_failure_at`
to `recovered_at` (or now, if not yet closed).

Examples:
- `"5m"` — 5 minutes
- `"1h 23m"` — 1 hour 23 minutes

---

## Slack Recovery Message Contents

The recovery notification uses green Block Kit formatting:
- **Header:** `:large_green_circle: Endpoint Recovered: {name}`
- **Fields:**
  - Endpoint name
  - URL
  - Outage duration (e.g. "42m")
  - Recovery timestamp
- **Footer:** EWA attribution

---

## State After Recovery

After recovery, `data/incidents.json` looks like:

```json
{
  "Production API": {
    "endpoint_name": "Production API",
    "url": "https://api.example.com/health",
    "status": "closed",
    "failure_count": 5,
    "first_failure_at": "2024-01-15T10:30:00Z",
    "last_failure_at": "2024-01-15T11:05:00Z",
    "recovered_at": "2024-01-15T11:12:00Z",
    "jira_key": "OPS-42",
    "jira_url": "https://yourorg.atlassian.net/browse/OPS-42"
  }
}
```

The `status` is `"closed"` so the next failure will open a **new** incident and
create a **new** Jira ticket.

---

## What Happens If the Agent Restarts During an Outage?

Because incident state is persisted to `data/incidents.json`:
- On restart, the orchestrator loads the existing state
- The open incident is still there with the correct failure count and Jira key
- Deduplication continues to work — no duplicate tickets are created
- When the endpoint recovers, the duration is calculated correctly from the
  original `first_failure_at`

This is one of the key benefits of persistent state in an agentic system.

---

## Jira Ticket Status

EWA does NOT automatically transition the Jira ticket when recovery is detected.
This is intentional — the engineering team may want to:
- Add a root cause analysis
- Link related issues
- Set a custom resolution

To auto-close the Jira ticket on recovery, add a `transition_issue()` call in
`agent/orchestrator._handle_recover()`:

```python
if closed_incident and closed_incident.jira_key:
    self.jira_client.transition_to_done(closed_incident.jira_key)
```

And implement `transition_to_done()` in `tools/jira_client.py` using the Jira
SDK's `transitions()` and `transition_issue()` methods.
