"""Logging setup and small redaction helpers."""

from __future__ import annotations

import logging
import os
import re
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
_QUERY_SECRET_RE = re.compile(
    r"(?i)([?&](?:key|api[_-]?key|apikey|token|access_token|secret|password)=)([^&\s'\"]+)"
)
_ENV_SECRET_NAMES = (
    "LLM_API_KEY",
    "OPENAI_API_KEY",
    "AMAP_API_KEY",
    "EMBEDDING_API_KEY",
    "MILVUS_TOKEN",
    "LANGSMITH_API_KEY",
    "LANGCHAIN_API_KEY",
)


def _redact_inline_secrets(text: str, secrets: Iterable[str] | None = None) -> str:
    result = _QUERY_SECRET_RE.sub(r"\1***", text)
    for secret in secrets or ():
        if secret:
            result = result.replace(secret, "***")
    for name in _ENV_SECRET_NAMES:
        value = os.environ.get(name)
        if value:
            result = result.replace(value, "***")
    return result


class SecretRedactionFilter(logging.Filter):
    """Redact secret values and credential query parameters from every log record."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
            redacted = _redact_inline_secrets(message)
            if redacted != message:
                record.msg = redacted
                record.args = ()
        except Exception:  # pragma: no cover - logging must never break the app
            pass
        return True


def configure_logging(level: str = "INFO") -> None:
    """Configure root logging once with a compact, structured-friendly format."""
    root = logging.getLogger()
    if getattr(root, "_tripmate_configured", False):
        return
    handler = logging.StreamHandler(sys.stderr)
    handler.addFilter(SecretRedactionFilter())
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s", datefmt="%Y-%m-%dT%H:%M:%S%z")
    )
    root.addHandler(handler)
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    # HTTP client logs include full request URLs (Amap puts its key in the query string).
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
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
    result = _redact_inline_secrets(text, secrets)
    if len(result) > max_length:
        result = result[:max_length] + "...[truncated]"
    return result
