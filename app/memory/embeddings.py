"""OpenAI-compatible embeddings client used by long-term memory."""

from __future__ import annotations

import math

import httpx

from app.core.exceptions import ProviderError, ProviderTimeoutError, ProviderUnavailableError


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
        vectors: list[list[float]] = []
        for row in rows:
            raw = row.get("embedding")
            if not isinstance(raw, list) or not raw:
                raise ProviderError("Embedding API returned an empty embedding.")
            try:
                vector = [float(value) for value in raw]
            except (TypeError, ValueError) as exc:
                raise ProviderError("Embedding API returned a non-numeric embedding.") from exc
            if not all(math.isfinite(value) for value in vector):
                raise ProviderError("Embedding API returned a non-finite embedding value.")
            vectors.append(vector)
        dimension = len(vectors[0])
        if dimension == 0 or any(len(vector) != dimension for vector in vectors):
            raise ProviderError("Embedding API returned inconsistent vector dimensions.")
        return vectors


__all__ = ["OpenAICompatibleEmbeddings"]
