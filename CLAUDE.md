# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

> The context-mode MCP routing rules apply here via the parent `Antern/CLAUDE.md` — they are not repeated in this file.

## What this repository is

An **Enterprise AI Customer Support Agent** implementation: a FastAPI +
Postgres backend (`src/enterprise_support_agent/`) and a Next.js frontend
(`frontend/`), built under a git-ledger harness (`.harness/`,
`tools/harness/`) that mechanically validates task records, gate
provenance, and learned-memory records — see `IMPLEMENTATION_LOOP.md` for
the operative development loop and `docs/harness-fix-plan.md` for the
harness's own design rationale.

**Prior life, kept for history only.** This repo began as a pure
**architecture-blueprint** phase: 12 capability modules designed into 36
ADRs (`ADR/`), compiled into TypeScript contracts (`src/contracts/*.ts`),
and drawn on a tldraw canvas (`whiteboard/`) — no runnable service, `tsc
--noEmit` over declarations only. That blueprint content — `LeftOver.md`,
`NEXT_SESSION_HANDOFF.md`, the old `IMPLEMENTATION_LOOP.md` — has been
moved to `tmp/typescript-era/`; none of it describes the code that exists
today. Anything below describes the repository **as it currently is**.
`ADR/` and `BLUEPRINT.md` remain live — the ADRs record real architectural
decisions still being implemented against, and `BLUEPRINT.md` documents
the Python ports-and-adapters layering the backend actually follows (see
`.harness/learned/repo-model/index.yaml` for the authoritative-document
index).

## Commands

```bash
# backend (repo root) — Python, ports-and-adapters
pip install -e '.[dev]'      # or: pip install -e . && pip install pytest httpx mypy pyyaml
pytest -q                    # tests/ (unit/api) — see tests/harness/ and tests/invariants/ too
mypy src                     # static typecheck
python3 -m tools.harness.check      # validates the .harness/ ledger — run before claiming a task done
python3 -m tools.harness.check --write   # also regenerates .harness/learned/evals/README.yaml

# frontend/ — Next.js
cd frontend && npm install
npm run dev                  # dev server
npm run lint                 # eslint
npm run typecheck            # tsc --noEmit
npm run test                 # vitest run

# e2e/ — Playwright, against the live docker-compose stack
docker compose up -d
cd e2e && npx playwright test

# whiteboard/ — separate npm project (tldraw canvas), unrelated to the service
cd whiteboard && npm install && npm run dev   # :5173
cd whiteboard && npm run build                # tsc -b + vite build
```

`whiteboard/` has its own `package.json`/`tsconfig`/`node_modules`,
independent of the root and of `frontend/`. Installing one does not
satisfy the others.

## Architecture

- **Backend** (`src/enterprise_support_agent/`): FastAPI routes under
  `api/routes/`, a `Protocol`-typed repository (`api/repository.py`) over
  asyncpg, Alembic migrations (`migrations/`). See
  `.harness/learned/skills/add-api-route.md` for the concrete route/
  repository pattern this codebase actually follows, and
  `.harness/learned/repo-model/index.yaml` for the full component→files
  map.
- **Frontend** (`frontend/`): Next.js dashboard; session issuance and
  verification live in the **backend** (`api/auth.py`), not the frontend —
  the frontend only checks cookie presence and forwards to the backend for
  verification (see `.harness/learned/repo-model/index.yaml`'s
  `frontend_auth`/`backend_auth` entries).
- **Harness** (`.harness/`, `tools/harness/`): a task ledger
  (`.harness/tasks/TASK-*.yaml`, schema in `SCHEMA.yaml`) plus a learned-
  memory store (`.harness/learned/`: experiences, invariants, skills,
  repo-model) that `tools/harness/check.py` validates mechanically —
  schema conformance, status-gate entailment, proof liveness, doc pointers,
  kickoff/ledger consistency. See `IMPLEMENTATION_LOOP.md` for how a task
  moves through this system end to end, and `docs/harness-fix-plan.md` for
  why each check exists.
- **Design history**: `ADR/` (36 architectural decisions from the design
  phase, still binding), `docs/specs/` (six longer capability specs that
  predate the ADRs), `HARNESSED_LOOP.md` (the historical 12-step design
  protocol that produced the ADRs — re-enter only when designing a
  genuinely new capability, not for implementation work).

## Known documentation drift — verify before trusting

- `tmp/typescript-era/LeftOver.md` and `tmp/typescript-era/
  NEXT_SESSION_HANDOFF.md` are stale completion claims from the blueprint
  phase (unverified typecheck claims, contract files that were never
  written) — historical, not to be trusted or re-verified against current
  code.
- Some ADR doc links point at `/Users/karthi/Desktop/Enterprise Customer
  Support Agent/…`, a path from an earlier machine; the equivalent files
  are at this repo's root.
- `.harness/checkpoints.md` and root `checkpoint.md` are two **separate**
  series (harness-era sessions vs. the Phase-1/TypeScript-era design
  log) — do not treat one as continuing the other.
- Before trusting any completion claim in `.harness/` (a task's `status`,
  an invariant's `proof_status`), run `python3 -m tools.harness.check` —
  it is the mechanical check, not documentation prose.

## Repository conventions

- **Offline-first tests.** Backend tests run with no network/cloud
  credentials by default; anything requiring real infra is tagged
  (see `proof_kind: infra` in `.harness/learned/invariants/` and
  `docs/harness-fix-plan.md`'s M8).
- **Env-backed config, never hardcoded literals** (`api/config.py`).
- **Connections-per-call is a Phase 0/1 note, not a durable rule.** See the
  Applicability section of `.harness/learned/skills/add-api-route.md` —
  this exact simplification generated a real TOCTOU defect once a route
  needed atomicity it didn't declare.
- **Push is gated — by policy, not by access.** `origin` is
  `itsramanathan/enterprise-customer-support-agent`, the repository owner's own
  GitHub, and the local git user matches it. Push rights are NOT in question. What
  gates publishing is the home CLAUDE.md rule that commits and pushes happen only
  when the owner asks. Batch commits locally; ask before pushing.
  (An earlier version of this line named `jkarthi-6666` and called push rights
  unconfirmed. That was stale and was repeated back to the owner several times as
  the reason for not pushing — the wrong reason for a correct action. Verify
  `git remote -v` rather than trusting this paragraph.)
