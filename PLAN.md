# Project Plan — Indian Markets Terminal

Product spec: `PROJECT_BLUEPRINT.md`. Runtime boundaries and policy:
`ARCHITECTURE.md`. This file tracks how the MVP and optional extensions are
sequenced without breaking the locked three-process architecture.

## Locked Decisions

| Topic | Decision |
|---|---|
| Runtime topology | `ingestor -> Redis Streams -> processor + Lua -> Redis Hash/PubSub + TimescaleDB -> read-only api (150 ms coalescer) -> React/Dockview/LWC v5` — unchanged. |
| Mode isolation | `DATA_MODE=mock|live` uses separate storage; synthetic data never enters live storage; live mode fails closed on mock storage. |
| Calendar | `exchange-calendars` `XBOM` proxy through `2026-12-31`; local `data/nse_holidays_<year>.json` mandatory for 2027+; fail closed for uncovered years; local `sessions_nse.json` stays authoritative for CAS/pre-open/post-close/Muhurat. |
| Live provider (M8) | **Upstox primary** (no static IP, zero cost, quotes/WS/history V3) with **Angel One as secondary/optional** adapter behind the same `MarketDataProvider` interface. Deferred: FYERS Standard (100-symbol cap), Kite Connect, DhanHQ Data, TrueData. |
| EOD batch data | Off-hours `backend/scripts/eod_sync/` only; never on tick path or imported by `ingestor`/`processor`/`api`. Primary `nse` (`BennyThadikaran/NseIndiaApi`); optional `jugaad-data` / `BennyThadikaran/BseIndiaApi`; no `marketcalls/openchart` in production. |
| Optional M9 modules | `backend/backtest/`, `backend/ml_forecast/`, intraday scanners run in separate venv/containers with separate requirements files; never write canonical market tables. |
| Dependencies | Exact pins; hash-locked `requirements.txt` for core only; separate `requirements-eod.txt`, `requirements-research.txt`, `requirements-ml.txt`; TA-Lib only after Docker wheel check; no `^`/`~`. |

## Milestones

### M5 — Frontend Foundation (current; no new tools)
Allowed files unchanged: `frontend/` root configs, `src/lib/*`, `src/data/*`,
`src/shell/*`, `src/modules/{wei,watchlist}/*`, plus generated contracts.
Gate: parser/reconnect/TS 6.0 checks; 200 symbols x 5 ticks/s, `< 500 ms`
median tick-to-screen, flat memory over 1 hour. Finish soak, cleanup synthetic
rows, security/reviewer checks, commit. **No calendar/provider/EOD changes
land in M5.**

### Plan/Docs Commit (after M5)
- Create `ARCHITECTURE.md`, `PLAN.md`, `PROJECT_BLUEPRINT.md` (repo-root copy
  so repo instructions resolve), and `data/nse_holidays_2027.json` template.
- Update `AGENTS.md`, `backend/AGENTS.md`, `opencode.jsonc`, `.env.example`
  with doc references, calendar/provider/EOD rules, and non-secret setting
  placeholders.
- No package installs and no implementation code in this commit.

### M6 — GP Chart Foundation + Calendar + EOD Scaffold
- `frontend/src/modules/gp/*`: Lightweight Charts v5 chart, history fetch with
  stale-response guard (request sequence/abort), live bar merge, Canvas
  primitive drawing zones (reference rectangle-drawing-tool pattern; no HTML
  overlays), Playwright `<canvas>` smoke check with zero console errors.
- Calendar: add `exchange-calendars` to core requirements (regenerate hashes
  under Python 3.12); integrate `XBOM` through `2026-12-31`; load local
  `data/nse_holidays_<year>.json`; explicit `CalendarCoverageError` for
  uncovered years / `None` lookups; tests for 2026-12-31 boundary, 2027
  holiday, 2027 Muhurat, and 2028 fail-closed.
- History: corporate-action-adjusted bars using `corporate_actions`; prefer
  adjusted `eod_prices` for closed days, otherwise `candles_1d`/intraday bars;
  never mix adjusted/unadjusted. Contract change only via Pydantic +
  `scripts/gen_contracts.sh`.
- EOD scaffold: `backend/scripts/eod_sync/` CLI, separate
  `backend/requirements-eod.txt`, SHA-256 run/checksum ledger, idempotent
  `eod_prices` + `corporate_actions` jobs; Alembic migration for
  `corporate_actions` unique key and any sync metadata tables.
- Gate: adjusted history consistency, stale REST ignored, Playwright canvas
  smoke, existing M1–M5 checks remain green.

### M7 — DES/EQS Real Data via Off-Hours EOD Sync
- Extend `eod_sync` with `nse` primary jobs for fundamentals (quarterly
  results, shareholding, announcements) and point-in-time index constituent
  snapshots; optional `jugaad-data` / `BseIndiaApi` companions; replace
  synthetic DES fixtures only when sync data exists, keep fixture fallback with
  `SAMPLE DATA` badge otherwise.
