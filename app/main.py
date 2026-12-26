"""FastAPI application entry point (`uv run uvicorn app.main:app`)."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from langchain_core.language_models.chat_models import BaseChatModel

from app.api.errors import install_exception_handlers
from app.api.memory_routes import router as memory_router
from app.api.routes import router as trips_router
from app.bootstrap import build_agent_suite, build_core, build_workflow_dependencies
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.llm.factory import configure_langsmith
from app.mcp.runtime import AmapMCPRuntime
from app.memory.bootstrap import create_memory_service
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
    memory_service: Any | None = None,
    mcp_runtime: AmapMCPRuntime | None = None,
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
        runtime: AmapMCPRuntime | None = None
        service_memory: Any | None = None
        try:
            core = build_core(app_settings, provider=provider, llm=llm, log=False)
            runtime = mcp_runtime or AmapMCPRuntime(app_settings)
            await runtime.start(core.registry)
            service_memory = (
                memory_service
                if memory_service is not None
                else create_memory_service(app_settings)
            )
            suite = build_agent_suite(core)
            deps = build_workflow_dependencies(
                core,
                suite,
                event_sink=make_event_sink(repo, bus),
                repository=repo,
                memory=service_memory,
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
            app.state.memory_service = service_memory
            app.state.mcp_runtime = runtime
            yield
        finally:
            if runtime is not None:
                await runtime.aclose()
            if service_memory is not None:
                await service_memory.aclose()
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
    app.include_router(memory_router)

    @app.get("/health", tags=["system"])
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/system/status", tags=["system"])
    async def system_status(request: Request) -> dict[str, Any]:
        """Safe diagnostics for optional MCP and memory integrations (no secrets)."""
        runtime = getattr(request.app.state, "mcp_runtime", None)
        memory = getattr(request.app.state, "memory_service", None)
        mcp_status = (
            runtime.status_dict()
            if runtime is not None
            else {
                "enabled": False,
                "connected": False,
                "available_tools": [],
                "missing_tools": [],
                "warning": None,
            }
        )
        return {
            "mcp": mcp_status,
            "memory": {
                "enabled": memory is not None,
                "backend": app_settings.memory_backend,
            },
        }

    return app


app = create_app()
