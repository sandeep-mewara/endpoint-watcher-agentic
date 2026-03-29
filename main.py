"""
main.py
-------
Entry point for the Endpoint Watch Agent (EWA).

Parses CLI arguments, loads environment variables from .env, initialises
the orchestrator, and starts the monitoring loop (or runs a single cycle).

Usage:
    # Run continuously (default):
    python main.py

    # Run one cycle then exit:
    python main.py --once

    # Dry-run mode (no real Jira/Slack calls):
    python main.py --dry-run --once

    # Custom config file:
    python main.py --config path/to/my-endpoints.yaml

    # Verbose debug logging:
    python main.py --log-level DEBUG

    # All together:
    python main.py --dry-run --once --config config/endpoints.yaml --log-level DEBUG
"""

import argparse
import os
import sys

# Load .env file before any other imports that read env vars
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    # python-dotenv is optional; env vars can be set manually
    pass

from agent.orchestrator import Orchestrator
from utils.logger import get_logger

log = get_logger(__name__)


def parse_args() -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(
        prog="ewa",
        description=(
            "Endpoint Watch Agent (EWA) — an agentic system that monitors "
            "HTTP endpoints and autonomously handles incidents via Jira and Slack."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python main.py                          # Run monitoring loop (production)
  python main.py --once                   # Check all endpoints once and exit
  python main.py --dry-run --once         # Preview what would happen, no API calls
  python main.py --log-level DEBUG        # Verbose output
  python main.py --config my-config.yaml  # Use a custom config file
        """,
    )

    parser.add_argument(
        "--config",
        metavar="PATH",
        help=(
            "Path to the endpoints YAML config file. "
            "Defaults to EWA_CONFIG_PATH env var or 'config/endpoints.yaml'."
        ),
    )

    parser.add_argument(
        "--state",
        metavar="PATH",
        help=(
            "Path to the incident state JSON file. "
            "Defaults to EWA_STATE_PATH env var or 'data/incidents.json'."
        ),
    )

    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=os.getenv("EWA_DRY_RUN", "false").lower() == "true",
        help=(
            "Run in dry-run mode: perform health checks and log what would "
            "happen, but do NOT call Jira or Slack APIs. "
            "Also enabled via EWA_DRY_RUN=true env var."
        ),
    )

    parser.add_argument(
        "--once",
        action="store_true",
        help="Check all endpoints once and exit instead of running continuously.",
    )

    parser.add_argument(
        "--log-level",
        metavar="LEVEL",
        default=os.getenv("EWA_LOG_LEVEL", "INFO"),
        choices=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"],
        help="Log verbosity level (default: INFO). Also set via EWA_LOG_LEVEL env var.",
    )

    parser.add_argument(
        "--log-format",
        metavar="FORMAT",
        default=os.getenv("EWA_LOG_FORMAT", "text"),
        choices=["text", "json"],
        help="Log output format: 'text' (default) or 'json'. Also set via EWA_LOG_FORMAT.",
    )

    return parser.parse_args()


def main() -> int:
    """
    Main entry point.

    Returns:
        Exit code (0 for success, 1 for unrecoverable error).
    """
    args = parse_args()

    # Propagate log settings to env so the logger picks them up
    os.environ["EWA_LOG_LEVEL"] = args.log_level
    os.environ["EWA_LOG_FORMAT"] = args.log_format

    log.info(
        "Endpoint Watch Agent starting",
        version="1.0.0",
        dry_run=args.dry_run,
        mode="once" if args.once else "loop",
    )

    try:
        # Build the orchestrator — wires up all tools and loads config
        orchestrator = Orchestrator(
            config_path=args.config,
            state_path=args.state,
            dry_run=args.dry_run,
        )
    except FileNotFoundError as e:
        log.error(f"Config file not found: {e}")
        print(f"\nError: {e}", file=sys.stderr)
        print(
            "Tip: create config/endpoints.yaml or pass --config <path>",
            file=sys.stderr,
        )
        return 1
    except Exception as e:
        log.error(f"Failed to initialise orchestrator: {e}", exc_info=True)
        print(f"\nError: {e}", file=sys.stderr)
        return 1

    try:
        if args.once:
            # Single-shot mode — useful for cron jobs or CI validation
            orchestrator.run_once()
        else:
            # Continuous loop mode — the primary production mode
            orchestrator.run_loop()
    except Exception as e:
        log.error(f"Orchestrator failed: {e}", exc_info=True)
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
