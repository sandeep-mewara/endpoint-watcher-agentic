# EWA Skills & Roles

The `skills/` folder contains two types of files:

---

## Role Files — "The Different Hats"

Each role file describes a **distinct perspective** on the agent's behaviour. Understanding roles helps you reason about *who* is doing *what* at each step of the agentic loop, and *where* to make changes when you want different behaviour.

| File | Role | Active During | Key Question Answered |
|------|------|--------------|----------------------|
| [role-architect.md](role-architect.md) | System Architect | Setup & configuration | What should we monitor, with what rules? |
| [role-analyst.md](role-analyst.md) | Incident Analyst | Every health check | What actually went wrong? |
| [role-commander.md](role-commander.md) | Incident Commander | Policy evaluation | What should we do about it? |
| [role-author.md](role-author.md) | Technical Writer | Ticket & alert creation | What do we tell the team? |
| [role-validator.md](role-validator.md) | Recovery Validator | Recovery detection | Is it really back, and what was the impact? |
| [role-developer.md](role-developer.md) | Developer / Extender | When extending EWA | Where do I make my changes? |

---

## Technical Reference Files

These files document the mechanics of each major skill — inputs, outputs, data flows, and extension points.

| File | Covers |
|------|--------|
| [endpoint-check.md](endpoint-check.md) | HTTP health checking, error classification, retry behaviour |
| [incident-escalation.md](incident-escalation.md) | Policy engine logic, ticket creation, Slack alerts, deduplication |
| [recovery-detection.md](recovery-detection.md) | Recovery detection, duration calculation, incident state transitions |

---

## The Agentic Loop in One View

```
OBSERVE   ──► Incident Analyst   ──► HealthResult
REASON    ──► Incident Commander ──► PolicyDecision
ACT       ──► Technical Writer   ──► GitHub Issue / Jira Ticket / Slack Alert
REMEMBER  ──► Recovery Validator ──► incidents.json updated

All governed by:
DESIGN    ──► System Architect   ──► endpoints.yaml + policy rules

You want to change it?
BUILD     ──► Developer          ──► role-developer.md
```
