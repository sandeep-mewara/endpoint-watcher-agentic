"""
config/loader.py
----------------
Loads endpoint configuration from a YAML file and returns typed dataclass
objects consumed by the orchestrator.

Environment variable interpolation: any value like ${VAR_NAME} in the YAML
is replaced with the corresponding environment variable (useful for secrets
in headers like Authorization tokens).

Usage:
    from config.loader import load_config
    settings, endpoints = load_config("config/endpoints.yaml")
"""

import os
import re
import yaml
from dataclasses import dataclass, field
from typing import Optional
from utils.logger import get_logger

log = get_logger(__name__)

# ---------------------------------------------------------------------------
# Typed config dataclasses
# ---------------------------------------------------------------------------

@dataclass
class EndpointConfig:
    """Configuration for a single monitored endpoint."""
    name: str
    url: str
    method: str = "GET"
    headers: dict = field(default_factory=dict)
    timeout_seconds: int = 10
    expected_status_codes: list[int] = field(default_factory=lambda: [200])
    check_interval_seconds: int = 60
    failure_threshold: int = 3
    # Optional: body to send with POST/PUT requests
    body: Optional[str] = None


@dataclass
class GlobalSettings:
    """Global defaults that apply to all endpoints unless overridden."""
    check_interval_seconds: int = 60
    default_failure_threshold: int = 3
    default_timeout_seconds: int = 10


# ---------------------------------------------------------------------------
# Environment variable interpolation
# ---------------------------------------------------------------------------

_ENV_VAR_PATTERN = re.compile(r"\$\{([^}]+)\}")


def _interpolate(value: object) -> object:
    """
    Recursively expand ${VAR} placeholders in strings, dicts, and lists.
    Unset variables are left as-is with a warning.
    """
    if isinstance(value, str):
        def replacer(match: re.Match) -> str:
            var_name = match.group(1)
            resolved = os.environ.get(var_name)
            if resolved is None:
                log.warning("Env var not set during config interpolation", var=var_name)
                return match.group(0)  # leave placeholder intact
            return resolved
        return _ENV_VAR_PATTERN.sub(replacer, value)
    elif isinstance(value, dict):
        return {k: _interpolate(v) for k, v in value.items()}
    elif isinstance(value, list):
        return [_interpolate(item) for item in value]
    return value


# ---------------------------------------------------------------------------
# Public loader
# ---------------------------------------------------------------------------

def load_config(config_path: Optional[str] = None) -> tuple[GlobalSettings, list[EndpointConfig]]:
    """
    Load and parse the endpoint configuration YAML file.

    Args:
        config_path: Path to the YAML config file. If None, uses the
                     EWA_CONFIG_PATH env var, then falls back to
                     'config/endpoints.yaml'.

    Returns:
        A tuple of (GlobalSettings, list[EndpointConfig]).

    Raises:
        FileNotFoundError: If the config file does not exist.
        ValueError: If the YAML is malformed or missing required fields.
    """
    path = config_path or os.getenv("EWA_CONFIG_PATH", "config/endpoints.yaml")

    if not os.path.exists(path):
        raise FileNotFoundError(f"Config file not found: {path}")

    log.info("Loading config", path=path)

    with open(path, "r") as f:
        raw = yaml.safe_load(f)

    if not isinstance(raw, dict):
        raise ValueError(f"Config file must be a YAML mapping, got: {type(raw)}")

    # --- Parse global settings ---
    raw_settings = raw.get("settings", {})
    settings = GlobalSettings(
        check_interval_seconds=raw_settings.get("check_interval_seconds", 60),
        default_failure_threshold=raw_settings.get("default_failure_threshold", 3),
        default_timeout_seconds=raw_settings.get("default_timeout_seconds", 10),
    )

    # --- Parse endpoints ---
    raw_endpoints = raw.get("endpoints", [])
    if not raw_endpoints:
        log.warning("No endpoints defined in config — nothing to monitor")

    endpoints: list[EndpointConfig] = []
    for i, ep in enumerate(raw_endpoints):
        if "name" not in ep:
            raise ValueError(f"Endpoint at index {i} is missing required field 'name'")
        if "url" not in ep:
            raise ValueError(f"Endpoint '{ep.get('name', i)}' is missing required field 'url'")

        # Apply env-var interpolation to the whole endpoint dict
        ep = _interpolate(ep)

        endpoints.append(EndpointConfig(
            name=ep["name"],
            url=ep["url"],
            method=ep.get("method", "GET").upper(),
            headers=ep.get("headers", {}),
            timeout_seconds=ep.get("timeout_seconds", settings.default_timeout_seconds),
            expected_status_codes=ep.get("expected_status_codes", [200]),
            check_interval_seconds=ep.get("check_interval_seconds", settings.check_interval_seconds),
            failure_threshold=ep.get("failure_threshold", settings.default_failure_threshold),
            body=ep.get("body"),
        ))

    log.info("Config loaded", endpoint_count=len(endpoints))
    return settings, endpoints
