# Role: System Architect

> **Hat:** Strategic designer of the monitoring system
> **Worn when:** Setting up EWA, adding new endpoints, tuning thresholds, deciding tooling

---

## What This Role Does

The System Architect is responsible for answering: *"What should we monitor, how often, and under what conditions should we act?"*

This role is exercised **before the agent runs** — it shapes the configuration and tooling choices that the agent will act on. It does not write incident tickets or send alerts; it designs the rules that govern when those things happen.

---

## Where This Role Lives in the Code

| Decision | File | Element |
|----------|------|---------|
| What to monitor | `config/endpoints.yaml` | `endpoints:` list |
| How often to check | `config/endpoints.yaml` | `check_interval_seconds` |
| How many failures before escalation | `config/endpoints.yaml` | `failure_threshold` |
| What counts as "healthy" | `config/endpoints.yaml` | `expected_status_codes` |
| Which issue tracker to use | `.env` → `ISSUE_TRACKER` | `github` or `jira` |
| Where incidents are persisted | `.env` → `EWA_STATE_PATH` | `data/incidents.json` |
| How the policy engine reasons | `agent/policy.py` | `PolicyEngine.evaluate()` |

---

## The Architect's Reasoning Framework

When designing or reviewing a monitoring configuration, the Architect asks:

```
1. What is the blast radius if this endpoint goes down?
   → High blast radius = lower failure_threshold (escalate sooner)
   → Low blast radius = higher threshold (tolerate some flakiness)

2. What is the expected response time of this endpoint?
   → Set timeout_seconds to 2–3× the p99 latency
   → Tight timeouts cause false positives; loose timeouts mask real issues

3. What HTTP statuses are actually healthy for this endpoint?
   → Not every service returns 200
   → learnbyinsight.com returns 406 without an Accept header → add 406 to expected_status_codes

4. How noisy is this endpoint?
   → Flaky services: increase failure_threshold to 3–5
   → Critical services: threshold of 1–2 so alerts fire immediately

5. Who needs to know when it's down?
   → ISSUE_TRACKER=github → engineers get a GitHub Issue
   → ISSUE_TRACKER=jira   → ops team gets a Jira ticket
   → Both paths notify Slack immediately
```

---

## Concrete Example: Designing the LearnByInsight Endpoint

```yaml
# Architect's decisions for https://learnbyinsight.com:
endpoints:
  - name: LearnByInsight
    url: https://learnbyinsight.com
    method: GET
    timeout_seconds: 15          # Architect: this is a content site, not a low-latency API
    expected_status_codes:
      - 200
      - 406                      # Architect: server rejects no-Accept-header requests — 406 is OK here
    failure_threshold: 2         # Architect: public site, flag after 2 consecutive failures
    check_interval_seconds: 60   # Architect: once per minute is enough for a learning site
```

**Why 406 is acceptable here:** The architect inspected the live response and found the server returns 406 when no `Accept` header is sent. Rather than adding headers (which would test header handling, not uptime), the architect accepts 406 as proof the server is alive.

---

## Architectural Trade-offs This Kit Demonstrates

| Trade-off | Choice Made | Why |
|-----------|-------------|-----|
| Polling vs push | Polling (periodic check loop) | Simple, no agent dependency on the endpoint; works for any HTTP service |
| One failure vs N failures before alerting | Configurable `failure_threshold` | Trades latency-to-alert for noise reduction |
| SDK vs MCP for integrations | MCP (stdio subprocesses) | No library to pin; tools are external capabilities, not embedded code |
| GitHub Issues vs Jira | Switchable via `ISSUE_TRACKER` | Different teams have different toolchains; the agent shouldn't care |
| Stateless vs stateful agent | Stateful (JSON store) | Required for deduplication; enables correct duration tracking and restart survival |

---

## How to Extend This Role

**Add a new endpoint:**
1. Open `config/endpoints.yaml`
2. Add an entry under `endpoints:` following the existing structure
3. Ask: what status codes are healthy? what timeout? what failure threshold?

**Add a new issue tracker:**
1. Create `tools/my_tracker_client.py` extending `BaseTool`
2. Return an object with `.key` and `.url` from `create_issue()`
3. Register it in `agent/orchestrator._build_ticket_client()`
4. Add `MY_TRACKER=...` as a valid `ISSUE_TRACKER` value

**Add a new policy rule:**
1. Open `agent/policy.py`
2. Add a condition to `PolicyEngine.evaluate()`
3. Consider adding a new `PolicyDecision.action` value and a matching handler in `orchestrator._check_endpoint()`

---

## What the Architect Does NOT Do

- Does not write the ticket body (that's the [Technical Writer](role-author.md) role)
- Does not decide whether a specific outage warrants a call (that's the [Incident Commander](role-commander.md))
- Does not interpret individual HealthResult signals (that's the [Incident Analyst](role-analyst.md))

The Architect sets the rules; the other roles execute within them.
