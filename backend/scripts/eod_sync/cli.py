"""CLI entry point for eod_sync scaffold.

Usage:
    python -m eod_sync CLI   # from backend/scripts/eod_sync/
    python backend/scripts/eod_sync/cli.py       # from project root

Commands:
    check       : Verify ledger integrity
    run-eod     : Run EOD prices sync (idempotent)
    run-ca      : Run corporate actions sync (idempotent)
    checksum    : Compute and display current checksum
"""
from __future__ import annotations

import argparse
import sys
from backend.scripts.eod_sync import (
    run_eod_prices,
    run_corporate_actions,
    verify_ledger,
    _compute_checksum,
)


def main() -> None:
    parser = argparse.ArgumentParser(description="EOD Sync Scaffold CLI")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("check", help="Verify ledger integrity")

    p_run_eod = sub.add_parser("run-eod", help="Run EOD prices sync")
    p_run_eod.add_argument(
        "--force", action="store_true", help="Force run regardless of idempotency"
    )

    p_run_ca = sub.add_parser("run-ca", help="Run corporate actions sync")
    p_run_ca.add_argument(
        "--force", action="store_true", help="Force run regardless of idempotency"
    )

    sub.add_parser("checksum", help="Compute and display current checksum")

    args = parser.parse_args()

    if args.command == "check":
        result = verify_ledger()
        print(f"Ledger verified: {result['verified']}")
        print(f"Total runs: {result['runs']}")

    elif args.command == "run-eod":
        result = run_eod_prices(force=args.force)
        print(f"EOD sync: {result['status']} (type={result['type']})")
        print(f"Ledger entries: {result['ledger_entries']}")

    elif args.command == "run-ca":
        result = run_corporate_actions(force=args.force)
        print(f"Corporate actions: {result['status']} (type={result['type']})")
        print(f"Ledger entries: {result['ledger_entries']}")

    elif args.command == "checksum":
        print(f"Current checksum: {_compute_checksum()}")

    else:
        parser.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()