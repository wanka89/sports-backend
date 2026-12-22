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

    # Which providers are enabled. All live parsers are wired; a provider
    # dropped from this list simply stops being collected.
    enabled_providers: str = ("sportsru,championat,matchtv,espn,premierleague,"
                              "scorehockey,scorelive,espnmma,jolpica,championat_tennis")

    # Provider politeness (stage-4 rules)
    provider_call_interval_seconds: float = 5.0   # min gap between endpoint calls
    provider_block_seconds: int = 3600            # 403/429 -> block this long
    max_response_bytes: int = 4_000_000           # reject pathological payloads

    # Background scheduler
    scheduler_enabled: bool = True


@lru_cache
def get_settings() -> Settings:
    return Settings()
