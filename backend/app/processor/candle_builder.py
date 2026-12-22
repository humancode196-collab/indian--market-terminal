"""1-minute OHLCV candle builder with cum_volume delta math and late-tick guard."""

import logging
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import NamedTuple

from app.contracts.market import Tick
from app.core.calendar import IST, MarketCalendar

logger = logging.getLogger("processor.candle_builder")


class BuiltCandle(NamedTuple):
    time: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int
    entry_ids: list[str]

    def as_row(
        self,
    ) -> tuple[datetime, Decimal, Decimal, Decimal, Decimal, int, list[str]]:
        return (
            self.time,
            self.open,
            self.high,
            self.low,
            self.close,
            self.volume,
            list(self.entry_ids),
        )


@dataclass
class CandleBuilderState:
    """In-memory state for one instrument's open 1m window."""

    open: Decimal | None = None
    high: Decimal | None = None
    low: Decimal | None = None
    close: Decimal | None = None
    volume: int = 0
    last_cum_volume: int | None = None
    last_cum_date: date | None = None
    tick_count: int = 0
    contributing_entry_ids: list[str] = field(default_factory=list)
    window_start: datetime | None = None


class CandleBuilder:
    """Builds 1-minute candles from ticks.

    - Only continuous-session ticks build candles.
    - cum_volume delta: first tick / new trading day = 0, negative delta = 0.
    - A tick from a later minute closes the open window (queued for commit)
      and opens the new minute; ticks from an earlier minute are late and
      logged, not merged.
    """

    def __init__(self) -> None:
        self._state: dict[str, CandleBuilderState] = defaultdict(CandleBuilderState)
        self._closed: dict[str, list[BuiltCandle]] = defaultdict(list)

    def add_tick(
        self,
        tick: Tick,
        entry_id: str,
        calendar: MarketCalendar,
        volume_delta: int | None = None,
    ) -> bool:
        """Add a tick to the builder.

        Returns True if the entry is tied to a candle (added, or already
        contributing to the open window); False if skipped (non-continuous
        session or late tick). Skipped entries can be ACKed immediately.
        """
        if not calendar.is_continuous_session(tick.exchange_ts):
            return False

        state = self._state[tick.instrument_id]
        tick_minute = tick.exchange_ts.replace(second=0, microsecond=0)

        # Retry replay after a failed commit: the entry already belongs to a
        # closed candle waiting in the commit queue, so treat it as tracked
        # (do not ACK it early and do not merge it into the newer window).
        queued = self._closed.get(tick.instrument_id, [])
        if any(entry_id in candle.entry_ids for candle in queued):
            return True

        # Late tick guard: older than the open window -> log, do not merge.
        if state.window_start is not None and tick_minute < state.window_start:
            logger.warning(
                "Late tick skipped: instrument=%s entry=%s tick_minute=%s window=%s",
                tick.instrument_id,
                entry_id,
                tick_minute.isoformat(),
                state.window_start.isoformat(),
            )
            return False

        # Minute rollover: close the completed window, then open the new minute.
        if state.window_start is not None and tick_minute > state.window_start:
            self._close_window(tick.instrument_id, state)
            state.window_start = tick_minute

        if state.window_start is None:
            state.window_start = tick_minute

        # Idempotent replay of the same stream entry for the open window.
        if entry_id in state.contributing_entry_ids:
            return True

        state.tick_count += 1
        state.contributing_entry_ids.append(entry_id)

        price = tick.ltp
        if state.open is None:
            state.open = price
        state.high = max(state.high, price) if state.high is not None else price
        state.low = min(state.low, price) if state.low is not None else price
        state.close = price

        state.volume += self._tick_volume_delta(state, tick, volume_delta)
        return True

    def _tick_volume_delta(
        self,
        state: CandleBuilderState,
        tick: Tick,
        volume_delta: int | None,
    ) -> int:
        # Lua-computed delta (persisted baseline) is authoritative when given;
        # the local math is the fallback for direct builder use.
        if tick.cum_volume is not None:
            tick_date = tick.exchange_ts.astimezone(IST).date()
            if state.last_cum_date is not None and tick_date != state.last_cum_date:
                state.last_cum_volume = None
            state.last_cum_date = tick_date
            if volume_delta is None:
                if state.last_cum_volume is None:
                    volume_delta = 0
                else:
                    volume_delta = max(tick.cum_volume - state.last_cum_volume, 0)
            state.last_cum_volume = tick.cum_volume
        if volume_delta is None:
            return 0
        return max(volume_delta, 0)

    def _close_window(
        self, instrument_id: str, state: CandleBuilderState
    ) -> BuiltCandle | None:
        if (
            state.tick_count == 0
            or state.window_start is None
            or state.open is None
            or state.high is None
            or state.low is None
            or state.close is None
        ):
            return None

        candle = BuiltCandle(
            time=state.window_start,
            open=state.open,
            high=state.high,
            low=state.low,
            close=state.close,
            volume=state.volume,
            entry_ids=list(state.contributing_entry_ids),
        )
        self._closed[instrument_id].append(candle)

        state.open = None
        state.high = None
        state.low = None
        state.close = None
        state.volume = 0
        state.tick_count = 0
        state.contributing_entry_ids.clear()
        # last_cum_volume / last_cum_date persist across minutes.
        return candle

    def flush_closed(self) -> dict[str, list[BuiltCandle]]:
        """Return closed candles ready for commit and clear the queue."""
        closed = {
            instrument_id: candles
            for instrument_id, candles in self._closed.items()
            if candles
        }
        self._closed.clear()
        return closed

    def requeue_closed(self, candles: dict[str, list[BuiltCandle]]) -> None:
        """Put uncommitted closed candles back after a failed DB write."""
        for instrument_id, items in candles.items():
            self._closed[instrument_id] = items + self._closed.get(instrument_id, [])

    def snapshot_open(self) -> dict[str, BuiltCandle]:
        """Copy in-progress candles without resetting state (2s upserts)."""
        result: dict[str, BuiltCandle] = {}
        for instrument_id, state in self._state.items():
            if (
                state.tick_count == 0
                or state.window_start is None
                or state.open is None
                or state.high is None
                or state.low is None
                or state.close is None
            ):
                continue
            result[instrument_id] = BuiltCandle(
                time=state.window_start,
                open=state.open,
                high=state.high,
                low=state.low,
                close=state.close,
                volume=state.volume,
                entry_ids=list(state.contributing_entry_ids),
            )
        return result


# Module-level singleton for processor
candle_builder = CandleBuilder()
