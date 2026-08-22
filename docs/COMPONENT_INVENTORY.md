# Component Inventory

Source-verified inventory of the 12 capability modules in the Enterprise AI Customer Support Agent architecture. Compiled from `ROADMAP.md`, `src/contracts/*.ts` (existence and content verified on disk), `ADR/*.md`, and `docs/specs/*.md`.

---

## 1. Knowledge Module

- **Epic key**: `E-KNOW`
- **Purpose**: Ingest, chunk, embed, and retrieve enterprise-wide canonical knowledge, resolving conflicts between sources by source reliability.
- **Sub-components / responsibilities**:
  - `IChunkingStrategy` — pluggable document chunking (`chunk(documentText, options)`), configurable via `ChunkingOptions` (maxChunkSize, overlapSize, preserveHeaders).
  - `IEmbeddingProvider` — pluggable embedding generation (`generateEmbedding(text)`), returns `EmbeddingResult` (embedding, dimensions, modelName).
  - `IKnowledgeEngine` — `runNightlyBatchSync()` (differential batch ingestion), `retrieveCandidates()` (candidate retrieval over managed RAG platform), `selectContext()` (Bayesian source reliability + MMR context selection), `publishConflictEvent()` (async conflict logging).
- **Contract file**: `src/contracts/IKnowledgeEngine.ts` (exists; defines `ChunkingOptions`, `IChunkingStrategy`, `EmbeddingResult`, `IEmbeddingProvider`, `IKnowledgeEngine`).
- **ADR range**: ADR 0001–0005.
  - 0001: Knowledge Source Authority / Bayesian Conflict Resolution
  - 0002: Retrieval Engine — Managed RAG Platform
  - 0003: Document Ingestion Sync Strategy
  - 0004: Extensible Chunking & Embedding Abstractions
  - 0005: Knowledge vs. Memory Architectural Boundary
- **Not owned**: No dedicated LLD spec file exists under `docs/specs/` for Knowledge (only ADRs and the contract). ADR 0005 establishes that Knowledge is **strictly read-only** during user chat turns and does not store session context, conversation turn history, user profile/preferences, or episodic agent reflections — that scope belongs to Memory & State.

---

## 2. Memory & State Module

- **Epic key**: `E-MEM`
- **Purpose**: Store and serve session conversation state, user profile/preferences, and run-scoped working memory.
- **Sub-components / responsibilities**:
  - `IMemoryStateStore` — `getConversationHistory()` / `appendTurn()` (session turns), `getUserProfile()` / `updateUserProfile()` (user profile memory), `getWorkingMemory()` / `setWorkingMemory()` / `clearWorkingMemory()` (TTL-bound working memory/scratchpad).
  - Supporting types: `SessionTurn` (turnId, role, content, timestamp), `UserProfileMemory` (userId, preferredLanguage, tier, customPreferences).
- **Contract file**: `src/contracts/IMemoryStateStore.ts` (exists).
- **ADR range**: ADR 0005 (boundary, shared with Knowledge), 0006–0009.
  - 0006: Identity-Linked Session Continuity
  - 0007: Working Memory TTL
  - 0008: Long-Term Promotion
  - 0009: Durable Runtime Checkpoints
- **Spec file**: `docs/specs/memory-state.md` (exists).
- **Not owned**: Per `docs/specs/memory-state.md` — "does not retrieve global knowledge, classify intent, authorize tools, or decide customer policy." Per ADR 0009, checkpoint retention/purge policy is delegated to Governance. Per ADR 0027 (Interaction), Interaction mints transport resume tokens while "Memory owns turn append/read" — the session lifecycle split is explicit there.

---

## 3. Agent Runtime Module

- **Epic key**: `E-RUN`
- **Purpose**: Classify intent, generate an execution plan from retrieved context, and run that plan through a durable, bounded harness.
- **Sub-components / responsibilities**:
  - `IIntentClassifier` — `classifyIntent(message)` → `AgentIntent`.
  - `IPlanner` — `generatePlan(intent, retrievedContext)` → `AgentPlan`.
  - `IAgentHarness` — `executePlan(sessionId, plan)` → `{ responseText, toolResults }`.
  - `IAgentRuntime` — composes the above three and exposes `processRequest(message)`.
