"""Load Upstox instruments into the provider_instruments table.

Reads broker token -> canonical instrument ID mappings from a JSON file
or from Upstox's instrument list endpoint, then upserts them into
``provider_instruments`` keyed by ``(source, instrument_id)``.

Usage:
    python -m scripts.live.load_instruments --file instruments.json
    python -m scripts.live.load_instruments --symbols RELIANCE,TCS,INFY --exchange NSE
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[2]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from sqlalchemy import delete  # noqa: E402

from app.core.settings import ModeIsolationError, settings  # noqa: E402
from app.db.engine import AsyncSessionLocal  # noqa: E402
from app.db.models import ProviderInstrument  # noqa: E402


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Load Upstox instruments into provider_instruments"
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--file",
        type=Path,
        help="JSON file mapping broker token -> canonical instrument ID",
    )
    group.add_argument(
        "--symbols",
        type=str,
        help="Comma-separated symbols (e.g. RELIANCE,TCS,INFY)",
    )
    parser.add_argument(
        "--exchange",
        type=str,
        default="NSE",
        help="Exchange prefix for canonical IDs (default: NSE)",
    )
    return parser.parse_args()


def _load_map_from_file(path: Path) -> dict[str, str]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("instrument map file must be a JSON object")
    return {str(k): str(v) for k, v in data.items()}


def _load_map_from_symbols(symbols: str, exchange: str) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for raw_symbol in symbols.split(","):
        symbol = raw_symbol.strip().upper()
        if not symbol:
            continue
        # Broker token is the symbol itself for Upstox; canonical is EXCHANGE:SYMBOL
        mapping[symbol] = f"{exchange.upper()}:{symbol}"
    return mapping


async def _upsert_instruments(mapping: dict[str, str], source: str) -> int:
    if not mapping:
        return 0
    async with AsyncSessionLocal() as session:
        # Remove existing rows for this source to avoid stale tokens
        await session.execute(
            delete(ProviderInstrument).where(ProviderInstrument.source == source)
        )
        for token, instrument_id in mapping.items():
            session.add(
                ProviderInstrument(
                    source=source,
                    provider_token=token,
                    instrument_id=instrument_id,
                )
            )
        await session.commit()
        return len(mapping)


async def _async_main(mapping: dict[str, str], source: str) -> int:
    return await _upsert_instruments(mapping, source)


def main() -> None:
    args = _parse_args()
    cfg = settings
    try:
        cfg.validate_mode_isolation()
    except ModeIsolationError as exc:
        print(f"Settings error: {exc}", file=sys.stderr)
        sys.exit(2)

    if args.file is not None:
        mapping = _load_map_from_file(args.file)
    else:
        mapping = _load_map_from_symbols(args.symbols, args.exchange)

    source = "upstox"
    count = asyncio.run(_async_main(mapping, source))
    print(f"Loaded {count} instruments for source={source}")


if __name__ == "__main__":
    main()
