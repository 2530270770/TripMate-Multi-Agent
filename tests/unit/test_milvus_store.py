from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.core.exceptions import MemoryStoreError
from app.memory.models import MemoryItem
from app.memory.store import MilvusMemoryStore


class FakeMilvusClient:
    def __init__(self, *, exists: bool = False, dim: int | None = None) -> None:
        self.exists = exists
        self.dim = dim
        self.created: list[dict] = []
        self.upserted: list[dict] = []
        self.search_calls: list[dict] = []
        self.query_calls: list[dict] = []
        self.closed = False
        self.fail_upsert = False
        self.fail_search = False

    def has_collection(self, collection_name: str) -> bool:
        return self.exists

    def describe_collection(self, collection_name: str) -> dict:
        fields = []
        if self.dim is not None:
            fields.append({"name": "embedding", "params": {"dim": self.dim}})
        return {"fields": fields}

    def create_collection(
        self, collection_name: str, schema=None, index_params=None, **kwargs
    ) -> None:
        field_names = []
        dimension = None
        for field in getattr(schema, "fields", []):
            field_names.append(field.name)
            if field.name == "embedding":
                dimension = (field.params or {}).get("dim")
        self.created.append(
            {
                "collection_name": collection_name,
                "field_names": field_names,
                "dim": dimension,
                "index_params": index_params,
                "consistency_level": kwargs.get("consistency_level"),
            }
        )
        self.exists = True
        self.dim = dimension

    def upsert(self, collection_name: str, rows: list[dict]) -> None:
        if self.fail_upsert:
            raise RuntimeError("milvus down")
        self.upserted.extend(rows)

    def search(
        self,
        collection_name: str,
        *,
        data=None,
        anns_field=None,
        filter="",
        limit=10,
        output_fields=None,
        search_params=None,
        **kwargs,
    ):
        if self.fail_search:
            raise RuntimeError("milvus down")
        self.search_calls.append(
            {
                "collection_name": collection_name,
                "data": data,
                "anns_field": anns_field,
                "filter": filter,
                "limit": limit,
                "output_fields": output_fields,
                "search_params": search_params,
                "consistency_level": kwargs.get("consistency_level"),
            }
        )
        hits = []
        for row in self.upserted:
            if f'user_id == "{row["user_id"]}"' not in filter:
                continue
            entity = {key: value for key, value in row.items() if key != "embedding"}
            hits.append({"id": row["memory_id"], "distance": 0.8, "entity": entity})
        return [hits[:limit]] if hits else [[]]

    def query(
        self,
        collection_name: str,
        *,
        filter="",
        output_fields=None,
        limit=100,
        **kwargs,
    ):
        self.query_calls.append(
            {
                "filter": filter,
                "limit": limit,
                "output_fields": output_fields,
                "consistency_level": kwargs.get("consistency_level"),
            }
        )
        rows = []
        for row in self.upserted:
            if f'user_id == "{row["user_id"]}"' not in filter:
                continue
            rows.append({key: value for key, value in row.items() if key != "embedding"})
        return rows[:limit]

    def close(self) -> None:
        self.closed = True


def _item(index: int = 1, *, user_id: str = "user-a") -> MemoryItem:
    return MemoryItem(
        memory_id=f"memory-{index}",
        user_id=user_id,
        memory_type="interest",
        content=f"用户兴趣偏好：美食{index}",
        source_trip_id=f"trip-{index}",
        created_at=datetime(2026, 5, index, tzinfo=timezone.utc),
    )


async def test_milvus_store_lazily_creates_collection_and_upserts():
    fake = FakeMilvusClient()
    store = MilvusMemoryStore(uri="http://unused", client=fake)
    await store.upsert([_item(1)], [[0.1, 0.2, 0.3]])

    assert fake.exists is True
    assert len(fake.created) == 1
    created = fake.created[0]
    assert created["collection_name"] == "tripmate_user_memories"
    assert created["dim"] == 3
    assert created["consistency_level"] == "Strong"
    assert set(created["field_names"]) == {
        "memory_id",
        "user_id",
        "memory_type",
        "content",
        "source_trip_id",
        "created_at",
        "embedding",
    }
    row = fake.upserted[0]
    assert row["memory_id"] == "memory-1"
    assert row["embedding"] == [0.1, 0.2, 0.3]
    assert row["created_at"] == int(datetime(2026, 5, 1, tzinfo=timezone.utc).timestamp())
    assert row["source_trip_id"] == "trip-1"


async def test_milvus_store_search_filters_by_user_and_returns_scores():
    fake = FakeMilvusClient()
    store = MilvusMemoryStore(uri="http://unused", client=fake)
    await store.upsert(
        [_item(1, user_id="user-a"), _item(2, user_id="user-b")], [[1.0, 0.0], [1.0, 0.0]]
    )
    hits = await store.search(user_id="user-a", embedding=[1.0, 0.0], limit=5)
    assert len(hits) == 1
    assert hits[0].memory_id == "memory-1"
    assert hits[0].score == pytest.approx(0.8)
    call = fake.search_calls[-1]
    assert call["filter"] == 'user_id == "user-a"'
    assert call["anns_field"] == "embedding"
    assert call["data"] == [[1.0, 0.0]]
    assert "embedding" not in call["output_fields"]
    assert call["consistency_level"] == "Strong"

    quoted = await store.search(user_id='user"a\\b', embedding=[1.0, 0.0], limit=5)
    assert quoted == []
    assert fake.search_calls[-1]["filter"] == 'user_id == "user\\"a\\\\b"'


async def test_milvus_store_list_sorts_newest_first_and_handles_missing_collection():
    fake = FakeMilvusClient()
    store = MilvusMemoryStore(uri="http://unused", client=fake)
    assert await store.list(user_id="user-a", limit=10) == []

    await store.upsert([_item(1), _item(3)], [[1.0, 0.0], [1.0, 0.0]])
    items = await store.list(user_id="user-a", limit=10)
    assert [item.memory_id for item in items] == ["memory-3", "memory-1"]
    assert all(item.score is None for item in items)


async def test_milvus_store_rejects_dimension_mismatch_and_wraps_errors():
    fake = FakeMilvusClient(exists=True, dim=2)
    store = MilvusMemoryStore(uri="http://unused", client=fake)
    with pytest.raises(MemoryStoreError) as exc_info:
        await store.search(user_id="u", embedding=[1.0, 2.0, 3.0], limit=3)
    assert "维度" in exc_info.value.message

    fake = FakeMilvusClient()
    fake.fail_upsert = True
    store = MilvusMemoryStore(uri="http://unused", client=fake)
    with pytest.raises(MemoryStoreError):
        await store.upsert([_item()], [[1.0, 0.0]])
    fake.fail_upsert = False
    fake.fail_search = True
    with pytest.raises(MemoryStoreError):
        await store.search(user_id="u", embedding=[1.0, 0.0], limit=1)


async def test_milvus_store_validates_item_vector_counts_and_closes():
    fake = FakeMilvusClient()
    store = MilvusMemoryStore(uri="http://unused", client=fake)
    with pytest.raises(MemoryStoreError):
        await store.upsert([_item(1), _item(2)], [[1.0, 0.0]])
    with pytest.raises(MemoryStoreError):
        await store.upsert([_item(1)], [[1.0, 0.0], [0.0, 1.0]])
    await store.upsert([_item(1)], [[1.0, 0.0]])
    await store.aclose()
    assert fake.closed is True
