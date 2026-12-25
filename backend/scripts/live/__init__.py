"""Live market data pipeline entry points.

Instruments loader, ingestor, processor, and API server for off-hours
and live market data via Upstox. Never imports eod_sync; never writes
md:ticks/snap:*/candles_1m from eod_sync.
"""
