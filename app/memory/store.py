"""Milvus-backed preference vector store."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any, ClassVar, Protocol, Sequence

from app.core.exceptions import MemoryStoreError
from app.memory.models import MemoryItem

logger = logging.getLogger("tripmate.memory.store")


class MemoryStore(Protocol):
    """Storage boundary so the memory service is testable without Milvus."""

    async def upsert(
        self, items: Sequence[MemoryItem], embeddings: Sequence[Sequence[float]]
    ) -> None: ...

    async def search(
        self, *, user_id: str, embedding: Sequence[float], limit: int
    ) -> list[MemoryItem]: ...

    async def list(self, *, user_id: str, limit: int) -> list[MemoryItem]: ...

    async def aclose(self) -> None: ...


def _escape_filter_literal(value: str) -> str:
    """Escape a value embedded in a double-quoted Milvus filter expression."""
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _validate_vector(vector: Sequence[float]) -> int:
    dimension = len(vector)
    if dimension == 0:
        raise MemoryStoreError("向量为空，无法写入或检索 Milvus。")
    return dimension


def _as_datetime(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, tz=timezone.utc)
    if isinstance(value, str) and value.strip():
        try:
            return _as_datetime(float(value))
        except ValueError:
            try:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
            except ValueError:
                pass
    return datetime.now(timezone.utc)


def _row_entity(row: Any) -> tuple[dict[str, Any], Any]:
    """Return (fields, score) for a Milvus search hit or query row."""
    if isinstance(row, dict):
        entity = row.get("entity") if isinstance(row.get("entity"), dict) else row
        score = row.get("distance", row.get("score"))
        return entity, score
    entity = getattr(row, "entity", None)
    if isinstance(entity, dict):
        return entity, getattr(row, "distance", getattr(row, "score", None))
    fields = getattr(row, "fields", None)
    if isinstance(fields, dict):
        return fields, getattr(row, "distance", getattr(row, "score", None))
    return {}, None


def _extract_dimension(description: Any) -> int | None:
    if not isinstance(description, dict):
        return None
    for field in description.get("fields") or []:
        if not isinstance(field, dict) or field.get("name") != "embedding":
            continue
        params = field.get("params") if isinstance(field.get("params"), dict) else {}
        for candidate in (
            params.get("dim"),
            params.get("dimension"),
            field.get("dim"),
            field.get("dimension"),
        ):
            if candidate is not None:
                try:
                    return int(candidate)
                except (TypeError, ValueError):
                    continue
    return None


class MilvusMemoryStore:
    """Milvus collection storing one embedding per preference fact.

    The collection is created lazily on first write/search. If an existing
    collection has a different vector dimension than the configured embedding
    model, operations fail explicitly instead of mixing incompatible vectors.
    """

    _OUTPUT_FIELDS: ClassVar[list[str]] = [
        "memory_id",
        "user_id",
        "memory_type",
        "content",
        "source_trip_id",
        "created_at",
    ]

    def __init__(
        self,
        *,
        uri: str,
        token: str = "",
        collection_name: str = "tripmate_user_memories",
        timeout_seconds: float = 10.0,
        client: Any | None = None,
    ) -> None:
        if not collection_name.strip():
            raise ValueError("collection_name is required")
        self._uri = uri
        self._token = token
        self.collection_name = collection_name.strip()
        self._timeout = timeout_seconds
        self._client = client
        self._ensure_lock = asyncio.Lock()
        self._dimension: int | None = None
        self._loaded_dimension = False

    # ------------------------------------------------------------------ client helpers
    def _ensure_client(self) -> Any:
        if self._client is not None:
            return self._client
        try:
            from pymilvus import MilvusClient

            self._client = MilvusClient(
                uri=self._uri, token=self._token, timeout=self._timeout
            )
        except Exception as exc:
            logger.exception("failed to create Milvus client")
            raise MemoryStoreError("无法创建 Milvus 客户端，请检查 MILVUS_URI 与服务可用性。") from exc
        return self._client

    async def _has_collection(self) -> bool:
        client = self._ensure_client()
        try:
            return bool(await asyncio.to_thread(client.has_collection, self.collection_name))
        except Exception as exc:
            logger.exception("Milvus has_collection failed")
            raise MemoryStoreError("无法访问 Milvus 集合。") from exc

    async def _ensure_collection(self, dimension: int) -> None:
        if self._loaded_dimension and self._dimension == dimension:
            return
        async with self._ensure_lock:
            if self._loaded_dimension and self._dimension == dimension:
                return
            client = self._ensure_client()
            try:
                exists = bool(
                    await asyncio.to_thread(client.has_collection, self.collection_name)
                )
                if exists:
                    description = await asyncio.to_thread(
                        client.describe_collection, self.collection_name
                    )
                    existing_dimension = _extract_dimension(description)
                    if existing_dimension is not None and existing_dimension != dimension:
                        raise MemoryStoreError(
                            f"Milvus 集合 {self.collection_name} 的向量维度 {existing_dimension} "
                            f"与当前 embedding 维度 {dimension} 不一致；请更换集合或 embedding 模型。"
                        )
                    self._dimension = existing_dimension or dimension
                    self._loaded_dimension = True
                    return
                await asyncio.to_thread(
                    self._create_collection, client, self.collection_name, dimension
                )
                self._dimension = dimension
                self._loaded_dimension = True
            except MemoryStoreError:
                raise
            except Exception as exc:
                logger.exception("Milvus collection setup failed")
                raise MemoryStoreError("创建或检查 Milvus 集合失败。") from exc

    @staticmethod
    def _create_collection(client: Any, collection_name: str, dimension: int) -> None:
        from pymilvus import DataType, MilvusClient

        schema = MilvusClient.create_schema(auto_id=False, enable_dynamic_field=False)
        schema.add_field(
            field_name="memory_id", datatype=DataType.VARCHAR, is_primary=True, max_length=64
        )
        schema.add_field(field_name="user_id", datatype=DataType.VARCHAR, max_length=128)
        schema.add_field(field_name="memory_type", datatype=DataType.VARCHAR, max_length=64)
        schema.add_field(field_name="content", datatype=DataType.VARCHAR, max_length=8192)
        schema.add_field(field_name="source_trip_id", datatype=DataType.VARCHAR, max_length=128)
        schema.add_field(field_name="created_at", datatype=DataType.INT64)
        schema.add_field(field_name="embedding", datatype=DataType.FLOAT_VECTOR, dim=dimension)
        index_params = MilvusClient.prepare_index_params()
        index_params.add_index(
            field_name="embedding",
            index_name="embedding_idx",
            index_type="AUTOINDEX",
            metric_type="COSINE",
        )
        client.create_collection(
            collection_name=collection_name,
            schema=schema,
            index_params=index_params,
            # Memory writes must be visible to the next recall immediately.
            consistency_level="Strong",
        )

    # ------------------------------------------------------------------ MemoryStore protocol
    async def upsert(
        self, items: Sequence[MemoryItem], embeddings: Sequence[Sequence[float]]
    ) -> None:
        if not items:
            return
        if len(items) != len(embeddings):
            raise MemoryStoreError("记忆条目数量与向量数量不一致。")
        dimension = _validate_vector(embeddings[0])
        if any(_validate_vector(vector) != dimension for vector in embeddings):
            raise MemoryStoreError("向量维度不一致，无法写入 Milvus。")
        await self._ensure_collection(dimension)
        rows: list[dict[str, Any]] = []
        for item, vector in zip(items, embeddings):
            rows.append(
                {
                    "memory_id": item.memory_id,
                    "user_id": item.user_id,
                    "memory_type": item.memory_type[:64],
                    "content": item.content[:2048],
                    "source_trip_id": (item.source_trip_id or "")[:128],
                    "created_at": int(item.created_at.timestamp()),
                    "embedding": list(vector),
                }
            )
        client = self._ensure_client()
        try:
            await asyncio.to_thread(client.upsert, self.collection_name, rows)
        except Exception as exc:
            logger.exception("Milvus upsert failed")
            raise MemoryStoreError("写入长期偏好记忆失败。") from exc

    async def search(
        self, *, user_id: str, embedding: Sequence[float], limit: int
    ) -> list[MemoryItem]:
        cleaned_user = (user_id or "").strip()
        if not cleaned_user:
            return []
        dimension = _validate_vector(embedding)
        await self._ensure_collection(dimension)
        client = self._ensure_client()
        expression = f'user_id == "{_escape_filter_literal(cleaned_user)}"'
        try:
            raw = await asyncio.to_thread(
                client.search,
                self.collection_name,
                data=[list(embedding)],
                anns_field="embedding",
                filter=expression,
                limit=max(1, min(int(limit), 100)),
                output_fields=self._OUTPUT_FIELDS,
                search_params={"metric_type": "COSINE", "params": {}},
                consistency_level="Strong",
            )
        except Exception as exc:
            logger.exception("Milvus search failed")
            raise MemoryStoreError("检索长期偏好记忆失败。") from exc
        hits: list[Any]
        if raw and isinstance(raw[0], list):
            hits = list(raw[0])
        else:
            hits = list(raw or [])
        results: list[MemoryItem] = []
        for hit in hits:
            entity, score = _row_entity(hit)
            try:
                item = MemoryItem(
                    memory_id=str(entity.get("memory_id") or ""),
                    user_id=str(entity.get("user_id") or cleaned_user),
                    memory_type=str(entity.get("memory_type") or "preference"),
                    content=str(entity.get("content") or ""),
                    source_trip_id=entity.get("source_trip_id") or None,
                    created_at=_as_datetime(entity.get("created_at")),
                    score=float(score) if score is not None else None,
                )
            except Exception:
                logger.warning("skipping malformed Milvus memory hit", exc_info=True)
                continue
            if item.memory_id and item.content:
                results.append(item)
        return results

    async def list(self, *, user_id: str, limit: int = 100) -> list[MemoryItem]:
        cleaned_user = (user_id or "").strip()
        if not cleaned_user:
            return []
        if not await self._has_collection():
            return []
        client = self._ensure_client()
        expression = f'user_id == "{_escape_filter_literal(cleaned_user)}"'
        try:
            rows = await asyncio.to_thread(
                client.query,
                self.collection_name,
                filter=expression,
                output_fields=self._OUTPUT_FIELDS,
                limit=max(1, min(int(limit), 1000)),
                consistency_level="Strong",
            )
        except Exception as exc:
            logger.exception("Milvus query failed")
            raise MemoryStoreError("读取长期偏好记忆失败。") from exc
        items: list[MemoryItem] = []
        for row in rows or []:
            entity, _score = _row_entity(row)
            try:
                item = MemoryItem(
                    memory_id=str(entity.get("memory_id") or ""),
                    user_id=str(entity.get("user_id") or cleaned_user),
                    memory_type=str(entity.get("memory_type") or "preference"),
                    content=str(entity.get("content") or ""),
                    source_trip_id=entity.get("source_trip_id") or None,
                    created_at=_as_datetime(entity.get("created_at")),
                )
            except Exception:
                logger.debug("skipping malformed Milvus memory row", exc_info=True)
                continue
            if item.memory_id and item.content:
                items.append(item)
        items.sort(key=lambda item: item.created_at, reverse=True)
        return items

    async def aclose(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            try:
                await asyncio.to_thread(client.close)
            except Exception:  # pragma: no cover - best effort shutdown
                logger.warning("Milvus client close raised", exc_info=True)


__all__ = ["MemoryStore", "MilvusMemoryStore"]
