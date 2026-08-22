# Component Connection Map

Factual wiring map of the 12 capabilities, derived from `src/pipeline/AgentOrchestratorSkeleton.ts`, `src/contracts/*.ts`, `src/types/domain.ts`, `ADR/0001-0036`, and `ROADMAP.md`. Every edge below is evidenced by a specific file or ADR; no priority/recommendation content is included.

## 1. End-to-end request trajectory

Source: `src/pipeline/AgentOrchestratorSkeleton.ts`, method `handleUserRequest(message: UserMessage)`.

| Step | Acting component | Method called | Data object produced/passed |
|---|---|---|---|
| 1 | Governance & Safety | `guardrail.verifyInputMessage(message)` | `GuardrailCheckResult` (`passed`, `violatedPolicies`, `sanitizedContent`) |
| 2 | Memory & State | `memoryStore.getConversationHistory(sessionId)`, `memoryStore.getUserProfile(userId)` | `SessionTurn[]`, `UserProfileMemory` |
| 3 | Agent Runtime | `runtime.intentClassifier.classifyIntent({...message, rawText: sanitizedContent})` | `AgentIntent` |
| 4 | Knowledge | `knowledgeEngine.retrieveCandidates(intent.primaryIntent)` then `knowledgeEngine.selectContext(...)` | `KnowledgeChunk[]` → `ContextSelectionResult` |
| 5 | Agent Runtime | `runtime.planner.generatePlan(intent, contextSelection.selectedChunks)` | `AgentPlan` |
| 6 | Agent Runtime → Action & Tools (in-band) | `runtime.harness.executePlan(sessionId, plan)` | `{ responseText, toolResults: ToolResult[] }` |
| 7 | Governance & Safety | `guardrail.verifyOutputResponse(executionResult.responseText)` | `GuardrailCheckResult.sanitizedContent` → `finalResponse` |
| 8 | Memory & State | `memoryStore.appendTurn(sessionId, {...})` ×2 (user turn, agent turn) | `SessionTurn` |

The orchestrator constructor wires exactly six components as direct dependencies: `IKnowledgeEngine`, `IMemoryStateStore`, `IAgentRuntime`, `IToolRegistry`, `IToolExecutor`, `IGovernanceGuardrail`. Interaction Gateway, Human Collaboration, Agent Coordination, Evaluation & Improvement, Observability, Economics, and Platform Engineering do not appear in this in-process constructor — their wiring is evidenced separately below (gateway sits upstream of `handleUserRequest`; the rest are cross-cutting/async, per §3).

## 2. Directed edge list

Format: `A -> B: what crosses the boundary — ADR`.

### Interaction Gateway boundary (upstream of the trajectory)
- **Interaction Gateway -> Agent Runtime**: `IInteractionGateway.ingest(channel, rawPayload) -> UserMessage`, the same `UserMessage` type consumed by `handleUserRequest`. — ADR 0025 (envelope), ADR 0026
- **Interaction Gateway -> Memory & State**: `resolveSession(channel, channelIdentity) -> { sessionId, userId }`; Interaction resolves the identity, Memory owns the turns keyed by those IDs. — ADR 0027 (Option 3: "Gateway resolves, Memory stores"), ADR 0006
- **Interaction Gateway -> Governance & Safety**: `ChannelEnvelope.authContext` (scheme, strength, expiry) travels into Governance ABAC attributes; merge of channel identity to `userId` is only permitted when auth strength meets tenant policy evaluated via ADR 0023. — ADR 0027 rule 2
- **Governance & Safety -> Interaction Gateway**: output rails (ADR 0021) run *before* `formatOutbound`/deliver; Interaction wraps an outbound `ChannelEnvelope` only after guardrail sanitization. — ADR 0025 rule 4

