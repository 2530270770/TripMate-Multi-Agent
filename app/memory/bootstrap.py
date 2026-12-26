"""Composition helper for the configured long-term memory service."""

from __future__ import annotations

import importlib.util
import re

from app.core.config import Settings
from app.core.exceptions import ConfigurationError
from app.memory.embeddings import LocalEmbeddings, OpenAICompatibleEmbeddings
from app.memory.service import UserMemoryService
from app.memory.store import MilvusMemoryStore

_COLLECTION_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,254}$")


def create_memory_service(settings: Settings) -> UserMemoryService | None:
    """Return a memory service when ``MEMORY_BACKEND`` is configured, else ``None``."""
    if settings.memory_backend == "disabled":
        return None
    if settings.memory_backend != "milvus":
        raise ConfigurationError(
            f"Unsupported MEMORY_BACKEND '{settings.memory_backend}'. Use 'disabled' or 'milvus'."
        )
    if not settings.embedding_model.strip():
        raise ConfigurationError(
            "MEMORY_BACKEND=milvus requires EMBEDDING_MODEL to be configured."
        )
    if not settings.milvus_uri.strip():
        raise ConfigurationError("MEMORY_BACKEND=milvus requires MILVUS_URI to be configured.")
    if not _COLLECTION_RE.match(settings.milvus_collection):
        raise ConfigurationError(
            "MILVUS_COLLECTION must start with a letter/underscore and contain only "
            "letters, digits, or underscores."
        )
    if settings.embedding_provider == "local":
        if importlib.util.find_spec("fastembed") is None:
            raise ConfigurationError(
                "EMBEDDING_PROVIDER=local requires the fastembed package; run `uv sync`."
            )
        embedder = LocalEmbeddings(
            model=settings.embedding_model,
            cache_dir=settings.embedding_cache_dir,
        )
    elif settings.embedding_provider == "openai":
        api_key = settings.embedding_api_key_value
        if not api_key:
            raise ConfigurationError(
                "EMBEDDING_PROVIDER=openai requires EMBEDDING_API_KEY (or LLM_API_KEY) to be configured."
            )
        embedder = OpenAICompatibleEmbeddings(
            model=settings.embedding_model,
            api_key=api_key,
            api_base=settings.embedding_api_base_value,
            timeout_seconds=settings.embedding_timeout_seconds,
        )
    else:
        raise ConfigurationError(
            f"Unsupported EMBEDDING_PROVIDER '{settings.embedding_provider}'. Use 'openai' or 'local'."
        )
    store = MilvusMemoryStore(
        uri=settings.milvus_uri,
        token=settings.milvus_token_value or "",
        collection_name=settings.milvus_collection,
    )
    return UserMemoryService(
        store,
        embedder,
        top_k=settings.memory_top_k,
        min_score=settings.memory_min_score,
        max_items_per_trip=settings.memory_max_items_per_trip,
    )


__all__ = ["create_memory_service"]
