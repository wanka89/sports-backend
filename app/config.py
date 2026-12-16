"""Application settings (env / .env driven)."""
from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SPORTS_", env_file=".env", extra="ignore")

    # Storage
    database_url: str = "sqlite:///./data/sports.db"

    # Collection cadence (seconds)
    live_poll_seconds: int = 60
    scheduled_poll_seconds: int = 1800
    history_poll_seconds: int = 21600

    # HTTP behaviour
    http_timeout_seconds: float = 20.0
    user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
    )

    # Which providers are enabled. sports.ru parser is the first active one;
    # the rest stay defined but off until wired.
    enabled_providers: str = "sportsru"


@lru_cache
def get_settings() -> Settings:
    return Settings()
