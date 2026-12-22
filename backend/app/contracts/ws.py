"""WebSocket client/server envelopes (v=1)."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.contracts.market import Quote


class WSEnvelope(BaseModel):
    v: Literal[1] = 1
    type: Literal["subscribe", "subscribed", "snapshot", "quote", "heartbeat", "error"]
    instrument_id: str | None = None
    payload: Quote | None = None
    ts: datetime = Field(default_factory=datetime.utcnow)