### Governance & Safety boundary
- **Governance & Safety -> Agent Runtime**: `GuardrailCheckResult.sanitizedContent` is the text the intent classifier receives (step 1→3 in trajectory); blocked requests short-circuit the orchestrator. — orchestrator step 1; ADR 0021
- **Governance & Safety -> Action & Tools**: `evaluatePolicy(PolicyEvaluationRequest) -> PolicyDecision`; Action & Tools must call this before any `isSideEffecting` execution; a missing decision defaults to `deny`. — ADR 0023 rule 4, `IGovernanceGuardrail`/`IToolRegistry` contracts
- **Governance & Safety -> Human Collaboration**: `PolicyEffect = 'escalate'` (or `u > τ_u` on a Maker-Checker action) publishes a redacted `PolicyDecision`/`GovernanceDecision` event; "Governance does not own the human queue" / "Governance does not wait on the human." — ADR 0023 rule 3, ADR 0024 rule 3
- **Governance & Safety -> Observability**: the WORM audit envelope (`decisionId`, tenant, session, actor, action, effect, policyIds, hashed input, `expectedLoss`, timestamp) is shipped to Observability. — ADR 0024 rule 4-5
- **Governance & Safety -> Evaluation & Improvement**: Evaluation "may copy [the audit envelope] into the golden suite," but neither Observability nor Evaluation may mutate the decision. — ADR 0024 rule 5
- **Knowledge (ingestion) -> Governance & Safety**: `sanitizeIngestionPayload` (irreversible tier) runs before ADR 0003's nightly crawl hands documents to the Managed RAG client. — ADR 0022 rule 1
- **Governance & Safety -> Interaction Gateway / Memory & State**: reversible-tier PII vault tokens (`{{pii:email:v1:...}}`) are handed to Interaction and Memory; only Action & Tools with an `allow` decision (ADR 0023) may detokenize. — ADR 0022 rule 2
- **Governance & Safety -> Knowledge (invariant)**: operational vault tokens are never indexed into Knowledge (ADR 0005 invariant ∂K/∂t_turn = 0, no session PII in K). — ADR 0022 rule 4, ADR 0005
- **Governance & Safety (output rail) -> Interaction Gateway**: re-runs the Knowledge-tier PII detector on user-visible text so vault tokens never leak to a channel. — ADR 0022 rule 5

### Knowledge ↔ Memory & State boundary
- **Knowledge -> Agent Runtime**: `retrieveCandidates(query) -> KnowledgeChunk[]`, then `selectContext(query, candidateChunks) -> ContextSelectionResult`, strictly read-only during chat turns. — ADR 0001, ADR 0002, ADR 0005 rule 1
- **Memory & State -> Agent Runtime**: `getConversationHistory`, `getUserProfile` are dynamically read-write during live execution. — ADR 0005 rule 2
- **Boundary rule** (not an edge, a partition): historical resolved tickets used as general reference = Knowledge (read-only corpus); a specific customer's open ticket/refund state = Memory & State (user-scoped session context). — ADR 0005 rule 3
- **Knowledge -> Knowledge (async)**: `runNightlyBatchSync()` is the only ingestion path; Knowledge is otherwise closed to write during a request. — ADR 0003
- **Knowledge -> Observability (async)**: `publishConflictEvent(ConflictEvent)` logs source disagreement asynchronously. — ADR 0001

### Agent Runtime ↔ Action & Tools boundary
- **Agent Runtime -> Action & Tools**: `harness.executePlan(sessionId, plan)` drives the tool-calling loop; tool calls are normalized to `ToolDefinition`/`ToolResult` via the MCP boundary. — ADR 0012, ADR 0013
- **Action & Tools -> Governance & Safety**: every `isSideEffecting` tool call gates on `evaluatePolicy` first (see above). — ADR 0023 rule 4
- **Action & Tools -> Economics**: (see Economics section below) reservation must be held before tool/model invocation proceeds.
- **Action & Tools -> Platform Engineering**: `IToolRegistry` maintains signed, versioned registry snapshots with rollback and a last-known-good static snapshot; "registration is never sufficient for authorization" (i.e., registry membership ≠ Governance `allow`). — ADR 0014
- **Action & Tools (two-phase) -> Action & Tools**: `isSideEffecting` classification requires authorization + idempotency key + prepare/confirm + `validateSideEffect` after execution; unknown verification returns `success: false`. — ADR 0015

### Agent Coordination boundary
- **Agent Runtime -> Agent Coordination**: `route(capability, payload, parentPlanId) -> DelegationTask`, used when the intent/plan needs a specialist sub-agent. — ADR 0028, `IAgentCoordinator`
- **Agent Coordination -> Agent Runtime**: `collect(taskId) -> SpecialistResult` returns delegated work to the parent plan. — ADR 0028
- **Agent Coordination -> Memory & State**: parent session memory is passed to sub-agents only as a read-only snapshot (`A2AMessageEnvelope`); only explicit schema-validated delta fields merge back into primary working memory. — ADR 0029 rules 2-3
- **Agent Coordination -> Governance & Safety**: conflict arbitration priority Tier 1 is "Governance & Policy Guardrails," which dominates over any sub-agent's competing result. — ADR 0030 (Priority Hierarchy Tier 1, citing ADR 0023)
- **Agent Coordination -> Human Collaboration**: Tier 3 of arbitration — when confidence delta between competing sub-agent results is below threshold, triggers Human-in-the-Loop escalation. — ADR 0030 (Tier 3, citing ADR 0016); `CoordinationConflict.resolution: 'human_escalate'` in `domain.ts`

