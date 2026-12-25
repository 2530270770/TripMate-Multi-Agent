"""FastAPI application entry point (`uv run uvicorn app.main:app`)."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from langchain_core.language_models.chat_models import BaseChatModel

from app.api.errors import install_exception_handlers
from app.api.routes import router as trips_router
from app.bootstrap import build_agent_suite, build_core, build_workflow_dependencies
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.llm.factory import configure_langsmith
from app.observability.events import EventBus, make_event_sink
from app.orchestration.graph import build_travel_graph
from app.orchestration.runner import WorkflowRunner
from app.services.trip_service import TripService
from app.storage.checkpoint import create_checkpointer
from app.storage.repository import SQLiteTripRepository


def create_app(
    settings: Settings | None = None,
    *,
    provider: Any | None = None,
    llm: BaseChatModel | None = None,
    repository: SQLiteTripRepository | None = None,
) -> FastAPI:
    """Build the FastAPI app with per-app dependencies (useful for tests)."""
    app_settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        configure_logging(app_settings.log_level)
        configure_langsmith(app_settings)
        owns_repository = repository is None
        repo = repository or SQLiteTripRepository(app_settings.database_path)
        checkpointer_handle = await create_checkpointer(app_settings)
        bus = EventBus()
        try:
            core = build_core(app_settings, provider=provider, llm=llm, log=False)
            suite = build_agent_suite(core)
            deps = build_workflow_dependencies(
                core,
                suite,
                event_sink=make_event_sink(repo, bus),
                repository=repo,
            )
            graph = build_travel_graph(deps, checkpointer=checkpointer_handle.saver)
            runner = WorkflowRunner(
                graph,
                default_require_confirmation=app_settings.require_confirmation,
            )
            service = TripService(repo, runner, bus, app_settings)
            app.state.trip_service = service
            app.state.repository = repo
            app.state.event_bus = bus
            app.state.checkpointer_handle = checkpointer_handle
            yield
        finally:
            await checkpointer_handle.aclose()
            if owns_repository:
                repo.close()

    app = FastAPI(
        title="TripMate API",
        version="0.6.0",
        description=(
            "Multi-agent trip planning with LangGraph, deterministic validation, "
            "bounded replanning, checkpoint/resume, and SQLite persistence. "
            "Travel research defaults to live open-data providers; source provenance and unavailable facts are exposed explicitly."
        ),
        lifespan=lifespan,
    )
    install_exception_handlers(app)
    app.include_router(trips_router)

    @app.get("/health", tags=["system"])
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
