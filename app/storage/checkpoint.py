"""LangGraph checkpointer factory.

Uses LangGraph's supported checkpointers (no custom graph checkpoint engine).
`memory` is process-local; `sqlite` persists workflow state across restarts.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import MemorySaver

from app.core.config import Settings
from app.core.exceptions import ConfigurationError


@dataclass
class CheckpointerHandle:
    saver: BaseCheckpointSaver
    close_callback: Callable[[], Awaitable[None]] | None = None

    async def aclose(self) -> None:
        if self.close_callback is not None:
            await self.close_callback()


async def create_checkpointer(settings: Settings) -> CheckpointerHandle:
    backend = settings.checkpoint_backend
    if backend == "memory":
        return CheckpointerHandle(MemorySaver())
    if backend == "sqlite":
        try:
            import aiosqlite
            from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
        except ImportError as exc:  # pragma: no cover - declared dependency
            raise ConfigurationError(
                "CHECKPOINT_BACKEND=sqlite requires the 'langgraph-checkpoint-sqlite' and 'aiosqlite' packages."
            ) from exc
        path = Path(settings.checkpoint_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        connection = await aiosqlite.connect(str(path))
        saver = AsyncSqliteSaver(connection)
        await saver.setup()

        async def _close() -> None:
            await connection.close()

        return CheckpointerHandle(saver=saver, close_callback=_close)
    raise ConfigurationError(
        f"Unsupported CHECKPOINT_BACKEND '{backend}'. Use 'memory' or 'sqlite'."
    )
