"""Trade and equity-curve statistics tests."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from backtest.accounting import ClosedTrade
from backtest.data import Bar
from backtest.engine import BacktestConfig, EquityPoint, Signal, run_backtest
from backtest.metrics import (
    compute_equity_stats,
    compute_trade_stats,
    summarize,
)

T0 = datetime(2026, 12, 22, 4, 0, tzinfo=timezone.utc)
T1 = T0 + timedelta(days=1)


def trade(pnl: str, charges: str = "10.00") -> ClosedTrade:
    return ClosedTrade(
        instrument_id="NSE:RELIANCE",
        entry_time=T0,
        exit_time=T1,
        quantity=10,
        exit_price=Decimal("110"),
        cost_basis_removed=Decimal("1000.00"),
        sell_charges=Decimal(charges),
        proceeds=Decimal("1100.00"),
        realized_pnl=Decimal(pnl),
    )


def point(equity: str) -> EquityPoint:
    value = Decimal(equity)
    return EquityPoint(
        timestamp=T0,
        close=Decimal("100"),
        cash=value,
        position_qty=0,
        market_value=Decimal("0.00"),
        equity=value,
        realized_pnl=Decimal("0.00"),
        unrealized_pnl=Decimal("0.00"),
    )


def test_trade_stats_mixed_trades() -> None:
    trades = [
        trade("100.00", "5.00"),
        trade("-50.00", "7.00"),
        trade("-25.00", "8.00"),
        trade("0.00", "1.00"),
    ]
    stats = compute_trade_stats(trades)
    assert stats.trade_count == 4
    assert stats.winning_trades == 1
    assert stats.losing_trades == 2
    assert stats.scratch_trades == 1
    assert stats.win_rate_pct == Decimal("25.00")
    assert stats.gross_profit == Decimal("100.00")
    assert stats.gross_loss == Decimal("75.00")
    assert stats.avg_win == Decimal("100.00")
    assert stats.avg_loss == Decimal("37.50")
    assert stats.profit_factor == Decimal("1.33")
    assert stats.total_realized_pnl == Decimal("25.00")
    assert stats.total_charges == Decimal("21.00")


def test_trade_stats_empty_and_no_losses() -> None:
    empty = compute_trade_stats([])
    assert empty.trade_count == 0
    assert empty.win_rate_pct == Decimal("0.00")
    assert empty.profit_factor is None
    assert empty.gross_profit == Decimal("0.00")
    only_wins = compute_trade_stats([trade("10.00")])
    assert only_wins.profit_factor is None
    assert only_wins.win_rate_pct == Decimal("100.00")


def test_equity_stats_return_and_drawdown() -> None:
    curve = [
        point("1000.00"),
        point("1200.00"),
        point("900.00"),
        point("1100.00"),
    ]
    stats = compute_equity_stats(Decimal("1000.00"), curve)
    assert stats.initial_cash == Decimal("1000.00")
    assert stats.final_equity == Decimal("1100.00")
    assert stats.total_return_pct == Decimal("10.00")
    assert stats.peak_equity == Decimal("1200.00")
    assert stats.max_drawdown == Decimal("300.00")
    assert stats.max_drawdown_pct == Decimal("25.00")
    with pytest.raises(ValueError, match="empty"):
        compute_equity_stats(Decimal("1000.00"), [])


def test_equity_stats_drawdown_from_initial_cash() -> None:
    stats = compute_equity_stats(Decimal("1000.00"), [point("800.00")])
    assert stats.max_drawdown == Decimal("200.00")
    assert stats.max_drawdown_pct == Decimal("20.00")
    assert stats.total_return_pct == Decimal("-20.00")


class RoundTripStrategy:
    def __init__(self) -> None:
        self._seens = 0

    def on_bar(self, bar: Bar, history: Sequence[Bar]) -> Signal | None:
        self._seens = len(history)
        if self._seens == 1:
            return Signal("BUY", quantity=10)
        if self._seens == 2:
            return Signal("SELL", quantity=10)
        return None


def test_summarize_uses_separate_trade_and_equity_stats() -> None:
    bars = (
        Bar(
            instrument_id="NSE:RELIANCE",
            time=T0,
            open=Decimal("100"),
            high=Decimal("102"),
            low=Decimal("99"),
            close=Decimal("101"),
        ),
        Bar(
            instrument_id="NSE:RELIANCE",
            time=T1,
            open=Decimal("101"),
            high=Decimal("106"),
            low=Decimal("100"),
            close=Decimal("105"),
        ),
        Bar(
            instrument_id="NSE:RELIANCE",
            time=T1 + timedelta(days=1),
            open=Decimal("105"),
            high=Decimal("108"),
            low=Decimal("104"),
            close=Decimal("107"),
        ),
    )
    result = run_backtest(bars, RoundTripStrategy(), BacktestConfig(quantity=10))
    summary = summarize(result)
    assert summary.trade_stats == compute_trade_stats(result.trades)
    assert summary.equity_stats == compute_equity_stats(
        result.initial_cash, result.equity_curve
    )
    assert summary.total_charges == result.total_charges
    assert summary.trade_stats.trade_count == 1
    assert summary.trade_stats.total_realized_pnl == result.realized_pnl
