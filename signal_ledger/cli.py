"""Command-line interface for running SignalLedger digest pipelines."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

from signal_ledger.pipeline import run_pipeline

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("signal_ledger.cli")


def build_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="signal_ledger.cli",
        description="SignalLedger: Provenance-anchored Startup News Digest Pipeline",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    run_cmd = sub.add_parser("run", help="Run ingestion, clustering, extraction, grounding, and digest build")
    run_cmd.add_argument(
        "--offline",
        action="store_true",
        help="Use saved RSS/HTML fixtures and deterministic offline extractor (zero API keys)",
    )
    run_cmd.add_argument(
        "--write-examples",
        action="store_true",
        help="Write generated edition.json and edition.md to examples/",
    )
    run_cmd.add_argument(
        "--db-path",
        type=Path,
        default=None,
        help="Optional custom SQLite database path",
    )
    run_cmd.add_argument(
        "--no-persist",
        action="store_true",
        help="Skip persisting edition to SQLite",
    )
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    """CLI entrypoint."""
    load_dotenv()
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "run":
        edition = asyncio.run(
            run_pipeline(
                offline=args.offline,
                db_path=args.db_path,
                write_examples=args.write_examples,
                persist=not args.no_persist,
            )
        )
        stats_dict = edition.stats.model_dump(mode="json")
        logger.info("Pipeline completed: %s", json.dumps(stats_dict))
        print(json.dumps(stats_dict, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
