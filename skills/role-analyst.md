# Role: Incident Analyst

> **Hat:** Signal reader and failure classifier
> **Worn when:** The EndpointChecker returns a result and EWA must understand what happened

---

## What This Role Does

The Incident Analyst reads raw health signals and turns them into structured, actionable failure reports. It answers: *"What actually went wrong, and what does it likely mean?"*

This role activates **after every health check** — not just on failures. Even a healthy check result passes through the analyst's lens before the policy engine acts.

---

## Where This Role Lives in the Code

| Responsibility | File | Method |
|----------------|------|--------|
| Making the HTTP request and collecting raw signals | `tools/endpoint_checker.py` | `EndpointChecker.check()` |
| Classifying the error type | `tools/endpoint_checker.py` | `_classify_error()` |
| Generating a human-readable diagnosis | `tools/github_client.py` | `_diagnostic_summary()` |
| Generating a human-readable diagnosis (Jira) | `tools/jira_mcp_client.py` | `_diagnostic_summary()` |
| Summarising a result in one line | `tools/endpoint_checker.py` | `HealthResult.summary()` |

---

## The Analyst's Signal Taxonomy

When a check completes, the analyst classifies it into one of five categories:

```
SUCCESS ✓
  └─ success=True, status_code in expected_status_codes
  └─ Meaning: endpoint is alive and behaving correctly

FAILURE TYPES:

  http_error   → server responded, but with an unexpected status code
                 e.g. 500, 503, 404
                 Key signal: status_code is set, error_type="http_error"
                 What it likely means: service is running but erroring internally

  timeout      → no response within timeout_seconds
                 Key signal: status_code=None, response_time_ms ≈ timeout×1000
                 What it likely means: service is overloaded or unreachable at the network layer

  dns          → hostname could not be resolved
                 Key signal: status_code=None, error_type="dns"
                 What it likely means: domain gone, DNS misconfigured, or host decommissioned

  connection_error → TCP connection refused or reset
                 Key signal: status_code=None, error_type="connection_error"
                 What it likely means: process is down, firewall blocking, wrong port

  unknown      → unexpected exception not caught by above
                 Key signal: error_type="unknown", full traceback in error_message
                 What it likely means: a bug in EWA itself, or a truly exotic failure
```

---

## The Analyst's Diagnostic Reasoning

For each failure type, the analyst generates a plain-English diagnostic summary that surfaces *possible causes* to help the on-call engineer:

```python
# From tools/github_client.py _diagnostic_summary()

if error_type == "timeout":
    → "The endpoint did not respond within the configured timeout.
       This may indicate the service is overloaded, a network issue,
       or the host is unreachable."

if error_type == "dns":
    → "DNS resolution failed for the hostname in <url>.
       The domain may not exist, DNS may be misconfigured,
       or the host may have been decommissioned."

if error_type == "connection_error":
    → "TCP connection to the endpoint was refused or failed.
       The server may be down, a firewall may be blocking access,
       or the port may not be listening."

if error_type == "http_error":
    → "The server responded with HTTP <status_code>,
       which is not in the list of expected status codes.
       The service may be in an error state or returning unexpected responses."
```

These aren't just logs — they go directly into the GitHub Issue or Jira ticket body so that the first engineer who opens the ticket immediately has a starting hypothesis.

---

## Concrete Example: Analysing a Timeout

```
Raw signal from EndpointChecker:
  HealthResult(
      endpoint_name="LearnByInsight",
      url="https://learnbyinsight.com",
      success=False,
      status_code=None,
      response_time_ms=15001.0,
      error_type="timeout",
      error_message="Request timed out after 15s (attempt 3/3)",
      checked_at=2024-01-15T10:30:15Z
  )

Analyst's interpretation:
  - Three consecutive HTTP attempts all exceeded 15 seconds
  - No response means we cannot determine if the process is alive
  - Most likely candidates: CDN issue, server overload, or network partition
  - Not a DNS issue (would have failed instantly with a different error)
  - Latency spike visible (response_time_ms = full timeout × attempts)
```

The analyst's classification feeds directly into the Incident Commander's decision on whether to escalate.

---

## Retry Behaviour: Why the Analyst Is Conservative

Before reporting a failure, the analyst retries the request up to 3 times (with 1-second delays) for **network-level failures only**:

```
Retry: YES for timeout, connection_error, unknown
Retry: NO for http_error (server is alive; retrying won't change a 503 to a 200)
Retry: NO for dns (if DNS failed once, it will fail again immediately)
```

This means: by the time the analyst reports `success=False`, it has tried at least 3 times. Transient blips don't become incidents.

---

## How to Extend This Role

**Add a new error type:**
1. Add a new `except` branch in `tools/endpoint_checker.py` `_check_once()`
2. Set `error_type="your_new_type"` in the returned `HealthResult`
3. Add a matching `elif` in `_diagnostic_summary()` in both `github_client.py` and `jira_mcp_client.py`

**Add latency-based failure detection:**
```python
# In endpoint_checker.py, after a successful HTTP response:
if result.response_time_ms > config.latency_threshold_ms:
    result.success = False
    result.error_type = "latency"
    result.error_message = f"Response time {result.response_time_ms:.0f}ms exceeds threshold {config.latency_threshold_ms}ms"
```
Then add `latency_threshold_ms` to `EndpointConfig` in `config/loader.py`.

**Add SSL certificate expiry checking:**
Create a separate tool `tools/ssl_checker.py` that checks days-until-expiry using `ssl.get_server_certificate()` and return a `HealthResult` with `error_type="ssl_expiry"`.

---

## What the Analyst Does NOT Do

- Does not decide whether to create a ticket (that's the [Incident Commander](role-commander.md))
- Does not write the ticket (that's the [Technical Writer](role-author.md))
- Does not decide whether recovery is real (that's the [Recovery Validator](role-validator.md))

The Analyst only observes and classifies. All decisions happen downstream.
