"""Logging setup and small redaction helpers."""

from __future__ import annotations

import logging
import os
import sys
from typing import Any, Iterable

_SENSITIVE_KEYS = (
    "api_key",
    "apikey",
    "authorization",
    "password",
    "secret",
    "token",
    "cookie",
    "credential",
)


def configure_logging(level: str = "INFO") -> None:
    """Configure root logging once with a compact, structured-friendly format."""
    root = logging.getLogger()
    if getattr(root, "_tripmate_configured", False):
        return
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s", datefmt="%Y-%m-%dT%H:%M:%S%z")
    )
    root.addHandler(handler)
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    root._tripmate_configured = True  # type: ignore[attr-defined]


def redact_mapping(mapping: dict[str, Any] | None, max_length: int = 300) -> dict[str, Any]:
    """Return a shallow copy safe for logs: sensitive keys redacted, values truncated."""
    if not mapping:
        return {}
    redacted: dict[str, Any] = {}
    for key, value in mapping.items():
        lowered = str(key).lower()
        if any(token in lowered for token in _SENSITIVE_KEYS):
            redacted[key] = "***"
        else:
            text = repr(value)
            redacted[key] = text if len(text) <= max_length else text[:max_length] + "...[truncated]"
    return redacted


def redact_text(text: str, secrets: Iterable[str] | None = None, max_length: int = 1000) -> str:
    """Redact known secret values and truncate text for safe logging."""
    result = text
    for secret in secrets or ():
        if secret:
            result = result.replace(secret, "***")
    env_secret = os.environ.get("LLM_API_KEY")
    if env_secret:
        result = result.replace(env_secret, "***")
    if len(result) > max_length:
        result = result[:max_length] + "...[truncated]"
    return result
