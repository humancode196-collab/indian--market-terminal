"""REST API integration tests: instruments, history, watchlists, NSE:M&M encoding."""

import asyncio
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

import httpx
from sqlalchemy import delete, select

from app.api.main import create_app
from app.db.engine import AsyncSessionLocal, engine
from app.db.models import Candle1m, Instrument, Watchlist
from app.db.repositories.instruments import get_instrument

MM = "NSE:M&M"
CANDLE_START = datetime(2026, 12, 22, 4, 30, tzinfo=timezone.utc)


async def _seed() -> list[str]:
    created: list[str] = []
    async with AsyncSessionLocal() as session:
        for iid, symbol, name in [
            (MM, "M&M", "Mahindra & Mahindra Ltd"),
            ("NSE:APITST", "APITST", "API Test Ltd"),
        ]:
            if await get_instrument(session, iid) is None:
                session.add(
                    Instrument(
                        instrument_id=iid,
                        exchange="NSE",
                        symbol=symbol,
                        name=name,
                        active=True,
                    )
                )
                created.append(iid)
        await session.commit()
        for offset in range(2):
            session.add(
                Candle1m(
                    instrument_id=MM,
                    time=CANDLE_START.replace(minute=30 + offset),
                    open=Decimal("100.0000"),
                    high=Decimal("102.0000"),
                    low=Decimal("99.0000"),
                    close=Decimal("101.5000"),
                    volume=1000 + offset,
                )
            )
        await session.commit()
    return created


async def _cleanup(created: list[str]) -> None:
    async with AsyncSessionLocal() as session:
        watchlist_ids = list(
            (
                await session.execute(
                    select(Watchlist.id).where(
                        Watchlist.name.like("API Test%")
                    )
                )
            ).scalars()
        )
        if watchlist_ids:
            await session.execute(
                delete(Watchlist).where(Watchlist.id.in_(watchlist_ids))
            )
        await session.execute(
            delete(Candle1m).where(
                Candle1m.instrument_id == MM,
                Candle1m.time >= CANDLE_START,
                Candle1m.time < CANDLE_START.replace(minute=35),
            )
        )
        for iid in created:
            instrument = await get_instrument(session, iid)
            if instrument is not None:
                await session.delete(instrument)
        await session.commit()


async def _scenario() -> None:
    created = await _seed()
    try:
        app = create_app()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            response = await client.get("/api/v1/health/live")
            assert response.status_code == 200

            response = await client.get(
                "/api/v1/instruments", params={"q": "M&M"}
            )
            assert response.status_code == 200
            items: list[dict[str, Any]] = response.json()["items"]
            ids = [item["instrument_id"] for item in items]
            assert MM in ids

            response = await client.get(
                "/api/v1/history/NSE:M%26M",
                params={
                    "interval": "1m",
                    "from": "2026-12-22T04:30:00Z",
                    "to": "2026-12-22T04:32:00Z",
                    "limit": 10,
                },
            )
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["instrument_id"] == MM
            assert body["interval"] == "1m"
            assert len(body["candles"]) == 2
            assert body["candles"][0]["instrument_id"] == MM

            # Colon encoded as %3A also resolves to NSE:M&M.
            response = await client.get(
                "/api/v1/history/NSE%3AM%26M", params={"interval": "1m"}
            )
            assert response.status_code == 200
            assert response.json()["instrument_id"] == MM

            assert (
                await client.get(
                    "/api/v1/history/NSE:M%26M", params={"interval": "2m"}
                )
            ).status_code == 422
            assert (
                await client.get(
                    "/api/v1/history/NSE:M%26M", params={"limit": 5001}
                )
            ).status_code == 422
            assert (
                await client.get("/api/v1/history/NSE:bad!")
            ).status_code == 422
            assert (
                await client.get(
                    "/api/v1/history/NSE:M%26M",
                    params={
                        "from": "2026-12-22T05:00:00Z",
                        "to": "2026-12-22T04:00:00Z",
                    },
                )
            ).status_code == 422

            response = await client.post(
                "/api/v1/watchlists", json={"name": "API Test List"}
            )
            assert response.status_code == 201
            watchlist_id = response.json()["id"]

            response = await client.post(
                f"/api/v1/watchlists/{watchlist_id}/items/NSE%3AM%26M"
            )
            assert response.status_code == 201
            item_id = response.json()["id"]
            assert response.json()["instrument_id"] == MM

            # Duplicate add is idempotent (same item, single row).
            response = await client.post(
                f"/api/v1/watchlists/{watchlist_id}/items/NSE:M%26M"
            )
            assert response.status_code == 201
            assert response.json()["id"] == item_id

            response = await client.get(f"/api/v1/watchlists/{watchlist_id}")
            assert response.status_code == 200
            assert len(response.json()["items"]) == 1

            response = await client.patch(
                f"/api/v1/watchlists/{watchlist_id}",
                json={"name": "API Test Renamed"},
            )
            assert response.status_code == 200
            assert response.json()["name"] == "API Test Renamed"

            response = await client.get("/api/v1/watchlists")
            assert response.status_code == 200
            assert any(
                item["id"] == watchlist_id for item in response.json()
            )

            response = await client.delete(
                f"/api/v1/watchlists/{watchlist_id}/items/NSE%3AM%26M"
            )
            assert response.status_code == 204
            response = await client.delete(
                f"/api/v1/watchlists/{watchlist_id}"
            )
            assert response.status_code == 204
            assert (
                await client.get(f"/api/v1/watchlists/{watchlist_id}")
            ).status_code == 404

            response = await client.post(
                "/api/v1/watchlists", json={"name": "API Test Unknown"}
            )
            other_id = response.json()["id"]
            assert (
                await client.post(
                    f"/api/v1/watchlists/{other_id}/items/NSE%3ANOPE"
                )
            ).status_code == 404
            assert (
                await client.post(
                    f"/api/v1/watchlists/{other_id}/items/NSE%3Abad!"
                )
            ).status_code == 422
            await client.delete(f"/api/v1/watchlists/{other_id}")

            assert (
                await client.post(
                    "/api/v1/watchlists", json={"name": "   "}
                )
            ).status_code == 422
    finally:
        await _cleanup(created)


async def _run() -> None:
    try:
        await _scenario()
    finally:
        await engine.dispose()


def test_rest_api_and_mm_url_encoding():
    asyncio.run(_run())
