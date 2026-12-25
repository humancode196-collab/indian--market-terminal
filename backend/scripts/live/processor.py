"""CLI entry point for the processor process.

Consumes Redis stream ``md:ticks``, builds 1m candles, upserts to
TimescaleDB, and XACKs after Postgres COMMIT.

Usage:
    python -m scripts.live.processor
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[2]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.core.settings import ModeIsolationError, settings  # noqa: E402
from app.processor.main import main as processor_main  # noqa: E402


def cli_main() -> None:
    try:
        settings.validate_mode_isolation()
    except ModeIsolationError as exc:
        print(f"Settings error: {exc}", file=sys.stderr)
        sys.exit(2)

    if settings.DATA_MODE != "live":
        print(
            "processor requires DATA_MODE=live; current mode: "
            f"{settings.DATA_MODE}",
            file=sys.stderr,
        )
        sys.exit(2)

    asyncio.run(processor_main())


if __name__ == "__main__":
    cli_main()
