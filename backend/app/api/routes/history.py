"""History route: GET /api/v1/history/{instrument_id}."""

from datetime import datetime, timezone
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.engine import get_session
from app.db.repositories.candles import HistoryQueryParams, get_candles_history

router = APIRouter(prefix="/history", tags=["history"])

INSTRUMENT_PATTERN = r"^(NSE|BSE):[A-Z0-9&-]+$"
Interval = Literal["1m", "5m", "15m", "1d"]


def _aware(ts: datetime | None) -> datetime | None:
    if ts is None:
        return None
    if ts.tzinfo is None:
        return ts.replace(tzinfo=timezone.utc)
    return ts


@router.get("/{instrument_id}")
async def get_history(  # noqa: PLR0913
    instrument_id: Annotated[str, Path(pattern=INSTRUMENT_PATTERN)],
    session: Annotated[AsyncSession, Depends(get_session)],
    interval: Annotated[Interval, Query()] = "1m",
    from_ts: Annotated[datetime | None, Query(alias="from")] = None,
    to_ts: Annotated[datetime | None, Query(alias="to")] = None,
    limit: Annotated[int, Query(ge=1, le=5000)] = 500,
) -> dict[str, Any]:
    from_aware = _aware(from_ts)
    to_aware = _aware(to_ts)
    if (
        from_aware is not None
        and to_aware is not None
        and from_aware > to_aware
    ):
        raise HTTPException(status_code=422, detail="invalid_range")
    rows = await get_candles_history(
        session,
        HistoryQueryParams(
            instrument_id=instrument_id,
            interval=interval,
            from_ts=from_aware,
            to_ts=to_aware,
            limit=limit,
        ),
    )
    return {
        "instrument_id": instrument_id,
        "interval": interval,
        "candles": rows,
    }
