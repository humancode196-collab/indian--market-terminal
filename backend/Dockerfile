# Backend container for the live market data pipeline.
# Build (from project root):
#   docker build -t markets-backend -f backend/Dockerfile .
# Run:
#   docker run --rm --env-file .env markets-backend ingestor
#   docker run --rm --env-file .env markets-backend processor
#   docker run --rm --env-file .env markets-backend api

FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# System deps
RUN apt-get update && apt-get install -y --no-install-recommends \
        gcc \
        libpq-dev \
        curl \
    && rm -rf /var/lib/apt/lists/*

# Core Python deps (EOD/research deps stay out of core image)
COPY backend/pyproject.toml backend/requirements.txt ./
RUN pip install --upgrade pip && \
    pip install -r requirements.txt && \
    pip install uvicorn fastapi httpx redis[hiredis] sqlalchemy[asyncio] psycopg[binary,pool] aiosqlite alembic

# Application code
COPY backend/app ./app
COPY backend/migrations ./migrations
COPY backend/alembic.ini ./alembic.ini
COPY backend/scripts/live ./scripts/live

# Default entrypoint; overridden per service in docker-compose
ENTRYPOINT ["python", "-m"]
CMD ["scripts.live.ingestor"]
