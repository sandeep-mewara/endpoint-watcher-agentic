# Endpoint Watch Agent (EWA) — CLAUDE.md

This file is the "system prompt" for Claude Code when working in this repository.
It describes the project architecture, conventions, and how to extend the system.

---

## What This Project Is

EWA is a **Python agentic system** that monitors HTTP endpoints and autonomously
handles incidents. It demonstrates a Claude-inspired tool-calling architecture
applied to a real operational problem.

When an endpoint fails enough times:
1. The agent creates a GitHub Issue via the **GitHub MCP server**
2. Posts a Slack alert to the Intuit incidents channel (`C0APD1FTPV1`) via the **Slack MCP server**
3. Tracks the incident to prevent duplicates
4. Detects recovery and closes the incident

---

## Architecture

EWA uses an **Observe → Reason → Act** loop with strict separation of concerns:

```
                  ┌─────────────────────────────────────┐
                  │           ORCHESTRATOR               │
                  │  (agent/orchestrator.py)             │
                  │                                      │
                  │  1. OBSERVE  → EndpointChecker tool  │
                  │  2. RECALL   → IncidentStore         │
                  │  3. REASON   → PolicyEngine          │
                  │  4. ACT      → MCP(GitHub/Slack)     │
                  │  5. REMEMBER → IncidentStore         │
                  └─────────────────────────────────────┘
                         ↑               ↓
              ┌──────────┴───┐     ┌─────┴──────────┐
              │ Config Loader│     │  State Store    │
              │(config/)     │     │(state/)         │
              └──────────────┘     └─────────────────┘
```

### Component Responsibilities

| Component | File | Responsibility |
|-----------|------|----------------|
| Orchestrator | `agent/orchestrator.py` | Coordinates the agent loop; calls tools in sequence |
| Policy Engine | `agent/policy.py` | Pure reasoning: decides action based on result + state |
| Endpoint Checker | `tools/endpoint_checker.py` | HTTP health checks with retry |
| GitHub Client | `tools/github_client.py` | Creates GitHub Issues via `@modelcontextprotocol/server-github` |
| Slack Client | `tools/slack_client.py` | Posts to Slack via `@modelcontextprotocol/server-slack` |
| MCP Runner | `tools/mcp_runner.py` | Async→sync bridge for all MCP server calls |
| Jira Client | `tools/jira_client.py` | Alternative: creates Jira issues (swap in orchestrator) |
| Slack Client | `tools/slack_client.py` | Posts Slack Block Kit messages |
| Incident Store | `state/incident_store.py` | JSON-backed state persistence |
| Config Loader | `config/loader.py` | Parses YAML config + env var interpolation |
| Logger | `utils/logger.py` | Structured text/JSON logging |

### Key Design Principles

1. **Tools never call each other** — only the orchestrator dispatches tool calls
2. **Policy engine is pure** — no side effects, deterministic, fully testable
3. **Tools handle their own retries** — the orchestrator doesn't retry tool calls
4. **Dry-run is first-class** — every side-effectful tool respects `dry_run=True`
5. **Errors are captured, not raised** — tools return result objects, not exceptions

---

## Development Commands

```bash
# Setup
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env     # then fill in credentials

# Run (dry-run, no API calls)
python main.py --dry-run --once

# Run in loop mode
python main.py --dry-run

# Debug logging
python main.py --dry-run --once --log-level DEBUG

# JSON logs (for piping to log tools)
python main.py --log-format json --once
```

---

## How to Add a New Tool

1. Create `tools/my_tool.py` that extends `BaseTool`:

```python
from tools.base import BaseTool

class MyTool(BaseTool):
    name = "my_tool"
    description = "Does something useful"

    def __init__(self, dry_run: bool = False):
        self.dry_run = dry_run

    def execute(self, **kwargs) -> dict:
        if self.dry_run:
            # log intent, return mock result
            ...
        # real implementation
        return {"success": True, "result": ...}
```

2. Instantiate it in `agent/orchestrator.py __init__`
3. Call it from the appropriate `_handle_*` method
4. Add a skill doc to `skills/`

---

## How to Add a New Policy Rule

Edit `agent/policy.py` — the `PolicyEngine.evaluate()` method.

Rules are applied top-to-bottom as if-elif conditions. Insert your new rule
in the right place in the decision tree. Always:
- Log the decision with `log.info("[POLICY] ...")`
- Return a `PolicyDecision` with a clear `reason` string
- Include `should_create_ticket` and `should_notify_slack` flags

Example — add a rule to mute notifications during maintenance windows:

```python
# At the top of evaluate(), before the failure checks:
if self._is_maintenance_window(config):
    return PolicyDecision(
        action="ignore",
        reason="Endpoint is in a maintenance window — suppressing alerts",
    )
```

---

## MCP Architecture

Both GitHub and Slack integrations use MCP servers over stdio transport.
`tools/mcp_runner.py` is the shared async→sync bridge.

