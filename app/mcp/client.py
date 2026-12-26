"""MCP client runtime: connect to an MCP server, discover tools, invoke them.

Supports the two transports needed by TripMate:

- ``stdio``: spawn the bundled Amap MCP server in a subprocess.
- ``streamable_http``: connect to a hosted MCP endpoint (e.g. the official
  Amap MCP server at https://mcp.amap.com/mcp).

The client is a thin protocol boundary. Discovery happens once at startup;
individual tool calls are serialized through a lock because a single MCP
session multiplexes requests internally but serializing keeps failure modes
predictable and avoids concurrent transport cancellation.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from mcp import ClientSession, types
from mcp.client.session import ConnectionClosedError
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import Settings
from app.core.exceptions import (
    ConfigurationError,
    ProviderError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)

logger = logging.getLogger("tripmate.mcp.client")


class MCPToolInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    description: str = ""
    input_schema: dict[str, Any] = Field(default_factory=dict)


def extract_tool_result(result: Any) -> Any:
    """Turn an MCP ``CallToolResult`` into JSON-serializable data.

    Structured content is preferred. Otherwise text blocks are joined and
    parsed as JSON; non-JSON text is preserved as ``{"text": ...}`` instead of
    being silently discarded.
    """
    structured = getattr(result, "structured_content", None)
    if structured is None:
        structured = getattr(result, "structuredContent", None)
    if structured is not None:
        if isinstance(structured, dict) and set(structured) == {"result"}:
            return structured["result"]
        return structured
    blocks = getattr(result, "content", None) or []
    texts: list[str] = []
    for block in blocks:
        text = getattr(block, "text", None)
        if isinstance(text, str):
            texts.append(text)
    joined = "\n".join(texts).strip()
    if not joined:
        return None
    try:
        return json.loads(joined)
    except json.JSONDecodeError:
        return {"text": joined}


class MCPSessionClient:
    """A connected MCP client session with typed errors and lifecycle management."""

    def __init__(
        self,
        *,
        transport: Literal["stdio", "streamable_http"],
        timeout_seconds: float = 20.0,
        command: str | None = None,
        args: list[str] | None = None,
        env: dict[str, str] | None = None,
        url: str | None = None,
    ) -> None:
        self.transport = transport
        self.timeout_seconds = timeout_seconds
        self._command = command
        self._args = list(args or [])
        self._env = env
        self._url = url
        self._stack: AsyncExitStack | None = None
        self._session: ClientSession | None = None
        self._lock = asyncio.Lock()

    @classmethod
    def from_settings(cls, settings: Settings) -> MCPSessionClient:
        timeout = settings.amap_mcp_timeout_seconds
        if settings.amap_mcp_transport == "stdio":
            api_key = settings.amap_api_key_value
            if not api_key:
                raise ConfigurationError(
                    "AMAP_MCP_TRANSPORT=stdio requires AMAP_API_KEY to be configured."
                )
            repo_root = str(Path(__file__).resolve().parents[2])
            env = dict(os.environ)
            env["AMAP_API_KEY"] = api_key
            env["AMAP_HTTP_TIMEOUT_SECONDS"] = str(settings.amap_http_timeout_seconds)
            env["LOG_LEVEL"] = settings.log_level
            env["PYTHONUTF8"] = "1"
            env["PYTHONIOENCODING"] = "utf-8"
            existing_path = env.get("PYTHONPATH")
            env["PYTHONPATH"] = (
                f"{repo_root}{os.pathsep}{existing_path}" if existing_path else repo_root
            )
            return cls(
                transport="stdio",
                timeout_seconds=timeout,
                command=sys.executable,
                args=["-m", "app.mcp.amap_server"],
                env=env,
            )
        if settings.amap_mcp_transport == "streamable_http":
            url = settings.amap_mcp_url.strip()
            if not url:
                raise ConfigurationError("AMAP_MCP_TRANSPORT=streamable_http requires AMAP_MCP_URL.")
            api_key = settings.amap_api_key_value
            if api_key:
                parts = urlsplit(url)
                query = dict(parse_qsl(parts.query, keep_blank_values=True))
                if not query.get("key"):
                    query["key"] = api_key
                    url = urlunsplit(
                        (parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment)
                    )
            return cls(transport="streamable_http", timeout_seconds=timeout, url=url)
        raise ConfigurationError(f"Unsupported AMAP_MCP_TRANSPORT '{settings.amap_mcp_transport}'.")

    @property
    def connected(self) -> bool:
        return self._session is not None

    async def connect(self) -> None:
        if self._session is not None:
            return
        stack = AsyncExitStack()
        try:
            if self.transport == "stdio":
                if not self._command:
                    raise ConfigurationError("stdio MCP client requires a command.")
                params = StdioServerParameters(
                    command=self._command,
                    args=self._args,
                    env=self._env,
                )
                read_stream, write_stream = await stack.enter_async_context(stdio_client(params))
            else:
                if not self._url:
                    raise ConfigurationError("streamable_http MCP client requires a URL.")
                read_stream, write_stream = await stack.enter_async_context(
                    streamable_http_client(self._url)
                )
            session = await stack.enter_async_context(ClientSession(read_stream, write_stream))
            try:
                await asyncio.wait_for(session.initialize(), timeout=self.timeout_seconds)
            except (asyncio.TimeoutError, TimeoutError) as exc:
                raise ProviderTimeoutError("MCP server initialization timed out.") from exc
            self._stack = stack
            self._session = session
        except BaseException:
            # Closing must run in the same task that opened the transport contexts.
            try:
                await stack.aclose()
            except Exception:  # pragma: no cover - best effort cleanup
                logger.debug("MCP cleanup after failed connect raised", exc_info=True)
            raise

    async def aclose(self) -> None:
        stack, self._stack = self._stack, None
        self._session = None
        if stack is not None:
            try:
                await stack.aclose()
            except Exception:  # pragma: no cover - shutdown is best effort
                logger.warning("MCP client shutdown raised", exc_info=True)

    async def _require_session(self) -> ClientSession:
        if self._session is None:
            await self.connect()
        if self._session is None:  # pragma: no cover - connect raises before this
            raise ProviderUnavailableError("MCP client is not connected.")
        return self._session

    @staticmethod
    def _wrap_error(exc: BaseException, action: str) -> Exception:
        if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
            return ProviderTimeoutError(f"MCP {action} timed out.")
        if isinstance(exc, ConnectionClosedError):
            return ProviderUnavailableError(f"MCP connection closed during {action}.")
        if isinstance(exc, (ConnectionError, OSError)):
            return ProviderUnavailableError(f"MCP transport failed during {action}.")
        if isinstance(exc, MCPError):
            return ProviderError(f"MCP server rejected the {action} request.")
        return ProviderError(f"MCP {action} failed ({type(exc).__name__}).")

    async def list_tools(self) -> list[MCPToolInfo]:
        session = await self._require_session()
        tools: list[MCPToolInfo] = []
        cursor: str | None = None
        try:
            while True:
                params = types.PaginatedRequestParams(cursor=cursor) if cursor else None
                result = await asyncio.wait_for(
                    session.list_tools(params=params), timeout=self.timeout_seconds
                )
                for tool in result.tools:
                    schema = getattr(tool, "input_schema", None)
                    if schema is None:
                        schema = getattr(tool, "inputSchema", None)
                    tools.append(
                        MCPToolInfo(
                            name=tool.name,
                            description=tool.description or "",
                            input_schema=schema if isinstance(schema, dict) else {},
                        )
                    )
                cursor = result.next_cursor
                if not cursor:
                    break
            return tools
        except Exception as exc:
            raise self._wrap_error(exc, "tool discovery") from exc

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        session = await self._require_session()
        async with self._lock:
            try:
                result = await asyncio.wait_for(
                    session.call_tool(
                        name, arguments, read_timeout_seconds=self.timeout_seconds
                    ),
                    timeout=self.timeout_seconds,
                )
            except Exception as exc:
                raise self._wrap_error(exc, f"tool '{name}' call") from exc
        if getattr(result, "is_error", False):
            message = "MCP tool returned an error."
            for block in getattr(result, "content", None) or []:
                text = getattr(block, "text", None)
                if isinstance(text, str) and text.strip():
                    message = f"MCP tool '{name}' returned an error: {text.strip()[:240]}"
                    break
            raise ProviderError(message)
        if not hasattr(result, "content"):
            raise ProviderError(f"MCP tool '{name}' returned an unsupported result type.")
        return extract_tool_result(result)


__all__ = ["MCPSessionClient", "MCPToolInfo", "extract_tool_result"]