- **Contract file**: `src/contracts/IAgentRuntime.ts` (exists).
- **ADR range**: ADR 0010–0012.
  - 0010: Hybrid Intent Classification
  - 0011: Static Playbooks with Planner Experiment
  - 0012: Provider Routing and Durable Harness
- **Spec file**: `docs/specs/agent-runtime.md` (exists).
- **Not owned**: Per `docs/specs/agent-runtime.md` — "does not own channel transport, knowledge ingestion, policy definitions, or tool implementation." Per ADR 0010, no free-form intent is accepted downstream — unknown/multi-intent/low-confidence results are routed to fallback or human policy.

---

## 4. Action & Tools Module

- **Epic key**: `E-ACT`
- **Purpose**: Provide a provider-neutral tool registry and executor with two-phase (prepare/confirm) execution and side-effect verification.
- **Sub-components / responsibilities**:
  - `IToolRegistry` — `registerTool()`, `getTool()`, `listTools()`.
  - `IToolExecutor` — `executeTool(toolName, parameters, callerContext)`, `validateSideEffect(toolName, result)`.
- **Contract file**: `src/contracts/IToolRegistry.ts` (exists; defines both `IToolRegistry` and `IToolExecutor`; no separate `IToolExecutor.ts` file).
- **ADR range**: ADR 0013–0015.
  - 0013: Provider-Neutral MCP Adapter
  - 0014: Signed Dynamic Registry
  - 0015: Two-Phase Side-Effect Verification
- **Spec file**: `docs/specs/action-tools.md` (exists).
- **Not owned**: Per `docs/specs/action-tools.md` — "does not choose business policy, generate user-facing prose, or own runtime step budgets." Per ADR 0023 (Governance), Action & Tools "must call `evaluatePolicy` before any `isSideEffecting` execution" — policy authorization is Governance's, not this module's.

---

## 5. Governance & Safety Module (Cross-Cutting)

- **Epic key**: `E-GOV`
- **Purpose**: Enforce input/output guardrails, PII sanitization at the ingestion boundary, policy decisions (OPA/Cedar), and fail-closed audit envelopes.
- **Sub-components / responsibilities**:
  - `IGovernanceGuardrail` — `sanitizeIngestionPayload()` (ADR 0002/0022), `verifyInputMessage()` (ADR 0021, returns `GuardrailCheckResult`), `verifyOutputResponse()` (ADR 0021), `evaluatePolicy()` (ADR 0023, returns `PolicyDecision`).
  - Supporting types: `GuardrailCheckResult` (passed, violatedPolicies, sanitizedContent, decision), `PolicyEvaluationRequest` (subject, resource, action, environment).
- **Contract file**: `src/contracts/IGovernanceGuardrail.ts` (exists).
- **ADR range**: ADR 0021–0024.
  - 0021: Input/Output Guardrail Cascade
  - 0022: Ingestion Boundary PII Sanitizer
  - 0023: OPA Policy Decision Point
  - 0024: Fail-Closed Audit Envelope
- **Spec file**: `docs/specs/governance-safety.md` (exists).
- **Not owned**: Per `docs/specs/governance-safety.md` — "does not classify customer intent, execute tools, deliver channel payloads, or own the human approval queue." Per ADR 0023 — "Governance does not own the human queue." Per ADR 0024 — "Governance owns the decision record. It does not own log shipping (Observability) or the approval queue (Human Collaboration)" and "Governance does not wait on the human" after escalation.

---

## 6. Interaction & Channel Gateway Module

- **Epic key**: `E-INT`
- **Purpose**: Unify inbound/outbound transport across channels (web, email, SMS, voice), normalize payloads, and bind sessions to authenticated identity.
- **Sub-components / responsibilities**:
  - `IChannelAdapter` — `normalizeInbound(rawPayload)` → `ChannelEnvelope`, `formatOutbound(envelope)` → raw payload, keyed by `channel: ChannelType`.
  - `IInteractionGateway` — `ingest(channel, rawPayload)` → `UserMessage`, `deliver(envelope)`, `resolveSession(channel, channelIdentity)` → `{ sessionId, userId }`.
- **Contract file**: `src/contracts/IInteractionGateway.ts` (exists; defines both `IChannelAdapter` and `IInteractionGateway`; no separate `IChannelAdapter.ts` file).
- **ADR range**: ADR 0025–0027.
  - 0025: Unified Channel Gateway
  - 0026: Channel Formatting Adapters
  - 0027: Session / Auth Binding
