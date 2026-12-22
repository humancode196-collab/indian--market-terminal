# Backend Rules
- Use `Decimal` + `NUMERIC(18,4)` for all prices/ratios; never raw `float`.
- Schema changes via Alembic only; run continuous aggregates in `autocommit_block()`.
- `processor` updates snapshots + publishes atomically via `lua_snapshot.lua`; `XACK` only after Postgres `COMMIT`; flush on `SIGTERM`/`SIGINT`.
- `api` is read-only for market data; broker tokens never leave `app/providers/`.
- Angel One: bridge `SmartWebSocketV2` sync callbacks via `loop.call_soon_threadsafe`, paise ÷ 100 (`Decimal`), ms -> UTC, local `OpenAPIScripMaster.json` cache, `1–2 req/s` historical throttle.
