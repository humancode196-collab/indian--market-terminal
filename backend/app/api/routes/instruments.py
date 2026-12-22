"""Instruments search route: GET /api/v1/instruments?q=."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.engine import get_session
from app.db.repositories.instruments import search_instruments

router = APIRouter(prefix="/instruments", tags=["instruments"])


class InstrumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    instrument_id: str
    exchange: str
    symbol: str
    name: str | None = None
    isin: str | None = None
    sector: str | None = None
    active: bool


@router.get("")
async def list_instruments(
    session: Annotated[AsyncSession, Depends(get_session)],
    q: Annotated[str, Query(max_length=100)] = "",
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> dict[str, Any]:
    rows = await search_instruments(session, q.strip(), limit)
    items = [InstrumentOut.model_validate(row).model_dump() for row in rows]
    return {"items": items, "count": len(items)}
