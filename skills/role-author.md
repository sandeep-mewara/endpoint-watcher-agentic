# Role: Technical Writer / Ticket Author

> **Hat:** Structures incident context into clear, actionable tickets
> **Worn when:** The Incident Commander decides `should_create_ticket=True`

---

## What This Role Does

The Technical Writer transforms raw failure data into a well-structured incident ticket that an engineer can act on without needing to re-investigate from scratch. It answers: *"If someone picks up this ticket cold at 2 AM, what do they need to know immediately?"*

This role is responsible for the **content and format** of every GitHub Issue and Jira ticket EWA creates. The quality of this output determines whether the on-call engineer spends 30 seconds understanding the incident or 30 minutes re-running the same analysis the agent already did.

---

## Where This Role Lives in the Code

| Responsibility | File | Method |
|----------------|------|--------|
| GitHub issue title | `tools/github_client.py` | `_build_title()` |
| GitHub issue body | `tools/github_client.py` | `_build_body()` |
| GitHub diagnostic paragraph | `tools/github_client.py` | `_diagnostic_summary()` |
| Jira issue summary | `tools/jira_mcp_client.py` | `_build_summary()` |
| Jira issue description | `tools/jira_mcp_client.py` | `_build_description()` |
| Jira diagnostic paragraph | `tools/jira_mcp_client.py` | `_diagnostic_summary()` |
| Slack alert message | `tools/slack_client.py` | `_build_alert_text()` |
| Slack recovery message | `tools/slack_client.py` | `_build_recovery_text()` |

---

## The Author's Content Model

Every ticket EWA creates answers five questions:

```
1. WHAT happened?
   → "[EWA] Endpoint DOWN: LearnByInsight (timeout)"
   → The title alone tells you: system, status, and failure class

2. WHERE is it?
   → URL: https://learnbyinsight.com
   → The actual endpoint — no hunting through dashboards

3. WHEN did it start?
   → Detected At: 2024-01-15 10:30:15 UTC
   → Precise timestamp, always in UTC

4. HOW bad is it?
   → Error Type: timeout
   → HTTP Status: N/A (no response)
   → Response Time: 15001ms (hit the full timeout)

5. WHY might this be happening?
   → Diagnostic Summary: "The endpoint did not respond within the configured timeout.
      This may indicate the service is overloaded, a network issue, or the host is unreachable."
   → Hypotheses, not conclusions — enough to start an investigation
```

---

## Concrete Example: GitHub Issue Output

```markdown
## Endpoint Health Alert

| Field | Value |
|-------|-------|
| **Endpoint** | LearnByInsight |
| **URL** | https://learnbyinsight.com |
| **Detected At** | 2024-01-15 10:30:15 UTC |
| **Error Type** | `timeout` |
| **Response Time** | 15001ms |

## Error Details

```
Request timed out after 15s (attempt 3/3)
```

## Diagnostic Summary

The endpoint did not respond within the configured timeout.
This may indicate the service is overloaded, a network issue,
or the host is unreachable.

---

> _This issue was automatically created by the Endpoint Watch Agent (EWA)._
> _Do not edit the title line — EWA uses it for deduplication._
```

**The deduplication footer matters.** If an engineer edits the title (e.g. changes "DOWN" to "RESOLVED"), EWA's title-based deduplication in future releases could break. The footer makes this constraint visible.

---

## Concrete Example: Slack Alert

```
🔴 *Endpoint Alert: LearnByInsight*

The following endpoint is DOWN and requires attention.

• *Endpoint:* LearnByInsight
• *URL:* https://learnbyinsight.com
• *Error:* timeout
• *Detected at:* 2024-01-15 10:30:15 UTC
• *Response time:* 15001ms

*Error details:* Request timed out after 15s (attempt 3/3)

📋 *Incident ticket:* #42 — https://github.intuit.com/smewara/ep-watcher-agentic/issues/42
```

The Slack message is intentionally shorter than the ticket — it's a notification, not documentation. Its job is to get the right person to click the ticket link.

---

## Format Differences: GitHub vs Jira

The same content is formatted differently for each tracker:

| Element | GitHub (Markdown) | Jira (Wiki markup) |
|---------|------------------|---------------------|
| Heading | `## Endpoint Health Alert` | `h2. Endpoint Health Alert` |
| Bold | `**Endpoint**` | `*Endpoint*` |
| Code block | ` ``` ` (fenced) | `{code}...{code}` |
| Table | Markdown table | Manual spacing or wiki tables |
| Horizontal rule | `---` | `----` |

This translation is handled by `_build_body()` vs `_build_description()` — same data, different rendering. Both methods call the same `_diagnostic_summary()` logic.

---

## How to Extend This Role

**Add runbook links to tickets:**

```python
# In github_client._build_body():
runbook_url = self._get_runbook_url(result.endpoint_name)
if runbook_url:
    lines.append(f"## Runbook\n\n[Incident Runbook]({runbook_url})")
```

**Add a severity tag to the title:**

```python
# In github_client._build_title():
severity = "P1" if result.error_type in ("dns", "connection_error") else "P2"
return f"[EWA][{severity}] Endpoint DOWN: {result.endpoint_name} ({error_label})"
```

**Include recent health history in the ticket body:**

Pass the incident store's failure history into `_build_body()` and add a section like:
```markdown
## Failure History
- First failure: 2024-01-15 10:28:15 UTC
- Failure count: 3 (at time of ticket creation)
```

**Add on-call owner to the Slack message:**

Read a mapping file (endpoint → Slack user ID) and tag the owner:
```python
owner = self._get_owner(result.endpoint_name)  # e.g. "@smewara"
text = f"... {owner} — this is your endpoint."
```

---

## What the Author Does NOT Do

- Does not decide IF a ticket should be created (that's the [Incident Commander](role-commander.md))
- Does not make the API call to GitHub/Jira (that's the `call_mcp_tool()` runner)
- Does not classify the failure (that's the [Incident Analyst](role-analyst.md))

The Author only formats. If you want a different ticket structure, this is the only place to change.
