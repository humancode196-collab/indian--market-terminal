"""Closed-trade and equity-curve statistics computed separately from accounting."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from backtest.accounting import ClosedTrade
from backtest.costs import PAISE
from backtest.engine import BacktestResult, EquityPoint

_ZERO = Decimal("0.00")
_HUNDRED = Decimal("100")
_PCT = Decimal("0.01")


def _money(value: Decimal) -> Decimal:
    return value.quantize(PAISE, rounding=ROUND_HALF_UP)


def _pct(value: Decimal) -> Decimal:
    return value.quantize(_PCT, rounding=ROUND_HALF_UP)


@dataclass(frozen=True, slots=True)
class TradeStats:
    trade_count: int
    winning_trades: int
    losing_trades: int
    scratch_trades: int
    win_rate_pct: Decimal
    gross_profit: Decimal
    gross_loss: Decimal
    avg_win: Decimal
    avg_loss: Decimal
    profit_factor: Decimal | None
    total_realized_pnl: Decimal
    total_charges: Decimal


@dataclass(frozen=True, slots=True)
class EquityStats:
    initial_cash: Decimal
    final_equity: Decimal
    total_return_pct: Decimal
    peak_equity: Decimal
    max_drawdown: Decimal
    max_drawdown_pct: Decimal


@dataclass(frozen=True, slots=True)
class BacktestSummary:
    trade_stats: TradeStats
    equity_stats: EquityStats
    total_charges: Decimal


def compute_trade_stats(trades: Sequence[ClosedTrade]) -> TradeStats:
    """Compute win/loss and P&L statistics from closed round-trip trades."""
    wins = [t for t in trades if t.realized_pnl > 0]
    losses = [t for t in trades if t.realized_pnl < 0]
    scratch = len(trades) - len(wins) - len(losses)
    gross_profit = _money(sum((t.realized_pnl for t in wins), _ZERO))
    gross_loss = _money(-sum((t.realized_pnl for t in losses), _ZERO))
    count = len(trades)
    win_rate = _pct(Decimal(len(wins)) * _HUNDRED / Decimal(count)) if count else _ZERO
    avg_win = _money(gross_profit / Decimal(len(wins))) if wins else _ZERO
    avg_loss = _money(gross_loss / Decimal(len(losses))) if losses else _ZERO
    profit_factor = (
        (gross_profit / gross_loss).quantize(_PCT, rounding=ROUND_HALF_UP)
        if gross_loss > 0
        else None
    )
    total_realized = _money(sum((t.realized_pnl for t in trades), _ZERO))
    total_charges = _money(sum((t.sell_charges for t in trades), _ZERO))
    return TradeStats(
        trade_count=count,
        winning_trades=len(wins),
        losing_trades=len(losses),
        scratch_trades=scratch,
        win_rate_pct=win_rate,
        gross_profit=gross_profit,
        gross_loss=gross_loss,
        avg_win=avg_win,
        avg_loss=avg_loss,
        profit_factor=profit_factor,
        total_realized_pnl=total_realized,
        total_charges=total_charges,
    )


def compute_equity_stats(
    initial_cash: Decimal, curve: Sequence[EquityPoint]
) -> EquityStats:
    """Compute total return and peak-to-trough drawdown from the equity curve."""
    if not curve:
        raise ValueError("Equity curve must not be empty")
    peak = initial_cash
    max_drawdown = _ZERO
    max_drawdown_pct = _ZERO
    for point in curve:
        peak = max(peak, point.equity)
        drawdown = _money(peak - point.equity)
        max_drawdown = max(max_drawdown, drawdown)
        drawdown_pct = _pct(drawdown * _HUNDRED / peak) if peak > 0 else _ZERO
        max_drawdown_pct = max(max_drawdown_pct, drawdown_pct)
    final_equity = curve[-1].equity
    total_return_pct = _pct(
        (final_equity - initial_cash) * _HUNDRED / initial_cash
    )
    return EquityStats(
        initial_cash=initial_cash,
        final_equity=final_equity,
        total_return_pct=total_return_pct,
        peak_equity=_money(peak),
        max_drawdown=max_drawdown,
        max_drawdown_pct=max_drawdown_pct,
    )


def summarize(result: BacktestResult) -> BacktestSummary:
    """Combine separate trade and equity statistics for a backtest result."""
    return BacktestSummary(
        trade_stats=compute_trade_stats(result.trades),
        equity_stats=compute_equity_stats(result.initial_cash, result.equity_curve),
        total_charges=result.total_charges,
    )


__all__ = [
    "BacktestSummary",
    "EquityStats",
    "TradeStats",
    "compute_equity_stats",
    "compute_trade_stats",
    "summarize",
]
