# Role: Recovery Validator

> **Hat:** Confirms genuine recovery and communicates the all-clear
> **Worn when:** A previously failing endpoint returns a healthy response

---

## What This Role Does

The Recovery Validator answers: *"Is the endpoint really back, and what was the impact?"*

This role closes the incident lifecycle. It is activated when the agent sees a successful health check for an endpoint that has an open incident. The Validator must:

1. Confirm recovery is genuine (not a transient flicker)
2. Calculate the outage impact (duration, failure count)
3. Close the incident record cleanly
4. Communicate the all-clear to the team

---

## Where This Role Lives in the Code

| Responsibility | File | Method |
|----------------|------|--------|
| Detecting recovery | `agent/policy.py` | `PolicyEngine.evaluate()` → action="recover" |
| Closing the incident | `state/incident_store.py` | `IncidentStore.close_incident()` |
| Calculating outage duration | `state/incident_store.py` | `Incident.duration_str()` |
| Posting the all-clear | `tools/slack_client.py` | `_build_recovery_text()` |
| Orchestrating the flow | `agent/orchestrator.py` | `_handle_recover()` |

---

## The Validator's Recovery Signal

Recovery is detected the moment a health check returns `success=True` for an endpoint with an open incident:

```python
# agent/policy.py
if result.success and incident and incident.is_open:
    return PolicyDecision(
        action="recover",
        reason="Endpoint is healthy again — closing incident",
        should_create_ticket=False,
        should_notify_slack=True,
    )
```

**One success is enough.** This is an intentional design choice: fast recovery detection matters more than avoiding rare false recoveries. If an endpoint bounces (goes down again after one success), the policy engine opens a new incident on the next failure cycle.

---

## The Validator's Output: Outage Impact Report

When closing an incident, the Validator computes:

```
Closed incident: LearnByInsight

Outage summary:
  First failure:  2024-01-15 10:28:15 UTC
  Last failure:   2024-01-15 11:07:15 UTC
  Recovered at:   2024-01-15 11:08:15 UTC
  Duration:       40m
  Failure count:  40 (one per check cycle)
  Ticket:         #42 → https://github.intuit.com/.../issues/42
```

The duration is computed by `Incident.duration_str()` in `state/incident_store.py`:

```python
delta = now - self.first_failure_at
hours, remainder = divmod(int(delta.total_seconds()), 3600)
minutes = remainder // 60
if hours:
    return f"{hours}h {minutes}m"
return f"{minutes}m"
```

---

## Concrete Example: Slack Recovery Notification

```
✅ *Endpoint Recovered: LearnByInsight*

The following endpoint has returned to a healthy state.

• *Endpoint:* LearnByInsight
• *URL:* https://learnbyinsight.com
• *Outage duration:* 40m
• *Recovered at:* 2024-01-15 11:08:15 UTC

Incident ticket #42 remains open for post-incident review.
```

The Validator deliberately does NOT close the GitHub/Jira ticket automatically. The engineering team may want to:
- Add a root cause analysis
- Link related incidents
- Set a custom resolution status
- Schedule a retrospective

The Validator's job is to signal recovery, not to determine why it happened or whether the fix is permanent.

---

## The Validator's State Transition

Before recovery:
```json
{
  "LearnByInsight": {
    "status": "open",
    "failure_count": 40,
    "first_failure_at": "2024-01-15T10:28:15Z",
    "last_failure_at": "2024-01-15T11:07:15Z",
    "jira_key": "#42",
    "jira_url": "https://github.intuit.com/.../issues/42"
  }
}
```

After recovery:
```json
{
  "LearnByInsight": {
    "status": "closed",
    "failure_count": 40,
    "first_failure_at": "2024-01-15T10:28:15Z",
    "last_failure_at": "2024-01-15T11:07:15Z",
    "recovered_at": "2024-01-15T11:08:15Z",
    "jira_key": "#42",
    "jira_url": "https://github.intuit.com/.../issues/42"
  }
}
```

`status: "closed"` is the gate. The next time this endpoint fails, the [Incident Commander](role-commander.md) will see no open incident and open a fresh one — creating a new ticket, not reusing the closed one.

---

## What Happens If the Agent Restarts During an Outage?

Because state is persisted to `data/incidents.json` before any Slack or ticket calls, the Validator can always complete its work after a restart:

- The open incident survives the restart
- `failure_count` and `first_failure_at` are preserved
- Duration is calculated from the original `first_failure_at`, not from the restart time
- Deduplication continues to work — no new tickets

This is why `IncidentStore` uses atomic writes (write to a temp file, then rename) — a crash mid-write cannot corrupt the state file.

---

## How to Extend This Role

**Require N consecutive successes before declaring recovery (conservative mode):**

```python
# In agent/policy.py:
if result.success and incident and incident.is_open:
    # Check if we've seen enough consecutive successes
    if incident.consecutive_successes < config.recovery_threshold:
        return PolicyDecision(action="monitor_recovery", ...)
    else:
        return PolicyDecision(action="recover", ...)
```
Add `consecutive_successes` to `Incident` and increment it in `IncidentStore.record_success()`.

**Auto-close the GitHub issue on recovery:**

```python
# In agent/orchestrator._handle_recover():
if closed_incident and closed_incident.jira_key:
    # Close the GitHub issue via the MCP server
    self.ticket_client.close_issue(closed_incident.jira_key)
```
Add a `close_issue()` method to `GitHubClient` that calls the `update_issue` MCP tool with `state="closed"`.

**Send an outage report email on recovery:**

```python
# In agent/orchestrator._handle_recover():
self.email_client.send_report(
    endpoint=config.name,
    duration=duration,
    failure_count=closed_incident.failure_count,
    ticket_url=closed_incident.jira_url,
)
```

---

## What the Validator Does NOT Do

- Does not decide IF to escalate (that's the [Incident Commander](role-commander.md))
- Does not reopen or update the GitHub/Jira ticket (by design — left to the team)
- Does not analyze why recovery occurred (that's a human retrospective)

The Validator's job ends at: incident closed, team notified, state clean.
