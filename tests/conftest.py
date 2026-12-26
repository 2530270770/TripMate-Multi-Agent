from __future__ import annotations

import pytest

from app.bootstrap import AgentSuite, CoreDependencies, build_agent_suite, build_core
from app.core.config import Settings
from app.models.travel import TravelRequest
from tests.helpers import sample_request_data


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        app_env="test",
        log_level="WARNING",
        llm_provider="mock",
        tool_provider="mock",
        max_agent_steps=8,
        max_tool_calls=16,
        max_task_duration_seconds=30.0,
        max_replanning_attempts=2,
        tool_timeout_seconds=2.0,
        tool_max_retries=1,
        tool_retry_backoff_seconds=0.0,
        database_path=str(tmp_path / "tripmate-test.db"),
        checkpoint_backend="memory",
        require_confirmation=False,
        amap_mcp_enabled=False,
        memory_backend="disabled",
    )


@pytest.fixture
def core(settings: Settings) -> CoreDependencies:
    return build_core(settings, log=False)


@pytest.fixture
def suite(core: CoreDependencies) -> AgentSuite:
    return build_agent_suite(core)


@pytest.fixture
def sample_request() -> TravelRequest:
    return TravelRequest.model_validate(sample_request_data())


@pytest.fixture
def api_client(settings: Settings):
    from fastapi.testclient import TestClient

    from app.main import create_app

    app = create_app(settings)
    with TestClient(app) as client:
        yield client
