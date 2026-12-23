"""External data provider base classes — isolated adapters."""

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from datetime import datetime

from app.contracts.fundamentals import Fundamentals
from app.contracts.market import Candle, Tick


class MarketDataProvider(ABC):
    """ABC for market data adapters (mock, replay, broker)."""

    @abstractmethod
    def ticks(self) -> AsyncIterator[Tick]:
        """Yield normalised Tick frames. One connection per provider instance."""
        ...

    @abstractmethod
    async def is_market_open(self) -> bool:
        """Return True if the broker/market is currently open."""
        ...

    @abstractmethod
    def provider_instruments(self) -> dict[str, str]:
        """Map broker token -> canonical ``EXCHANGE:SYMBOL`` instrument ID.

        Broker tokens never leave the adapter; callers persist the returned
        mapping in ``provider_instruments`` keyed by ``(source, instrument_id)``.
        """
        ...

    def canonical_for_token(self, token: str) -> str | None:
        """Resolve one broker token to its canonical instrument ID."""
        return self.provider_instruments().get(token)

    async def close(self) -> None:
        """Release adapter resources. Optional; default no-op."""
        return None


class HistoricalDataProvider(ABC):
    """ABC for adapters exposing normalised historical candles."""

    @abstractmethod
    async def get_candles(
        self,
        instrument_id: str,
        interval: str,
        start: datetime,
        end: datetime,
    ) -> list[Candle]:
        """Return localised candles for ``instrument_id`` in ``[start, end]``."""
        ...


class FundamentalsProvider(ABC):
    """ABC for fundamentals adapters (fixture, broker)."""

    @abstractmethod
    async def get_fundamentals(self, instrument_id: str) -> Fundamentals | None:
        """Return Fundamentals for one instrument, or None if unknown."""
        ...
