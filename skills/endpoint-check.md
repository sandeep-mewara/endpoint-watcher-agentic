# Skill: Endpoint Health Check

**File:** `tools/endpoint_checker.py`
**Class:** `EndpointChecker`
**Tool Name:** `endpoint_checker`

> **Role perspective:** This skill is exercised by the [Incident Analyst](role-analyst.md) role.
> The Analyst reads the raw signals this skill produces and classifies them into actionable failure types.

---

## What This Skill Does

The endpoint health check skill is the agent's primary sensor — it reaches out
to the real world and measures whether a configured endpoint is alive and responding
correctly.

For each endpoint, it:
1. Makes an HTTP request using the configured method, headers, and timeout
2. Checks the response status code against the expected list
3. Measures round-trip latency
4. Classifies any failure into a typed error category
5. Retries up to 2 times on transient network failures before reporting failure

---

## Inputs

The skill accepts an `EndpointConfig` object (from `config/loader.py`):

| Field | Type | Description |
|-------|------|-------------|
| `name` | `str` | Human-readable endpoint name |
| `url` | `str` | Full URL to check |
| `method` | `str` | HTTP method: GET, POST, PUT, etc. |
| `headers` | `dict` | Optional request headers |
| `timeout_seconds` | `int` | Max seconds to wait for a response |
| `expected_status_codes` | `list[int]` | Status codes considered "healthy" |
| `body` | `str \| None` | Optional request body for POST/PUT |

---

## Outputs

Returns a `HealthResult` dataclass:

| Field | Type | Present When |
|-------|------|-------------|
| `endpoint_name` | `str` | Always |
| `url` | `str` | Always |
| `success` | `bool` | Always |
| `status_code` | `int \| None` | Server responded |
| `response_time_ms` | `float \| None` | Request completed |
| `error_type` | `str \| None` | On failure |
| `error_message` | `str \| None` | On failure |
| `checked_at` | `datetime` | Always |

---

## Error Classification

| `error_type` | Cause |
|---|---|
| `"http_error"` | Server responded but with an unexpected status code |
| `"timeout"` | No response within `timeout_seconds` |
| `"dns"` | DNS resolution failed (hostname not found) |
| `"connection_error"` | TCP connection refused or network unreachable |
| `"unknown"` | Unexpected exception (logged with full traceback) |

---

## Retry Behaviour

Before reporting a failure, the skill retries the request:
- **Max retries:** 2 (3 attempts total)
- **Delay between retries:** 1 second (fixed)
- **No retry on HTTP errors:** If the server responds with a status code (even an
  unexpected one), the skill does NOT retry — the server is reachable, the response
  is just wrong. Retries are only for network-level failures.

This means a transient blip (e.g., a brief network hiccup) won't immediately
increment the failure counter in the policy engine.

---

## Design Notes

- **Never raises** — all errors are caught and returned as a HealthResult with
  `success=False`. The orchestrator always receives a usable result.
- **Stateless** — the checker holds no state between calls. Each invocation is independent.
- **Single responsibility** — the checker only measures health. It has no knowledge
  of policy thresholds, incident state, or what to do with the result.

---

## Example Output

```python
# Healthy endpoint
HealthResult(
    endpoint_name="Production API",
    url="https://api.example.com/health",
    success=True,
    status_code=200,
    response_time_ms=142.3,
    error_type=None,
    error_message=None,
    checked_at=datetime(2024, 1, 15, 10, 30, 0, tzinfo=UTC),
)

# Timed out endpoint
HealthResult(
    endpoint_name="Production API",
    url="https://api.example.com/health",
    success=False,
    status_code=None,
    response_time_ms=10001.0,
    error_type="timeout",
    error_message="Request timed out after 10s",
    checked_at=datetime(2024, 1, 15, 10, 30, 10, tzinfo=UTC),
)
```
