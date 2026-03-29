"""
state/incident_store.py
-----------------------
Persistent incident state store backed by a local JSON file.

This is the memory of the agent. It tracks which endpoints currently have
open incidents, how many consecutive failures have occurred, and what Jira
ticket (if any) was created. This prevents duplicate tickets from being
filed for the same ongoing outage.

The store is intentionally simple — a flat JSON dict keyed by endpoint name.
For production use you could swap this for a SQLite, Redis, or database backend
by implementing the same interface (get / open_incident / close_incident / etc).

File structure (data/incidents.json):
{
  "Production API": {
    "endpoint_name": "Production API",
    "url": "https://...",
    "status": "open",                  // "open" or "closed"
    "failure_count": 4,
    "first_failure_at": "2024-01-15T10:30:00Z",
    "last_failure_at": "2024-01-15T10:32:00Z",
    "recovered_at": null,
    "jira_key": "OPS-42",
    "jira_url": "https://yourorg.atlassian.net/browse/OPS-42"
  }
}

Usage:
    from state.incident_store import IncidentStore
    store = IncidentStore()
    incident = store.get("Production API")
    store.open_incident("Production API", health_result)
    store.set_jira_info("Production API", "OPS-42", "https://...")
    store.close_incident("Production API")
"""

import json
import os
import tempfile
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from typing import Optional
from utils.logger import get_logger

log = get_logger(__name__)


# ---------------------------------------------------------------------------
# Incident dataclass — mirrors the JSON structure
# ---------------------------------------------------------------------------

@dataclass
class Incident:
    """Represents the current state of an incident for one endpoint."""
    endpoint_name: str
    url: str
    status: str               # "open" or "closed"
    failure_count: int
    first_failure_at: str     # ISO 8601 UTC string
    last_failure_at: str      # ISO 8601 UTC string
    recovered_at: Optional[str] = None
    jira_key: Optional[str] = None
    jira_url: Optional[str] = None

    @property
    def is_open(self) -> bool:
        return self.status == "open"

    def duration_str(self) -> str:
        """Human-readable duration from first failure to now (or recovery)."""
        try:
            start = datetime.fromisoformat(self.first_failure_at.replace("Z", "+00:00"))
            end_str = self.recovered_at or _utcnow_iso()
            end = datetime.fromisoformat(end_str.replace("Z", "+00:00"))
            delta = end - start
            minutes = int(delta.total_seconds() // 60)
            if minutes < 60:
                return f"{minutes}m"
            hours = minutes // 60
            rem = minutes % 60
            return f"{hours}h {rem}m"
        except Exception:
            return "unknown duration"


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------
# IncidentStore
# ---------------------------------------------------------------------------

class IncidentStore:
    """
    JSON-backed store for tracking open and closed incidents.

    Thread safety: not designed for concurrent access; the agent runs as a
    single-threaded loop so this is fine. Writes are atomic via tmp-file rename.
    """

    def __init__(self, path: Optional[str] = None) -> None:
        self.path = path or os.getenv("EWA_STATE_PATH", "data/incidents.json")
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self._data: dict[str, dict] = self._load()

    # -----------------------------------------------------------------------
    # Public API
    # -----------------------------------------------------------------------

    def get(self, endpoint_name: str) -> Optional[Incident]:
        """Return the current incident for this endpoint, or None."""
        raw = self._data.get(endpoint_name)
        if raw is None:
            return None
        return Incident(**raw)

    def open_incident(self, endpoint_name: str, url: str) -> Incident:
        """
        Record the first failure for an endpoint, opening a new incident.
        If one already exists (shouldn't happen — check first), it is overwritten.
        """
        now = _utcnow_iso()
        incident = Incident(
            endpoint_name=endpoint_name,
            url=url,
            status="open",
            failure_count=1,
            first_failure_at=now,
            last_failure_at=now,
        )
        self._data[endpoint_name] = asdict(incident)
        self._save()
        log.info("Incident opened", endpoint=endpoint_name, failure_count=1)
        return incident

    def increment_failure(self, endpoint_name: str, url: str) -> Incident:
        """
        Increment the failure counter for an existing or new incident.
        If no incident exists yet, one is created (equivalent to open_incident).
        """
        raw = self._data.get(endpoint_name)
        if raw is None:
            return self.open_incident(endpoint_name, url)

        raw["failure_count"] = raw.get("failure_count", 0) + 1
        raw["last_failure_at"] = _utcnow_iso()
        raw["status"] = "open"
        raw["recovered_at"] = None
        self._data[endpoint_name] = raw
        self._save()

        incident = Incident(**raw)
        log.info(
            "Failure count incremented",
            endpoint=endpoint_name,
            failure_count=incident.failure_count,
        )
        return incident

    def set_jira_info(self, endpoint_name: str, jira_key: str, jira_url: str) -> None:
        """Attach a Jira ticket key and URL to an open incident."""
        if endpoint_name not in self._data:
            log.warning("set_jira_info called for unknown endpoint", endpoint=endpoint_name)
            return
        self._data[endpoint_name]["jira_key"] = jira_key
        self._data[endpoint_name]["jira_url"] = jira_url
        self._save()
        log.info("Jira info attached to incident", endpoint=endpoint_name, jira_key=jira_key)

    def close_incident(self, endpoint_name: str) -> Optional[Incident]:
        """
        Mark an incident as recovered/closed.
        Returns the closed incident, or None if no incident was open.
        """
        raw = self._data.get(endpoint_name)
        if raw is None or raw.get("status") == "closed":
            return None

        raw["status"] = "closed"
        raw["recovered_at"] = _utcnow_iso()
        self._data[endpoint_name] = raw
        self._save()

        incident = Incident(**raw)
        log.info(
            "Incident closed (recovery detected)",
            endpoint=endpoint_name,
            duration=incident.duration_str(),
        )
        return incident

    def all_open(self) -> list[Incident]:
        """Return all currently open incidents."""
        return [
            Incident(**raw)
            for raw in self._data.values()
            if raw.get("status") == "open"
        ]

    # -----------------------------------------------------------------------
    # Private helpers — JSON persistence
    # -----------------------------------------------------------------------

    def _load(self) -> dict[str, dict]:
        """Load the JSON store from disk, returning an empty dict if not found."""
        if not os.path.exists(self.path):
            log.debug("No incident store found, starting fresh", path=self.path)
            return {}
        try:
            with open(self.path, "r") as f:
                data = json.load(f)
            log.debug("Incident store loaded", path=self.path, incidents=len(data))
            return data
        except (json.JSONDecodeError, OSError) as e:
            log.error("Failed to load incident store — starting fresh", path=self.path, error=str(e))
            return {}

    def _save(self) -> None:
        """Atomically write the current state to disk."""
        dir_ = os.path.dirname(self.path)
        try:
            # Write to a temp file in the same directory, then rename (atomic on POSIX)
            fd, tmp_path = tempfile.mkstemp(dir=dir_, suffix=".tmp")
            with os.fdopen(fd, "w") as f:
                json.dump(self._data, f, indent=2)
            os.replace(tmp_path, self.path)
        except OSError as e:
            log.error("Failed to persist incident store", path=self.path, error=str(e))
