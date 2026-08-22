# BLUEPRINT — Python Architecture for the Enterprise AI Customer Support Agent

Status: design document. No implementation code. Written after the TypeScript codebase was
deleted; this is the Python replacement design, derived from `docs/COMPONENT_INVENTORY.md`,
`docs/COMPONENT_CONNECTIONS.md`, `ADR/0001-0036`, and `ROADMAP.md`. It contains no
priority or sequencing recommendation — that decision is reserved by the user.

---

## 1. Architectural style

**Decision: ports-and-adapters (hexagonal architecture), with `typing.Protocol` ports and
one adapter package per component.**

The original TypeScript design was already contract-first: 9 of the 12 components shipped a
`src/contracts/*.ts` interface, and `docs/COMPONENT_CONNECTIONS.md` is literally a directed
graph of port calls between components (`IKnowledgeEngine.retrieveCandidates`,
`IGovernanceGuardrail.evaluatePolicy`, etc.). ADR 0004 already writes its chunking/embedding
abstractions as Python `Protocol` classes. Choosing hexagonal is not inventing a style — it is
naming the one the ADRs already assume, so this section still evaluates it against two real
alternatives rather than treating it as predetermined.

**Rejected: layered architecture (presentation → application → domain → infrastructure).**
Layering assumes a single top-to-bottom call direction. This system's cross-cutting
components — Governance & Safety, Economics, Observability — do not sit in one layer; per
`docs/COMPONENT_CONNECTIONS.md` §3 they "touch every request but sit outside the
orchestrator's own call sequence." Governance is called from Interaction, Agent Runtime,
Action & Tools, and Agent Coordination alike (ADR 0021, 0023). A layered tree would force
these into either a shared "cross-cutting layer" (which is just ports-and-adapters with
extra ceremony) or duplicated per-layer copies. Rejected: it cannot express the graph that
already exists.

**Rejected: event-driven-first (message bus as the primary integration mechanism).** The
8-step request trajectory in `docs/COMPONENT_CONNECTIONS.md` §1 is a synchronous call chain
(`handleUserRequest` → guardrail → memory → intent → knowledge → plan → execute → guardrail
→ memory) with a hard user-facing latency budget. Building a bus for that path buys
infrastructure the walking skeleton does not need yet, and every synchronous port call would
still need a request/response shape sitting on top of the bus — i.e., the port contract,
just indirected. The async edges that already exist in the design — `runNightlyBatchSync`
(ADR 0003), `publishConflictEvent` (ADR 0001), `recordShadowSample` (ADR 0031), delegation to
Agent Coordination (ADR 0028) — are exactly the edges that graduate to a bus at scale (§4,
Stage 3). Event-driven-first would apply that treatment uniformly on day one, which is
premature for a single-process walking skeleton. Rejected: it optimizes for a scale the
component doesn't yet operate at, and the edges that need it are already identifiable
without it.

Ports-and-adapters wins because the seam it creates — a `Protocol` port called by the
orchestrator, satisfied by an in-process adapter today — is precisely the seam that lets the
same call become a network call later without touching the orchestrator or the port
signature. That seam is elaborated in §4.

---

## 2. Design pattern per component

One row per capability module (`docs/COMPONENT_INVENTORY.md` §1–12). "Plain module" means:
a function or small class with no named pattern, because none is warranted — imposing one
would be an abstraction without concrete need, which the anti-slop rules forbid.

