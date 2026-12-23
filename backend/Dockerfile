# Backend core image — used to verify hash-locked wheels install on Linux.
# TA-Lib is NOT added until a prebuilt wheel install is proven inside this image.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY requirements.txt ./
# Runtime-only section; --no-deps matches the repo's direct-pin hash-lock style.
RUN sed '/^# Dev\/test/,$d' requirements.txt > /tmp/requirements-runtime.txt \
    && python -m pip install --no-deps --require-hashes -r /tmp/requirements-runtime.txt

COPY app ./app
COPY migrations ./migrations
COPY alembic.ini ./
COPY scripts ./scripts

RUN useradd --create-home --uid 10001 appuser \
    && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000
CMD ["python", "-m", "uvicorn", "app.api.main:app", "--host", "127.0.0.1", "--port", "8000"]
