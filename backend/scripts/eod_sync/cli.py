"""CLI entry point for off-hours NSE EOD sync.

Usage:
    python -m scripts.eod_sync.cli              # from backend/
    python backend/scripts/eod_sync/cli.py      # from project root

Commands:
    check                   : Verify DB ledger integrity
    run-eod                 : Sync official NSE daily bars (+ delivery data)
    run-ca                  : Sync NSE splits, bonuses, and dividends
    run-fundamentals        : Sync NSE results, shareholding, announcements
    checksum                : Compute and display config fingerprint
"""

from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[2]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.core.settings import ModeIsolationError  # noqa: E402
from scripts.eod_sync import (  # noqa: E402
    EodSyncError,
    compute_config_checksum,
    run_corporate_actions,
    run_eod_prices,
    run_fundamentals,
    verify_ledger,
)


def _iso_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("dates must use YYYY-MM-DD") from exc


def _add_force(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-run even when the latest ledger checksum matches",
    )


def _print_run_result(result: dict[str, object]) -> None:
    print(f"{result['type']} sync: {result['status']}")
    print(f"Rows affected: {result['rows_affected']}")
    print(f"Ledger entries: {result['ledger_entries']}")
    print(f"Checksum: {result['checksum']}")
    if "trade_date" in result:
        print(f"Trade date: {result['trade_date']}")
    if "from_date" in result:
        label = (
            "Action window"
            if result.get("type") == "corporate_actions"
            else "Announcement window"
        )
        print(f"{label}: {result['from_date']}..{result['to_date']}")
    if "actions" in result:
        print(f"Recognised actions: {result['actions']}")
    if "statement_periods" in result:
        print(f"Statement periods: {result['statement_periods']}")
        print(f"Shareholding rows: {result['shareholding']}")
        print(f"Announcements inserted: {result['announcements']}")
    warnings = result.get("warnings")
    if isinstance(warnings, list):
        for warning in warnings:
            print(f"Warning: {warning}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Off-hours NSE EOD sync")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("check", help="Verify DB ledger integrity")

    p_run_eod = sub.add_parser("run-eod", help="Sync official NSE daily bars")
    _add_force(p_run_eod)
    p_run_eod.add_argument(
        "--date",
        dest="trade_date",
        type=_iso_date,
        help="Explicit backfill date (YYYY-MM-DD); still requires off-hours execution",
    )

    p_run_ca = sub.add_parser("run-ca", help="Sync NSE corporate actions")
    _add_force(p_run_ca)
    p_run_ca.add_argument(
        "--from-date",
        type=_iso_date,
        help="Explicit backfill window start (YYYY-MM-DD)",
    )
    p_run_ca.add_argument(
        "--to-date",
        type=_iso_date,
        help="Explicit backfill window end (YYYY-MM-DD)",
    )

    p_run_fund = sub.add_parser(
        "run-fundamentals",
        help="Sync NSE results, shareholding, and announcements",
    )
    _add_force(p_run_fund)
    p_run_fund.add_argument(
        "--from-date",
        type=_iso_date,
        help="Announcement window start (YYYY-MM-DD)",
    )
    p_run_fund.add_argument(
        "--to-date",
        type=_iso_date,
        help="Announcement window end (YYYY-MM-DD)",
    )

    sub.add_parser("checksum", help="Compute and display config fingerprint")

    args = parser.parse_args(argv)

    try:
        if args.command == "check":
            result = verify_ledger()
            print(f"Ledger verified: {result['verified']}")
            print(f"Total runs: {result['runs']}")
            if not result["verified"]:
                print(f"Error: {result.get('error', 'unknown ledger error')}")
                sys.exit(1)

        elif args.command == "run-eod":
            result = run_eod_prices(
                force=args.force,
                trade_date=args.trade_date,
            )
            _print_run_result(result)

        elif args.command == "run-ca":
            result = run_corporate_actions(
                force=args.force,
                from_date=args.from_date,
                to_date=args.to_date,
            )
            _print_run_result(result)

        elif args.command == "run-fundamentals":
            result = run_fundamentals(
                force=args.force,
                from_date=args.from_date,
                to_date=args.to_date,
            )
            _print_run_result(result)

        elif args.command == "checksum":
            print(f"Config fingerprint: {compute_config_checksum()}")

        else:
            parser.print_help()
            sys.exit(1)

    except (EodSyncError, ModeIsolationError) as exc:
        print(f"EOD sync error: {exc}", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
