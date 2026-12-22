"""WebSocket endpoint: /ws/market-data."""

import logging
import re

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import ValidationError

from app.api.ws_hub import WSClient, WSHub, is_allowed_origin
from app.contracts.ws import WSEnvelope
from app.db.engine import AsyncSessionLocal
from app.db.repositories.instruments import get_instrument

logger = logging.getLogger("api.ws")
router = APIRouter(prefix="/ws", tags=["ws"])

INSTRUMENT_RE = re.compile(r"^(NSE|BSE):[A-Z0-9&-]+$")


async def _handle_message(hub: WSHub, client: WSClient, raw: str) -> None:
    try:
        envelope = WSEnvelope.model_validate_json(raw)
    except ValidationError:
        hub.send_error(client)
        return
    instrument_id = envelope.instrument_id
    if envelope.type != "subscribe" or not instrument_id:
        hub.send_error(client, instrument_id)
        return
    if INSTRUMENT_RE.fullmatch(instrument_id) is None:
        hub.send_error(client, instrument_id)
        return
    async with AsyncSessionLocal() as session:
        instrument = await get_instrument(session, instrument_id)
    if instrument is None or not instrument.active:
        hub.send_error(client, instrument_id)
        return
    ok = await hub.subscribe(client, instrument_id)
    if not ok:
        hub.send_error(client, instrument_id)


@router.websocket("/market-data")
async def market_data(websocket: WebSocket) -> None:
    if not is_allowed_origin(websocket.headers.get("origin")):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    hub: WSHub = websocket.app.state.ws_hub
    client = await hub.register(websocket)
    try:
        while True:
            raw = await websocket.receive_text()
            await _handle_message(hub, client, raw)
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.warning("WS connection error: %s", type(exc).__name__)
    finally:
        await hub.unregister(client)
