"""ML forecast isolated module — Kronos/PyTorch worker triggered via Redis job queue.

Never imported by ingestor/processor/api. Runs in its own venv/container with
backend/requirements-ml.txt. Never writes candles_1m/eod_prices.
"""
