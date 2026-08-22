# Build context: repo root (needs pyproject.toml + src/ + alembic.ini +
# migrations/). One image serves both the `app` service (uvicorn) and the
# one-shot `migrate` service (alembic + seed) in docker-compose.yml, so both
# the ASGI app and the alembic config must be present.
FROM python:3.12.7-slim AS base

# curl backs the container healthcheck; nothing else is added.
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY pyproject.toml ./
COPY src ./src
COPY alembic.ini ./
COPY migrations ./migrations

RUN pip install --no-cache-dir .

EXPOSE 8000

CMD ["uvicorn", "enterprise_support_agent.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
