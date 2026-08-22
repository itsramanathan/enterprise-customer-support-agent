# Build context: ./frontend (Next.js 16 + TypeScript). Verified against the
# actual frontend source: standard "build"/"start" scripts (no "typecheck"
# script — CI runs `tsc --noEmit` directly), and Node 20.18.1 builds and runs
# it without issue (confirmed by an actual `docker compose up --build`).
FROM node:20.18.1-slim AS base

# curl backs the container healthcheck; nothing else is added.
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY package.json package-lock.json* ./
RUN npm ci

COPY . .
RUN npm run build

EXPOSE 3000

CMD ["npm", "start"]
