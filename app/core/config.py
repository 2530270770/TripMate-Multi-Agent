"""Centralized application settings.

Configuration is read from environment variables and an optional local
`.env` file. Travel research defaults to live public data; the LLM remains
an explicit offline mock until a real compatible model is configured.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    app_env: str = "development"
    log_level: str = "INFO"

    # LLM
    llm_provider: str = "mock"
    llm_model: str = ""
    llm_api_base: str | None = None
    llm_api_key: SecretStr | None = None
    llm_temperature: float = 0.0

    # Travel data provider
    tool_provider: str = "live"
    # Live open-data provider (TOOL_PROVIDER=live): public, key-free services.
    nominatim_url: str = "https://nominatim.openstreetmap.org"
    overpass_url: str = "https://overpass.openstreetmap.fr/api/interpreter"
    overpass_fallback_url: str = "https://overpass-api.de/api/interpreter"
    open_meteo_forecast_url: str = "https://api.open-meteo.com/v1/forecast"
    open_meteo_archive_url: str = "https://archive-api.open-meteo.com/v1/archive"
    routing_url: str = "https://routing.openstreetmap.de"
    wikipedia_url: str = "https://zh.wikipedia.org/w/api.php"
    wikipedia_fallback_url: str = "https://en.wikipedia.org/w/api.php"
    # Wikimedia requires a User-Agent with contact info; replace the local URL for public deployments.
    live_user_agent: str = "TripMate/0.6 (https://github.com/2530270770/TripMate-Multi-Agent) httpx/0.28"
    live_http_timeout_seconds: float = Field(default=25.0, gt=0, le=120)
    nominatim_min_interval_seconds: float = Field(default=1.1, ge=0, le=10)
    # Process-local live-data cache TTLs. Negative results use a shorter TTL.
    live_geocode_cache_ttl_seconds: float = Field(default=86400.0, gt=0, le=604800)
    live_place_cache_ttl_seconds: float = Field(default=21600.0, gt=0, le=604800)
    live_overpass_cache_ttl_seconds: float = Field(default=1800.0, gt=0, le=86400)
    live_negative_cache_ttl_seconds: float = Field(default=300.0, gt=0, le=3600)

    # Harness limits
    max_agent_steps: int = Field(default=6, ge=1, le=30)
    max_tool_calls: int = Field(default=12, ge=0, le=100)
    max_task_duration_seconds: float = Field(default=360.0, gt=0, le=3600)
    max_replanning_attempts: int = Field(default=2, ge=0, le=5)
    tool_timeout_seconds: float = Field(default=45.0, gt=0, le=120)
    tool_max_retries: int = Field(default=2, ge=0, le=5)
    tool_retry_backoff_seconds: float = Field(default=1.0, ge=0, le=5)
    max_context_chars: int = Field(default=60000, ge=2000, le=200000)

    # Persistence
    database_path: str = "data/tripmate.db"
    checkpoint_backend: Literal["memory", "sqlite"] = "memory"
    checkpoint_path: str = "data/checkpoints.sqlite"

    # Human-in-the-loop
    require_confirmation: bool = False

    # Optional LangSmith tracing
    langsmith_tracing: bool = False
    langsmith_api_key: SecretStr | None = None
    langsmith_project: str = "tripmate"

    @field_validator("llm_provider", "tool_provider")
    @classmethod
    def _normalize_provider(cls, value: str) -> str:
        return value.strip().lower()

    @field_validator("log_level")
    @classmethod
    def _normalize_log_level(cls, value: str) -> str:
        return value.strip().upper()

    @property
    def llm_api_key_value(self) -> str | None:
        return self.llm_api_key.get_secret_value() if self.llm_api_key else None

    @property
    def database_file(self) -> Path:
        return Path(self.database_path)

    @property
    def llm_model_name(self) -> str:
        return self.llm_model or ("mock-travel" if self.llm_provider == "mock" else "")


@lru_cache
def get_settings() -> Settings:
    return Settings()


def clear_settings_cache() -> None:
    """Testing helper: drop the cached settings singleton."""
    get_settings.cache_clear()
