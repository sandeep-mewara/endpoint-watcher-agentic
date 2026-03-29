# Endpoint Watch Agent (EWA)

A Python agentic system that continuously monitors HTTP endpoints and autonomously
handles incidents — creating Jira tickets and posting Slack notifications when
endpoints fail, with deduplication and recovery detection.

EWA is also a **hands-on learning kit** for agentic systems. It is small enough
to understand end-to-end but rich enough to demonstrate:

- Planning and reasoning over structured inputs
- Tool-calling with clear separation of concerns
- Stateful decision-making across multiple runs
- Autonomous incident handling without human intervention

---

## How the Agentic Architecture Works

EWA follows a classic **Observe → Reason → Act** loop, the same pattern used in
Claude's tool-calling architecture:

```
┌─────────────────────────────────────────────────────────────┐
│                      ORCHESTRATOR                           │
│                  (agent/orchestrator.py)                    │
│                                                             │
│  for each endpoint:                                         │
│    1. OBSERVE  → call EndpointChecker tool                  │
│    2. RECALL   → read incident state from IncidentStore     │
│    3. REASON   → ask PolicyEngine: what should I do?        │
│    4. ACT      → dispatch to JiraClient / SlackClient       │
│    5. REMEMBER → update IncidentStore                       │
│                                                             │
│  sleep(interval) → repeat                                   │
└─────────────────────────────────────────────────────────────┘
```

The orchestrator is the "brain" — it coordinates but doesn't implement details.
Each tool (EndpointChecker, JiraClient, SlackClient) is an independent, swappable
component. The PolicyEngine contains all decision logic and has no side effects.

---

## Project Structure

```
ep-watcher-agentic/
│
├── agent/                      # The agentic layer
│   ├── orchestrator.py         # Main loop: observe-reason-act
│   └── policy.py               # Incident policy engine (pure reasoning)
│
├── tools/                      # Tool adapters (all extend BaseTool)
│   ├── base.py                 # Abstract tool base class
│   ├── endpoint_checker.py     # HTTP health checks with retry
│   ├── jira_client.py          # Creates Jira incident tickets
│   └── slack_client.py         # Posts Slack Block Kit notifications
│
├── state/
│   └── incident_store.py       # JSON-backed incident persistence
│
├── config/
│   ├── loader.py               # YAML config loader + env var interpolation
│   └── endpoints.yaml          # Your endpoint definitions
│
├── utils/
│   └── logger.py               # Structured logging (text + JSON modes)
│
├── skills/                     # Claude skills documentation
│   ├── endpoint-check.md
│   ├── incident-escalation.md
│   └── recovery-detection.md
│
├── data/                       # Runtime state (auto-created, gitignore this)
│   └── incidents.json
│
├── main.py                     # CLI entry point
├── requirements.txt
├── .env.example                # Template for credentials
└── CLAUDE.md                   # Architecture guide for Claude Code
```

---

## Setup

### 1. Clone and create a virtual environment

```bash
git clone <your-repo>
cd ep-watcher-agentic

python -m venv .venv
source .venv/bin/activate        # macOS/Linux
# or: .venv\Scripts\activate     # Windows
```

### 2. Install dependencies

```bash
pip install -r requirements.txt
```

### 3. Configure environment variables

```bash
cp .env.example .env
```

Edit `.env` with your credentials:

```bash
# Jira
JIRA_SERVER=https://yourorg.atlassian.net
JIRA_EMAIL=you@yourorg.com
JIRA_API_TOKEN=your_api_token         # https://id.atlassian.com/manage-profile/security/api-tokens
JIRA_PROJECT_KEY=OPS

# Slack
SLACK_BOT_TOKEN=xoxb-...              # Create at https://api.slack.com/apps
SLACK_CHANNEL=#incidents
```

### 4. Configure endpoints

Edit `config/endpoints.yaml`:

```yaml
settings:
  check_interval_seconds: 60
  default_failure_threshold: 3

endpoints:
  - name: "My API"
    url: "https://api.myapp.com/health"
    method: GET
    timeout_seconds: 10
    expected_status_codes: [200]
    failure_threshold: 3
```

---

## Running Locally

### Dry-run mode (no real Jira/Slack calls — recommended for testing)

```bash
# Check all endpoints once, print what would happen
python main.py --dry-run --once

# Continuous loop mode (Ctrl+C to stop)
python main.py --dry-run
```

### Production mode

```bash
# Check once
python main.py --once

# Run forever (continuous monitoring)
python main.py
```

### Options

```
--config PATH      Custom config file path
--state PATH       Custom state file path
--dry-run          No real Jira/Slack calls
--once             Run one cycle and exit
--log-level LEVEL  DEBUG, INFO, WARNING, ERROR (default: INFO)
--log-format FMT   text (default) or json
```

---

