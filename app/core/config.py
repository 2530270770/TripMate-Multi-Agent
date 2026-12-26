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
    llm_request_timeout_seconds: float = Field(default=90.0, gt=0, le=300)
    planner_max_output_tokens: int = Field(default=4000, ge=512, le=12000)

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

    # MCP: Amap (高德地图) tools over the Model Context Protocol.
    # stdio launches the bundled Amap MCP server; streamable_http talks to a hosted MCP endpoint.
    amap_mcp_enabled: bool = False
    amap_mcp_transport: Literal["stdio", "streamable_http"] = "stdio"
    amap_mcp_url: str = "https://mcp.amap.com/mcp"
    amap_api_key: SecretStr | None = None
    amap_mcp_tools: str = "maps_weather,maps_geo,maps_regeocode,maps_input_tips"
    amap_mcp_timeout_seconds: float = Field(default=20.0, gt=0, le=120)
    amap_http_timeout_seconds: float = Field(default=20.0, gt=0, le=120)

    # Long-term user preference memory (Milvus vector store).
    memory_backend: Literal["disabled", "milvus"] = "disabled"
    milvus_uri: str = "http://localhost:19530"
    milvus_token: SecretStr | None = None
    milvus_collection: str = "tripmate_user_memories"
    memory_top_k: int = Field(default=5, ge=1, le=20)
    memory_min_score: float = Field(default=0.35, ge=-1.0, le=1.0)
    memory_max_items_per_trip: int = Field(default=20, ge=1, le=100)
    # OpenAI-compatible embeddings endpoint used by the memory store.
    embedding_provider: Literal["openai", "local"] = "openai"
    embedding_model: str = ""
    embedding_api_base: str | None = None
    embedding_api_key: SecretStr | None = None
    embedding_timeout_seconds: float = Field(default=20.0, gt=0, le=120)
    # Required only for EMBEDDING_PROVIDER=local (real local fastembed ONNX model, no API key).
    embedding_cache_dir: str = "data/fastembed_cache"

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

    @field_validator(
        "llm_provider", "tool_provider", "memory_backend", "amap_mcp_transport", "embedding_provider"
    )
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
    def amap_api_key_value(self) -> str | None:
        return self.amap_api_key.get_secret_value() if self.amap_api_key else None

    @property
    def milvus_token_value(self) -> str | None:
        return self.milvus_token.get_secret_value() if self.milvus_token else None

    @property
    def embedding_api_key_value(self) -> str | None:
        """Dedicated embedding key, falling back to the LLM provider key."""
        if self.embedding_api_key:
            return self.embedding_api_key.get_secret_value()
        return self.llm_api_key_value

    @property
    def embedding_api_base_value(self) -> str:
        return self.embedding_api_base or self.llm_api_base or "https://api.openai.com/v1"

    @property
    def amap_tool_names(self) -> list[str]:
        return [name.strip() for name in self.amap_mcp_tools.split(",") if name.strip()]

    @property
    def database_file(self) -> Path:
        return Path(self.database_path)

    @property
    def llm_model_name(self) -> str:
        return self.llm_model or ("mock-travel" if self.llm_provider == "mock" else "")

    @property
    def is_deepseek_model(self) -> bool:
        """Detect DeepSeek even when accessed through a custom OpenAI-compatible gateway."""
        model = self.llm_model_name.lower()
        api_base = (self.llm_api_base or "").lower()
        return "deepseek" in model or "deepseek" in api_base


@lru_cache
def get_settings() -> Settings:
    return Settings()


def clear_settings_cache() -> None:
    """Testing helper: drop the cached settings singleton."""
    get_settings.cache_clear()
