from __future__ import annotations

import json

import httpx
import pytest

from app.core.config import Settings
from app.core.exceptions import (
    ConfigurationError,
    ProviderError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)
from app.memory.bootstrap import create_memory_service
from app.memory.embeddings import LocalEmbeddings, OpenAICompatibleEmbeddings
from app.memory.models import validate_user_id
from app.memory.preferences import (
    build_recall_query,
    extract_preferences,
    memory_id_for,
)
from app.memory.service import UserMemoryService
from app.models.travel import TravelRequest, TravelRequestDraft
from tests.fakes.memory import FakeEmbeddings, FakeMemoryStore
from tests.helpers import demo_request, sample_request_data


def test_preference_extraction_uses_explicit_draft_fields_and_is_deterministic():
    request = TravelRequest.model_validate(sample_request_data()).model_copy(
        update={
            "origin": "Shanghai",
            "transport_preferences": ["地铁"],
            "accommodation_preferences": ["民宿"],
            "requirements": ["尽量不折返"],
        }
    )
    draft = TravelRequestDraft.model_validate(
        {
            "destinations": request.destinations,
            "start_date": request.start_date,
            "end_date": request.end_date,
            "travelers": request.travelers,
            "total_budget": request.total_budget,
            "budget_basis": request.budget_basis,
            "currency": request.currency,
            "interests": request.interests,
            "travel_pace": request.travel_pace,
            "requirements": request.requirements,
            "transport_preferences": request.transport_preferences,
            "accommodation_preferences": request.accommodation_preferences,
        }
    )
    drafts = extract_preferences(
        request, feedback=["希望少走路", "希望少走路"], draft=draft
    )
    types = [item.memory_type for item in drafts]
    assert types.count("interest") == 2
    assert types.count("pace") == 1
    assert types.count("budget_style") == 1
    assert types.count("requirement") == 1
    assert types.count("transport") == 1
    assert types.count("accommodation") == 1
    assert types.count("origin") == 1
    assert types.count("feedback") == 1
    assert any("适中" in item.content for item in drafts if item.memory_type == "pace")
    assert drafts == extract_preferences(
        request, feedback=["希望少走路", "希望少走路"], draft=draft
    )


def test_preference_extraction_does_not_invent_unexpressed_pace():
    request = demo_request()
    draft = TravelRequestDraft(destinations=request.destinations, interests=request.interests)
    drafts = extract_preferences(request, draft=draft)
    assert all(item.memory_type != "pace" for item in drafts)
    assert all(item.memory_type != "budget_style" for item in drafts)
    # Interests and explicit requirements are data the user supplied.
    assert {item.memory_type for item in drafts} == {"interest", "requirement"}

    capped = extract_preferences(request, draft=draft, max_items=2)
    assert len(capped) == 2


def test_memory_ids_are_stable_and_whitespace_normalized():
    first = memory_id_for("user-1", "interest", "用户兴趣偏好：美食")
    second = memory_id_for("user-1", "interest", "  用户兴趣偏好：美食  ")
    other_user = memory_id_for("user-2", "interest", "用户兴趣偏好：美食")
    assert first == second
    assert first != other_user
    assert len(first) == 32
    assert memory_id_for("user-1", "requirement", "用户兴趣偏好：美食") != first


def test_recall_query_contains_constraints_and_preferences():
    query = build_recall_query(demo_request())
    for expected in ("Osaka", "Kyoto", "美食", "历史", "轻松", "尽量不折返", "包含本地美食"):
        assert expected in query


def test_validate_user_id():
    assert validate_user_id(" user-1 ") == "user-1"
    assert validate_user_id("  ") is None
    assert validate_user_id(None) is None
    assert validate_user_id("用户_01") == "用户_01"
    for invalid in ("has space", 'quote"', "a" * 65, "slash/name"):
        with pytest.raises(ValueError):
            validate_user_id(invalid)


