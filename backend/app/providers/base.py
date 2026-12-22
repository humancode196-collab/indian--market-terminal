"""External data provider base classes — isolated adapters."""

from abc import ABC, abstractmethod
from typing import AsyncIterator

from app.contracts.fundamentals import Fundamentals
from app.contracts.market import Tick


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


class FundamentalsProvider(ABC):
    """ABC for fundamentals adapters (fixture, broker)."""

    @abstractmethod
    async def get_fundamentals(self, instrument_id: str) -> Fundamentals | None:
        """Return Fundamentals for one instrument, or None if unknown."""
        ...
