from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes import filings, health, history, instruments, watchlists, ws
from app.api.ws_hub import WSHub
from app.core.settings import settings


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    hub: WSHub | None = getattr(app.state, "ws_hub", None)
    if hub is None:
        hub = WSHub()
        app.state.ws_hub = hub
    await hub.start()
    try:
        yield
    finally:
        await hub.stop()


def create_app(hub: WSHub | None = None) -> FastAPI:
    application = FastAPI(
        title="Indian Markets Terminal API",
        version="0.1.0",
        lifespan=_lifespan,
    )
    if hub is not None:
        application.state.ws_hub = hub

    application.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://127.0.0.1:5173",
            "http://localhost:5173",
        ],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    api_v1 = APIRouter(prefix="/api/v1")
    api_v1.include_router(health.router)
    api_v1.include_router(instruments.router)
    api_v1.include_router(history.router)
    api_v1.include_router(watchlists.router)
    api_v1.include_router(filings.router)
    application.include_router(api_v1)

    # Legacy root health paths kept for existing scripts/checks.
    application.include_router(health.router)
    application.include_router(ws.router)
    return application


app = create_app()

__all__ = ["app", "create_app", "settings"]
