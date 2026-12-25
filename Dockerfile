FROM ghcr.io/astral-sh/uv:0.12.10 AS uv

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

COPY --from=uv /uv /uvx /bin/

WORKDIR /app

COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev

COPY app ./app
COPY frontend ./frontend
COPY README.md ./

ENV PATH="/app/.venv/bin:$PATH" \
    LLM_PROVIDER=mock \
    TOOL_PROVIDER=mock \
    DATABASE_PATH=/data/tripmate.db \
    CHECKPOINT_BACKEND=sqlite \
    CHECKPOINT_PATH=/data/checkpoints.sqlite

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
