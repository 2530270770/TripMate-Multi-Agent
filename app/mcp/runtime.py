"""Lifecycle manager that registers Amap MCP tools with the Harness at startup."""

from __future__ import annotations

import logging
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.core.config import Settings
from app.core.exceptions import ConfigurationError
from app.harness.tool_registry import ToolRegistry
from app.mcp.client import MCPSessionClient
from app.mcp.tools import AMAP_MCP_TOOL_NAMES, build_mcp_tool_specs
from app.tools.research_tools import RESEARCH_AGENTS

logger = logging.getLogger("tripmate.mcp.runtime")


class MCPRuntimeStatus(BaseModel):
    """Safe, serializable MCP availability summary for diagnostics."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    connected: bool = False
    available_tools: list[str] = Field(default_factory=list)
    missing_tools: list[str] = Field(default_factory=list)
    warning: str | None = None


class AmapMCPRuntime:
    """Owns the MCP session and exposes its status; failures degrade explicitly."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._client: MCPSessionClient | None = None
        self.status = MCPRuntimeStatus(enabled=settings.amap_mcp_enabled)

    async def start(self, registry: ToolRegistry) -> MCPRuntimeStatus:
        if not self.settings.amap_mcp_enabled:
            self.status = MCPRuntimeStatus(enabled=False)
            return self.status
        wanted = list(dict.fromkeys(self.settings.amap_tool_names))
        client: MCPSessionClient | None = None
        try:
            client = MCPSessionClient.from_settings(self.settings)
            await client.connect()
            discovered = await client.list_tools()
            by_name = {tool.name: tool for tool in discovered}
            selected = [
                tool
                for tool in discovered
                if tool.name in AMAP_MCP_TOOL_NAMES and tool.name in wanted
            ]
            missing = [name for name in wanted if name not in by_name]
            if not selected:
                await client.aclose()
                warning = "已启用高德 MCP，但服务未提供任何受支持的已配置工具。"
                self.status = MCPRuntimeStatus(
                    enabled=True,
                    connected=False,
                    missing_tools=missing,
                    warning=warning,
                )
                logger.warning(warning)
                return self.status
            specs = build_mcp_tool_specs(
                client,
                selected,
                allowed_agents=RESEARCH_AGENTS,
                supported_names=AMAP_MCP_TOOL_NAMES,
            )
            for spec in specs:
                registry.register(spec)
            warning = (
                f"高德 MCP 服务未提供以下工具：{', '.join(missing)}。" if missing else None
            )
            self._client = client
            self.status = MCPRuntimeStatus(
                enabled=True,
                connected=True,
                available_tools=[spec.name for spec in specs],
                missing_tools=missing,
                warning=warning,
            )
            if warning:
                logger.warning(warning)
            logger.info("Registered MCP tools: %s", ", ".join(self.status.available_tools))
            return self.status
        except ConfigurationError as exc:
            if client is not None:
                await client.aclose()
            self.status = MCPRuntimeStatus(enabled=True, connected=False, warning=exc.message)
            logger.warning("Amap MCP is not configured correctly: %s", exc.message)
            return self.status
        except Exception as exc:  # startup must not crash the planning service
            if client is not None:
                await client.aclose()
            warning = f"高德 MCP 工具不可用（{type(exc).__name__}），本次运行不会调用 MCP 工具。"
            self.status = MCPRuntimeStatus(
                enabled=True,
                connected=False,
                missing_tools=wanted,
                warning=warning,
            )
            logger.warning("Failed to start Amap MCP runtime: %s", type(exc).__name__, exc_info=True)
            return self.status

    async def aclose(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            await client.aclose()

    def status_dict(self) -> dict[str, Any]:
        return self.status.model_dump(mode="json")


__all__ = ["AmapMCPRuntime", "MCPRuntimeStatus"]