async def test_memory_service_remember_recall_and_user_scoping():
    store = FakeMemoryStore(score=0.9)
    embeddings = FakeEmbeddings()
    service = UserMemoryService(store, embeddings, top_k=3, min_score=0.35, max_items_per_trip=20)
    request = demo_request()

    written = await service.remember(user_id="user-a", request=request, trip_id="trip-1")
    assert written.stored_count == len(store.items)
    assert written.stored_count > 0
    assert written.warnings == []
    assert all(item.user_id == "user-a" for item in store.items.values())
    assert all(item.source_trip_id == "trip-1" for item in store.items.values())

    # Re-remembering the same request upserts the same preferences (no duplicates).
    count = len(store.items)
    again = await service.remember(user_id="user-a", request=request, trip_id="trip-2")
    assert again.stored_count == count
    assert len(store.items) == count
    assert all(item.source_trip_id == "trip-2" for item in store.items.values())

    recalled = await service.recall(user_id="user-a", request=request)
    assert recalled.warnings == []
    assert len(recalled.items) == min(3, count)
    assert all(item.score == 0.9 for item in recalled.items)
    assert store.search_calls[-1]["user_id"] == "user-a"
    assert store.search_calls[-1]["limit"] == 3

    other_user = await service.recall(user_id="user-b", request=request)
    assert other_user.items == []
    assert await service.list_memories("user-a")
    assert await service.list_memories("user-b") == []

    await service.aclose()
    assert store.closed is True


async def test_memory_service_threshold_filters_low_similarity():
    store = FakeMemoryStore(score=0.1)
    service = UserMemoryService(store, FakeEmbeddings(), top_k=5, min_score=0.35)
    await service.remember(user_id="u", request=demo_request())
    recalled = await service.recall(user_id="u", request=demo_request())
    assert recalled.items == []
    assert recalled.warnings == []


async def test_memory_service_failures_become_warnings():
    store = FakeMemoryStore()
    service = UserMemoryService(store, FakeEmbeddings())
    store.fail_upsert = True
    written = await service.remember(user_id="u", request=demo_request())
    assert written.stored_count == 0
    assert written.warnings and "写入失败" in written.warnings[0]

    store.fail_search = True
    recalled = await service.recall(user_id="u", request=demo_request())
    assert recalled.items == []
    assert recalled.warnings and "检索失败" in recalled.warnings[0]

    no_user = await service.recall(user_id=None, request=demo_request())
    assert no_user.items == [] and no_user.warnings == []
    invalid = await service.remember(user_id="bad id", request=demo_request())
    assert invalid.stored_count == 0
    assert invalid.warnings


async def test_embeddings_client_sends_openai_compatible_request():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        payload = json.loads(request.content)
        assert payload["model"] == "text-embedding-test"
        assert payload["input"] == ["第一段", "第二段"]
        return httpx.Response(
            200,
            json={
                "data": [
                    {"index": 1, "embedding": [0.2, 0.3]},
                    {"index": 0, "embedding": [0.1, 0.2]},
                ]
            },
        )

    provider = OpenAICompatibleEmbeddings(
        model="text-embedding-test",
        api_key="secret-key",
        api_base="https://embed.example/v1",
        transport=httpx.MockTransport(handler),
    )
    vectors = await provider.embed(["第一段", "第二段"])
    assert vectors == [[0.1, 0.2], [0.2, 0.3]]
    assert str(seen[0].url) == "https://embed.example/v1/embeddings"
    assert seen[0].headers["authorization"] == "Bearer secret-key"
    assert await provider.embed([]) == []


