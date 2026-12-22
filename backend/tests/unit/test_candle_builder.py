"""Candle builder unit tests: OHLCV, cum_volume deltas, session/late guards."""

from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from app.contracts.market import Tick
from app.core.calendar import calendar
from app.processor.candle_builder import CandleBuilder

IST = ZoneInfo("Asia/Kolkata")
INSTRUMENT = "NSE:RELIANCE"


def make_tick(
    ltp: str,
    ts: datetime,
    cum_volume: int | None = None,
    instrument_id: str = INSTRUMENT,
) -> Tick:
    return Tick(
        instrument_id=instrument_id,
        ltp=Decimal(ltp),
        cum_volume=cum_volume,
        exchange_ts=ts,
        received_ts=ts,
    )


def ts(hour: int, minute: int, second: int = 0, day: int = 22) -> datetime:
    return datetime(2026, 12, day, hour, minute, second, tzinfo=IST)


def test_ohlc_and_cum_volume_delta_math():
    builder = CandleBuilder()

    assert builder.add_tick(make_tick("100", ts(10, 0, 5), 1000), "1-0", calendar)
    assert builder.add_tick(make_tick("102", ts(10, 0, 20), 1040), "2-0", calendar)
    # Negative delta clamps to 0.
    assert builder.add_tick(make_tick("98", ts(10, 0, 40), 1000), "3-0", calendar)
    assert builder.add_tick(make_tick("101", ts(10, 1, 1), 1100), "4-0", calendar)

    closed = builder.flush_closed()
    assert list(closed) == [INSTRUMENT]
    candle = closed[INSTRUMENT][0]
    assert candle.time == ts(10, 0)
    assert candle.open == Decimal("100")
    assert candle.high == Decimal("102")
    assert candle.low == Decimal("98")
    assert candle.close == Decimal("98")
    assert candle.volume == 40  # 0 baseline + 40 + 0
    assert candle.entry_ids == ["1-0", "2-0", "3-0"]

    # The 10:01 tick opened the next window; last_cum_volume persisted (1000).
    open_candles = builder.snapshot_open()
    current = open_candles[INSTRUMENT]
    assert current.time == ts(10, 1)
    assert current.open == Decimal("101")
    assert current.high == Decimal("101")
    assert current.low == Decimal("101")
    assert current.close == Decimal("101")
    assert current.volume == 100  # 1100 - 1000
    assert current.entry_ids == ["4-0"]


def test_no_cum_volume_baseline_gives_zero_volume():
    builder = CandleBuilder()
    builder.add_tick(make_tick("200", ts(10, 0, 1), None), "e1", calendar)
    builder.add_tick(make_tick("201", ts(10, 0, 2), None), "e2", calendar)
    builder.add_tick(make_tick("202", ts(10, 1, 0), None), "e3", calendar)

    candle = builder.flush_closed()[INSTRUMENT][0]
    assert candle.open == Decimal("200")
    assert candle.high == Decimal("201")
    assert candle.low == Decimal("200")
    assert candle.close == Decimal("201")
    assert candle.volume == 0
    # The 10:01 tick opened the next window.
    assert builder.snapshot_open()[INSTRUMENT].open == Decimal("202")


def test_explicit_lua_delta_is_used():
    builder = CandleBuilder()
    builder.add_tick(
        make_tick("50", ts(10, 0, 1), 500), "e1", calendar, volume_delta=0
    )
    builder.add_tick(
        make_tick("51", ts(10, 0, 2), 525), "e2", calendar, volume_delta=25
    )
    builder.add_tick(
        make_tick("52", ts(10, 0, 3), 530), "e3", calendar, volume_delta=-5
    )
    assert builder.snapshot_open()[INSTRUMENT].volume == 25


def test_day_rollover_resets_baseline():
    builder = CandleBuilder()
    builder.add_tick(make_tick("100", ts(10, 0, 5, day=22), 100), "d1-1", calendar)
    builder.add_tick(make_tick("105", ts(10, 0, 15, day=22), 150), "d1-2", calendar)

    # First tick of the next trading day has no baseline -> delta 0.
    builder.add_tick(make_tick("110", ts(10, 0, 5, day=23), 20), "d2-1", calendar)
    builder.add_tick(make_tick("112", ts(10, 0, 20, day=23), 55), "d2-2", calendar)

    closed = builder.flush_closed()
    assert len(closed[INSTRUMENT]) == 1
    day1 = closed[INSTRUMENT][0]
    assert day1.time == ts(10, 0, day=22)
    assert day1.volume == 50

    day2 = builder.snapshot_open()[INSTRUMENT]
    assert day2.time == ts(10, 0, day=23)
    assert day2.volume == 35  # 0 baseline + (55 - 20)


