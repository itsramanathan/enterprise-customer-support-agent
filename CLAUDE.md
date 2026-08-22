# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

> The context-mode MCP routing rules apply here via the parent `Antern/CLAUDE.md` — they are not repeated in this file.

## What this repository is

An **architecture blueprint** for an Enterprise AI Customer Support Agent, currently between two phases:

- **Phase 1 (design) — complete.** 12 capability modules designed, formalized into 36 ADRs, compiled into TypeScript contracts, and drawn on a tldraw canvas.
- **Phase 2 (implementation) — not started.** `src/modules/`, `src/mocks/`, and `tests/` do not exist yet. Everything under `src/` today is interfaces plus one non-functional skeleton.

Consequence: there is no runnable service. `tsc --noEmit` type-checks declarations only; there is nothing to execute.

## Commands

```bash
npm install                # root: typescript + vitest
npm run typecheck          # tsc --noEmit over src/ and tests/
npm test                   # vitest run (no test files exist yet)
npx vitest run tests/memory.test.ts          # single file
npx vitest run -t "clamps TTL to the ceiling" # single test by name

cd whiteboard && npm install && npm run dev  # tldraw canvas at :5173
cd whiteboard && npm run build               # tsc -b + vite build
cd whiteboard && npm run lint                # oxlint
```

`whiteboard/` is a **separate npm project** with its own `package.json`, `tsconfig`, and `node_modules`. Root and whiteboard installs are independent; installing one does not satisfy the other.

## Architecture

### The 12-capability decomposition

Every artifact in this repo — ADR, contract, epic, canvas page, spec — is indexed by the same 12 capabilities. Execution order follows a topological dependency graph:

```
PHASE 1 FOUNDATION      PHASE 2 CORE RUNTIME   PHASE 3 ORCHESTRATION   PHASE 4 PLATFORM
  Knowledge               Agent Runtime          Action & Tools          Observability
  Memory & State          Interaction Gateway    Agent Coordination      Economics
  Governance & Safety                            Human Collaboration     Platform Engineering
                                                 Evaluation & Improvement
```

Governance & Safety is **cross-cutting**, not a leaf: it gates both the input and output of every other module.

### ADR number → capability

ADRs are numbered by capability block. Nothing in the filename ordering signals this, so the map matters:

| ADRs | Capability | Contract |
|---|---|---|
| 0001–0005 | Knowledge | `IKnowledgeEngine.ts` |
| 0006–0009 | Memory & State | `IMemoryStateStore.ts` |
| 0010–0012 | Agent Runtime | `IAgentRuntime.ts` |
| 0013–0015 | Action & Tools | `IToolRegistry.ts` |
| 0016–0017 | Human Collaboration | *missing* |
| 0018 | Observability | *missing* |
| 0019–0020 | Economics | *missing* |
| 0021–0024 | Governance & Safety | `IGovernanceGuardrail.ts` |
| 0025–0027 | Interaction Gateway | `IInteractionGateway.ts` |
| 0028–0030 | Agent Coordination | `IAgentCoordinator.ts` |
| 0031–0033 | Evaluation & Improvement | `IEvaluationEngine.ts` |
| 0034–0036 | Platform Engineering | `IPlatformRuntime.ts` |

ADRs are **not uniform** — three schemas coexist, and depth predicts implementation-readiness:

| Tier | ADRs | Shape |
|---|---|---|
| Deep (69–108 lines) | 0001–0005, 0021–0027 | Numbered sections, enumerated decision rules naming other modules by contract method. Implementation-ready. |
| Terse (16–19 lines) | 0006–0020 | `## Decision rules` as a single dense paragraph. Constraints are real but under-specified; expect open questions. |
| Medium (44–62) | 0028–0031 | Numbered, decision present, fewer cross-module specifics. |
| Compact (24–25) | 0032–0036 | Only two headings (Context, Consequences) — but the decision rules are nested *inside* the Context section. Decisions exist; grep for "Decision Rules:" or "We choose", not for a heading. |

