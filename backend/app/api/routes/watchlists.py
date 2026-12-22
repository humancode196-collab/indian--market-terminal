"""Watchlist CRUD routes (/api/v1/watchlists)."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Response, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.contracts.watchlist import Watchlist as WatchlistContract
from app.contracts.watchlist import WatchlistItem as WatchlistItemContract
from app.db.engine import get_session
from app.db.models import Watchlist, WatchlistItem
from app.db.repositories import watchlists as repo
from app.db.repositories.instruments import get_instrument

router = APIRouter(prefix="/watchlists", tags=["watchlists"])

INSTRUMENT_PATTERN = r"^(NSE|BSE):[A-Z0-9&-]+$"


class WatchlistBody(BaseModel):
    name: str = Field(min_length=1, max_length=100)

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("name must not be blank")
        return stripped


def _item_out(item: WatchlistItem) -> WatchlistItemContract:
    return WatchlistItemContract(
        id=item.id,
        watchlist_id=item.watchlist_id,
        instrument_id=item.instrument_id,
        created_at=item.created_at,
    )


def _watchlist_out(
    watchlist: Watchlist, items: list[WatchlistItem]
) -> WatchlistContract:
    return WatchlistContract(
        id=watchlist.id,
        name=watchlist.name,
        items=[_item_out(item) for item in items],
        created_at=watchlist.created_at,
    )


async def _load_watchlist(
    session: AsyncSession, watchlist_id: int
) -> Watchlist:
    watchlist = await repo.get_watchlist(session, watchlist_id)
    if watchlist is None:
        raise HTTPException(status_code=404, detail="watchlist_not_found")
    return watchlist


@router.get("", response_model=list[WatchlistContract])
async def list_watchlists(
    session: Annotated[AsyncSession, Depends(get_session)],
) -> list[WatchlistContract]:
    watchlists = await repo.list_watchlists(session)
    grouped = await repo.list_items_for_watchlists(
        session, [watchlist.id for watchlist in watchlists]
    )
    return [
        _watchlist_out(watchlist, grouped.get(watchlist.id, []))
        for watchlist in watchlists
    ]


@router.post(
    "",
    response_model=WatchlistContract,
    status_code=status.HTTP_201_CREATED,
)
async def create_watchlist(
    body: WatchlistBody,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> WatchlistContract:
    created = await repo.create_watchlist(session, body.name)
    return _watchlist_out(created, [])


@router.get("/{watchlist_id}", response_model=WatchlistContract)
async def read_watchlist(
    watchlist_id: Annotated[int, Path(ge=1)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> WatchlistContract:
    watchlist = await _load_watchlist(session, watchlist_id)
    items = await repo.list_items(session, watchlist_id)
    return _watchlist_out(watchlist, items)


@router.patch("/{watchlist_id}", response_model=WatchlistContract)
async def update_watchlist(
    watchlist_id: Annotated[int, Path(ge=1)],
    body: WatchlistBody,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> WatchlistContract:
    watchlist = await _load_watchlist(session, watchlist_id)
    renamed = await repo.rename_watchlist(session, watchlist, body.name)
    items = await repo.list_items(session, watchlist_id)
    return _watchlist_out(renamed, items)


@router.delete("/{watchlist_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_watchlist(
    watchlist_id: Annotated[int, Path(ge=1)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Response:
    watchlist = await _load_watchlist(session, watchlist_id)
    await repo.delete_watchlist(session, watchlist)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{watchlist_id}/items/{instrument_id}",
    response_model=WatchlistItemContract,
    status_code=status.HTTP_201_CREATED,
)
async def add_watchlist_item(
    watchlist_id: Annotated[int, Path(ge=1)],
    instrument_id: Annotated[str, Path(pattern=INSTRUMENT_PATTERN)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> WatchlistItemContract:
    await _load_watchlist(session, watchlist_id)
    instrument = await get_instrument(session, instrument_id)
    if instrument is None or not instrument.active:
        raise HTTPException(status_code=404, detail="instrument_not_found")
    existing = await repo.get_item(session, watchlist_id, instrument_id)
    if existing is not None:
        return _item_out(existing)
    item = await repo.add_item(session, watchlist_id, instrument_id)
    return _item_out(item)


@router.delete(
    "/{watchlist_id}/items/{instrument_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def remove_watchlist_item(
    watchlist_id: Annotated[int, Path(ge=1)],
    instrument_id: Annotated[str, Path(pattern=INSTRUMENT_PATTERN)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Response:
    await _load_watchlist(session, watchlist_id)
    removed = await repo.remove_item(session, watchlist_id, instrument_id)
    if not removed:
        raise HTTPException(status_code=404, detail="item_not_found")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
