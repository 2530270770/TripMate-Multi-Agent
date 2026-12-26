"""LLM factory: one place to select and construct the chat model."""

from __future__ import annotations

import os

from langchain_core.language_models.chat_models import BaseChatModel

from app.core.config import Settings
from app.core.exceptions import ConfigurationError
from app.llm.mock import MockTravelChatModel


def create_chat_model(settings: Settings) -> BaseChatModel:
    provider = settings.llm_provider
    if provider == "mock":
        return MockTravelChatModel(model_name=settings.llm_model_name)
    if provider in {"openai", "openai-compatible", "openai_compatible"}:
        api_key = settings.llm_api_key_value or os.environ.get("OPENAI_API_KEY")
        if not api_key:
            raise ConfigurationError(
                "LLM_PROVIDER=openai requires LLM_API_KEY (or OPENAI_API_KEY) to be configured."
            )
        if not settings.llm_model_name:
            raise ConfigurationError("LLM_PROVIDER=openai requires LLM_MODEL to be configured.")
        try:
            from langchain_openai import ChatOpenAI
        except ImportError as exc:  # pragma: no cover - dependency is declared
            raise ConfigurationError("langchain-openai is not installed; run `uv sync`.") from exc
        kwargs: dict = {
            "model": settings.llm_model_name,
            "api_key": api_key,
            "temperature": settings.llm_temperature,
            "timeout": settings.llm_request_timeout_seconds,
            # Retry policy is owned by ExecutionLoop to avoid nested retry delays.
            "max_retries": 0,
        }
        if settings.llm_api_base:
            kwargs["base_url"] = settings.llm_api_base
        if settings.is_deepseek_model:
            # DeepSeek enables thinking by default. Planner selection is a bounded
            # structured-output task, so explicitly disable reasoning tokens.
            kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
        return ChatOpenAI(**kwargs)
    raise ConfigurationError(
        f"Unsupported LLM_PROVIDER '{provider}'. Use 'mock' (offline) or 'openai' (compatible API)."
    )


def configure_langsmith(settings: Settings) -> None:
    """Enable LangSmith tracing only when explicitly configured with a key."""
    if not settings.langsmith_tracing:
        return
    key = (
        settings.langsmith_api_key.get_secret_value()
        if settings.langsmith_api_key
        else os.environ.get("LANGSMITH_API_KEY") or os.environ.get("LANGCHAIN_API_KEY")
    )
    if not key:
        raise ConfigurationError(
            "LANGSMITH_TRACING=true requires LANGSMITH_API_KEY (or LANGCHAIN_API_KEY)."
        )
    os.environ["LANGCHAIN_TRACING_V2"] = "true"
    os.environ["LANGCHAIN_API_KEY"] = key
    os.environ["LANGCHAIN_PROJECT"] = settings.langsmith_project