In every tier, the *decision rules* section is the only enforceable content — it carries concrete constraints (default TTLs, key structures, idempotency requirements, fail-closed defaults). Theoretical sections are expected-loss / information-gain justification, not implementation guidance.

### How the pieces bind

`src/types/domain.ts` holds every shared entity (`UserMessage`, `KnowledgeChunk`, `PolicyDecision`, `AgentPlan`, …). Contracts import from it; modules implement contracts; ADRs constrain module behavior. A module is correct only when it satisfies **both** its contract's type signature and its ADRs' decision rules — the contract alone is not the spec.

`src/pipeline/AgentOrchestratorSkeleton.ts` is the one place the whole system is legible end-to-end: an 8-step single-request trajectory (input guardrail → memory read → intent → retrieve + select → plan → execute → output guardrail → memory write). Read it before any module work — it shows which capability calls which, and in what order.

### The two loops

- `HARNESSED_LOOP.md` — the 12-step **design** protocol that produced the ADRs. Historical; only re-enter it when designing a *new* capability.
- `IMPLEMENTATION_LOOP.md` — the 6-step **Phase 2** protocol, and the operative one: contract + ADR binding → service implementation (Strategy Pattern, env config) → offline mocks in `src/mocks/` → tests in `tests/<component>.test.ts` → OTel + guardrail instrumentation → commit.

Two instrumentation requirements from that loop are easy to miss because they are cross-cutting rather than per-module: OpenTelemetry tracing on key method boundaries (ADR 0018), and routing all outbound text through `IGovernanceGuardrail` (ADR 0021).

## Known documentation drift — verify before trusting

Several completion claims in the docs are not backed by artifacts on disk:

- `LeftOver.md` marks all 12 contracts RESOLVED and names `IHumanCollaboration.ts`, `IObservability.ts`, `IEconomics.ts`. **Those three files do not exist.** 9 of 12 contracts are present.
- ADRs 0032–0036 look decision-less by heading but are not — their decision rules sit inside the Context section. What they actually lack is the rejected-alternatives analysis the deep ADRs carry.
- ADR 0008 (long-term promotion) and ADR 0009 (durable checkpoints) mandate behavior with **no corresponding method on `IMemoryStateStore`**. Implementing Memory & State requires either extending the contract or placing that behavior on the concrete class. Do not silently mutate `src/contracts/` — flag it.
- Doc links point at `/Users/karthi/Desktop/Enterprise Customer Support Agent/…`. Dead paths from an earlier machine; the equivalent files are at the repo root.
- `NEXT_SESSION_HANDOFF.md` claimed a verified 0-error typecheck. No compiler was installed at the time, so that claim was untested — and 14 real errors were present. Re-verify any similar assertion rather than inheriting it.

`docs/specs/` holds six longer capability specs (memory-state, governance-safety, agent-runtime, action-tools, human-collaboration, observability-economics) that predate the ADRs.

## Repository conventions

- **NodeNext ESM.** `"type": "module"` + `"module": "NodeNext"` means relative imports need explicit `.js` extensions in `.ts` source (`from '../types/domain.js'`). Omitting them fails `tsc` and would throw `ERR_MODULE_NOT_FOUND` at runtime.
- **Offline-first tests.** Per IMPLEMENTATION_LOOP Step 3, every mock provider lives in `src/mocks/` and the suite must run with no network or cloud credentials.
- **Deterministic clocks.** TTL and checkpoint behavior (ADRs 0007, 0009) is time-dependent; inject a `now: () => number` rather than calling `Date.now()` inline so expiry is assertable without sleeps.
- **Push is gated.** `origin` is `jkarthi-6666/enterprise-customer-support-agent` while the local git user is `itsramanathan`. Push rights are unconfirmed and the home CLAUDE.md gates publishing to `main`. Batch commits locally; ask before pushing.
