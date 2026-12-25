# Live Market Data Pipeline

Three-process architecture: **ingestor → Redis Streams → processor +
Lua → TimescaleDB/Redis → read-only API**.

## Prerequisites

- Docker Desktop running
- `.env` with live-mode credentials (never committed):

```
DATA_MODE=live
MARKET_DATA_PROVIDER=upstox
LIVE_DATABASE_URL=postgresql+asyncpg://postgres:postgres@127.0.0.1:5432/markets
LIVE_REDIS_URL=redis://:redispassword@127.0.0.1:6379/0
UPSTOX_ACCESS_TOKEN=your_upstox_access_token
```

## Process 1: Load instruments (one-time)

Map Upstox broker tokens to canonical `NSE:SYMBOL` instrument IDs:

```bash
python -m scripts.live.load_instruments --symbols RELIANCE,TCS,INFY --exchange NSE
```

Or from a JSON file:

```bash
python -m scripts.live.load_instruments --file instruments.json
```

## Process 2: Ingestor (tick producer)

Connects to Upstox REST LTP polling, publishes ticks to Redis stream
`md:ticks`:

```bash
python -m scripts.live.ingestor
```

## Process 3: Processor (candle builder + TimescaleDB)

Consumes `md:ticks`, builds 1m OHLCV candles, upserts to TimescaleDB,
and XACKs after Postgres COMMIT:

```bash
python -m scripts.live.processor
```

## Process 4: API (read-only)

Serves REST + WebSocket for live quotes and history:

```bash
python -m scripts.live.api --host 127.0.0.1 --port 8000
```

Endpoints:

- `GET /api/v1/instruments?q=RELIANCE` — instrument search
- `GET /api/v1/history/{instrument_id}?interval=1m&from=&to=&limit=5000` — history
- `WS /ws/market-data` — live quotes (subscribe via `{"type":"subscribe","instrument_id":"NSE:RELIANCE"}`)
- `GET /api/v1/health/ready` — readiness check

## Docker

All services (TimescaleDB, Redis, backend) via Docker Compose:

```bash
docker compose up -d
```

The backend container entrypoint selects the process via the
`LIVE_PROCESS` environment variable: `ingestor`, `processor`, or `api`.

## Guards

- Never imports `eod_sync`; never writes `md:ticks`/`snap:*`/`candles_1m` from EOD jobs
- `DATA_MODE=live` + explicit `LIVE_DATABASE_URL`/`LIVE_REDIS_URL` required
- Broker tokens stay inside `app/providers/upstox/` only
- `nse`/`jugaad-data` stay in `requirements-eod.txt`, not core requirements
