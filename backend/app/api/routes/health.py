import logging
from typing import Any

import redis.asyncio as aioredis
from fastapi import APIRouter
from sqlalchemy import text

from app.core.settings import settings
from app.db.engine import engine

logger = logging.getLogger("api.health")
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
        checks["db"] = "error"
        logger.warning("Readiness check failed for db: %s", type(exc).__name__)

    try:
        r = aioredis.from_url(settings.resolved_redis_url, decode_responses=True)
        await r.ping()
        await r.close()
        checks["redis"] = "ok"
    except Exception as exc:
        checks["redis"] = "error"
        logger.warning("Readiness check failed for redis: %s", type(exc).__name__)

    all_ok = all(v == "ok" for v in checks.values())
    return {
        "status": "ready" if all_ok else "not ready",
        "checks": checks,
    }
