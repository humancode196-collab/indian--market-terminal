"""1m batch upsert, history query (eod_prices + caggs merge)."""

import logging
from datetime import datetime
from decimal import Decimal
from typing import Sequence

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Candle1m

logger = logging.getLogger("repo.candles")


async def upsert_candles_batch(
    instrument_id: str,
    candles: Sequence[
        tuple[datetime, Decimal, Decimal, Decimal, Decimal, int, list[str]]
    ],
) -> None:
    """Upsert multiple 1m candles for one instrument.

    candles: list of (time, open, high, low, close, volume, entry_ids)
    """
    if not candles:
        return

    from app.db.engine import AsyncSessionLocal
    async with AsyncSessionLocal() as session:
        for time, open_, high, low, close, volume, _entry_ids in candles:
            stmt = pg_insert(Candle1m).values(
                instrument_id=instrument_id,
                time=time,
                open=open_,
                high=high,
                low=low,
                close=close,
                volume=volume,
            )
            stmt = stmt.on_conflict_do_update(
                index_elements=["instrument_id", "time"],
                set_={
                    "open": stmt.excluded.open,
                    "high": stmt.excluded.high,
                    "low": stmt.excluded.low,
                    "close": stmt.excluded.close,
                    "volume": stmt.excluded.volume,
                },
            )
            await session.execute(stmt)
        await session.commit()
        logger.debug("Upserted %d candles for %s", len(candles), instrument_id)


class HistoryQueryParams:
    """Parameters for candle history query."""

    def __init__(
        self,
        instrument_id: str,
        interval: str,
        from_ts: datetime | None = None,
        to_ts: datetime | None = None,
        limit: int = 5000,
    ) -> None:
        self.instrument_id = instrument_id
        self.interval = interval
        self.from_ts = from_ts
        self.to_ts = to_ts
        self.limit = limit


async def get_candles_history(
    session: AsyncSession,
    params: HistoryQueryParams,
) -> list[dict[str, str]]:
    """Query candles from appropriate table/view based on interval.

    Intervals: 1m (candles_1m), 5m (candles_5m), 15m (candles_15m), 1d (candles_1d).
    """
    # Map interval to table
    table_map = {
        "1m": "candles_1m",
        "5m": "candles_5m",
        "15m": "candles_15m",
        "1d": "candles_1d",
    }
    table = table_map.get(params.interval)
    if not table:
        raise ValueError(f"Invalid interval: {params.interval}")

    # Table name is from controlled map, not user input
    query = f"""
        SELECT instrument_id, time, open, high, low, close, volume
        FROM {table}
        WHERE instrument_id = :inst_id
    """  # noqa: S608
    query_params: dict[str, str | datetime | int] = {
        "inst_id": params.instrument_id,
        "limit": params.limit,
    }

    if params.from_ts:
        query += " AND time >= :from_ts"
        query_params["from_ts"] = params.from_ts
    if params.to_ts:
        query += " AND time <= :to_ts"
        query_params["to_ts"] = params.to_ts

    query += " ORDER BY time ASC LIMIT :limit"

    result = await session.execute(text(query), query_params)
    rows = result.fetchall()

    return [
        {
            "instrument_id": r.instrument_id,
            "time": r.time.isoformat(),
            "open": str(r.open),
            "high": str(r.high),
            "low": str(r.low),
            "close": str(r.close),
            "volume": r.volume,
        }
        for r in rows
    ]
