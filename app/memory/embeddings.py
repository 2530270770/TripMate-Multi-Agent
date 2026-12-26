"""Embedding providers for long-term memory: OpenAI-compatible HTTP and local ONNX models."""

from __future__ import annotations

import asyncio
import logging
import math
import threading
from collections.abc import Callable, Iterable
from typing import Any

import httpx

from app.core.exceptions import ProviderError, ProviderTimeoutError, ProviderUnavailableError

logger = logging.getLogger("tripmate.memory.embeddings")


def _validate_vectors(raw_vectors: Iterable[Any], expected: int, *, source: str) -> list[list[float]]:
    """Validate count, numeric values, finiteness and consistent dimensions."""
    vectors_raw = list(raw_vectors)
    if len(vectors_raw) != expected:
        raise ProviderError(f"{source} returned an unexpected number of embeddings.")
    vectors: list[list[float]] = []
    for raw in vectors_raw:
        if raw is None:
            raise ProviderError(f"{source} returned an empty embedding.")
        try:
            vector = [float(value) for value in raw]
        except (TypeError, ValueError) as exc:
            raise ProviderError(f"{source} returned a non-numeric embedding.") from exc
        if not vector:
            raise ProviderError(f"{source} returned an empty embedding.")
        if not all(math.isfinite(value) for value in vector):
            raise ProviderError(f"{source} returned a non-finite embedding value.")
        vectors.append(vector)
    dimension = len(vectors[0])
    if any(len(vector) != dimension for vector in vectors):
        raise ProviderError(f"{source} returned inconsistent vector dimensions.")
    return vectors


class OpenAICompatibleEmbeddings:
    """Minimal ``/embeddings`` client; validates shape and dimensions strictly."""

    def __init__(
        self,
        *,
        model: str,
        api_key: str,
        api_base: str,
        timeout_seconds: float = 20.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not model.strip():
            raise ValueError("embedding model is required")
        if not api_key.strip():
            raise ValueError("embedding api key is required")
        self.model = model.strip()
        self._api_key = api_key.strip()
        base = api_base.strip().rstrip("/")
        self.endpoint = base if base.endswith("/embeddings") else f"{base}/embeddings"
        self.timeout_seconds = timeout_seconds
        self._transport = transport

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        payload = {"model": self.model, "input": [str(text) for text in texts]}
        headers = {"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"}
        try:
            async with httpx.AsyncClient(
                timeout=self.timeout_seconds,
                transport=self._transport,
                headers={"User-Agent": "TripMate-Memory/1.0"},
            ) as client:
                response = await client.post(self.endpoint, json=payload, headers=headers)
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError("Embedding API request timed out.") from exc
        except httpx.HTTPError as exc:
            raise ProviderUnavailableError("Embedding API is unreachable.") from exc
        if response.status_code == 429 or response.status_code >= 500:
            raise ProviderUnavailableError(
                f"Embedding API returned HTTP {response.status_code}."
            )
        if response.status_code >= 400:
            raise ProviderError(f"Embedding API rejected the request (HTTP {response.status_code}).")
        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderError("Embedding API returned a non-JSON response.") from exc
        if not isinstance(data, dict) or not isinstance(data.get("data"), list):
            raise ProviderError("Embedding API returned an unexpected response shape.")
        rows = [row for row in data["data"] if isinstance(row, dict)]
        if len(rows) != len(texts):
            raise ProviderError("Embedding API returned an unexpected number of embeddings.")
        if all(isinstance(row.get("index"), int) for row in rows):
            rows.sort(key=lambda row: row["index"])
        return _validate_vectors(
            (row.get("embedding") for row in rows), len(texts), source="Embedding API"
        )


class LocalEmbeddings:
    """Real local embeddings using fastembed (ONNX runtime, no API key).

    The model is loaded lazily on first use; fastembed downloads it into
    ``cache_dir`` once. Inference is serialized in a worker thread because
    ONNX sessions are CPU-bound and a single model instance is shared.
    """

    def __init__(
        self,
        *,
        model: str,
        cache_dir: str | None = None,
        model_factory: Callable[[], Any] | None = None,
    ) -> None:
        if not model.strip():
            raise ValueError("embedding model is required")
        self.model = model.strip()
        self.cache_dir = cache_dir
        self._model_factory = model_factory
        self._model: Any | None = None
        self._lock = threading.Lock()

    def _load_model(self) -> Any:
        if self._model is not None:
            return self._model
        if self._model_factory is not None:
            self._model = self._model_factory()
            return self._model
        try:
            from fastembed import TextEmbedding
        except ImportError as exc:
            raise ProviderError(
                "fastembed is not installed; run `uv sync` to use local embeddings."
            ) from exc
        try:
            kwargs: dict[str, Any] = {"model_name": self.model}
            if self.cache_dir:
                kwargs["cache_dir"] = self.cache_dir
            self._model = TextEmbedding(**kwargs)
        except Exception as exc:
            logger.warning(
                "failed to load local embedding model %s: %s",
                self.model,
                type(exc).__name__,
                exc_info=True,
            )
            raise ProviderError(
                f"Local embedding model '{self.model}' could not be loaded ({type(exc).__name__})."
            ) from exc
        return self._model

    def _embed_sync(self, texts: list[str]) -> list[list[float]]:
        with self._lock:
            model = self._load_model()
            try:
                raw = list(model.embed(texts))
            except ProviderError:
                raise
            except Exception as exc:
                logger.warning(
                    "local embedding inference failed: %s", type(exc).__name__, exc_info=True
                )
                raise ProviderError(
                    f"Local embedding inference failed ({type(exc).__name__})."
                ) from exc
        return _validate_vectors(raw, len(texts), source="Local embedding model")

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        return await asyncio.to_thread(self._embed_sync, [str(text) for text in texts])


__all__ = ["LocalEmbeddings", "OpenAICompatibleEmbeddings"]