| # | Component | Pattern | Motivating ADR | Note |
|---|---|---|---|---|
| 1 | Knowledge | Strategy (chunking) + Strategy (embedding) | ADR 0004 | Two independent strategy axes, per the ADR's own `ChunkingStrategy`/`EmbeddingProvider` Protocols. Conflict resolution (ADR 0001) is a scoring function inside the port, not a separate pattern. |
| 2 | Memory & State | Plain module (repository-shaped port, no pattern) | ADR 0005–0009 | A CRUD-shaped store behind one Protocol. Imposing Repository-as-a-named-pattern here adds a label, not behavior; the port itself already is the abstraction. |
| 3 | Agent Runtime | Mediator (the orchestrator itself) | ADR 0010–0012 | The orchestrator (backed by the `agent_runtime` port group) coordinates Knowledge, Memory, Governance, Action & Tools without those components referencing each other directly — textbook Mediator. |
| 4 | Action & Tools | Registry (tool registry) + two-phase commit (execution) | ADR 0014, ADR 0015 | Two distinct concerns in one component: `ToolRegistry` is a signed, versioned lookup (Registry); `ToolExecutor.execute_tool` is prepare/confirm/verify (2PC), not the same pattern. |
| 5 | Governance & Safety | Chain of Responsibility (guardrail cascade) | ADR 0021 | Input → dialog → execution → output rails, each rail short-circuiting on a fail-closed verdict, is CoR by definition. `evaluatePolicy` (ADR 0023) is a plain function call into this chain's execution rail, not a separate pattern. |
| 6 | Interaction & Channel Gateway | Strategy (`ChannelAdapter` per channel) | ADR 0026 | Five baseline adapters per ADR 0026 rule 2 — Web, Email, SMS, Voice, Slack — each selected by factory, explicitly modeled on the ADR 0004 strategy precedent (ADR 0026 §5 cites it directly). |
| 7 | Agent Coordination | Plain module (deterministic capability router, no pattern) | ADR 0028 | A router is a dispatch table keyed by capability schema, not a named GoF pattern; ADR 0028 explicitly rejects free-form dynamic spawn, which rules out any pattern implying dynamic instantiation (e.g., Factory-of-agents). |
| 8 | Human Collaboration | Plain module (queue + state machine, no pattern) | ADR 0016–0017 | A durable priority queue with SLA timers and a lease-based handoff record. No contract file existed in the TS version either (`docs/COMPONENT_INVENTORY.md` §8) — ports are derived from the spec, see §5. |
| 9 | Evaluation & Improvement | Strategy (shadow variant execution) | ADR 0031 | Control vs. candidate is the same shape as ADR 0004's strategy swap: two interchangeable implementations scored against the same interface. ADR 0032/0033 extend this with a golden-suite runner and a failure-clustering step — both are additional behavior on the same shadow-harness port, not new patterns (see §7 on the 0032–0036 discrepancy). |
| 10 | Observability | Plain module (sink, no pattern) | ADR 0018 | Receives trace/audit events and ships them. No contract file existed in the TS version; port derived from spec (§5). |
| 11 | Economics | Plain module (budget gate, no pattern) | ADR 0019–0020 | A reservation check and a cache lookup. No contract file existed in the TS version; port derived from spec (§5). |
| 12 | Platform Engineering | Plain module (health/snapshot facade, no pattern) | ADR 0034–0036 | `PlatformRuntime` is a thin facade over infrastructure operations (health, snapshot, restore); the infrastructure decisions themselves (K8s, Redis, GitOps) are deployment configuration, not application code patterns (§7). |

---

## 3. Package tree

Repo root already holds `ADR/`, `docs/`, `whiteboard/`, and the planning markdown files
(`ROADMAP.md`, `checkpoint.md`, etc.) — those are untouched. This section adds `pyproject.toml`,
`src/`, and `tests/` alongside them; there is no extra project-name wrapper directory.

All ports below are **synchronous** (`def`, not `async def`) — see §5 for the trade-off this
decision resolves.

