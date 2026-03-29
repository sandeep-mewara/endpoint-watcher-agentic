# Role: Developer / Extender

> **Hat:** Engineer who extends, customises, or learns from the EWA codebase
> **Worn when:** You want to add a new tool, endpoint, policy rule, or integration

---

## What This Role Does

The Developer is the meta-role — the person (or agent) reading this kit to understand how it works and how to change it. It answers: *"Where do I make changes to get the behaviour I want?"*

Every other role in this skills folder describes what EWA does _by default_. The Developer role describes how to _change_ any of it.

---

## The Extension Points at a Glance

```
Want to change...                Look here
──────────────────────────────────────────────────────────
What gets monitored              config/endpoints.yaml
How failure is classified        tools/endpoint_checker.py
When to escalate                 agent/policy.py
Where tickets go                 ISSUE_TRACKER env var
                                 or tools/github_client.py
                                 or tools/jira_mcp_client.py
What the ticket says             tools/github_client._build_body()
                                 tools/jira_mcp_client._build_description()
Where Slack messages go          SLACK_CHANNEL env var
                                 or tools/slack_client.py
How incidents are stored         state/incident_store.py
How the loop runs                agent/orchestrator.py
```

---

## EWA's Core Design Contract

Before extending EWA, understand the one rule everything follows:

> **Tools are external capabilities. The orchestrator only decides which tool to call.**

This means:
- Every integration (GitHub, Jira, Slack, endpoint HTTP) is a `BaseTool` subclass
- The orchestrator never imports HTTP libraries, ticket SDKs, or Slack clients directly
- The policy engine is a pure function — zero side effects, zero network calls
- State is persisted separately from logic; tools don't own state

Break this contract and EWA becomes hard to test, extend, and reason about.

---

## How to Add a New Tool (e.g. PagerDuty)

**Step 1: Create the tool**

```python
# tools/pagerduty_client.py
from tools.base import BaseTool
from tools.mcp_runner import call_mcp_tool  # or use requests directly

class PagerDutyClient(BaseTool):
    name = "pagerduty_client"
    description = "Triggers a PagerDuty incident for critical failures"

    def __init__(self, dry_run: bool = False):
        self.dry_run = dry_run

    def execute(self, **kwargs) -> dict:
        result = kwargs["result"]
        if self.dry_run:
            log.info("[DRY RUN] Would trigger PagerDuty", endpoint=result.endpoint_name)
            return {"success": True}
        # ... real implementation
        return {"success": True}
```

**Step 2: Wire it into the orchestrator**

```python
# agent/orchestrator.py __init__():
self.pagerduty_client = PagerDutyClient(dry_run=dry_run)
```

**Step 3: Call it from the right action handler**

```python
# agent/orchestrator._handle_escalate():
if decision.should_page:   # you'll add this field to PolicyDecision
    self.pagerduty_client.execute(result=result)
```

**Step 4: Add env vars**

```bash
# .env.example
PAGERDUTY_API_KEY=your_key_here
PAGERDUTY_SERVICE_ID=your_service_id
```

---

## How to Add a New Policy Rule

The policy engine (`agent/policy.py`) is the only place that contains `if/elif` decision logic. Adding a rule means adding a condition here:

```python
# Example: Add "critical" action for DNS failures (always escalate immediately)
def evaluate(self, result, incident, config):
    # New rule: DNS failures are always critical regardless of threshold
    if not result.success and result.error_type == "dns":
        return PolicyDecision(
            action="escalate",
            reason="DNS failure — escalating immediately (threshold bypassed)",
            should_create_ticket=incident is None or not incident.is_open,
            should_notify_slack=True,
        )

    # ... rest of existing logic
```

No changes needed anywhere else — the new rule only affects the Commander's output.

---

## How to Add a New Issue Tracker

1. Create `tools/my_tracker_client.py` extending `BaseTool`
2. Implement `create_issue(result: HealthResult)` returning an object with `.key` and `.url`
3. In `agent/orchestrator._build_ticket_client()`, add:
   ```python
   elif tracker == "my_tracker":
       from tools.my_tracker_client import MyTrackerClient
       return MyTrackerClient(dry_run=dry_run)
   ```
4. Add `"my_tracker"` to `_VALID_TRACKERS`
5. Set `ISSUE_TRACKER=my_tracker` in `.env`

The orchestrator, Slack client, and state store will all work without modification because they only access `.key` and `.url`.

---

## How to Test Your Changes

**Dry-run mode is your first friend:**

```bash
python main.py --dry-run --once
```

This runs the full agent loop but every tool logs its intent instead of making real calls. Use it to verify your new code paths are reached correctly.

**Unit-test the policy engine directly:**

```python
from agent.policy import PolicyEngine
from tools.endpoint_checker import HealthResult
from datetime import datetime, timezone

engine = PolicyEngine()
result = HealthResult(
    endpoint_name="test",
    url="https://example.com",
    success=False,
    status_code=503,
    error_type="http_error",
    error_message="503 Service Unavailable",
    response_time_ms=200.0,
    checked_at=datetime.now(timezone.utc),
)

# Test: below threshold
decision = engine.evaluate(result=result, incident=None, config=config_with_threshold_3)
assert decision.action == "monitor"
assert not decision.should_create_ticket
```

**Integration test with a real failing endpoint:**

Point `config/endpoints.yaml` at `https://httpbin.org/status/503`:
```yaml
- name: "Test Failure Endpoint"
  url: "https://httpbin.org/status/503"
  expected_status_codes: [200]
  failure_threshold: 1
```
Then run `python main.py --dry-run --once` and verify the incident is created and the correct dry-run logs appear.

---

## The Agentic Pattern: What This Kit Teaches

If you've read all the role files, you've seen the full agentic loop in action:

```
OBSERVE   → Incident Analyst   (tools/endpoint_checker.py)
             "What happened?"

REASON    → Incident Commander (agent/policy.py)
             "What should we do?"

ACT       → Technical Writer   (tools/github_client.py, tools/slack_client.py)
             "Create the ticket, send the alert"

REMEMBER  → Recovery Validator (state/incident_store.py)
             "Update state so we don't repeat ourselves"

DESIGN    → System Architect   (config/endpoints.yaml, agent/policy.py rules)
             "What rules govern all of the above?"
```

Each role is isolated. Each communicates through typed data structures (`HealthResult`, `PolicyDecision`, `Incident`). None knows what the others do internally.

This is the same pattern Claude uses when it calls tools: observe (read files, search), reason (decide what to do), act (call tools), remember (update state). EWA is a minimal, runnable implementation of that pattern for a real operational problem.

---

## Common Extension Mistakes to Avoid

| Mistake | Better Approach |
|---------|----------------|
| Adding HTTP calls inside `PolicyEngine.evaluate()` | Keep the policy engine pure; put side effects in the orchestrator's action handlers |
| Hardcoding Slack channel or repo inside a tool | Read from env vars; the tool shouldn't know its own deployment config |
| Catching all exceptions silently in a tool | Let exceptions propagate or log them explicitly; the retry wrapper in `github_client.py` shows the right pattern |
| Storing incident state inside a tool | All state goes through `IncidentStore`; tools are stateless |
| Writing directly to `data/incidents.json` | Always use `IncidentStore` methods; they handle atomic writes |
