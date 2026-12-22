from typing import Any

import redis.asyncio as aioredis
from fastapi import APIRouter
from sqlalchemy import text

from app.core.settings import settings
from app.db.engine import engine

router = APIRouter(prefix="/health")


@router.get("/live")
async def live() -> dict[str, Any]:
    return {"status": "ok"}


@router.get("/ready")
async def ready() -> dict[str, Any]:
    checks: dict[str, str] = {}

    try:
        async with engine.begin() as conn:
            await conn.execute(text("SELECT 1"))
        checks["db"] = "ok"
    except Exception as exc:
        checks["db"] = f"error: {exc}"

    try:
        r = aioredis.from_url(settings.REDIS_URL, decode_responses=True)
        await r.ping()
        await r.close()
        checks["redis"] = "ok"
    except Exception as exc:
        checks["redis"] = f"error: {exc}"

    all_ok = all(v == "ok" for v in checks.values())
    return {
        "status": "ready" if all_ok else "not ready",
        "checks": checks,
    }