## Environment Variables

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `JIRA_SERVER` | Yes* | — | Jira Cloud base URL |
| `JIRA_EMAIL` | Yes* | — | Atlassian account email |
| `JIRA_API_TOKEN` | Yes* | — | Jira API token |
| `JIRA_PROJECT_KEY` | Yes* | — | Project key (e.g. OPS) |
| `JIRA_ISSUE_TYPE` | No | `Bug` | Issue type name |
| `SLACK_BOT_TOKEN` | Yes* | — | Slack bot token |
| `SLACK_CHANNEL` | Yes* | — | Channel name or ID |
| `EWA_CONFIG_PATH` | No | `config/endpoints.yaml` | Config file location |
| `EWA_STATE_PATH` | No | `data/incidents.json` | State file location |
| `EWA_DRY_RUN` | No | `false` | Enable dry-run globally |
| `EWA_LOG_LEVEL` | No | `INFO` | Log verbosity |
| `EWA_LOG_FORMAT` | No | `text` | `text` or `json` |

_*Required only in non-dry-run mode_

---

## How to Configure Endpoints

Each endpoint in `config/endpoints.yaml` supports:

```yaml
- name: "My Service"           # Friendly name (used in Jira/Slack)
  url: "https://..."           # URL to check
  method: GET                  # HTTP method (GET, POST, PUT, etc.)
  timeout_seconds: 10          # Max wait time before "timeout" error
  expected_status_codes:       # List of healthy status codes
    - 200
    - 204
  check_interval_seconds: 60   # How often to check (loop mode)
  failure_threshold: 3         # Consecutive failures before escalating
  headers:                     # Optional request headers
    Authorization: "${MY_API_KEY}"   # ${VAR} is replaced from env
  body: '{"ping": true}'       # Optional POST body
```

---

## How Deduplication Works

EWA ensures one Jira ticket per outage, no matter how many check cycles run
during the outage:

1. **First failure crossing the threshold** → ticket created, stored in `data/incidents.json`
2. **Subsequent failing checks** → policy sees `incident.is_open=True`, skips ticket creation
3. **Endpoint recovers** → incident closed (`status="closed"`)
4. **Next failure after recovery** → new incident opened, new ticket created

The state is stored in `data/incidents.json`:

```json
{
  "My Service": {
    "status": "open",
    "failure_count": 4,
    "jira_key": "OPS-42",
    "jira_url": "https://yourorg.atlassian.net/browse/OPS-42",
    "first_failure_at": "2024-01-15T10:30:00Z",
    "last_failure_at": "2024-01-15T10:36:00Z",
    "recovered_at": null
  }
}
```

---

## Example Alert Flow (End-to-End)

**Scenario:** "My Service" has `failure_threshold: 3` and checks every 60s.

```
10:30:00  Check 1 → HTTP 503
          Policy: "monitor" (failure 1/3)
          Action: increment failure count

10:31:00  Check 2 → HTTP 503
          Policy: "monitor" (failure 2/3)
          Action: increment failure count

10:32:00  Check 3 → HTTP 503
          Policy: "escalate" (threshold reached!)
          Action: [TOOL] JiraClient.create_issue() → OPS-42
                  [STATE] incident opened, jira_key=OPS-42
                  [TOOL] SlackClient.post_alert(ticket=OPS-42)
          Slack message sent with red circle + Jira link

10:33:00  Check 4 → HTTP 503
          Policy: "escalate" (incident already open — dedup!)
          Action: increment failure count only
          No new Jira ticket, no Slack spam

10:45:00  Check N → HTTP 200 ✓
          Policy: "recover"
          Action: [STATE] incident closed (duration: 15m)
                  [TOOL] SlackClient.post_recovery(duration="15m")
          Slack message sent with green circle
```

---

## Future Extensions

This project is intentionally minimal — here are natural next steps:

| Extension | Where to implement |
|-----------|-------------------|
| PagerDuty alerts | Add `tools/pagerduty_client.py` |
| GitHub Issues instead of Jira | Add `tools/github_client.py`, swap in orchestrator |
| SQLite state store | Replace `state/incident_store.py` |
| Maintenance windows | Add rule in `agent/policy.py` |
| Auto-close Jira on recovery | Add `transition_to_done()` in `tools/jira_client.py` |
| Prometheus metrics | Emit metrics from `agent/orchestrator.py` |
| Webhook trigger (instead of polling) | Replace `run_loop()` with a web server |
| Multi-region checks | Add region awareness to `tools/endpoint_checker.py` |
| Severity levels | Extend `PolicyDecision` with severity field |
| LLM-generated summaries | Use Claude API in `tools/jira_client._diagnostic_summary()` |

---

## Learning Agentic Systems with EWA

EWA demonstrates the core patterns of production agentic systems:

| Pattern | Where in EWA |
|---------|-------------|
| **Tool calling** | `BaseTool` + all `tools/*.py` |
| **Reasoning layer** | `agent/policy.py` (`PolicyEngine`) |
| **Orchestration** | `agent/orchestrator.py` (`Orchestrator`) |
| **State management** | `state/incident_store.py` |
| **Planning** | `config/loader.py` loads the "task list" |
| **Deduplication** | `policy.py` + `incident_store.py` together |
| **Retry logic** | `tools/endpoint_checker.py`, `jira_client.py`, `slack_client.py` |
| **Dry-run mode** | `dry_run` flag passed to all tools |
| **Structured output** | `HealthResult`, `PolicyDecision`, `Incident` dataclasses |

---

## License

MIT — use freely for learning, internal tooling, or production operations.