- Alembic migrations for statement periods/delivery fields/shareholding/
  announcements/index constituents/sync ledger (as needed by the repositories).
- `DES` company profile + 8Q table, `EQS` virtualized screener with live
  `change_min`/`change_max` filters; missing values render `—`.
- Gate: `pe_ttm` split-adjusted, consolidated/standalone separation, missing
  values `—`, live screener filters; no synthetic live data.

### M8 — Live Providers (Upstox Primary, Angel One Optional)
- Extend `MarketDataProvider` with `provider_instruments()` mapping broker
  tokens <-> canonical `EXCHANGE:SYMBOL`; optional historical provider method.
- Implement `backend/app/providers/upstox/` (OAuth daily expiry `03:30 IST`,
  rate limits `50/s`, `500/min`, `2,000/30 min`, candle chunks per API limits,
  WS + history V3) and `backend/app/providers/angel_one/` behind the same
  interface (paise `Decimal`, UTC timestamps, daily scrip-master cache, thread
  bridge, `<= 30 days/req`, ~`3 req/s`) — only if time/scope allows after Upstox
  passes contract tests; existing Angel settings are retained.
- Alembic migration: `provider_instruments` primary key `(source,
  instrument_id)`.
- Settings: `MARKET_DATA_PROVIDER`, mode-scoped DB/Redis settings and startup
  guard; `.env.example` placeholders for Upstox (credentials stay in `.env`).
- Add backend Docker image for wheel verification; optional `ta-lib-python`
  (`talib.stream`) only if Docker prebuilt wheel install is proven and needed.
- Gate: recorded/replay provider contract tests, mock edges deterministic,
  live mode refuses mock storage, no broker tokens outside `app/providers/`.

### M9 — Optional Isolated Extensions
Separate venv/containers and requirements files; all stay out of the three
core processes.
- `backend/backtest/`: read-only closed candles/adjusted history; pure-Python
  simulator with Indian 6-component fill ledger, `T` close -> `T+1` open fills,
  independent accounting recomputation tests; evaluate `vectorbt`
  (Apache-2.0 + Commons Clause, force next-bar fills) for sweeps; `quantstats`
  0.0.86 for return tear sheets; `montecarlo` drawdown-order checks; trade
  stats computed separately.
- `backend/ml_forecast/`: PyTorch Kronos worker triggered via Redis job queue
  with Redis cache (`NeoQuasar/Kronos-Tokenizer-base` + `Kronos-base`;
  `Kronos-small` CPU fallback); preserve Monte Carlo paths (median/mean,
  P10–P90, up/down counts) with IST calendar `y_timestamp`s; separate forecasts
  table and out-of-sample scoring; GP dashed forecast series strictly after
  last real candle with `EXPERIMENTAL FORECAST` badge; never writes
  `candles_1m`/`eod_prices`.
- Intraday scanners (pure Python/SQL on closed `candles_5m` and `snap:*`):
  Strength Board, closed-candle Order Block + FVG/displacement + invalidation,
  sector-flow/breadth strip.
- Gate: no look-ahead (closed bars only), independent accounting tests, Monte
  Carlo robustness checks, no core-process imports of heavy libraries.

## Dependency Strategy

| File | Contents | Milestone | Install target |
|---|---|---|---|
| `backend/requirements.txt` | Existing hash-locked core deps + `exchange-calendars` (exact pin + regenerated sha256) | M6 | ingestor/processor/api/dev |
| `backend/requirements-eod.txt` | `nse` primary; optional `jugaad-data`, BSE adapter deps | M6–M7 | off-hours `eod_sync` only |
| `backend/requirements-research.txt` | optional `ta-lib-python` after Docker wheel proof, backtest/scanner deps (`vectorbt` if chosen, `quantstats==0.0.86`, `montecarlo`) | M9 | separate backtest/scanner venv/container |
| `backend/requirements-ml.txt` | PyTorch + Kronos worker deps | M9 | separate ML container |
| `backend/pyproject.toml` | Exact dev pins (existing); optional groups only if needed for tooling | M6/M9 | dev |
| `frontend/package.json` / `package-lock.json` | Existing exact pins; no change planned now (LWC stays `5.3.0`) | M6 only if plugin dev dep approved | frontend build |

No packages are installed and no implementation files are changed until the
relevant milestone is approved.

## Open Approvals / Checks

- OSV dependency scan still requires explicit user approval.
- Ta-Lib Docker wheel compatibility must be proven before adding it.
- `data/nse_holidays_2027.json` is an unverified template; populate from
  official NSE circulars before adding 2027 to `covered_years`.

## Explicitly Skipped

Backtrader, pyfolio-reloaded, nautilus_trader (unless live tick execution
enters scope), fragmented pandas-ta forks, bundling openalgo,
`marketcalls/openchart` in production, Next.js terminal clones.
