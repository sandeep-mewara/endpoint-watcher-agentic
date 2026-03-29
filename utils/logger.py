"""
utils/logger.py
---------------
Structured logging setup for the Endpoint Watch Agent.

All components use get_logger(__name__) to get a named logger. Logs are
emitted as JSON when EWA_LOG_FORMAT=json (good for log aggregators) or as
human-readable text otherwise (good for local development).

Usage:
    from utils.logger import get_logger
    log = get_logger(__name__)
    log.info("Checking endpoint", endpoint="Production API", url="https://...")
"""

import logging
import sys
import os
import json
from datetime import datetime, timezone
from typing import Any


# ---------------------------------------------------------------------------
# JSON formatter — emits one JSON object per log line
# ---------------------------------------------------------------------------

class JsonFormatter(logging.Formatter):
    """Format log records as newline-delimited JSON for log aggregators."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        # Include any extra fields attached via log.info("msg", extra={...})
        for key, value in record.__dict__.items():
            if key not in (
                "name", "msg", "args", "levelname", "levelno", "pathname",
                "filename", "module", "exc_info", "exc_text", "stack_info",
                "lineno", "funcName", "created", "msecs", "relativeCreated",
                "thread", "threadName", "processName", "process", "message",
                "taskName",
            ):
                payload[key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload)


# ---------------------------------------------------------------------------
# Human-readable formatter — colourised for the terminal
# ---------------------------------------------------------------------------

LEVEL_COLOURS = {
    "DEBUG":    "\033[36m",   # cyan
    "INFO":     "\033[32m",   # green
    "WARNING":  "\033[33m",   # yellow
    "ERROR":    "\033[31m",   # red
    "CRITICAL": "\033[35m",   # magenta
}
RESET = "\033[0m"


class TextFormatter(logging.Formatter):
    """Colourised single-line log format for local development."""

    FMT = "{colour}[{level:<8}]{reset} {ts}  {name:<30} {msg}{extra}"

    def format(self, record: logging.LogRecord) -> str:
        colour = LEVEL_COLOURS.get(record.levelname, "")
        ts = datetime.now(timezone.utc).strftime("%H:%M:%S")

        # Collect any extra key=value pairs for inline display
        standard_keys = {
            "name", "msg", "args", "levelname", "levelno", "pathname",
            "filename", "module", "exc_info", "exc_text", "stack_info",
            "lineno", "funcName", "created", "msecs", "relativeCreated",
            "thread", "threadName", "processName", "process", "message",
            "taskName",
        }
        extras = {
            k: v for k, v in record.__dict__.items()
            if k not in standard_keys
        }
        extra_str = ""
        if extras:
            extra_str = "  " + "  ".join(f"{k}={v}" for k, v in extras.items())

        line = self.FMT.format(
            colour=colour,
            level=record.levelname,
            reset=RESET,
            ts=ts,
            name=record.name,
            msg=record.getMessage(),
            extra=extra_str,
        )
        if record.exc_info:
            line += "\n" + self.formatException(record.exc_info)
        return line


# ---------------------------------------------------------------------------
# EWALogger — adapter that enables log.info("msg", key=value) syntax
# ---------------------------------------------------------------------------

class EWALogger(logging.LoggerAdapter):
    """
    A LoggerAdapter that accepts arbitrary keyword arguments in log calls.

    Standard Python logging only allows these kwargs on log methods:
        exc_info, stack_info, stacklevel, extra
    Any other kwarg (e.g. endpoint=, url=, version=) raises a TypeError.

    This adapter intercepts those custom kwargs in process() and moves them
    into the 'extra' dict, which our JsonFormatter and TextFormatter read
    from record.__dict__ to display them alongside the message.

    Usage:
        log.info("Checking endpoint", endpoint="Prod", url="https://...")
        log.error("Failed", error=str(e), exc_info=True)   # exc_info still works
    """

    # kwargs that logging.Logger._log() understands natively — leave these alone
    _LOGGING_KWARGS = frozenset({"exc_info", "stack_info", "stacklevel", "extra"})

    def process(self, msg: str, kwargs: dict) -> tuple:
        """Route custom kwargs into 'extra' so formatters can display them."""
        # Split: custom fields vs standard logging control kwargs
        custom = {k: v for k, v in list(kwargs.items()) if k not in self._LOGGING_KWARGS}
        for k in custom:
            del kwargs[k]

        # Merge into 'extra', preserving any caller-supplied extra={} dict
        extra = dict(self.extra)           # adapter-level base context (usually {})
        extra.update(kwargs.pop("extra", {}))  # caller's explicit extra={} if any
        extra.update(custom)               # our kwargs like endpoint=, url=

        if extra:
            kwargs["extra"] = extra
        return msg, kwargs


# ---------------------------------------------------------------------------
# Public factory
# ---------------------------------------------------------------------------

_configured = False


def _configure_root(level: str, fmt: str) -> None:
    """Configure the root logger once for the whole process."""
    global _configured
    if _configured:
        return
    _configured = True

    root = logging.getLogger()
    root.setLevel(level.upper())

    handler = logging.StreamHandler(sys.stdout)
    if fmt == "json":
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(TextFormatter())
    root.addHandler(handler)


def get_logger(name: str) -> EWALogger:
    """
    Return a named EWALogger that supports log.info("msg", key=value) syntax.

    Log level is controlled by the EWA_LOG_LEVEL env var (default INFO).
    Log format is controlled by EWA_LOG_FORMAT env var: 'text' (default) or 'json'.
    """
    level = os.getenv("EWA_LOG_LEVEL", "INFO")
    fmt = os.getenv("EWA_LOG_FORMAT", "text")
    _configure_root(level, fmt)
    return EWALogger(logging.getLogger(name), {})