def test_non_continuous_session_ticks_are_skipped():
    builder = CandleBuilder()
    # Pre-open 09:05 and CAS 15:35 on 2026-12-22 are not continuous.
    assert not builder.add_tick(make_tick("100", ts(9, 5), 10), "pre", calendar)
    assert not builder.add_tick(make_tick("100", ts(15, 35), 20), "cas", calendar)
    assert builder.snapshot_open() == {}
    assert builder.flush_closed() == {}


def test_late_tick_is_logged_and_not_merged():
    builder = CandleBuilder()
    assert builder.add_tick(make_tick("100", ts(10, 1, 5), 100), "new", calendar)
    # Older than open window -> skipped, not merged.
    assert not builder.add_tick(make_tick("50", ts(10, 0, 30), 50), "old", calendar)

    current = builder.snapshot_open()[INSTRUMENT]
    assert current.time == ts(10, 1)
    assert current.open == Decimal("100")
    assert current.close == Decimal("100")
    assert current.volume == 0
    assert current.entry_ids == ["new"]

    # Rollover closes the 10:01 window; late tick is not in any candle.
    builder.add_tick(make_tick("101", ts(10, 2, 0), 120), "next", calendar)
    candle = builder.flush_closed()[INSTRUMENT][0]
    assert candle.time == ts(10, 1)
    assert candle.entry_ids == ["new"]


def test_duplicate_entry_id_is_idempotent():
    builder = CandleBuilder()
    tick = make_tick("100", ts(10, 0, 5), 500)
    assert builder.add_tick(tick, "dup", calendar, volume_delta=0)
    assert builder.add_tick(tick, "dup", calendar, volume_delta=25)

    current = builder.snapshot_open()[INSTRUMENT]
    assert current.volume == 0
    assert current.entry_ids == ["dup"]


def test_snapshot_open_keeps_accumulating_state():
    builder = CandleBuilder()
    builder.add_tick(make_tick("100", ts(10, 0, 5), 10), "e1", calendar)
    first_snapshot = builder.snapshot_open()[INSTRUMENT]
    assert first_snapshot.close == Decimal("100")
    assert first_snapshot.volume == 0

    builder.add_tick(make_tick("101", ts(10, 0, 20), 25), "e2", calendar)
    second_snapshot = builder.snapshot_open()[INSTRUMENT]
    assert second_snapshot.open == Decimal("100")
    assert second_snapshot.high == Decimal("101")
    assert second_snapshot.close == Decimal("101")
    assert second_snapshot.volume == 15
    assert second_snapshot.entry_ids == ["e1", "e2"]


def test_requeue_closed_restores_uncommitted_candles():
    builder = CandleBuilder()
    builder.add_tick(make_tick("100", ts(10, 0, 5), 10), "e1", calendar)
    builder.add_tick(make_tick("101", ts(10, 1, 0), 20), "e2", calendar)

    closed = builder.flush_closed()
    builder.requeue_closed(closed)
    assert builder.flush_closed() == closed


def test_retry_replay_of_queued_closed_entry_is_not_duplicated_or_acked():
    builder = CandleBuilder()
    builder.add_tick(make_tick("100", ts(10, 0, 5), 10), "a", calendar)
    builder.add_tick(make_tick("101", ts(10, 1, 0), 20), "b", calendar)
    builder.add_tick(make_tick("102", ts(10, 2, 0), 30), "c", calendar)

    closed = builder.flush_closed()
    builder.requeue_closed(closed)

    # Simulate batch retry: older entries are already covered by queued
    # candles, so they stay tracked and do not get merged into the 10:02 window.
    assert builder.add_tick(make_tick("100", ts(10, 0, 5), 10), "a", calendar)
    assert builder.add_tick(make_tick("101", ts(10, 1, 0), 20), "b", calendar)
    assert builder.add_tick(make_tick("102", ts(10, 2, 0), 30), "c", calendar)

    assert builder.flush_closed() == closed
    current = builder.snapshot_open()[INSTRUMENT]
    assert current.time == ts(10, 2)
    assert current.open == Decimal("102")
    assert current.volume == 10
    assert current.entry_ids == ["c"]
