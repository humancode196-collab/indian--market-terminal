"""Market data payload contracts: Tick, Quote, Candle, CorporateAction."""

from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

from app.core.calendar import AwareDatetime


class Tick(BaseModel):
    instrument_id: str = Field(..., pattern=r"^(NSE|BSE):[A-Z0-9&-]+$")
    ltp: Decimal
    prev_close: Decimal | None = None
    cum_volume: int | None = None
    exchange_ts: AwareDatetime
    received_ts: AwareDatetime


class Quote(Tick):
    seq: int
    change: Decimal | None = None
    change_pct: Decimal | None = None
    day_open: Decimal | None = None
    day_high: Decimal | None = None
    day_low: Decimal | None = None


class Candle(BaseModel):
    instrument_id: str = Field(..., pattern=r"^(NSE|BSE):[A-Z0-9&-]+$")
    time: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int = 0


class CorporateAction(BaseModel):
    instrument_id: str = Field(..., pattern=r"^(NSE|BSE):[A-Z0-9&-]+$")
    ex_date: datetime
    action_type: Literal["split", "bonus", "dividend"]
    ratio: Decimal | None = None