async def test_embeddings_client_maps_errors_and_shape_problems():
    def server_error(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={})

    provider = OpenAICompatibleEmbeddings(
        model="m",
        api_key="k",
        api_base="https://embed.example/v1",
        transport=httpx.MockTransport(server_error),
    )
    with pytest.raises(ProviderUnavailableError):
        await provider.embed(["x"])

    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout", request=request)

    provider = OpenAICompatibleEmbeddings(
        model="m",
        api_key="k",
        api_base="https://embed.example/v1",
        transport=httpx.MockTransport(timeout),
    )
    with pytest.raises(ProviderTimeoutError):
        await provider.embed(["x"])

    def bad_shape(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0]}]})

    provider = OpenAICompatibleEmbeddings(
        model="m",
        api_key="k",
        api_base="https://embed.example/v1",
        transport=httpx.MockTransport(bad_shape),
    )
    with pytest.raises(ProviderError):
        await provider.embed(["x", "y"])


class FakeLocalModel:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.fail = False
        self.vectors: list[list[float]] = []

    def embed(self, texts: list[str]):
        self.calls.append(list(texts))
        if self.fail:
            raise RuntimeError("onnx failure")
        return self.vectors or [[1.0, 2.0] for _ in texts]


async def test_local_embeddings_lazy_loads_once_and_validates_output():
    model = FakeLocalModel()
    loads: list[int] = []

    def factory():
        loads.append(1)
        return model

    embedder = LocalEmbeddings(model="fake-local-model", cache_dir="unused", model_factory=factory)
    assert loads == []
    assert await embedder.embed([]) == []
    assert loads == []
    assert await embedder.embed(["第一段", "第二段"]) == [[1.0, 2.0], [1.0, 2.0]]
    assert model.calls[0] == ["第一段", "第二段"]
    assert await embedder.embed(["第三段"]) == [[1.0, 2.0]]
    assert loads == [1]

    model.fail = True
    with pytest.raises(ProviderError):
        await embedder.embed(["失败"])

    bad = FakeLocalModel()
    bad.vectors = [[1.0]]  # two inputs but only one vector
    bad_embedder = LocalEmbeddings(model="bad", model_factory=lambda: bad)
    with pytest.raises(ProviderError):
        await bad_embedder.embed(["a", "b"])


def test_memory_bootstrap_configuration(monkeypatch):
    disabled = Settings(app_env="test", memory_backend="disabled", _env_file=None)
    assert create_memory_service(disabled) is None

    missing_model = Settings(
        app_env="test", memory_backend="milvus", llm_api_key="llm-key", _env_file=None
    )
    with pytest.raises(ConfigurationError):
        create_memory_service(missing_model)

    missing_key = Settings(
        app_env="test",
        memory_backend="milvus",
        embedding_model="embed-model",
        llm_api_key=None,
        embedding_api_key=None,
        _env_file=None,
    )
    with pytest.raises(ConfigurationError):
        create_memory_service(missing_key)

    configured = Settings(
        app_env="test",
        memory_backend="milvus",
        embedding_model="embed-model",
        embedding_api_key="embed-key",
        embedding_api_base="https://embed.example/v1",
        milvus_uri="http://milvus:19530",
        _env_file=None,
    )
    service = create_memory_service(configured)
    assert isinstance(service, UserMemoryService)
    assert service.top_k == configured.memory_top_k

    local = Settings(
        app_env="test",
        memory_backend="milvus",
        embedding_provider="local",
        embedding_model="BAAI/bge-small-zh-v1.5",
        embedding_cache_dir="data/test-fastembed-cache",
        llm_api_key=None,
        embedding_api_key=None,
        _env_file=None,
    )
    local_service = create_memory_service(local)
    assert isinstance(local_service, UserMemoryService)
    assert isinstance(local_service.embedder, LocalEmbeddings)
    assert local_service.embedder.model == "BAAI/bge-small-zh-v1.5"
    assert local_service.embedder.cache_dir == "data/test-fastembed-cache"

    local_missing_model = Settings(
        app_env="test",
        memory_backend="milvus",
        embedding_provider="local",
        llm_api_key=None,
        embedding_api_key=None,
        _env_file=None,
    )
    with pytest.raises(ConfigurationError):
        create_memory_service(local_missing_model)