- **Not owned**: No dedicated LLD spec file exists under `docs/specs/` for Interaction (only ADRs and the contract). Per ADR 0025 — "Interaction owns transport, normalization, and delivery. It does not classify intent, retrieve knowledge, or authorize tools." Also explicitly: "transcript persistence (Memory), auth identity store, voice STT/TTS model training" are not owned. Per ADR 0026 — rich media/attachment storage is "not owned here (OPEN)." Per ADR 0027 — "Not owned: password/IdP implementation, CRM golden-record, long-term preference curation"; also "Interaction mints transport resume tokens; Memory owns turn append/read."

---

## 7. Agent Coordination Module

- **Epic key**: `E-COORD`
- **Purpose**: Route sub-intents to specialized sub-agents via a deterministic, capability-based delegation router, collect results, and arbitrate conflicts between agents.
- **Sub-components / responsibilities**:
  - `IAgentCoordinator` — `route(capability, payload, parentPlanId)` → `DelegationTask`, `collect(taskId)` → `SpecialistResult`, `arbitrate(conflict)` → `CoordinationConflict`.
- **Contract file**: `src/contracts/IAgentCoordinator.ts` (exists).
- **ADR range**: ADR 0028–0030.
  - 0028: Delegation & Sub-Agent Routing (bounded delegation depth capped at N=2; sub-agents expose capability schemas via `ICapabilityDescriptor`)
  - 0029: A2A Protocol and State Sync
  - 0030: Multi-Agent Conflict Arbitration
- **Not owned**: No dedicated LLD spec file exists under `docs/specs/` for Agent Coordination (only ADRs and the contract). No explicit "not owned" clause is stated verbatim in ADR 0028–0030; ADR 0028 does state the module rejects "Free-Form Dynamic Agent Spawn" (arbitrary dynamic sub-agent spawning) as a rejected option in favor of the deterministic capability-based router.

---

## 8. Human Collaboration Module

- **Epic key**: `E-HUMAN`
- **Purpose**: Provide a durable, priority-ordered approval queue with SLA/escalation timers, and a context-preserving live-agent handoff path.
- **Sub-components / responsibilities**: No dedicated contract file defines named sub-interfaces for this module (see below); per the spec, it "receives escalation requests, risk/context summaries, and operator decisions" and "returns approval, rejection, clarification, or handoff events."
- **Contract file**: No contract file exists for Human Collaboration under `src/contracts/`.
- **ADR range**: ADR 0016–0017.
  - 0016: Durable Approval Queue
  - 0017: Context-Preserving Handoff
- **Spec file**: `docs/specs/human-collaboration.md` (exists).
- **Not owned**: Per `docs/specs/human-collaboration.md` — "does not classify intent, execute tools, or replace the channel gateway."

---

## 9. Evaluation & Improvement Module

- **Epic key**: `E-EVAL`
- **Purpose**: Run shadow-mode experiments (control vs. candidate), score trajectories, gate promotion decisions, and run automated regression suites.
- **Sub-components / responsibilities**:
  - `IEvaluationEngine` — `recordShadowSample()`, `scoreTrajectory(trajectoryId, variant)`, `evaluatePromotionGate(spec)` → `PromotionGateResult`, `runRegressionSuite(suiteId)` → `{ passed, failedCases }`.
  - Supporting type: `ShadowExperimentSpec` (experimentId, controlVariant, candidateVariant, primaryMetric, minSamples, maxLatencyRegression, maxCostRegression).
- **Contract file**: `src/contracts/IEvaluationEngine.ts` (exists).
- **ADR range**: ADR 0031–0033.
  - 0031: Shadow-Mode Experimentation and RAGAS
  - 0032: Regression Testing and Human Feedback
  - 0033: Failure Mode Analytics and Self-Improvement
- **Not owned**: No dedicated LLD spec file exists under `docs/specs/` for Evaluation (only ADRs and the contract). No explicit verbatim "not owned" clause appears in ADR 0031–0033; cross-references from other modules establish that Evaluation consumes Governance's audit envelope ("Evaluation may copy it into the golden suite. Neither may mutate the decision" — ADR 0024) and that Governance's classifier/Cedar promotion is gated through Evaluation's shadow parity and golden suite (ADR 0023).

---

## 10. Observability & Telemetry Module

