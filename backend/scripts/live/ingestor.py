"""CLI entry point for the ingestor process.

Runs the active MarketDataProvider and publishes ticks to Redis stream
``md:ticks``. Only runs in live mode (never mock).

Usage:
    python -m scripts.live.ingestor
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[2]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.core.settings import ModeIsolationError, settings  # noqa: E402
from app.ingestor.main import main as ingestor_main  # noqa: E402


def cli_main() -> None:
    try:
        settings.validate_mode_isolation()
    except ModeIsolationError as exc:
        print(f"Settings error: {exc}", file=sys.stderr)
        sys.exit(2)

    if settings.DATA_MODE != "live":
        print(
            "ingestor requires DATA_MODE=live; current mode: "
            f"{settings.DATA_MODE}",
            file=sys.stderr,
        )
        sys.exit(2)

    asyncio.run(ingestor_main())


if __name__ == "__main__":
    cli_main()
