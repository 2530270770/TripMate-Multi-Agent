"""Read-only API for inspecting long-term user preference memory."""

from __future__ import annotations

from fastapi import APIRouter, Query, Request

from app.memory.models import USER_ID_PATTERN, MemoryListResponse

router = APIRouter(prefix="/api/memories", tags=["memory"])


@router.get("", response_model=MemoryListResponse)
async def list_memories(
    request: Request,
    user_id: str = Query(
        ...,
        min_length=1,
        max_length=64,
        pattern=USER_ID_PATTERN,
        description="User identifier whose stored preferences should be listed",
    ),
) -> MemoryListResponse:
    """List stored preferences for a user; returns enabled=false when memory is disabled."""
    service = getattr(request.app.state, "memory_service", None)
    if service is None:
        return MemoryListResponse(enabled=False)
    items = await service.list_memories(user_id, limit=100)
    return MemoryListResponse(enabled=True, items=items)
