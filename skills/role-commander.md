# Role: Incident Commander

> **Hat:** Decision-maker for escalation, monitoring, and recovery
> **Worn when:** The PolicyEngine evaluates a HealthResult against current incident state

---

## What This Role Does

The Incident Commander reads the analyst's signal and the current incident history, then decides: *"What should we do right now — ignore, watch, escalate, or stand down?"*

This role is the **reasoning core** of the agent. It is implemented as a pure function with no side effects — it only reasons and returns a decision. Every action the agent takes (creating a ticket, posting to Slack, incrementing a counter) is a consequence of this role's decision.

---

## Where This Role Lives in the Code

| Responsibility | File | Method |
|----------------|------|--------|
| Decision logic | `agent/policy.py` | `PolicyEngine.evaluate()` |
| Decision model | `agent/policy.py` | `PolicyDecision` dataclass |
| Dispatching actions | `agent/orchestrator.py` | `_check_endpoint()` |
| Escalation handler | `agent/orchestrator.py` | `_handle_escalate()` |
| Monitor handler | `agent/orchestrator.py` | `_handle_monitor()` |
| Recovery handler | `agent/orchestrator.py` | `_handle_recover()` |
| Ignore handler | `agent/orchestrator.py` | `_handle_ignore()` |

---

## The Commander's Decision Tree

```
INPUT:
  result: HealthResult      ← from the Incident Analyst
  incident: Incident|None   ← from the state store (what do we already know?)
  config: EndpointConfig    ← from the Architect's configuration

DECISION LOGIC:

  if result.success == True:
      if incident exists and incident.is_open:
          → RECOVER
            "Endpoint was DOWN, now healthy. Close the incident."
            should_notify_slack = True
            should_create_ticket = False  (no new ticket needed)
      else:
          → IGNORE
            "Endpoint is healthy. No action needed."

  if result.success == False:
      current_failures = incident.failure_count if incident else 0
      new_failure_count = current_failures + 1

      if new_failure_count < config.failure_threshold:
          → MONITOR
            "Failure detected, but below threshold. Watch and wait."
            should_notify_slack = False
            should_create_ticket = False

      if new_failure_count >= config.failure_threshold:
          if incident and incident.is_open:
              → ESCALATE (ongoing)
                "Threshold crossed and incident already open. Dedup — no new ticket."
                should_create_ticket = False
                should_notify_slack = False   (already notified on first escalation)
          else:
              → ESCALATE (new)
                "Threshold crossed, no open incident. Create ticket, notify Slack."
                should_create_ticket = True
                should_notify_slack = True
```

---

## The Commander's Most Important Rule: Deduplication

**Once a ticket is open, do not open another one.**

This is the hardest judgment call to get right in incident management, and EWA handles it explicitly:

```python
# agent/policy.py
if incident and incident.is_open:
    # Incident already open — ongoing outage, not a new one
    should_create_ticket = False
```

Without this, a 30-minute outage with 60-second checks would create 30 tickets. With it, one ticket is created at escalation and remains the single source of truth until recovery.

The deduplication state is stored in `data/incidents.json` and survives agent restarts.

---

## Concrete Example: Full Incident Lifecycle

```
State: No open incident for "LearnByInsight"

Cycle 1: EndpointChecker returns success=False (timeout)
  Commander sees: failure_count=0 → threshold=2 → 1 < 2 → MONITOR
  Action: increment failure count → failure_count=1

Cycle 2: EndpointChecker returns success=False (timeout again)
  Commander sees: failure_count=1 → threshold=2 → 2 >= 2 → ESCALATE (new)
  Action: create GitHub Issue, post Slack alert, open incident
  Ticket: #42

Cycle 3: EndpointChecker returns success=False (still down)
  Commander sees: incident open (is_open=True) → ESCALATE (ongoing)
  Action: increment failure count only. No new ticket. No new Slack message.
  Reason: "Engineers already know. Don't noise them again."

Cycle 4: EndpointChecker returns success=True (recovered!)
  Commander sees: success=True + incident open → RECOVER
  Action: close incident, post recovery to Slack
```

---

## The Commander's Constraints (What It Cannot Do)

The Commander is a **pure reasoning function** — it:
- Has NO knowledge of Slack, GitHub, or Jira
- Makes NO network calls
- Has NO side effects
- Returns ONLY a `PolicyDecision` dataclass

This separation means you can unit-test the Commander completely offline:

```python
from agent.policy import PolicyEngine, PolicyDecision
from tools.endpoint_checker import HealthResult
from state.incident_store import Incident

engine = PolicyEngine()
result = HealthResult(success=False, error_type="timeout", ...)
decision = engine.evaluate(result=result, incident=None, config=config)
assert decision.action == "monitor"       # no open incident yet
assert decision.should_create_ticket == False
```

---

## How to Extend This Role

**Add a new policy action (e.g. "page"):**

```python
# In agent/policy.py:
if new_failure_count >= config.pagerduty_threshold:
    return PolicyDecision(
        action="page",
        reason=f"Failure count {new_failure_count} exceeded PagerDuty threshold",
        should_create_ticket=True,
        should_notify_slack=True,
        should_page=True,   # add this field to PolicyDecision
    )

# In agent/orchestrator._check_endpoint():
elif decision.action == "page":
    self._handle_page(config, result, decision, current_incident)
```

**Add severity tiers:**

```python
# In agent/policy.py, inside the ESCALATE branch:
severity = "critical" if result.error_type in ("dns", "connection_error") else "warning"
return PolicyDecision(action="escalate", severity=severity, ...)
```

**Add a recovery threshold (require N successes before closing):**

```python
# Track success streak in incident_store
if incident and incident.is_open and result.success:
    if incident.success_streak < config.recovery_threshold:
        return PolicyDecision(action="monitor", reason="Recovery not yet confirmed")
    else:
        return PolicyDecision(action="recover", ...)
```

---

## What the Commander Does NOT Do

- Does not inspect HTTP responses directly (that's the [Incident Analyst](role-analyst.md))
- Does not write tickets (that's the [Technical Writer](role-author.md))
- Does not decide what to monitor (that's the [System Architect](role-architect.md))

The Commander applies policy rules to signals. That's all.
