"""Watchlist CRUD repository."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Watchlist, WatchlistItem


async def list_watchlists(session: AsyncSession) -> list[Watchlist]:
    result = await session.execute(select(Watchlist).order_by(Watchlist.id))
    return list(result.scalars().all())


async def get_watchlist(
    session: AsyncSession, watchlist_id: int
) -> Watchlist | None:
    return await session.get(Watchlist, watchlist_id)


async def list_items(
    session: AsyncSession, watchlist_id: int
) -> list[WatchlistItem]:
    result = await session.execute(
        select(WatchlistItem)
        .where(WatchlistItem.watchlist_id == watchlist_id)
        .order_by(WatchlistItem.id)
    )
    return list(result.scalars().all())


async def list_items_for_watchlists(
    session: AsyncSession, watchlist_ids: list[int]
) -> dict[int, list[WatchlistItem]]:
    grouped: dict[int, list[WatchlistItem]] = {wid: [] for wid in watchlist_ids}
    if not watchlist_ids:
        return grouped
    result = await session.execute(
        select(WatchlistItem)
        .where(WatchlistItem.watchlist_id.in_(watchlist_ids))
        .order_by(WatchlistItem.id)
    )
    for item in result.scalars().all():
        grouped.setdefault(item.watchlist_id, []).append(item)
    return grouped


async def create_watchlist(session: AsyncSession, name: str) -> Watchlist:
    watchlist = Watchlist(name=name)
    session.add(watchlist)
    await session.commit()
    await session.refresh(watchlist)
    return watchlist


async def rename_watchlist(
    session: AsyncSession, watchlist: Watchlist, name: str
) -> Watchlist:
    watchlist.name = name
    await session.commit()
    await session.refresh(watchlist)
    return watchlist


async def delete_watchlist(
    session: AsyncSession, watchlist: Watchlist
) -> None:
    await session.delete(watchlist)
    await session.commit()


async def get_item(
    session: AsyncSession, watchlist_id: int, instrument_id: str
) -> WatchlistItem | None:
    result = await session.execute(
        select(WatchlistItem).where(
            WatchlistItem.watchlist_id == watchlist_id,
            WatchlistItem.instrument_id == instrument_id,
        )
    )
    return result.scalars().first()


async def add_item(
    session: AsyncSession, watchlist_id: int, instrument_id: str
) -> WatchlistItem:
    item = WatchlistItem(
        watchlist_id=watchlist_id, instrument_id=instrument_id
    )
    session.add(item)
    await session.commit()
    await session.refresh(item)
    return item


async def remove_item(
    session: AsyncSession, watchlist_id: int, instrument_id: str
) -> bool:
    item = await get_item(session, watchlist_id, instrument_id)
    if item is None:
        return False
    await session.delete(item)
    await session.commit()
    return True
