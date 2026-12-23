"""Seeded deterministic MockTickProvider for Milestone 2 (mock mode)."""

import asyncio
import random
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import AsyncIterator, ClassVar

from app.contracts.market import Tick
from app.core.calendar import IST, calendar
from app.providers.base import MarketDataProvider


class MockTickProvider(MarketDataProvider):
    """Deterministic seedable tick generator.

    Produces one tick per symbol per tick_interval seconds, cycling through
    a fixed symbol list. Same seed -> identical tick sequence.
    """

    SYMBOLS: ClassVar[list[str]] = [
        "NSE:RELIANCE",
        "NSE:TCS",
        "NSE:HDFCBANK",
        "NSE:INFY",
        "NSE:ICICIBANK",
    ]
    BASE_PRICES: ClassVar[dict[str, Decimal]] = {
        "NSE:RELIANCE": Decimal("2900.00"),
        "NSE:TCS": Decimal("3850.00"),
        "NSE:HDFCBANK": Decimal("1720.00"),
        "NSE:INFY": Decimal("1650.00"),
        "NSE:ICICIBANK": Decimal("1250.00"),
    }

    def __init__(self, seed: int = 42, tick_interval: float = 1.0) -> None:
        self._rng = random.Random(seed)  # noqa: S311  # mock data, not cryptographic
        self._tick_interval = tick_interval
        self._last_price: dict[str, Decimal] = dict(self.BASE_PRICES)
        self._base_time = datetime(2026, 12, 22, 9, 15, tzinfo=timezone.utc)
        self._tick_counter = 0

    async def ticks(self) -> AsyncIterator[Tick]:
        while True:
            now = self._base_time + timedelta(seconds=self._tick_counter)
            self._tick_counter += 1
            for symbol in self.SYMBOLS:
                base = self._last_price[symbol]
                drift = self._rng.uniform(-0.5, 0.5)
                price = base + Decimal(str(drift))
                self._last_price[symbol] = price
                yield Tick(
                    instrument_id=symbol,
                    ltp=price,
                    prev_close=base,
                    cum_volume=None,
                    exchange_ts=now,
                    received_ts=now,
                )
            await asyncio.sleep(self._tick_interval)

    async def is_market_open(self) -> bool:
        now = datetime.now(IST)
        return calendar.is_trading_day(now.date()) and calendar.is_continuous_session(
            now
        )

    def provider_instruments(self) -> dict[str, str]:
        """Mock tokens are the canonical instrument IDs themselves."""
        return {symbol: symbol for symbol in self.SYMBOLS}