```
(repo root)
├── ADR/                                # existing — unchanged
├── docs/                               # existing — unchanged
├── whiteboard/                         # existing — unchanged
├── ROADMAP.md, checkpoint.md, ...       # existing — unchanged
├── BLUEPRINT.md                        # this document
├── pyproject.toml                      # stdlib-only for the skeleton; no dependency pins yet; src-layout (see §5)
├── src/
│   └── enterprise_support_agent/
│       ├── __init__.py
│       ├── domain/                     # shared value types, frozen dataclasses, no behavior
│       │   ├── __init__.py
│       │   ├── messages.py             # UserMessage, ChannelEnvelope, AgentIntent
│       │   ├── knowledge.py            # KnowledgeChunk, ContextSelectionResult, ChunkingOptions
│       │   ├── memory.py               # SessionTurn, UserProfileMemory
│       │   ├── plans.py                # AgentPlan, ToolResult, DelegationTask, SpecialistResult
│       │   └── governance.py           # GuardrailCheckResult, PolicyEvaluationRequest, PolicyDecision
│       ├── ports/                      # typing.Protocol interfaces — ONE per component boundary
│       │   ├── __init__.py
│       │   ├── knowledge_engine.py     # KnowledgeEngine: retrieve_candidates, select_context, run_nightly_batch_sync (was IKnowledgeEngine.ts)
│       │   ├── memory_state_store.py   # MemoryStateStore: get/append conversation, profile, working memory (was IMemoryStateStore.ts)
│       │   ├── agent_runtime.py        # IntentClassifier, Planner, AgentHarness Protocols (was IAgentRuntime.ts)
│       │   ├── tool_registry.py        # ToolRegistry, ToolExecutor (was IToolRegistry.ts)
│       │   ├── governance_guardrail.py # GovernanceGuardrail: verify_input/output, evaluate_policy (was IGovernanceGuardrail.ts)
│       │   ├── interaction_gateway.py  # ChannelAdapter, InteractionGateway (was IInteractionGateway.ts)
│       │   ├── agent_coordinator.py    # AgentCoordinator: route, collect, arbitrate (was IAgentCoordinator.ts)
│       │   ├── human_collaboration.py  # ApprovalQueue, HandoffGateway — derived, no TS contract ever existed for this module
│       │   ├── evaluation_engine.py    # EvaluationEngine: record_shadow_sample, score, promotion_gate (was IEvaluationEngine.ts)
│       │   ├── observability_sink.py   # TelemetrySink — derived, no TS contract ever existed for this module
│       │   ├── economics_gate.py       # BudgetGate, SemanticCache — derived, no TS contract ever existed for this module
│       │   └── platform_runtime.py     # PlatformRuntime: get_health, snapshot/restore (was IPlatformRuntime.ts)
│       ├── adapters/                   # concrete implementations of the ports above, one dir per component
│       │   ├── knowledge/
│       │   │   ├── chunking_fixed_window.py     # Strategy: FixedWindowChunkingStrategy (ADR 0004 default)
│       │   │   ├── embedding_managed_platform.py # Strategy: ManagedPlatformEmbeddingProvider (ADR 0004 default)
│       │   │   └── in_memory_knowledge_engine.py # stub KnowledgeEngine for the walking skeleton
│       │   ├── memory/
│       │   │   └── in_memory_store.py            # stub MemoryStateStore, dict-backed
│       │   ├── agent_runtime/
│       │   │   ├── intent_classifier.py          # stub IntentClassifier
│       │   │   ├── planner.py                    # stub Planner
│       │   │   └── harness.py                    # stub AgentHarness
│       │   ├── action_tools/
│       │   │   ├── registry.py                   # Registry: signed/versioned tool lookup (ADR 0014)
│       │   │   └── two_phase_executor.py         # 2PC: prepare/confirm/validate_side_effect (ADR 0015)
│       │   ├── governance/
│       │   │   ├── rails/
│       │   │   │   ├── input_rail.py             # CoR link 1 (ADR 0021)
│       │   │   │   ├── dialog_rail.py            # CoR link 2
│       │   │   │   ├── execution_rail.py         # CoR link 3 — calls evaluate_policy
│       │   │   │   └── output_rail.py            # CoR link 4
│       │   │   └── guardrail_cascade.py          # chains the four rails, fail-closed default
│       │   ├── interaction/
│       │   │   ├── web_chat_adapter.py           # Strategy per ADR 0026
│       │   │   ├── email_adapter.py
│       │   │   ├── sms_adapter.py
│       │   │   ├── voice_adapter.py
│       │   │   ├── slack_adapter.py
│       │   │   └── gateway.py                    # InteractionGateway: ingest/deliver/resolve_session
│       │   ├── coordination/
│       │   │   └── capability_router.py          # deterministic router, depth-capped at 2 (ADR 0028)
│       │   ├── human_collaboration/
│       │   │   └── in_memory_approval_queue.py   # stub queue, derived port (ADR 0016-0017)
│       │   ├── evaluation/
│       │   │   └── shadow_harness.py             # Strategy: control vs. candidate execution (ADR 0031)
│       │   ├── observability/
│       │   │   └── stdout_sink.py                # stub TelemetrySink — prints trace events
│       │   ├── economics/
│       │   │   └── in_memory_budget_gate.py      # stub budget/reservation check
│       │   └── platform/
│       │       └── local_platform_runtime.py     # stub health/snapshot facade
│       ├── orchestrator.py             # Mediator: the 8-step handle_user_request trajectory
│       ├── composition_root.py         # THE scaling seam — see §4. Wires ports to adapters for this process.
│       ├── trace.py                    # shared trace-event helper — see §6
│       └── demo.py                     # python -m enterprise_support_agent.demo — see §6 (single module, no subpackage)
└── tests/
    └── test_orchestrator_trajectory.py # asserts the 8-step trace is emitted in order
```

