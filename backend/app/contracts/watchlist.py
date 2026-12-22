"""Watchlist payload contracts — Watchlist, WatchlistItem."""

from datetime import datetime

from pydantic import BaseModel, Field


class WatchlistItem(BaseModel):
    id: int | None = None
    watchlist_id: int | None = None
    instrument_id: str = Field(..., pattern=r"^(NSE|BSE):[A-Z0-9&-]+$")
    created_at: datetime | None = None


class Watchlist(BaseModel):
    id: int | None = None
    name: str = Field(..., min_length=1, max_length=100)
    items: list[WatchlistItem] = Field(default_factory=list)
    created_at: datetime | None = None
