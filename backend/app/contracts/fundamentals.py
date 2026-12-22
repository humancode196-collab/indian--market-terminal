"""Fundamentals payload contracts — StatementPeriod, Fundamentals, ScreenerRow."""

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

from app.core.calendar import AwareDatetime


class StatementPeriod(BaseModel):
    period_end: date
    period_type: Literal["quarter", "year"]
    basis: Literal["consolidated", "standalone"]
    audited: bool | None = None
    revenue: Decimal | None = None
    operating_profit: Decimal | None = None
    net_profit: Decimal | None = None
    diluted_eps: Decimal | None = None
    total_equity: Decimal | None = None
    total_debt: Decimal | None = None


class Fundamentals(BaseModel):
    instrument_id: str = Field(..., pattern=r"^(NSE|BSE):[A-Z0-9&-]+$")
    name: str
    isin: str
    sector: str | None = None
    description: str | None = None
    market_cap: Decimal | None = None
    pe_ttm: Decimal | None = None
    roe_ttm_pct: Decimal | None = None
    week52_high: Decimal | None = None
    week52_low: Decimal | None = None
    periods: list[StatementPeriod] = Field(default_factory=list)
    source: str
    as_of: AwareDatetime
    synthetic: bool = False


class ScreenerRow(BaseModel):
    instrument_id: str = Field(..., pattern=r"^(NSE|BSE):[A-Z0-9&-]+$")
    name: str
    sector: str | None = None
    market_cap: Decimal | None = None
    pe_ttm: Decimal | None = None
    roe_ttm_pct: Decimal | None = None
    week52_high: Decimal | None = None
    week52_low: Decimal | None = None
    ltp: Decimal | None = None
    change: Decimal | None = None
    change_pct: Decimal | None = None
