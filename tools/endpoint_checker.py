"""
tools/endpoint_checker.py
--------------------------
The endpoint health check tool — the agent's "eyes" on the outside world.

For each configured endpoint, this tool:
1. Makes an HTTP request (GET, POST, etc.)
2. Validates the response status code against the expected list
3. Measures response latency
4. Catches and classifies errors: timeout, DNS, connection refused, HTTP error
5. Optionally retries on transient failures before declaring failure

It returns a HealthResult — a normalised, typed object that the rest of the
system (policy engine, state store, Jira/Slack tools) can consume without
knowing anything about HTTP internals.

This tool NEVER raises — all errors are captured in the HealthResult.

Usage:
    from tools.endpoint_checker import EndpointChecker, HealthResult
    checker = EndpointChecker()
    result = checker.check(endpoint_config)
    if not result.success:
        print(f"DOWN: {result.error_type} — {result.error_message}")
"""

import socket
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

import requests
from requests.exceptions import Timeout, ConnectionError as RequestsConnectionError

from tools.base import BaseTool
from config.loader import EndpointConfig
from utils.logger import get_logger

log = get_logger(__name__)

# How many times to retry a failed request before reporting failure
_MAX_RETRIES = 2
# Seconds to wait between retries
_RETRY_DELAY_SECONDS = 1.0


# ---------------------------------------------------------------------------
# HealthResult — the normalised output of a health check
# ---------------------------------------------------------------------------

@dataclass
class HealthResult:
    """
    Normalised result of a single endpoint health check.

    This is the primary data object passed between agent components.
    The policy engine reads it to decide what action to take.
    The Jira/Slack tools read it to build human-readable messages.
    """
    endpoint_name: str
    url: str
    success: bool

    # Present if the request completed (even with an error status)
    status_code: Optional[int] = None
    response_time_ms: Optional[float] = None

    # Present if the request failed
    error_type: Optional[str] = None    # "timeout" | "dns" | "connection_error" | "http_error"
    error_message: Optional[str] = None

    # When the check was performed
    checked_at: datetime = None  # type: ignore  # set in __post_init__

    def __post_init__(self) -> None:
        if self.checked_at is None:
            self.checked_at = datetime.now(timezone.utc)

    def summary(self) -> str:
        """One-line human-readable summary, useful for logs and notifications."""
        if self.success:
            return (
                f"OK  [{self.status_code}] {self.url}  "
                f"({self.response_time_ms:.0f}ms)"
            )
        return (
            f"FAIL [{self.error_type or self.status_code}] {self.url}  "
            f"— {self.error_message or 'unknown error'}"
        )


# ---------------------------------------------------------------------------
# EndpointChecker tool
# ---------------------------------------------------------------------------

class EndpointChecker(BaseTool):
    """
    HTTP health check tool.

    Checks a single endpoint and returns a HealthResult.
    Retries up to _MAX_RETRIES times on transient failures.
    """

    name = "endpoint_checker"
    description = "Performs an HTTP health check against a configured endpoint"

    def execute(self, **kwargs) -> dict:
        """
        Execute a health check. Prefer calling check() directly for typed results.

        Kwargs:
            config (EndpointConfig): The endpoint to check.

        Returns:
            dict with 'success' bool and 'result' HealthResult.
        """
        config: EndpointConfig = kwargs["config"]
        result = self.check(config)
        return {"success": result.success, "result": result}

    def check(self, config: EndpointConfig) -> HealthResult:
        """
        Perform the health check with retry logic.

        Args:
            config: The endpoint configuration to check.

        Returns:
            HealthResult with success/failure details.
        """
        last_result: Optional[HealthResult] = None

        for attempt in range(1, _MAX_RETRIES + 2):  # attempts: 1, 2, 3
            result = self._single_check(config)
            last_result = result

            if result.success:
                if attempt > 1:
                    log.info(
                        "Endpoint recovered on retry",
                        endpoint=config.name,
                        attempt=attempt,
                    )
                return result

            # Don't retry if we got a definitive HTTP error response (not a network issue)
            if result.error_type == "http_error":
                log.debug(
                    "HTTP error — not retrying",
                    endpoint=config.name,
                    status_code=result.status_code,
                )
                return result

            if attempt <= _MAX_RETRIES:
                log.debug(
                    "Transient failure — retrying",
                    endpoint=config.name,
                    attempt=attempt,
                    max_retries=_MAX_RETRIES,
                    error=result.error_type,
                )
                time.sleep(_RETRY_DELAY_SECONDS)

        return last_result  # type: ignore

    # -----------------------------------------------------------------------
    # Private — single HTTP request (no retry logic here)
    # -----------------------------------------------------------------------

    def _single_check(self, config: EndpointConfig) -> HealthResult:
        """Make exactly one HTTP request and return a HealthResult."""
        start = time.monotonic()

        try:
            response = requests.request(
                method=config.method,
                url=config.url,
                headers=config.headers,
                timeout=config.timeout_seconds,
                data=config.body,
                allow_redirects=True,
            )
            elapsed_ms = (time.monotonic() - start) * 1000

            # Check if the status code is in the expected list
            if response.status_code in config.expected_status_codes:
                log.debug(
                    "Endpoint healthy",
                    endpoint=config.name,
                    status=response.status_code,
                    latency_ms=f"{elapsed_ms:.0f}",
                )
                return HealthResult(
                    endpoint_name=config.name,
                    url=config.url,
                    success=True,
                    status_code=response.status_code,
                    response_time_ms=elapsed_ms,
                )
            else:
                # Got a response but not the expected status code
                log.warning(
                    "Unexpected status code",
                    endpoint=config.name,
                    status=response.status_code,
                    expected=config.expected_status_codes,
                )
                return HealthResult(
                    endpoint_name=config.name,
                    url=config.url,
                    success=False,
                    status_code=response.status_code,
                    response_time_ms=elapsed_ms,
                    error_type="http_error",
                    error_message=(
                        f"Expected status {config.expected_status_codes}, "
                        f"got {response.status_code}"
                    ),
                )

        except Timeout:
            elapsed_ms = (time.monotonic() - start) * 1000
            log.warning(
                "Endpoint timed out",
                endpoint=config.name,
                timeout_s=config.timeout_seconds,
            )
            return HealthResult(
                endpoint_name=config.name,
                url=config.url,
                success=False,
                response_time_ms=elapsed_ms,
                error_type="timeout",
                error_message=f"Request timed out after {config.timeout_seconds}s",
            )

        except RequestsConnectionError as e:
            # This covers both DNS failures and refused connections
            error_str = str(e)
            error_type = "dns" if "getaddrinfo" in error_str or "NameResolutionError" in error_str else "connection_error"
            log.warning(
                "Endpoint connection failed",
                endpoint=config.name,
                error_type=error_type,
                error=error_str[:120],
            )
            return HealthResult(
                endpoint_name=config.name,
                url=config.url,
                success=False,
                error_type=error_type,
                error_message=f"Connection failed: {error_str[:200]}",
            )

        except Exception as e:
            # Catch-all for unexpected errors — still return a result, never raise
            log.error(
                "Unexpected error during health check",
                endpoint=config.name,
                error=str(e),
                exc_info=True,
            )
            return HealthResult(
                endpoint_name=config.name,
                url=config.url,
                success=False,
                error_type="unknown",
                error_message=f"Unexpected error: {str(e)}",
            )
