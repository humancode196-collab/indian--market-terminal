"""Application settings and DATA_MODE=mock|live storage isolation guard."""

from __future__ import annotations

from functools import lru_cache
from urllib.parse import urlparse

from pydantic_settings import BaseSettings, SettingsConfigDict


class ModeIsolationError(RuntimeError):
    """Raised when DATA_MODE / provider / storage settings are unsafe."""


class Settings(BaseSettings):
    DATA_MODE: str = "mock"
    MARKET_DATA_PROVIDER: str = ""

    DATABASE_URL: str = "postgresql+asyncpg://postgres:postgres@127.0.0.1:5432/markets"
    REDIS_URL: str = "redis://:redispassword@127.0.0.1:6379/0"

    # Mode-scoped storage (preferred). Mock and live must never share storage.
    MOCK_DATABASE_URL: str = ""
    MOCK_REDIS_URL: str = ""
    LIVE_DATABASE_URL: str = ""
    LIVE_REDIS_URL: str = ""

    # Upstox API v3 (Milestone 8 live adapter — tokens stay in .env/adapter)
    UPSTOX_CLIENT_ID: str = ""
    UPSTOX_CLIENT_SECRET: str = ""
    UPSTOX_REDIRECT_URI: str = ""
    UPSTOX_ACCESS_TOKEN: str = ""

    # Angel One SmartAPI (Milestone 8 optional secondary, read-only market data)
    ANGEL_API_KEY: str = ""
    ANGEL_CLIENT_CODE: str = ""
    ANGEL_MPIN: str = ""
    ANGEL_TOTP_SECRET: str = ""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    @property
    def resolved_database_url(self) -> str:
        if self.DATA_MODE == "live":
            return self.LIVE_DATABASE_URL
        return self.MOCK_DATABASE_URL or self.DATABASE_URL

    @property
    def resolved_redis_url(self) -> str:
        if self.DATA_MODE == "live":
            return self.LIVE_REDIS_URL
        return self.MOCK_REDIS_URL or self.REDIS_URL

    @property
    def resolved_provider(self) -> str:
        if self.DATA_MODE == "mock":
            return "mock"
        return self.MARKET_DATA_PROVIDER or "upstox"

    @property
    def is_live(self) -> bool:
        return self.DATA_MODE == "live"

    def validate_mode_isolation(self) -> None:
        """Fail closed when mode, storage, or provider settings are unsafe.

        Called at process startup (ingestor, engine/DB users). Raises
        ModeIsolationError with an actionable message; never logs secrets.
        """
        if self.DATA_MODE not in {"mock", "live"}:
            raise ModeIsolationError(
                f"DATA_MODE must be 'mock' or 'live', got {self.DATA_MODE!r}"
            )

        if self.DATA_MODE == "mock":
            provider = self.MARKET_DATA_PROVIDER or "mock"
            if provider != "mock":
                raise ModeIsolationError(
                    "DATA_MODE=mock only allows MARKET_DATA_PROVIDER=mock "
                    "(broker credentials are never used in mock mode)"
                )
            if not self.resolved_database_url or not self.resolved_redis_url:
                raise ModeIsolationError(
                    "Mock mode requires a database URL and a Redis URL"
                )
            return

        # Live mode: provider + explicit, non-mock storage.
        provider = self.resolved_provider
        if provider not in {"upstox", "angel_one"}:
            raise ModeIsolationError(
                "Live mode requires MARKET_DATA_PROVIDER=upstox|angel_one, "
                f"got {provider!r}"
            )

        if not self.LIVE_DATABASE_URL or not self.LIVE_REDIS_URL:
            raise ModeIsolationError(
                "Live mode requires explicit LIVE_DATABASE_URL and LIVE_REDIS_URL "
                "(separate from mock storage); refusing to fall back to mock storage"
            )

        live_db = urlparse(self.LIVE_DATABASE_URL)
        mock_db = urlparse(self.MOCK_DATABASE_URL or self.DATABASE_URL)
        live_db_name = live_db.path.lstrip("/").lower()
        mock_db_name = mock_db.path.lstrip("/").lower()
        if "mock" in live_db_name or (mock_db_name and live_db_name == mock_db_name):
            raise ModeIsolationError(
                "Live mode refuses mock storage: LIVE_DATABASE_URL must point at a "
                "database separate from mock storage"
            )

        live_redis = urlparse(self.LIVE_REDIS_URL)
        mock_redis = urlparse(self.MOCK_REDIS_URL or self.REDIS_URL)
        if "mock" in live_redis.path.lower() or (
            live_redis.netloc == mock_redis.netloc
            and live_redis.path == mock_redis.path
        ):
            raise ModeIsolationError(
                "Live mode refuses mock storage: LIVE_REDIS_URL must point at a "
                "Redis instance/database separate from mock storage"
            )


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
