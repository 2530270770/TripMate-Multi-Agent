"""In-memory fakes for long-term memory tests (no Milvus, no embeddings API)."""

from __future__ import annotations

from typing import Any, Sequence

from app.memory.models import MemoryItem


class FakeEmbeddings:
    """Deterministic 2-D embedder; tests only need shape, not semantics."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        return [[1.0, 0.0] if text else [0.0, 1.0] for text in texts]


class FakeMemoryStore:
    """Stores records in a dict and returns them with a configurable score."""

    def __init__(self, *, score: float | None = 0.9) -> None:
        self.items: dict[str, MemoryItem] = {}
        self.score = score
        self.search_calls: list[dict[str, Any]] = []
        self.closed = False
        self.fail_upsert = False
        self.fail_search = False

    async def upsert(
        self, items: Sequence[MemoryItem], embeddings: Sequence[Sequence[float]]
    ) -> None:
        if self.fail_upsert:
            raise RuntimeError("fake memory write failure")
        assert len(items) == len(embeddings)
        for item in items:
            self.items[item.memory_id] = item.model_copy(deep=True)

    async def search(
        self, *, user_id: str, embedding: Sequence[float], limit: int
    ) -> list[MemoryItem]:
        if self.fail_search:
            raise RuntimeError("fake memory search failure")
        self.search_calls.append({"user_id": user_id, "embedding": list(embedding), "limit": limit})
        hits = [
            item.model_copy(update={"score": self.score})
            for item in self.items.values()
            if item.user_id == user_id
        ]
        hits.sort(key=lambda item: item.created_at, reverse=True)
        return hits[:limit]

    async def list(self, *, user_id: str, limit: int) -> list[MemoryItem]:
        records = [item.model_copy() for item in self.items.values() if item.user_id == user_id]
        records.sort(key=lambda item: item.created_at, reverse=True)
        return records[:limit]

    async def aclose(self) -> None:
        self.closed = True
