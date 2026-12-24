"""Deterministic engine and no-lookahead tests."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from backtest.data import Bar
from backtest.engine import (
    BacktestConfig,
    BacktestResult,
    Signal,
    run_backtest,
)

BASE = datetime(2026, 12, 22, 4, 0, tzinfo=timezone.utc)


def bar(
    day: int,
    *,
    open_: str,
    close: str,
    high: str | None = None,
    low: str | None = None,
) -> Bar:
    open_dec = Decimal(open_)
    close_dec = Decimal(close)
    high_dec = Decimal(high) if high is not None else max(open_dec, close_dec)
    low_dec = Decimal(low) if low is not None else min(open_dec, close_dec)
    return Bar(
        instrument_id="NSE:RELIANCE",
        time=BASE + timedelta(days=day),
        open=open_dec,
        high=high_dec,
        low=low_dec,
        close=close_dec,
        volume=1000,
    )


def three_bars() -> tuple[Bar, Bar, Bar]:
    return (
        bar(0, open_="100", close="101"),
        bar(1, open_="102", close="103"),
        bar(2, open_="104", close="105"),
    )


class ScriptedStrategy:
    def __init__(self, signals: dict[int, Signal | None]) -> None:
        self._signals = signals
        self.histories: list[tuple[Bar, ...]] = []

    def on_bar(self, bar: Bar, history: Sequence[Bar]) -> Signal | None:
        snapshot = tuple(history)
        assert snapshot[-1] is bar
        self.histories.append(snapshot)
        return self._signals.get(len(snapshot) - 1)


def test_signal_fills_next_bar_open_and_never_same_bar() -> None:
    bars = three_bars()
    strategy = ScriptedStrategy({0: Signal("BUY"), 1: Signal("SELL")})
    result = run_backtest(
        bars, strategy, BacktestConfig(quantity=10)
    )

    assert [len(snapshot) for snapshot in strategy.histories] == [1, 2, 3]
    assert strategy.histories[0] == (bars[0],)
    assert strategy.histories[1] == bars[:2]
    assert strategy.histories[2] == bars[:3]

    assert len(result.entries) == 2
    entry, exit_ = result.entries
    assert entry.side == "BUY"
    assert entry.timestamp == bars[1].time
    assert entry.price == bars[1].open == Decimal("102")
    assert entry.quantity == 10
    assert exit_.side == "SELL"
    assert exit_.timestamp == bars[2].time
    assert exit_.price == bars[2].open == Decimal("104")
    assert exit_.quantity == 10

    assert [point.position_qty for point in result.equity_curve] == [0, 10, 0]
    assert result.unfilled_orders == ()
    assert result.final_position_qty == 0
    assert result.realized_pnl == exit_.realized_pnl
    assert result.final_equity == result.final_cash
    assert result.equity_curve[1].equity > result.initial_cash
    assert result.final_cash > result.initial_cash


def test_signal_on_last_bar_never_fills() -> None:
    bars = three_bars()
    strategy = ScriptedStrategy({2: Signal("BUY")})
    result = run_backtest(bars, strategy)

    assert result.entries == ()
    assert result.trades == ()
    assert result.final_position_qty == 0
    assert result.final_cash == result.initial_cash
    assert len(result.unfilled_orders) == 1
    order = result.unfilled_orders[0]
    assert order.bar_time == bars[-1].time
    assert order.signal == Signal("BUY")
    assert "no next bar" in order.reason
    assert all(point.position_qty == 0 for point in result.equity_curve)


def test_insufficient_cash_at_execution_records_unfilled() -> None:
    bars = three_bars()
    strategy = ScriptedStrategy({0: Signal("BUY")})
    config = BacktestConfig(initial_cash=Decimal("100.00"), quantity=10)
    result = run_backtest(bars, strategy, config)

    assert result.entries == ()
    assert result.final_position_qty == 0
    assert result.final_cash == Decimal("100.00")
    assert len(result.unfilled_orders) == 1
    assert "Insufficient cash" in result.unfilled_orders[0].reason
    assert result.unfilled_orders[0].bar_time == bars[1].time


def test_sell_while_flat_records_unfilled() -> None:
    bars = three_bars()
    strategy = ScriptedStrategy({0: Signal("SELL")})
    result = run_backtest(bars, strategy)

    assert result.entries == ()
    assert result.final_position_qty == 0
    assert len(result.unfilled_orders) == 1
    assert "exceeds" in result.unfilled_orders[0].reason


def test_backtest_is_deterministic() -> None:
    bars = three_bars()
    first: BacktestResult = run_backtest(
        bars, ScriptedStrategy({0: Signal("BUY"), 1: Signal("SELL")})
    )
    second: BacktestResult = run_backtest(
        bars, ScriptedStrategy({0: Signal("BUY"), 1: Signal("SELL")})
    )
    assert first == second
    assert first.equity_curve == second.equity_curve
    assert first.entries == second.entries


def test_signal_quantity_override_and_partial_sell() -> None:
    bars = three_bars()
    strategy = ScriptedStrategy(
        {
            0: Signal("BUY", quantity=4),
            1: Signal("SELL", quantity=2),
        }
    )
    result = run_backtest(bars, strategy, BacktestConfig(quantity=10))

    assert [entry.quantity for entry in result.entries] == [4, 2]
    assert result.final_position_qty == 2
    assert len(result.trades) == 1
    assert result.trades[0].quantity == 2


def test_empty_or_unordered_bars_rejected() -> None:
    strategy = ScriptedStrategy({})
    with pytest.raises(ValueError, match="At least one"):
        run_backtest([], strategy)
    bars = three_bars()
    with pytest.raises(ValueError, match="ascending"):
        run_backtest([bars[1], bars[0], bars[2]], strategy)


def test_signal_and_config_validation() -> None:
    with pytest.raises(ValueError, match="side"):
        Signal("HOLD")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="quantity"):
        Signal("BUY", quantity=0)
    with pytest.raises(ValueError, match="quantity"):
        BacktestConfig(quantity=0)
    with pytest.raises(ValueError, match="initial_cash"):
        BacktestConfig(initial_cash=Decimal("0"))
    with pytest.raises(ValueError, match="initial_cash"):
        BacktestConfig(initial_cash=Decimal("100.00") + Decimal("NaN"))
