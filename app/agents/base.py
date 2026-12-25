"""Small shared helpers for agents."""

from __future__ import annotations

from uuid import uuid4


def make_run_id(prefix: str, agent: str) -> str:
    return f"{prefix}:{agent}:{uuid4().hex[:8]}"