### Human Collaboration boundary
- **Governance & Safety -> Human Collaboration**: escalation event (see above). — ADR 0023 rule 3, ADR 0024 rule 3
- **Agent Coordination -> Human Collaboration**: arbitration escalation (see above). — ADR 0030
- **Human Collaboration -> Agent Runtime (handoff)**: a signed handoff envelope (summary, transcript references, unresolved intent, tool history, next action) transfers a single ownership lease and emits closure/resume events, redacted by role. — ADR 0017
- **Human Collaboration (queue) -> Evaluation & Improvement**: `IEvaluationEngine`/regression suite relates to ADR 0016; human supervisor interventions feed the "self-healing evaluation pipeline." — ADR 0032

### Evaluation & Improvement boundary (mostly out-of-band/async)
- **Agent Runtime execution -> Evaluation & Improvement**: `recordShadowSample(EvaluationSample)` streams production queries to candidate strategies in shadow mode without impacting primary turn latency. — ADR 0031 rules 1-2
- **Evaluation & Improvement -> Governance & Safety (Cedar experiment)**: Cedar-adapter promotion requires shadow parity with OPA (no decision disagreement on the golden suite). — ADR 0023 rule 5, ADR 0031, ADR 0033
- **Evaluation & Improvement -> Agent Runtime/Knowledge/Action & Tools (promotion gate)**: `evaluatePromotionGate(ShadowExperimentSpec) -> PromotionGateResult` gates promotion of new retrieval strategies, prompts, or providers. — ADR 0031
- **Evaluation & Improvement -> (self-improvement loop)**: failure clustering (Retrieval Miss, Intent Misclassification, Tool Error) feeds bounded self-improvement; automated prompt-optimization proposals require human sign-off before entering shadow mode; fully autonomous online prompt mutation is explicitly forbidden. — ADR 0033 rules 1-2

### Observability boundary (cross-cutting, async sink)
- **Governance & Safety -> Observability**: audit envelope shipment (see above). — ADR 0024 rule 5
- **Action & Tools (formatting failures) -> Observability**: format/delivery errors surface as delivery failures to Observability, not as a new agent turn. — ADR 0026 rule 6
- **All in-line components -> Observability**: OTel-compatible redacted trajectory tracing gives request-to-tool traceability without exposing sensitive content (implied cross-cutting instrumentation of every step). — ADR 0018

### Economics boundary (cross-cutting gate)
- **Agent Runtime/Action & Tools -> Economics**: tenant/user/run token budgets are reserved before spend, reconciled against provider usage after; degrade order is cache → smaller model → shorter context → human escalation. — ADR 0019
- **Economics -> Human Collaboration**: final degrade step, "human escalation," when budget/rate constraints are exhausted. — ADR 0019
- **Economics (semantic cache) -> Agent Runtime**: cache is bypassed for personalized or side-effecting requests; only deterministic, policy-approved prompt segments are cached, namespaced by tenant/model/prompt version. — ADR 0020

### Platform Engineering boundary (infrastructure substrate)
- **Platform Engineering -> Memory & State**: `IPlatformRuntime` backs durable runtime checkpoints and the Redis state/backup engine that Memory & State's session store relies on. — ADR 0009, ADR 0035 ("Relates To": ADR 0005)
- **Platform Engineering -> Action & Tools**: `IToolRegistry` signed/versioned snapshots and rollback rely on the platform's deployment pipeline. — ADR 0014, ADR 0036
- **Platform Engineering -> all components**: Kubernetes auto-scaling and CI/CD pipelines are the deployment substrate for every module. — ADR 0034, ADR 0036

## 3. Cross-cutting vs. in-line vs. out-of-band