```
# When ISSUE_TRACKER=github (default):
Orchestrator.ticket_client = GitHubClient
  └── call_mcp_tool("npx", ["@modelcontextprotocol/server-github"], "create_issue")
        └── spawns Node.js process via npx
              └── GITHUB_PERSONAL_ACCESS_TOKEN + GITHUB_API_URL (enterprise) → GitHub REST API

# When ISSUE_TRACKER=jira:
Orchestrator.ticket_client = JiraMCPClient
  └── call_mcp_tool("python", ["-m", "mcp_atlassian"], "jira_create_issue")
        └── spawns Python subprocess (same venv)
              └── JIRA_URL + JIRA_USERNAME + JIRA_API_TOKEN → Jira REST API

# Always:
Orchestrator.slack_client = SlackClient
  └── call_mcp_tool("npx", ["@modelcontextprotocol/server-slack"], "slack_post_message")
        └── spawns Node.js process via npx
              └── SLACK_BOT_TOKEN + SLACK_TEAM_ID → Slack Web API
```

MCP server processes are spawned fresh per tool call. npx/Python cache the
packages locally after the first download.

**Prerequisites:**
- `node >= 18` + `npx` for GitHub/Slack MCP servers (`node --version && npx --version`)
- `mcp-atlassian` installed in the same venv (in `requirements.txt`)

## Switching Issue Trackers

Set `ISSUE_TRACKER` in `.env` — no code changes required:

```bash
ISSUE_TRACKER=github   # → GitHubClient (github.intuit.com)
ISSUE_TRACKER=jira     # → JiraMCPClient (jira.cloud.intuit.com)
```

The orchestrator's `_build_ticket_client()` reads this at startup and
instantiates the right client. Both return objects with `.key` and `.url`
so the rest of the system (Slack messages, state store) is completely unaware
of which tracker is in use.

---

## Environment Variables

### Selector
| Variable | Default | Description |
|----------|---------|-------------|
| `ISSUE_TRACKER` | `github` | Which tracker to use: `github` or `jira` |

### GitHub MCP (`ISSUE_TRACKER=github`)
| Variable | Required | Description |
|----------|----------|-------------|
| `GITHUB_PERSONAL_ACCESS_TOKEN` | Yes* | PAT — Issues: Read+Write |
| `GITHUB_REPO` | Yes* | `owner/repo` |
| `GITHUB_ENTERPRISE_URL` | No | `https://github.intuit.com` — routes MCP to enterprise API |
| `GITHUB_LABELS` | No | Comma-separated labels (default: `incident,ewa-automated`) |

### Jira MCP (`ISSUE_TRACKER=jira`)
| Variable | Required | Description |
|----------|----------|-------------|
| `JIRA_URL` | Yes* | `https://jira.cloud.intuit.com` |
| `JIRA_USERNAME` | Yes* | Atlassian account email |
| `JIRA_API_TOKEN` | Yes* | API token from id.atlassian.com |
| `JIRA_PROJECT_KEY` | Yes* | Project key (e.g. `OPS`) |
| `JIRA_ISSUE_TYPE` | No | Issue type (default: `Bug`) |

### Slack MCP
| Variable | Required | Description |
|----------|----------|-------------|
| `SLACK_BOT_TOKEN` | Yes* | Bot token (`xoxb-...`) |
| `SLACK_TEAM_ID` | Yes* | Workspace ID (required by Slack MCP server) |
| `SLACK_CHANNEL` | Yes* | `C0APD1FTPV1` (Intuit Enterprise Slack) |

### EWA
| Variable | Default | Description |
|----------|---------|-------------|
| `EWA_CONFIG_PATH` | `config/endpoints.yaml` | Config file |
| `EWA_STATE_PATH` | `data/incidents.json` | Incident state file |
| `EWA_DRY_RUN` | `false` | No-op mode |
| `EWA_LOG_LEVEL` | `INFO` | DEBUG / INFO / WARNING / ERROR |
| `EWA_LOG_FORMAT` | `text` | `text` or `json` |

_*Required only in non-dry-run mode_

---

## Testing Without Real Credentials

Run with `--dry-run` — all MCP calls are intercepted and logged locally.
The `config/endpoints.yaml` includes a `Simulated Failing Service` endpoint
(httpbin.org/status/503) that immediately triggers the escalation path.

```bash
python main.py --dry-run --once --log-level DEBUG
```

---

## File Layout

```
ep-watcher-agentic/
├── agent/
│   ├── orchestrator.py     # Agentic loop
│   └── policy.py           # Decision logic
├── tools/
│   ├── base.py             # Abstract tool base class
│   ├── endpoint_checker.py # HTTP health checks
│   ├── mcp_runner.py       # Async→sync bridge for all MCP calls
│   ├── github_client.py    # GitHub Issues via @modelcontextprotocol/server-github
│   ├── jira_mcp_client.py  # Jira issues via mcp-atlassian (python -m mcp_atlassian)
│   ├── jira_client.py      # Legacy Jira SDK adapter (kept for reference)
│   └── slack_client.py     # Slack via @modelcontextprotocol/server-slack
├── state/
│   └── incident_store.py   # JSON state persistence
├── config/
│   ├── loader.py           # Config parsing
│   └── endpoints.yaml      # Endpoint definitions
├── utils/
│   └── logger.py           # Structured logging
├── skills/                 # Claude skills documentation
│   ├── endpoint-check.md
│   ├── incident-escalation.md
│   └── recovery-detection.md
├── data/                   # Runtime state (gitignored)
│   └── incidents.json
├── main.py                 # Entry point
├── requirements.txt
├── .env.example
├── CLAUDE.md               # This file
└── README.md
```
