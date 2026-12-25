"""Tool registry: registration, lookup, availability, and agent-level allowlists."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Sequence

from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, ConfigDict

from app.core.exceptions import DuplicateToolError, ToolNotAllowedError, ToolNotFoundError, ToolUnavailableError

_NAME_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]{1,63}$")


@dataclass(frozen=True)
class ToolSpec:
    """Everything the harness needs to govern one tool."""

    name: str
    description: str
    args_schema: type[BaseModel]
    handler: Callable[[Any], Awaitable[Any] | Any]
    allowed_agents: frozenset[str] | None = None
    timeout_seconds: float | None = None
    max_retries: int | None = None
    tags: tuple[str, ...] = ()
    available: bool = True

    def allowed_for(self, agent_name: str) -> bool:
        return self.allowed_agents is None or agent_name in self.allowed_agents


class ToolRegistry:
    """Central catalog of agent-callable tools. Every execution must resolve here."""

    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec, *, replace: bool = False) -> None:
        if not _NAME_RE.match(spec.name):
            raise ValueError(f"invalid tool name '{spec.name}'")
        if spec.name in self._tools and not replace:
            raise DuplicateToolError(f"Tool '{spec.name}' is already registered.")
        if not (isinstance(spec.args_schema, type) and issubclass(spec.args_schema, BaseModel)):
            raise TypeError("ToolSpec.args_schema must be a Pydantic BaseModel subclass")
        self._tools[spec.name] = spec

    def get(self, name: str) -> ToolSpec:
        try:
            return self._tools[name]
        except KeyError as exc:
            raise ToolNotFoundError(f"Unknown tool '{name}'.") from exc

    def __contains__(self, name: str) -> bool:
        return name in self._tools

    def __len__(self) -> int:
        return len(self._tools)

    def names(self, agent_name: str | None = None, allowed_tools: Sequence[str] | None = None) -> list[str]:
        names: list[str] = []
        for name, spec in self._tools.items():
            if not spec.available:
                continue
            if allowed_tools is not None and name not in allowed_tools:
                continue
            if agent_name is not None and not spec.allowed_for(agent_name):
                continue
            names.append(name)
        return names

    def resolve(
        self, agent_name: str, name: str, allowed_tools: Sequence[str] | None = None
    ) -> ToolSpec:
        """Resolve a tool for an agent: unknown, unavailable, and unauthorized tools are rejected."""
        spec = self.get(name)  # raises ToolNotFoundError
        if allowed_tools is not None and name not in allowed_tools:
            raise ToolNotAllowedError(f"Agent '{agent_name}' is not allowed to use tool '{name}' in this task.")
        if not spec.allowed_for(agent_name):
            raise ToolNotAllowedError(f"Agent '{agent_name}' is not allowed to use tool '{name}'.")
        if not spec.available:
            raise ToolUnavailableError(f"Tool '{name}' is currently unavailable.")
        return spec

    def to_langchain_tools(
        self, agent_name: str, allowed_tools: Sequence[str] | None = None
    ) -> list[BaseTool]:
        """Expose authorized tools to the model. Execution still goes through ToolExecutor."""
        tools: list[BaseTool] = []
        for name, spec in self._tools.items():
            if not spec.available:
                continue
            if allowed_tools is not None and name not in allowed_tools:
                continue
            if not spec.allowed_for(agent_name):
                continue

            async def _unused(_args: Any) -> Any:  # pragma: no cover - schema binding only
                raise RuntimeError("Tool schema binding must not execute tools directly")

            tools.append(
                StructuredTool.from_function(
                    coroutine=_unused,
                    name=spec.name,
                    description=spec.description,
                    args_schema=spec.args_schema,
                )
            )
        return tools

    def metadata(self) -> list[dict[str, Any]]:
        """Serializable metadata for docs/API exposure."""
        return [
            {
                "name": spec.name,
                "description": spec.description,
                "args_schema": spec.args_schema.model_json_schema(),
                "allowed_agents": sorted(spec.allowed_agents) if spec.allowed_agents else None,
                "available": spec.available,
                "timeout_seconds": spec.timeout_seconds,
                "max_retries": spec.max_retries,
            }
            for spec in self._tools.values()
        ]
