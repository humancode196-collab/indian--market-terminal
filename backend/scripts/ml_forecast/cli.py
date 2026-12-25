"""CLI entry point for the isolated ML forecast worker.

Usage:
    python -m scripts.ml_forecast.cli        # from backend/
    python backend/scripts/ml_forecast/cli.py # from project root

Commands:
    forecast     : Produce a forecast for one symbol
    enqueue      : Push a forecast request onto the Redis job queue
    dequeue      : Pop and run one forecast request from the queue
    check        : Verify the worker can import its optional deps
"""

from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path
from typing import Any

BACKEND_ROOT = Path(__file__).resolve().parents[2]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from scripts.ml_forecast import (  # noqa: E402
    DEFAULT_HORIZON_DAYS,
    DEFAULT_MODEL,
    ForecastRequest,
    JobQueue,
    MLForecastError,
    run_forecast,
)


def _iso_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("dates must use YYYY-MM-DD") from exc


def _print_result(result: Any) -> None:
    print(f"Symbol: {result.symbol}")
    print(f"Model: {result.model}")
    print(f"As of: {result.as_of}")
    print(f"Horizon: {result.horizon_days} day(s)")
    print(f"Points: {len(result.points)}")
    if result.warnings:
        for warning in result.warnings:
            print(f"Warning: {warning}")
    for point in result.points:
        conf = (
            f" (conf={point.confidence})"
            if point.confidence is not None
            else ""
        )
        print(f"  {point.ts.isoformat()} -> {point.predicted_close}{conf}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Isolated ML forecast worker")
    sub = parser.add_subparsers(dest="command")

    p_forecast = sub.add_parser("forecast", help="Produce a forecast for one symbol")
    p_forecast.add_argument("symbol", help="Instrument symbol (e.g. RELIANCE)")
    p_forecast.add_argument(
        "--horizon",
        type=int,
        default=DEFAULT_HORIZON_DAYS,
        help=f"Forecast horizon in days (1-{30}, default {DEFAULT_HORIZON_DAYS})",
    )
    p_forecast.add_argument(
        "--model",
        default=DEFAULT_MODEL,
        help=f"Model name (default {DEFAULT_MODEL})",
    )
    p_forecast.add_argument(
        "--as-of",
        dest="as_of",
        type=_iso_date,
        help="As-of date (YYYY-MM-DD); defaults to today",
    )

    p_enqueue = sub.add_parser(
        "enqueue", help="Push a forecast request onto the Redis job queue"
    )
    p_enqueue.add_argument("symbol", help="Instrument symbol")
    p_enqueue.add_argument(
        "--redis-url",
        dest="redis_url",
        help="Redis URL (e.g. redis://localhost:6379/0)",
    )
    p_enqueue.add_argument(
        "--horizon",
        type=int,
        default=DEFAULT_HORIZON_DAYS,
        help="Forecast horizon in days",
    )
    p_enqueue.add_argument(
        "--model",
        default=DEFAULT_MODEL,
        help="Model name",
    )
    p_enqueue.add_argument(
        "--as-of",
        dest="as_of",
        type=_iso_date,
        help="As-of date (YYYY-MM-DD)",
    )

    p_dequeue = sub.add_parser(
        "dequeue", help="Pop and run one forecast request from the queue"
    )
    p_dequeue.add_argument(
        "--redis-url",
        dest="redis_url",
        help="Redis URL (e.g. redis://localhost:6379/0)",
    )

    sub.add_parser("check", help="Verify optional dependency imports")

    args = parser.parse_args(argv)

    try:
        if args.command == "forecast":
            result = run_forecast(
                ForecastRequest(
                    symbol=args.symbol,
                    horizon_days=args.horizon,
                    model=args.model,
                    as_of=args.as_of,
                )
            )
            _print_result(result)

        elif args.command == "enqueue":
            queue = JobQueue(url=args.redis_url)
            ok = queue.enqueue(
                ForecastRequest(
                    symbol=args.symbol,
                    horizon_days=args.horizon,
                    model=args.model,
                    as_of=args.as_of,
                )
            )
            if ok:
                print(f"Enqueued forecast request for {args.symbol}")
            else:
                print("Job queue unavailable (no Redis); request not enqueued")

        elif args.command == "dequeue":
            queue = JobQueue(url=args.redis_url)
            request = queue.dequeue()
            if request is None:
                print("No forecast requests in queue")
                return
            result = run_forecast(request)
            _print_result(result)

        elif args.command == "check":
            from scripts.ml_forecast import load_model

            model = load_model(DEFAULT_MODEL)
            print(f"Model loaded: {type(model).__name__}")
            print("OK")

        else:
            parser.print_help()
            sys.exit(1)

    except MLForecastError as exc:
        print(f"ML forecast error: {exc}", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
