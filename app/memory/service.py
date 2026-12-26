"""User long-term memory service: recall, write, and inspect preferences."""

from __future__ import annotations

import logging
from typing import Any, Sequence

from app.core.exceptions import ProviderError
from app.memory.models import (
    MemoryItem,
    MemoryRecallResult,
    MemoryWriteResult,
    validate_user_id,
)
from app.memory.preferences import build_recall_query, extract_preferences, memory_id_for
from app.memory.store import MemoryStore
from app.models.execution import utcnow
from app.models.travel import TravelRequest

logger = logging.getLogger("tripmate.memory.service")


class UserMemoryService:
    """Coordinates embeddings and the vector store with explicit failure reporting."""

    def __init__(
        self,
        store: MemoryStore,
        embedder: Any,
        *,
        top_k: int = 5,
        min_score: float = 0.35,
        max_items_per_trip: int = 20,
    ) -> None:
        self.store = store
        self.embedder = embedder
        self.top_k = max(1, top_k)
        self.min_score = min_score
        self.max_items_per_trip = max(1, max_items_per_trip)

    @staticmethod
    def _clean_user_id(user_id: str | None) -> str | None:
        return validate_user_id(user_id)

    async def recall(
        self,
        *,
        user_id: str | None,
        request: TravelRequest,
        top_k: int | None = None,
    ) -> MemoryRecallResult:
        """Recall semantically similar preferences for a user (empty when unavailable)."""
        try:
            cleaned = self._clean_user_id(user_id)
        except ValueError:
            return MemoryRecallResult(warnings=["用户标识格式无效，本次未使用长期偏好记忆。"])
        if not cleaned:
            return MemoryRecallResult()
        limit = max(1, min(top_k or self.top_k, self.top_k))
        query = build_recall_query(request)
        try:
            vectors = await self.embedder.embed([query])
            if len(vectors) != 1 or not vectors[0]:
                raise ProviderError("Embedding API returned no query vector.")
            hits = await self.store.search(
                user_id=cleaned, embedding=vectors[0], limit=limit
            )
        except Exception as exc:
            # Failures must never block planning; surface a truthful warning instead.
            logger.warning("long-term memory recall failed: %s", type(exc).__name__, exc_info=True)
            return MemoryRecallResult(
                warnings=[
                    f"长期偏好记忆检索失败（{type(exc).__name__}），本次规划未使用历史偏好。"
                ]
            )
        filtered = [
            item
            for item in hits
            if item.score is None or item.score >= self.min_score
        ]
        return MemoryRecallResult(items=filtered[:limit])

    async def remember(
        self,
        *,
        user_id: str | None,
        request: TravelRequest,
        trip_id: str | None = None,
        feedback: Sequence[str] | None = None,
        draft: Any | None = None,
    ) -> MemoryWriteResult:
        """Persist deterministic preference facts derived from a completed trip."""
        try:
            cleaned = self._clean_user_id(user_id)
        except ValueError:
            return MemoryWriteResult(
                warnings=["用户标识格式无效，本次偏好未写入长期记忆。"]
            )
        if not cleaned:
            return MemoryWriteResult()
        drafts = extract_preferences(
            request,
            feedback=list(feedback or []),
            draft=draft,
            max_items=self.max_items_per_trip,
        )
        if not drafts:
            return MemoryWriteResult()
        created_at = utcnow()
        items = [
            MemoryItem(
                memory_id=memory_id_for(cleaned, draft.memory_type, draft.content),
                user_id=cleaned,
                memory_type=draft.memory_type,
                content=draft.content,
                source_trip_id=trip_id,
                created_at=created_at,
            )
            for draft in drafts
        ]
        try:
            vectors = await self.embedder.embed([item.content for item in items])
            if len(vectors) != len(items) or any(not vector for vector in vectors):
                raise ProviderError("Embedding API returned unexpected vectors.")
            await self.store.upsert(items, vectors)
        except Exception as exc:
            logger.warning("long-term memory write failed: %s", type(exc).__name__, exc_info=True)
            return MemoryWriteResult(
                warnings=[
                    f"长期偏好记忆写入失败（{type(exc).__name__}），本次偏好未保存。"
                ]
            )
        return MemoryWriteResult(stored_count=len(items))

    async def list_memories(
        self, user_id: str | None, *, limit: int = 100
    ) -> list[MemoryItem]:
        """List stored preferences for inspection (store errors propagate)."""
        cleaned = self._clean_user_id(user_id)
        if not cleaned:
            return []
        return await self.store.list(user_id=cleaned, limit=limit)

    async def aclose(self) -> None:
        try:
            await self.store.aclose()
        except Exception:  # pragma: no cover - best effort shutdown
            logger.warning("memory store close raised", exc_info=True)


__all__ = ["UserMemoryService"]
