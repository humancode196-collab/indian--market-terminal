"""Isolated read-only backtest package (optional M9; never imported by core)."""

from backtest.accounting import (
    AccountingError,
    AccountState,
    ClosedTrade,
    InsufficientFundsError,
    LedgerEntry,
    Position,
    PositionError,
    recompute_account,
    verify_accounting,
)
from backtest.costs import (
    CostBreakdown,
    CostSchedule,
    CostValidationError,
    compute_costs,
)
from backtest.data import (
    Bar,
    load_bars_csv,
    load_bars_json,
    load_eod_bars,
    load_intraday_bars,
    prepare_bars,
)
from backtest.engine import (
    BacktestConfig,
    BacktestResult,
    EquityPoint,
    Signal,
    Strategy,
    UnfilledOrder,
    run_backtest,
)
from backtest.metrics import (
    BacktestSummary,
    EquityStats,
    TradeStats,
    compute_equity_stats,
    compute_trade_stats,
    summarize,
)

__all__ = [
    "AccountState",
    "AccountingError",
    "BacktestConfig",
    "BacktestResult",
    "BacktestSummary",
    "Bar",
    "ClosedTrade",
    "CostBreakdown",
    "CostSchedule",
    "CostValidationError",
    "EquityPoint",
    "EquityStats",
    "InsufficientFundsError",
    "LedgerEntry",
    "Position",
    "PositionError",
    "Signal",
    "Strategy",
    "TradeStats",
    "UnfilledOrder",
    "compute_costs",
    "compute_equity_stats",
    "compute_trade_stats",
    "load_bars_csv",
    "load_bars_json",
    "load_eod_bars",
    "load_intraday_bars",
    "prepare_bars",
    "recompute_account",
    "run_backtest",
    "summarize",
    "verify_accounting",
]