- **In-line (appear directly in `handleUserRequest`'s 8 steps)**: Governance & Safety (steps 1, 7), Memory & State (steps 2, 8), Agent Runtime (steps 3, 5, 6), Action & Tools (step 6, via `harness.executePlan`), Knowledge (step 4).
- **Cross-cutting (touch every request but sit outside the orchestrator's own call sequence)**: Interaction Gateway (upstream of step 1 — produces the `UserMessage` and resolves the session; ADR 0025/0027), Observability (OTel tracing wraps every step; ADR 0018), Economics (token reservation gates model/tool calls on every turn; ADR 0019).
- **Out-of-band / async**: Knowledge ingestion (`runNightlyBatchSync`, ADR 0003), Knowledge conflict logging (`publishConflictEvent`, ADR 0001), Agent Coordination delegation and A2A sync (only invoked when a plan requires a specialist; ADR 0028-0030), Human Collaboration (escalation-triggered, not per-turn; ADR 0016-0017), Evaluation & Improvement shadow mode and regression suites (`recordShadowSample`, RAGAS scoring, promotion gates; ADR 0031-0033), Platform Engineering (deployment/infra, not per-request; ADR 0034-0036).

## 4. Ownership boundaries frequently confused

- **Knowledge vs. Memory & State**: Knowledge = enterprise-wide, multi-tenant, read-only during chat, updated only out-of-band via ingestion. Memory & State = session context, turn history, user profile, dynamically read-write during live execution. A specific customer's open-ticket/refund state is Memory, not Knowledge, even though it looks like "support history." — ADR 0005 §3
- **Interaction Gateway vs. Memory & State (session identity)**: Interaction Gateway *resolves* channel identity to `{sessionId, userId}` via `resolveSession`; it does not become the profile/identity store. Memory & State *owns* turn append/read once resolved. Clearing a transport connection (e.g. closing a websocket) does not delete history — that's Memory's domain, not the Gateway's. — ADR 0027 §1, §3 (Option 3: "Gateway resolves, Memory stores")
- **Governance & Safety vs. Human Collaboration (escalation queue)**: Governance *decides* (`allow`/`deny`/`escalate` via the OPA PDP) and publishes a redacted escalation event; it explicitly "does not own the human queue" and "does not wait on the human." Human Collaboration owns the durable approval queue, SLA/lease/escalation-timeout mechanics, and the append-only decision log. — ADR 0023 §3 rule 3, ADR 0016
- **Action & Tools vs. Governance & Safety (authorization)**: tool *registration* (signed registry, allowlisted capabilities) is never sufficient for *authorization* — every side-effecting call must independently pass `evaluatePolicy`, and a missing/timed-out decision defaults to `deny`. — ADR 0014, ADR 0023 rule 4/6
- **Agent Coordination vs. Governance & Safety (conflict resolution)**: Agent Coordination arbitrates *which sub-agent's result wins* (domain-authoritative sub-agent, confidence delta), but Governance & Policy Guardrails is Tier 1 / dominant over any such arbitration outcome. — ADR 0030 Priority Hierarchy
- **Observability vs. Evaluation & Improvement (audit envelope)**: Observability *ships* the audit envelope; Evaluation *may copy* it into the golden suite; explicitly "neither may mutate the decision." — ADR 0024 rule 5
- **Knowledge ingestion PII vs. Interaction/Memory PII (two-tier sanitizer)**: the Knowledge-tier sanitization is irreversible (typed placeholders, no vault mapping); the Interaction/Memory-tier is reversible (vault tokens), detokenizable only by Action & Tools under an explicit `allow` policy — these are governed by the same ADR (0022) but are not interchangeable stores.

## 5. Component graph

```mermaid
flowchart LR
    IG["Interaction Gateway"]
    GOV["Governance & Safety"]
    MEM["Memory & State"]
    RT["Agent Runtime"]
    KN["Knowledge"]
    AT["Action & Tools"]
    AC["Agent Coordination"]
    HC["Human Collaboration"]
    EV["Evaluation & Improvement"]
    OBS["Observability"]
    ECO["Economics"]
    PE["Platform Engineering"]

    IG -->|"ingest: UserMessage (ADR 0025)"| RT
    IG -->|"resolveSession (ADR 0027)"| MEM
    IG -->|"authContext (ADR 0027)"| GOV
    GOV -->|"output rails before deliver (ADR 0025 r4)"| IG

    GOV -->|"sanitizedContent (ADR 0021)"| RT
    MEM -->|"history, profile (ADR 0005)"| RT
    KN -->|"KnowledgeChunk[] (ADR 0001/0002)"| RT
    RT -->|"appendTurn (ADR 0005)"| MEM

    RT -->|"executePlan (ADR 0012/0013)"| AT
    AT -->|"evaluatePolicy (ADR 0023 r4)"| GOV
    GOV -->|"escalate event (ADR 0023 r3, 0024 r3)"| HC
    AT -->|"registry snapshot (ADR 0014)"| PE

    RT -->|"route/DelegationTask (ADR 0028)"| AC
    AC -->|"collect/SpecialistResult (ADR 0028)"| RT
    AC -->|"read-only snapshot (ADR 0029)"| MEM
    AC -->|"Tier1 dominance (ADR 0030)"| GOV
    AC -->|"Tier3 escalation (ADR 0030)"| HC

    HC -->|"handoff envelope (ADR 0017)"| RT
    HC -->|"interventions (ADR 0032)"| EV

    GOV -->|"audit envelope (ADR 0024 r5)"| OBS
    OBS -->|"golden suite copy (ADR 0024 r5)"| EV
    RT -->|"shadow samples (ADR 0031)"| EV
    EV -->|"promotion gate (ADR 0031/0033)"| RT

    KN -->|"sanitizeIngestionPayload (ADR 0022 r1)"| GOV
    GOV -->|"vault tokens (ADR 0022 r2)"| MEM

    RT -->|"token reservation (ADR 0019)"| ECO
    ECO -->|"degrade: human escalation (ADR 0019)"| HC

    PE -.->|"infra substrate (ADR 0034-0036)"| MEM
    PE -.->|"infra substrate (ADR 0034-0036)"| RT
```
