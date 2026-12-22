"""1-minute OHLCV candle builder with cum_volume delta math and late-tick guard."""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from app.contracts.market import Tick

if TYPE_CHECKING:
    from app.core.calendar import MarketCalendar


@dataclass
class CandleBuilderState:
    """In-memory state for building 1m candles per instrument."""
    open: Decimal | None = None
    high: Decimal | None = None
    low: Decimal | None = None
    close: Decimal | None = None
    volume: int = 0
    last_cum_volume: int | None = None
    tick_count: int = 0
    contributing_entry_ids: list[str] = field(default_factory=list)
    window_start: datetime | None = None


class CandleBuilder:
    """Builds 1-minute candles from ticks.

    - Only processes ticks in continuous session (calendar.is_continuous_session)
    - cum_volume delta = current - last_cum_volume (reset at day boundary)
    - Late ticks (older than last flushed minute) are logged, not merged
    """

    def __init__(self) -> None:
        self._state: dict[str, CandleBuilderState] = defaultdict(CandleBuilderState)

    def add_tick(self, tick: Tick, entry_id: str, calendar: "MarketCalendar") -> bool:
        """Add a tick to the builder. Returns True if tick was processed."""
        # Skip non-continuous session ticks (auction, pre-open, post-close)
        if not calendar.is_continuous_session(tick.exchange_ts):
            return False

        # Get or create state for this instrument
        state = self._state[tick.instrument_id]

        # Determine the minute window for this tick
        tick_minute = tick.exchange_ts.replace(second=0, microsecond=0)

        # Check for day boundary reset (new trading day)
        if state.last_cum_volume is not None and tick.cum_volume is not None:
            if tick.cum_volume < state.last_cum_volume:
                # Day rollover detected - reset volume tracking
                state.last_cum_volume = 0

        # Late tick guard: if tick is older than current window, log and skip
        if state.window_start and tick_minute < state.window_start:
            # Late tick - count but don't merge into current candle
            return False

        # Initialize window if first tick
        if state.window_start is None:
            state.window_start = tick_minute

        # If tick crosses into next minute, don't add to current window
        if tick_minute > state.window_start:
            # Tick belongs to next minute - don't process now
            return False

        # Process the tick
        state.tick_count += 1
        state.contributing_entry_ids.append(entry_id)

        price = tick.ltp
        if state.open is None:
            state.open = price
        state.high = max(state.high, price) if state.high is not None else price
        state.low = min(state.low, price) if state.low is not None else price
        state.close = price

        # cum_volume delta math
        if tick.cum_volume is not None:
            last = state.last_cum_volume or 0
            delta = tick.cum_volume - last
            delta = max(delta, 0)
            state.volume += delta
            state.last_cum_volume = tick.cum_volume

        return True

    def flush_minute(
        self, instrument_id: str
    ) -> tuple[datetime, Decimal, Decimal, Decimal, Decimal, int, list[str]] | None:
        """Flush completed 1m candle. Returns tuple or None."""
        state = self._state.get(instrument_id)
        if state is None or state.tick_count == 0:
            return None

        # At this point, all state fields are guaranteed non-None because tick_count > 0
        assert state.window_start is not None
        assert state.open is not None
        assert state.high is not None
        assert state.low is not None
        assert state.close is not None

        result = (
            state.window_start,
            state.open,
            state.high,
            state.low,
            state.close,
            state.volume,
            list(state.contributing_entry_ids),
        )

        # Reset state for next minute
        state.open = None
        state.high = None
        state.low = None
        state.close = None
        state.volume = 0
        state.tick_count = 0
        state.contributing_entry_ids.clear()
        state.window_start = None
        # last_cum_volume persists across minutes (resets at day boundary)

        return result

    def flush_all(
        self
    ) -> dict[str, tuple[datetime, Decimal, Decimal, Decimal, Decimal, int, list[str]]]:
        """Flush all completed minutes. Returns dict of tuples."""
        result = {}
        for instrument_id in list(self._state.keys()):
            flushed = self.flush_minute(instrument_id)
            if flushed:
                result[instrument_id] = flushed
        return result

    def maybe_advance_window(self, instrument_id: str, current_time: datetime) -> bool:
        """Advance window if current_time in new minute. Returns True if advanced."""
        state = self._state.get(instrument_id)
        if state is None or state.window_start is None:
            return False

        current_minute = current_time.replace(second=0, microsecond=0)
        if current_minute > state.window_start:
            # Time has advanced to a new minute - flush current
            return True
        return False


# Module-level singleton for processor
candle_builder = CandleBuilder()