**Beginner path**: fill in `adapters/knowledge/in_memory_knowledge_engine.py`,
`adapters/memory/in_memory_store.py`, `adapters/agent_runtime/*.py`, and
`adapters/governance/guardrail_cascade.py` with real logic, leave every other adapter as its
stub, and the orchestrator already runs an 8-step trajectory end to end. Nothing else in the
tree needs to change to get a working simplest-version agent.

Where a file's comment above names the deleted TypeScript interface it replaces (`was
IKnowledgeEngine.ts`), that is historical provenance only — the Python `Protocol` carries no
`I`-prefix; see §5 for why.

**Scale path**: see §4 — the same tree, unmoved.

---

## 4. Scaling narrative

The tree in §3 does not change shape across scale stages. What changes is which adapter
module `composition_root.py` imports, and where the work behind a port call actually runs.

### Stage 1 — single agent, one process
`composition_root.py` imports every adapter from `adapters/*` directly and constructs the
orchestrator with in-process instances: `Orchestrator(knowledge=InMemoryKnowledgeEngine(),
memory=InMemoryMemoryStateStore(), ...)`. Every port call is a plain, synchronous Python
function call, in the same thread, in the same process. This is the walking skeleton in §6.

### Stage 2 — multi-agent with coordination
`adapters/coordination/capability_router.py` and `adapters/human_collaboration/*` start
carrying real traffic: Agent Runtime delegates sub-intents through `AgentCoordinator.route`
(ADR 0028) to specialist adapters that also live under `adapters/`, still in-process, still
behind the same `ports/agent_coordinator.py` Protocol, still called synchronously. Async
edges identified in `docs/COMPONENT_CONNECTIONS.md` §3 — `publish_conflict_event`,
`record_shadow_sample`, delegation results — move off the request path onto a background
worker (a thread pool or a separate process reading a task queue) that calls the same
synchronous port methods; the request-path caller only enqueues and returns. No port
signature changes; only what sits behind `composition_root.py`, and who calls it, changes.

### Stage 3 — hundreds of agents, cloud-deployed ("software factory")
The composition root is replaced, not the ports. `composition_root.py` for this stage
constructs the same `KnowledgeEngine`, `AgentCoordinator`, etc. Protocols, but backs them
with transport adapters — gRPC/HTTP clients, a message-bus publisher for the async edges —
whose methods still satisfy the identical *synchronous* Protocol signature from the caller's
side (the adapter itself may run an async client internally and block on it at the
boundary, or run in its own process reached over a blocking RPC call). Because every port method's parameters and
return types are already the frozen dataclasses in `domain/` (serializable, no closures, no
live object references), swapping an in-process adapter for a network adapter requires no
change to `orchestrator.py`, no change to `ports/`, and no change to any adapter that does
not itself need to move to another host. Platform Engineering's ADR 0034 (Kubernetes,
HPA) and ADR 0036 (GitOps, immutable images) become the deployment substrate for this stage
— they configure how many processes run and where, not how the code inside one process is
structured.

**What never changes across all three stages**: `domain/`, `ports/`, `orchestrator.py`,
`trace.py`. **What changes each stage**: the contents of `composition_root.py`, and which
files in `adapters/` are in-process stubs versus real transport clients.

---

## 5. Trade-offs

**Ports-and-adapters vs. layered vs. event-driven-first** — resolved in §1 in favor of
hexagonal; layered cannot express cross-cutting components, event-driven-first is
infrastructure the synchronous 8-step path doesn't need yet.

**In-process-first vs. message-bus-now.** Chosen: in-process first (Stage 1/2 in §4), bus
deferred to Stage 3. Alternative considered: stand up a real message bus (e.g., an
in-process asyncio queue backed later by Kafka/SQS) from the start, on the theory that it's
easier to build the seam once than to retrofit it. Rejected because the walking skeleton's
job (§6) is to prove the 8-step trajectory is wired correctly; a bus adds a serialization
and delivery-guarantee surface that has nothing to do with that proof, and every ADR that
names an async edge (0001 conflict events, 0031 shadow samples) already tells us exactly
which edges need the bus later — there is no discovery cost to deferring it.

**How far to split modules vs. keeping them few.** Chosen: one port file and one adapter
directory per capability module (12 of each), matching the ADR component boundaries exactly,
rather than either (a) one mega `ports.py` with all 12 Protocols, or (b) splitting further,
e.g., separate files per sub-component (`ChunkingStrategy` and `EmbeddingProvider` as
distinct port files instead of both living in `ports/knowledge_engine.py`). Rejected (a)
because a single file would force every adapter to import a module carrying unrelated
Protocols, coupling components that the ADRs go out of their way to decouple (ADR 0005's
Knowledge/Memory boundary exists specifically to prevent this kind of entanglement).
Rejected (b) because Chunking and Embedding are two strategy axes of one component with one
ADR (0004) and one inventory entry — splitting them into separate port files multiplies
files without reducing complexity, which the anti-slop rules forbid outright.

**Deriving ports for the three contract-less components (Human Collaboration, Observability,
Economics).** `docs/COMPONENT_INVENTORY.md` §8, §10, §11 confirm no TS contract file ever
existed for these three. This blueprint invents `ApprovalQueue`/`HandoffGateway`,
`TelemetrySink`, and `BudgetGate`/`SemanticCache` from the prose specs
(`docs/specs/human-collaboration.md`, `docs/specs/observability-economics.md`) rather than
leaving them unstructured. That is a judgment call, stated plainly: these three Protocols
are this document's synthesis, not a carried-over decision, and should get the same
implementation-time scrutiny as any other new interface before being treated as settled.

**Synchronous ports vs. async-from-the-start.** Chosen: every `Protocol` method in `ports/`
is declared synchronous (`def`, not `async def`), across all three scaling stages in §4.
Alternative considered: declare every port `async def` immediately, on the theory that
Stage 2's task queue and Stage 3's network adapters will need concurrency anyway. Rejected
for the walking skeleton because (a) sync is what a beginner can run and reason about
without learning an event loop first, and (b) mixing sync and async signatures across the 12
ports later would force sync-over-async bridging at every call site that isn't yet
converted — a retrofit that touches every port file, which is exactly the kind of
structural decision that cannot be deferred safely. The cost of choosing sync now is that
Stage 3's network adapters must block at the port boundary (running their own async client
internally, or using a blocking RPC stub) rather than exposing native `async def` all the
way to the orchestrator; that cost is paid once, inside individual adapter files, not by
retrofitting every Protocol.

**Package naming: `Protocol` names carry no `I`-prefix.** The deleted TypeScript codebase
named contracts `IKnowledgeEngine.ts`, `IMemoryStateStore.ts`, etc. — Hungarian-style
interface prefixing is TypeScript/C#/Java convention, not Python. ADR 0004's own Python
snippets already model the target convention: `ChunkingStrategy` and `EmbeddingProvider`,
no prefix. This document uses that convention throughout for every port
(`KnowledgeEngine`, `MemoryStateStore`, `TelemetrySink`, `ApprovalQueue`, `BudgetGate`, and
so on); §3's file comments name the historical TypeScript file each Python port replaces
(`was IKnowledgeEngine.ts`) so the two are never confused, without carrying the prefix
forward into new code.

**`src/` layout vs. flat layout.** Chosen: `src/enterprise_support_agent/` (src-layout), per
§3. Alternative considered: a flat layout with the package directory at the repo root
alongside `pyproject.toml`. Rejected because flat layout lets an accidental `import
enterprise_support_agent` resolve to the working copy even when the package isn't installed,
masking packaging errors that would only surface after a real install; src-layout forces an
editable install (`pip install -e .`) before anything can import the package, which is a
small extra setup step traded for catching that class of error immediately rather than in
production.

---

## 6. The walking-skeleton contract

The next task implements every adapter listed in §3 as a stub: **no business logic, one
trace-event emission per call, one canned return value.** This section specifies that
contract so the next task has nothing to invent.

**Trace event fields** (`trace.py` defines a single frozen dataclass, `TraceEvent`):
- `timestamp`: UTC ISO-8601 string, set at emission time.
- `trace_id`: one value per `demo` run, threading every event in a single trajectory together.
- `session_id`: the conversation/session identifier the event belongs to.
- `component`: the capability module name emitting the event (e.g., `"governance"`, `"knowledge"`), matching `docs/COMPONENT_INVENTORY.md` naming.
- `action`: the port method invoked (e.g., `"verify_input_message"`, `"retrieve_candidates"`).
- `handoff_to`: the component the call is handing control or data to next, or `None` if terminal for this step (makes the 8-step trajectory and the cross-component edges in `docs/COMPONENT_CONNECTIONS.md` §2 directly visible in the emitted log).
- `detail`: a short string, canned per stub (e.g., `"stub: returned passed=True"`), never real payload content.

**Where the helper lives**: `src/enterprise_support_agent/trace.py`, one function,
`emit(component, action, handoff_to, detail, *, session_id, trace_id)`, stdlib `print` (or
`logging`) only — no dependency. Every stub adapter calls this exactly once per port method
it implements.

**Demo entrypoint**: `python -m enterprise_support_agent.demo`. It constructs the
`composition_root` Stage-1 wiring, sends one canned `UserMessage` through
`orchestrator.handle_user_request`, and the console output is the ordered trace of the
8-step trajectory in `docs/COMPONENT_CONNECTIONS.md` §1, bracketed by the Interaction
Gateway's `ingest`/`deliver` calls (which sit upstream/downstream of the orchestrator per
that doc's §1 note). Running it is the acceptance test that every component is wired in the
right order before any real logic exists.

---

## 7. Anti-slop: why these stubs are not the placeholder implementations the rules forbid

The anti-slop rules ("no placeholder implementations, no TODOs, no dead code") govern code
whose job is to do something and doesn't. The stubs specified in §6 have a different,
single, stated job: **emit a trace event proving the wiring is correct.** That job is fully
implemented in every stub — nothing is left undone, nothing is a TODO standing in for future
work on that same responsibility. A stub that returns a canned `GuardrailCheckResult(passed=
True, ...)` is not a broken guardrail; it is a complete implementation of "prove this port is
reachable and returns the right shape," which is the only responsibility a walking skeleton
adapter has. When the next task adds real guardrail logic, that is new functionality being
added to a module, not a TODO being resolved — the distinction the rules are protecting.

**On the 0032–0036 discrepancy.** These five ADRs were flagged as recording no decision;
that is not accurate. All five contain accepted, specific decisions — ADR 0032 (golden
regression dataset + CI integration + human-feedback tagging), ADR 0033 (failure-mode
clustering + human sign-off gate on prompt mutation), ADR 0034 (Kubernetes HPA thresholds),
ADR 0035 (Redis cluster + Postgres snapshot cadence), ADR 0036 (Terraform/Helm + ArgoCD
GitOps + SHA-pinned images). What they lack is a rejected-alternatives analysis in the ADR
0001/0021/0023-style Bayesian framework, and none of them implies a new Python design
pattern beyond what ADR 0031 (Evaluation) and the plain-facade treatment (Platform
Engineering, §2 row 12) already cover — they are operational/infrastructure decisions, not
package-structure decisions. §2 reflects that: no new pattern is assigned for 0032–0036
specifically because their content is deployment configuration and extensions of an
already-covered shadow-harness Strategy, not because no decision exists.

---

## 8. Self-improvement seam (note only, not designed)

The user's stated end state is self-improvement via the Evaluation component. The attachment
point already exists in the ADRs and is visible in `docs/COMPONENT_CONNECTIONS.md`'s
Evaluation boundary section: `EvaluationEngine.evaluate_promotion_gate` (ADR 0031) is the
port a self-improvement loop would call to decide whether a candidate strategy — a new
chunking strategy, prompt, or provider — replaces the production one, and ADR 0033's bounded
self-improvement rule (failure clustering → offline proposal → **required human sign-off**
→ shadow mode, never fully autonomous online mutation) is the governor on that loop. In the
package tree, this seam lives entirely inside `adapters/evaluation/shadow_harness.py` and
`ports/evaluation_engine.py` — no other component needs to change to support it. This
document does not design the self-improvement loop itself; it only names where it attaches.