- **Epic key**: `E-OBS`
- **Purpose**: Emit OpenTelemetry-compatible traces, metrics, and audit records from runtime/tool/memory events, with redaction at collection.
- **Sub-components / responsibilities**: No dedicated contract file or named sub-interfaces exist for this module; per the spec, "Observability receives runtime/tool/memory events and emits traces, metrics, and audit records."
- **Contract file**: No contract file exists for Observability under `src/contracts/`.
- **ADR range**: ADR 0018.
  - 0018: OTel Redacted Trajectory Tracing
- **Spec file**: `docs/specs/observability-economics.md` (exists; covers both Observability and Economics).
- **Not owned**: Per `docs/specs/observability-economics.md` (jointly with Economics) — "Neither changes business answers or owns provider execution." Per ADR 0024 (Governance) — "Observability ships the envelope" (log shipping is Observability's role, contrasted with Governance owning the decision record itself).

---

## 11. Economics & Token Management Module

- **Epic key**: `E-ECON`
- **Purpose**: Track token spend against budgets/reservations with rate limiting, and run a tenant-scoped semantic prompt cache.
- **Sub-components / responsibilities**: No dedicated contract file or named sub-interfaces exist for this module; per the spec, "Economics receives token/model/cache usage and emits budget decisions."
- **Contract file**: No contract file exists for Economics under `src/contracts/`.
- **ADR range**: ADR 0019–0020.
  - 0019: Reservations and Rate Limits
  - 0020: Tenant-Scoped Semantic Cache
- **Spec file**: `docs/specs/observability-economics.md` (exists; shared with Observability).
- **Not owned**: Per `docs/specs/observability-economics.md` (jointly with Observability) — "Neither changes business answers or owns provider execution."

---

## 12. Platform Engineering Module

- **Epic key**: `E-PLAT`
- **Purpose**: Provide health/readiness reporting and durable state-store snapshot/restore for the platform runtime.
- **Sub-components / responsibilities**:
  - `IPlatformRuntime` — `getHealth()` → `HealthSnapshot` (ready, live, dependencies), `snapshotStateStore(reason)` → `{ snapshotId, location }`, `restoreStateStore(snapshotId)`.
- **Contract file**: `src/contracts/IPlatformRuntime.ts` (exists).
- **ADR range**: ADR 0034–0036.
  - 0034: Kubernetes Infrastructure
  - 0035: Redis State Backup Engine
  - 0036: Reproducible Deployment Pipelines
- **Not owned**: No dedicated LLD spec file exists under `docs/specs/` for Platform Engineering (only ADRs and the contract). No explicit verbatim "not owned" clause appears in ADR 0034–0036.

---

## Summary of contract-file coverage

| Module | Epic | Contract file present |
| --- | --- | --- |
| Knowledge | E-KNOW | Yes — `IKnowledgeEngine.ts` |
| Memory & State | E-MEM | Yes — `IMemoryStateStore.ts` |
| Agent Runtime | E-RUN | Yes — `IAgentRuntime.ts` |
| Action & Tools | E-ACT | Yes — `IToolRegistry.ts` |
| Governance & Safety | E-GOV | Yes — `IGovernanceGuardrail.ts` |
| Interaction & Channel Gateway | E-INT | Yes — `IInteractionGateway.ts` |
| Agent Coordination | E-COORD | Yes — `IAgentCoordinator.ts` |
| Human Collaboration | E-HUMAN | No contract file exists |
| Evaluation & Improvement | E-EVAL | Yes — `IEvaluationEngine.ts` |
| Observability & Telemetry | E-OBS | No contract file exists |
| Economics & Token Management | E-ECON | No contract file exists |
| Platform Engineering | E-PLAT | Yes — `IPlatformRuntime.ts` |

`src/contracts/` contains exactly 9 files total: `IAgentCoordinator.ts`, `IAgentRuntime.ts`, `IEvaluationEngine.ts`, `IGovernanceGuardrail.ts`, `IInteractionGateway.ts`, `IKnowledgeEngine.ts`, `IMemoryStateStore.ts`, `IPlatformRuntime.ts`, `IToolRegistry.ts`. `docs/specs/` contains exactly 6 files: `action-tools.md`, `agent-runtime.md`, `governance-safety.md`, `human-collaboration.md`, `memory-state.md`, `observability-economics.md` — no spec files exist for Knowledge, Interaction, Coordination, Evaluation, or Platform Engineering.
