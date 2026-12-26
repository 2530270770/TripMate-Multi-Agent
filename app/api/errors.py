"""Consistent JSON error responses and exception handlers."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.exceptions import (
    ConfigurationError,
    InvalidUserInputError,
    MemoryStoreError,
    TripMateError,
    TripNotFoundError,
    WorkflowStateError,
)

logger = logging.getLogger("tripmate.api")


def error_content(code: str, message: str, *, details: Any = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if details is not None:
        error["details"] = details
    return {"error": error}


def _response(status_code: int, code: str, message: str, *, details: Any = None) -> JSONResponse:
    return JSONResponse(status_code=status_code, content=error_content(code, message, details=details))


def install_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(TripNotFoundError)
    async def _not_found(request: Request, exc: TripNotFoundError) -> JSONResponse:
        return _response(404, exc.code, exc.message)

    @app.exception_handler(WorkflowStateError)
    async def _state_error(request: Request, exc: WorkflowStateError) -> JSONResponse:
        return _response(409, exc.code, exc.message)

    @app.exception_handler(InvalidUserInputError)
    async def _invalid_input(request: Request, exc: InvalidUserInputError) -> JSONResponse:
        return _response(422, exc.code, exc.message)

    @app.exception_handler(ConfigurationError)
    async def _configuration_error(request: Request, exc: ConfigurationError) -> JSONResponse:
        return _response(500, exc.code, exc.message)

    @app.exception_handler(MemoryStoreError)
    async def _memory_error(request: Request, exc: MemoryStoreError) -> JSONResponse:
        logger.warning("memory store request failed: %s", exc.message)
        return _response(503, exc.code, exc.message)

    @app.exception_handler(TripMateError)
    async def _tripmate_error(request: Request, exc: TripMateError) -> JSONResponse:
        return _response(500, exc.code, exc.message)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        details = [
            {
                "loc": list(error.get("loc", ())),
                "msg": error.get("msg", "invalid value"),
                "type": error.get("type", "value_error"),
            }
            for error in exc.errors()
        ]
        return _response(422, "validation_error", "Request validation failed.", details=details)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = "not_found" if exc.status_code == 404 else "http_error"
        return _response(exc.status_code, code, str(exc.detail))

    @app.exception_handler(Exception)
    async def _internal_error(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled API error")
        return _response(500, "internal_error", "Internal server error.")
