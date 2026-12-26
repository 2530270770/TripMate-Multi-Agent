"""Composition root: build providers, harness, and agents from settings."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

from langchain_core.language_models.chat_models import BaseChatModel

from app.agents.planner import PlannerAgent
from app.agents.research import ResearchAgent
from app.agents.reviewer import ReviewerAgent
from app.agents.supervisor import SupervisorAgent
from app.agents.travel_agent import TravelAgent
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.harness.agent_executor import AgentExecutor
from app.harness.middleware import LoggingMiddleware, MiddlewareChain
from app.harness.tool_executor import ToolExecutor
from app.harness.tool_registry import ToolRegistry
from app.llm.factory import configure_langsmith, create_chat_model
from app.orchestration.dependencies import EventSink, WorkflowDependencies
from app.services.providers import TravelDataProvider, create_travel_provider
from app.tools.research_tools import build_tool_registry


@dataclass
class CoreDependencies:
    settings: Settings
    llm: BaseChatModel
    provider: TravelDataProvider
    registry: ToolRegistry
    middleware: MiddlewareChain
    tool_executor: ToolExecutor
    agent_executor: AgentExecutor


@dataclass
class AgentSuite:
    supervisor: SupervisorAgent
    research: ResearchAgent
    planner: PlannerAgent
    reviewer: ReviewerAgent
    travel_agent: TravelAgent


def build_core(
    settings: Settings | None = None,
    *,
    provider: TravelDataProvider | None = None,
    llm: BaseChatModel | None = None,
    extra_middleware: Sequence[Any] | None = None,
    log: bool = True,
) -> CoreDependencies:
    settings = settings or get_settings()
    if log:
        configure_logging(settings.log_level)
        configure_langsmith(settings)
    model = llm or create_chat_model(settings)
    data_provider = provider or create_travel_provider(settings)
    registry = build_tool_registry(data_provider)
    middleware = MiddlewareChain([LoggingMiddleware(), *(extra_middleware or [])])
    tool_executor = ToolExecutor(
        registry,
        middleware=middleware,
        default_timeout_seconds=settings.tool_timeout_seconds,
        default_max_retries=settings.tool_max_retries,
        retry_backoff_seconds=settings.tool_retry_backoff_seconds,
    )
    agent_executor = AgentExecutor(
        model,
        registry,
        tool_executor,
        middleware=middleware,
        default_max_steps=settings.max_agent_steps,
        default_max_tool_calls=settings.max_tool_calls,
        default_max_duration_seconds=settings.max_task_duration_seconds,
        default_max_replanning_attempts=settings.max_replanning_attempts,
        max_model_call_seconds=settings.llm_request_timeout_seconds,
    )
    return CoreDependencies(
        settings=settings,
        llm=model,
        provider=data_provider,
        registry=registry,
        middleware=middleware,
        tool_executor=tool_executor,
        agent_executor=agent_executor,
    )


def build_agent_suite(core: CoreDependencies) -> AgentSuite:
    settings = core.settings
    max_context = settings.max_context_chars
    supervisor = SupervisorAgent(core.agent_executor, max_context_chars=max_context)
    # Research tool loops follow the configured agent step budget; real models with
    # MCP + provider tools often need more than the old fixed 4-step cap to summarize.
    research = ResearchAgent(
        core.agent_executor, max_context_chars=max_context, max_steps=settings.max_agent_steps
    )
    planner = PlannerAgent(
        core.agent_executor,
        # Planning needs only a compact candidate shortlist; keeping this much
        # smaller than the general agent context reduces real-LLM latency.
        max_context_chars=(
            max_context if settings.llm_provider == "mock" else min(max_context, 16000)
        ),
        enable_transport_estimates=(settings.tool_provider == "mock"),
        max_output_tokens=settings.planner_max_output_tokens,
    )
    reviewer = ReviewerAgent(
        core.agent_executor,
        max_context_chars=(
            max_context if settings.llm_provider == "mock" else min(max_context, 12000)
        ),
        model_name=settings.llm_model_name,
    )
    travel_agent = TravelAgent(supervisor, research, planner, reviewer)
    return AgentSuite(
        supervisor=supervisor,
        research=research,
        planner=planner,
        reviewer=reviewer,
        travel_agent=travel_agent,
    )


def build_workflow_dependencies(
    core: CoreDependencies,
    suite: AgentSuite,
    *,
    event_sink: EventSink | None = None,
    hitl_enabled: bool = False,
    require_confirmation: bool | None = None,
    repository: Any | None = None,
    memory: Any | None = None,
) -> WorkflowDependencies:
    return WorkflowDependencies(
        settings=core.settings,
        supervisor=suite.supervisor,
        research=suite.research,
        planner=suite.planner,
        reviewer=suite.reviewer,
        event_sink=event_sink,
        hitl_enabled=hitl_enabled,
        require_confirmation=(
            core.settings.require_confirmation if require_confirmation is None else require_confirmation
        ),
        repository=repository,
        memory=memory,
    )
