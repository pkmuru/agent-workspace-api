# syntax=docker/dockerfile:1

# ---- Build stage: the locked dependencies, installed into /app/.venv ----
FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.7 /uv /bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-dev

# ---- Runtime stage ----
FROM python:3.12-slim AS runtime
WORKDIR /app
# Run as non-root
RUN useradd --system --no-create-home app
COPY --from=build /app/.venv /app/.venv
COPY alembic.ini ./
COPY migrations ./migrations
COPY app ./app
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
USER app
EXPOSE 8000
# Configuration comes from the environment (see .env.example).
# Migrations are a separate step with the same image:  alembic upgrade head
CMD ["fastapi", "run", "app/main.py", "--port", "8000"]
