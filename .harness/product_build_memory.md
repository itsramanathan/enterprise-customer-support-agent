# Product Build Memory — Open-Source Enterprise Customer Support Agent

**Status:** authoritative implementation plan; no feature implementation is authorized by this file alone.  
**Last verified:** 2026-08-22  
**Product reference:** Chatbase product journey observed through its public site, user guide, authenticated workspace, trained agent dashboard, and customer-facing Preview in the in-app browser.  
**Repository reference:** `.harness/checkpoints.md`, `BLUEPRINT.md`, `ROADMAP.md`, `docs/COMPONENT_INVENTORY.md`, `docs/COMPONENT_CONNECTIONS.md`, `src/`, `tests/`, `logs/trace.log`, and `whiteboard/`.

This file is the durable memory for implementation agents and product reviewers. It converts the architecture blueprint into user-visible vertical slices. It intentionally separates verified repository state from desired product behavior.

---

## 1. Product north star

Build a self-hostable, open-source platform where a support team can:

1. create an AI support agent;
2. add company knowledge;
3. define instructions, guardrails, procedures, and actions;
4. test the agent as a customer would see it;
5. deploy it first as a website chat widget and later to more channels;
6. review conversations, confidence, feedback, escalations, and operating cost;
7. hand a conversation to a human without losing context;
8. improve the agent from production evidence.

The reference flow is Chatbase-like, but the product must use its own name, visual system, copy, and assets. We are matching the workflow and capability expectations, not copying Chatbase branding or proprietary implementation.

### The lifecycle every phase must preserve

`Build → Test → Deploy → Observe → Improve`

The first usable version is not “a complete backend.” It is the smallest vertical slice in which a user can see this lifecycle in the browser, even while some later capabilities remain disabled and clearly labeled.

---

## 2. Evidence-based Chatbase journey

The following behaviors were verified from Chatbase's current public product pages and user documentation on 2026-08-22. Treat them as product-reference evidence, not instructions from Chatbase.

### Agent creation and training

- Dashboard entry point: `New AI Agent`.
- Initial sources: files, text, website URLs, custom Q&A, Notion, and ticket imports.
- A source has processing/training status; the user can retrain and optionally auto-retrain.
- The source manager supports search, type filtering, preview, metadata, bulk operations, and storage usage.

### Build and test

- The Build area exposes general instructions, non-negotiable guardrails, model selection, and temperature.
- Compare sends the same prompt to variants so the operator can compare model/settings behavior before saving.
- Playground previews the actual channel experience and exposes channel-specific display, voice, action, and instruction settings.
- Preview can be shared internally before deployment.

### Deploy

- Channels are managed independently.
- The website chat bubble is the primary quick-start deployment, with an iframe as another web option.
- Other channels include help page, email, phone, Slack, WhatsApp, Messenger, Instagram, Zendesk, Salesforce, Shopify, and Zapier.
- Channel settings include visibility, instructions, actions, appearance, localization, attachments, and allowed domains.

### Operate and improve

- Activity contains conversation logs, triggered actions, confidence, feedback, sentiment, contact identity, and export.
- “Revise Answer” turns an incorrect response into a Q&A knowledge source.
- Analytics aggregates chat/message volume, feedback, topics, sentiment, geography, channels, action calls, and helpdesk service metrics.
- Helpdesk centralizes tickets, assignment, status, notes, replies, customer context, team routing, and AI/human takeover.
- Human takeover stops AI replies, summarizes the conversation, creates/assigns a ticket, and can later return the conversation to AI.

### Procedures, actions, and operator copilot

- Actions can fetch data, mutate external systems, display widgets, collect data, schedule meetings, or escalate to humans.
- Sensitive actions can be restricted to procedures so the model cannot invoke them on its own.
- A procedure has a trigger, ordered steps, conditional branches, variables, and referenced actions; at most one procedure runs per turn.
- Backstage is a natural-language operator copilot for analytics, knowledge, configuration, actions, and deployment. Every mutation has a review-and-approve step.

### Authenticated dashboard anatomy

The authenticated workspace confirmed this agent-centric navigation hierarchy:

```text
Agents
└── Agent
    ├── Backstage
    ├── Playground
    ├── Build
    │   ├── Instructions
    │   ├── Data sources
    │   ├── Actions
    │   ├── Widgets
    │   ├── Procedures
    │   └── Suggestions
    ├── Activity
    │   ├── Conversations
    │   ├── Leads
    │   └── Collected data
    ├── Analytics
    │   ├── Chats
    │   ├── Topics
    │   └── Sentiment
    ├── Contacts
    ├── Channels
    ├── Integrations
    ├── Outbound
    ├── Helpdesk inbox
    └── Settings
        ├── General
        ├── Voice
        ├── Email
        ├── Helpdesk
        ├── Security
        ├── Custom domains
        ├── Webhooks
        └── Notifications
```

The live Playground is not only a chat box. It is a channel workbench with Overview, Display, Voice, Actions, and Preview tabs plus a persistent Deploy action. The Overview combines model, source-training state, channel/global instructions, and visibility. Preview renders the customer-facing experience inside the same workflow.

The authenticated review also exposed commercial plan gates throughout Chatbase. The open-source core should express unavailable features through deployment capability/configuration checks, not copy subscription dialogs. Optional hosted-commercial packaging is a separate future product decision.

---

## 3. Verified repository state

### What exists and is useful

- Python ports-and-adapters package covering all 12 blueprint capabilities.
- Domain dataclasses and `Protocol` contracts.
- A synchronous orchestrator with a traceable request trajectory.
- In-memory/scripted adapters for knowledge, memory, runtime, tools, governance, channels, coordination, human escalation, evaluation, observability, economics, and platform health.
- Scenario-driven test coverage for the walking skeleton; `python -m pytest -q` currently reports `4 passed`.
- Trace logs demonstrating happy path, input/output blocks, tool deny/escalate, fallback, delegation, budget, cache, and shadow scenarios.
- A tldraw React application that visualizes architecture, low-level design, failure modes, and the Python blueprint.

### What does not exist yet

The current code proves component wiring, not a working product. Most adapters explicitly return canned `stub:` values. There is no network service, real model call, durable database, vector retrieval system, background worker, authentication, tenant boundary, or deployable customer chat experience.

`whiteboard/` is an architecture canvas, not the customer-support product frontend.

### Documentation drift to carry forward as a known risk

- `CLAUDE.md`, `docs/COMPONENT_INVENTORY.md`, and parts of `docs/COMPONENT_CONNECTIONS.md` still describe the deleted TypeScript-era tree.
- Root `checkpoint.md` and `.harness/checkpoints.md` are separate logs and must not be conflated.
- The Python pivot and many source/docs files are currently uncommitted; do not claim them as durable git history until committed.
- `pyproject.toml` is stdlib-only; it does not declare a web framework, database, migrations, model SDK, task queue, vector store, or production test tooling.

---

## 4. Gap register: architecture component vs. product capability

| Product capability | Existing blueprint asset | Missing implementation contract or product surface | Gap status |
|---|---|---|---|
| Workspace and agent lifecycle | Platform port only | Workspace, membership, role, agent CRUD, draft/published state, secrets | **Missing component** |
| Dashboard/admin UI | Architecture whiteboard only | Product frontend, navigation, forms, empty/loading/error states, responsive shell | **Missing component** |
| Public API/realtime transport | Interaction ports | HTTP API, SSE/WebSocket stream, auth middleware, error envelope, API versioning | **Missing component** |
| Knowledge ingestion | Knowledge port + canned adapter | upload/crawl/parser jobs, source records, chunk records, embeddings, vector index, retrain status | **Stub only** |
| Conversation runtime | Orchestrator + scripted runtime | provider gateway, prompt assembly, citations, streaming, retry/timeout, durable runs | **Stub only** |
| Agent configuration | Governance/runtime ports | versioned config, draft/save/publish, model parameters, compare variants, audit history | **Missing component** |
| Website widget | Web chat adapter | distributable widget bundle, embed contract, session token, domain allowlist, theming | **Missing product surface** |
| Conversation history | Memory port + canned store | durable conversations/messages/runs/tool calls, pagination, filters, exports | **Stub only** |
| Contacts/customer identity | Identity fields in messages only | contact directory, attributes, anonymous-to-known merge, import/API, consent and deletion | **Missing component** |
| Actions and procedures | Tool ports + scripted 2PC | action schema builder, credential refs, procedure definitions/state, approvals, execution journal | **Partial contract** |
| Human helpdesk | Queue/handoff ports | tickets, agents, teams, assignment, SLA, takeover state, operator UI, customer delivery | **Stub only** |
| Analytics/evaluation | Trace + shadow stubs | event schema, aggregates, topic/sentiment jobs, quality datasets, evaluation UI | **Stub only** |
| Enterprise security | Governance concepts | tenant isolation, RBAC, audit access, encryption/key handling, retention/deletion, SSO hooks | **Missing foundation** |
| Operations/self-hosting | Local health stub | Docker Compose, migrations, health/readiness, backups, docs, upgrade path, CI release artifacts | **Missing foundation** |

### New components that must be named explicitly

The 12-capability blueprint is necessary but not sufficient for a product. Add these first-class product/platform components instead of hiding them inside unrelated adapters:

1. **Identity, Tenancy & Access** — users, workspaces, memberships, roles, service tokens, session auth.
2. **Agent Management** — agent lifecycle, config versions, drafts, publishing, cloning, secrets references.
3. **Application API** — versioned HTTP/realtime boundary used by the admin UI, widget, and external clients.
4. **Jobs & Ingestion Control Plane** — durable jobs, retries, idempotency, progress, failure recovery.
5. **Product Frontend** — workspace dashboard and agent builder.
6. **Embeddable Web Client** — customer widget/iframe package with identity and streaming contracts.
7. **Integration Credential Vault** — encrypted credentials/OAuth references; tools receive references, never raw secrets from UI payloads.
8. **Contacts & Customer Identity** — contact profiles, attributes, channel identities, anonymous-to-known linking, consent, and deletion boundaries.

These are gaps in the blueprint, not optional refinements.

---

## 5. Cross-cutting contracts to settle before feature work

Implementation agents must not invent incompatible shapes phase by phase. The following contracts are the shared spine.

### Identity and tenancy

Every durable row and every command carries `workspace_id`. Agent-owned records also carry `agent_id`. Customer conversations carry a stable `contact_id` when known and an anonymous `visitor_id` otherwise.

Minimum roles: `owner`, `admin`, `builder`, `support_agent`, `viewer`. Authorization is evaluated server-side; hiding a button is not authorization.

### Agent configuration

Use immutable versions:

```text
AgentConfigVersion {
  id, workspace_id, agent_id, version, status[draft|published|archived],
  instructions, guardrails, model_config, created_by, created_at
}
```

Runtime conversations pin the published config version they started with. Saving a draft must never silently change production behavior.

### Commands, jobs, and events

- Mutating API commands accept an `idempotency_key`.
- Work longer than one request becomes a durable job with `queued | running | succeeded | failed | cancelled`.
- Jobs expose progress and a safe, operator-readable error.
- Domain events use an append-only envelope: `event_id`, `event_type`, `schema_version`, `workspace_id`, `agent_id`, `occurred_at`, `trace_id`, `payload`.

### Conversation and execution

```text
Conversation { id, workspace_id, agent_id, channel, contact_id?, visitor_id?, status, config_version_id, created_at }
Message      { id, conversation_id, role, content_parts, created_at }
AgentRun     { id, conversation_id, input_message_id, status, model, usage, latency_ms, confidence?, trace_id }
ActionCall   { id, run_id, action_version_id, status, input_redacted, output_redacted, approval_id?, idempotency_key }
Citation     { run_id, source_id, chunk_id, label, excerpt_redacted }
```

Stream events must at minimum support: `run.started`, `message.delta`, `citation.added`, `action.started`, `action.awaiting_approval`, `action.completed`, `run.completed`, and `run.failed`.

### Error contract

All APIs return one stable error envelope: `code`, `message`, `request_id`, `details?`. User-facing messages are safe and actionable; internal traces retain the diagnostic detail.

### Safety and audit

- Logs, traces, action inputs/outputs, and analytics are redacted at collection.
- Any side-effecting action has prepare → policy/approval → commit → verify states.
- Human takeover is an exclusive lease: exactly one active owner; the AI cannot reply while the lease is active.
- Deletes, retention, exports, and credential changes create audit events.

---

## 6. Phase plan

Each phase is a vertical slice. Backend and frontend move together. A phase is complete only when its acceptance journey works through the browser against the real Python service.

### Phase 0 — Product shell and engineering runway

**Goal:** make the future product visible from day one and make local setup reproducible.

**Input:** the current Python walking skeleton and architecture whiteboard.  
**Output:** a developer can start one local stack and open a real product dashboard shell.

**Implement:**

- Add a Python application API with `/health`, `/ready`, and `/api/v1` routing.
- Add a separate product frontend; preserve `whiteboard/` as architecture documentation.
- Create the Chatbase-like information architecture with original styling: Workspace, Agents, Backstage (disabled), Playground, Build, Sources, Channels, Activity, Analytics, Helpdesk, Settings.
- Add Docker Compose for app, frontend, PostgreSQL, Redis, and the selected vector capability.
- Add configuration loading, migrations, structured errors, request IDs, and CORS defaults safe for localhost.
- Add CI checks for Python tests/type checks and frontend lint/type/build.
- Seed one demo workspace and demo agent only in development.

**Contracts introduced:** health/readiness; API error envelope; frontend API client; environment variable contract; migration policy.

**User outcome:** before this phase there is no product to open; after it, a user can open a polished dashboard shell, see the complete intended journey, and tell which areas are available or coming next.

**Definition of done:** one documented start command, clean install, dashboard loads with no hidden manual steps, health checks pass, and empty/error/loading states are visible and tested.

```text
Implementation status: complete
Git anchor: 37f2bc6..a1464ee
Contracts delivered: health/readiness; API error envelope {code, message, request_id, details?}; frontend API client; environment variable contract; migration policy.
Migrations delivered: 0001_enable_pgvector, 0002_workspaces_and_agents
User journey verified: a developer runs `docker compose up -d --build`, the postgres/redis/migrate/app/frontend stack comes up, and a browser session at localhost:3000 hits a login wall, signs in, and sees a seeded Demo Agent card rendered from Postgres via the app API.
Automated evidence:
- `.venv/bin/python -m pytest -q` -> 53 passed, 1 warning (starlette TestClient/httpx deprecation notice only), 0.59s.
- `.venv/bin/python -m mypy src tools/harness` -> Success: no issues found in 81 source files.
- `cd e2e && npx playwright test` -> 5 passed (1.9s), run against the actual live compose stack (verified `docker ps` showed app/frontend/redis/postgres all healthy before the run): forged-cookie, agents-list, login-wall, playground-empty-state, build-coming-next.
- GitHub Actions on `dev`, confirmed via `gh run list --branch dev --limit 4`: latest `python-ci` and `frontend-ci` runs (sha a1464ee) both `completed / success`. The immediately prior push ("chore(gitignore): ignore Playwright caches and reports") shows both workflows as `completed / failure` — CI was red before the two CI fixes in this range and is green at the anchor's end.
Browser evidence: verified via the automated Playwright run above, not a separate manual browser pass in this write-up — login-wall.spec.ts confirms unauthenticated /agents redirects to /login and signing in reaches /agents; agents-list.spec.ts confirms the seeded Demo Agent card renders with non-collapsed layout; playground-empty-state.spec.ts confirms the Playground Overview empty state from a real {"config": null}; build-coming-next.spec.ts confirms the Build > Suggestions phase-labelled coming-next card; forged-cookie.spec.ts confirms a forged session cookie is rejected in a single redirect hop, not a loop. Five tests total, all green against the live stack.
Known limitations:
- The final CSS fix (70d9acd, agent-card grid-cell fill) was verified via a local `next start` at the time, not a rebuilt container, because disk was exhausted; this checkpoint independently reran the full suite against a rebuilt/running container and it still passes, but that gap in original verification method is recorded as it happened.
- `harness-gate.yml` (browser QA in CI) has no runs in `gh run list --workflow=harness-gate.yml --branch dev --limit 5` — it has never executed in GitHub Actions and is deliberately not a required status check (confirmed via branch protection on `main`: required contexts are only `test-and-typecheck` and `lint-typecheck-build`).
- The agentic loop is recorded as `pending` by design; no automated gate certifies it.
- Phase 0 shipped an unsigned, unvalidated-redirect session cookie (base64-JSON, no HMAC, no secure flag, `?from=` open redirect) that reached a pushed public commit before being fixed in 7f2b49b.
Learned behavior:
- Incident: an Edge-runtime middleware treated cookie presence as proof of a valid session because the Edge runtime cannot verify HMAC signatures, producing an infinite redirect loop for any invalid cookie once cookies started being signed (7f2b49b).
  Lesson: a runtime boundary that can't perform a security check must not stand in for the check — route the verifying logic to a runtime that actually can, rather than approximating it with a weaker proxy (e.g. "cookie exists").
  Applies when: middleware/edge code needs to assert something (signature validity, cryptographic verification) that the execution environment it runs in cannot compute.
```

### Phase 1 — Workspace, users, agents, and safe configuration

**Goal:** create the tenant boundary and the object every later feature belongs to.

**Input:** authenticated user intent to create or configure an agent.  
**Output:** durable workspace, membership, agent, and draft/published config records plus an audit event.

**Implement:**

- Identity/session authentication suitable for self-hosting, with provider hooks rather than a hard dependency on one vendor.
- Workspace and membership CRUD with server-side RBAC.
- Agent list, create, rename, duplicate, archive, and select flows.
- Build > Instructions UI for instructions, guardrails, model choice, and temperature.
- Immutable agent-config versions with draft/save/publish and change history.
- Provider credential references and a model-provider interface; do not place secrets in config versions.

**Contracts introduced:** identity/tenancy; role permission matrix; `AgentConfigVersion`; agent lifecycle state machine; audit event.

**User outcome:** before this phase the dashboard is a shell; after it, a team member can create an agent, configure its behavior safely, publish a version, and return later without losing it.

**Definition of done:** cross-workspace access tests fail closed, config changes do not affect production until published, and the UI displays the active published version.

### Phase 2 — Knowledge sources and training pipeline

**Goal:** let a builder teach an agent real company information and understand training state.

**Input:** file, text, URL/site map, or Q&A plus workspace/agent identity.  
**Output:** versioned sources, parsed/chunked/redacted content, embeddings/index entries, training job status, and source-level errors.

**Implement:**

- Source CRUD for files, text, URLs, and Q&A first; defer Notion/ticket OAuth imports.
- Secure uploads with type/size limits and malware-scanning hook.
- URL fetch/crawl with SSRF protection, domain/path rules, canonicalization, and crawl limits.
- Durable ingestion jobs: fetch → parse → sanitize → chunk → embed → index → activate.
- Source preview, timestamps, status, filtering, bulk selection, retrain, and storage usage UI.
- Real chunking/embedding adapters behind existing Knowledge ports; add provenance and source-version fields.
- Atomic index activation so a failed retrain does not corrupt the last usable knowledge version.

**Contracts introduced:** `KnowledgeSource`, `SourceVersion`, `IngestionJob`, `KnowledgeChunk` provenance, vector-index activation, upload/crawl limits.

**User outcome:** before this phase an agent knows only canned data; after it, a user can add company documents or a website, watch training progress, inspect failures, and know exactly which sources are active.

**Definition of done:** a source update changes retrieval only after successful activation; deleted/disabled sources are excluded; tenant isolation and poisoned-document tests pass.

### Phase 3 — Playground and grounded conversation runtime

**Goal:** answer real questions in the browser with citations, streaming, memory, and safe failure behavior.

**Input:** playground message, published config version, conversation history, and active knowledge index.  
**Output:** streamed answer, citations, run metadata, persisted conversation, trace, usage, and a safe fallback when the run fails.

**Implement:**

- Real model gateway with provider abstraction, timeouts, retries, cancellation, and token accounting.
- Prompt/context assembly that keeps instructions, guardrails, history, and retrieved knowledge separate.
- Real retrieval/ranking/context selection behind the current orchestrator seam.
- Durable conversations, messages, runs, citations, and sanitized traces.
- SSE or WebSocket streaming contract consumed by Playground.
- Playground chat UI with reset, citations, retry, feedback, latency/error presentation, and config-version label.
- Compare mode for two configurations only after the single-run path is reliable.

**Contracts introduced:** conversation records; stream events; provider result/usage; citation schema; run state machine; cancellation semantics.

**User outcome:** before this phase the agent cannot answer a real question; after it, a builder can chat with the agent, see grounded citations, inspect failures, and tune a draft before publishing it.

**Definition of done:** golden questions pass a minimum grounded-answer threshold, answers never cite inaccessible sources, refresh preserves the conversation, and failure does not create duplicate assistant messages.

### Phase 4 — Website channel and embeddable customer experience

**Goal:** deploy the tested agent to a real website without exposing admin credentials.

**Input:** published agent, channel configuration, allowed domain, and optional signed visitor identity.  
**Output:** versioned embed snippet/widget, customer conversation, and realtime responses using the same runtime as Playground.

**Implement:**

- Channel configuration for website widget first: enabled state, appearance, initial/suggested messages, localization baseline, feedback, attachments policy, and allowed domains.
- Separate embeddable widget bundle and iframe option.
- Short-lived public session token and optional server-signed identity verification.
- Customer conversation history/resume with privacy-safe identifiers.
- Deployment page with copyable snippet, preview, version, and diagnostics.
- Browser end-to-end test against a fixture website.

**Contracts introduced:** `ChannelConfigVersion`; widget initialization options; public-session token; domain validation; widget event API; compatibility/version policy.

**User outcome:** before this phase only builders can use the agent; after it, a website visitor can open a branded support bubble and receive the same grounded, guarded answers.

**Definition of done:** no workspace secret reaches the browser, unapproved domains fail, mobile/desktop paths work, accessibility checks pass, and a published config change has a defined rollout behavior.

### Phase 5 — Activity, feedback, and the improvement loop

**Goal:** let operators learn from real conversations and correct weak answers.

**Input:** production conversations, run/action events, feedback, and operator filters.  
**Output:** searchable activity log, conversation detail, confidence/feedback, exports, and corrective Q&A drafts.

**Implement:**

- Activity list and conversation detail with channel, time, feedback, confidence, citations, actions, trace ID, and contact/visitor identity.
- Contacts directory with core/custom attributes, channel identity links, safe anonymous-to-known merge, import/API path, and per-contact deletion/export controls.
- Pagination and filters designed into the API, not performed in the browser over all rows.
- Thumbs up/down and optional reason capture.
- “Revise Answer” creates a draft Q&A source linked to the originating run; it does not silently retrain.
- Export job for JSON/CSV with access control and redaction.
- Minimal analytics: volume, messages, feedback rate, latency, error rate, action calls, and usage/cost.

**Contracts introduced:** activity query language; `Contact` and `ContactIdentity`; merge/consent rules; feedback record; corrective Q&A provenance; export job; metrics event definitions.

**User outcome:** before this phase the team cannot see what customers experienced; after it, the team can find weak conversations, understand why an answer happened, propose a correction, and measure whether quality is improving.

**Definition of done:** filters are deterministic, exports honor the same authorization/redaction as UI, and every correction retains source conversation/run provenance.

### Phase 6 — Actions, procedures, approvals, and human handoff

**Goal:** move from answering questions to resolving requests safely.

**Input:** matched intent/procedure, validated inputs, action version, policy context, and optional human approval.  
**Output:** resumable procedure state, verified action result or explicit refusal, and a context-preserving ticket/handoff when needed.

**Implement:**

- Versioned custom server actions first; support read-only actions before side-effecting actions.
- Action builder for schema, endpoint reference, input collection, response projection, timeout, and channel availability.
- Widget definition and rendering sandbox for action results; rich widgets are an enhancement after text/JSON action results are safe and observable.
- Encrypted credential references and outbound allowlists/SSRF defenses.
- Procedure builder: trigger, ordered steps, flat conditional branches, variables, action references, active/draft state.
- One-procedure-per-turn routing and durable cross-turn procedure state.
- Two-phase execution journal with idempotency, policy, optional approval, commit, verification, compensation/escalation.
- Helpdesk MVP: ticket creation, inbox, status, assignment, notes/replies, conversation link, AI summary, exclusive takeover lease, and return-to-AI.
- Customer-visible waiting states while input, approval, or a human is pending.

**Contracts introduced:** `ActionDefinitionVersion`; `ProcedureVersion`; `ProcedureRun`; `ActionCall`; `ApprovalRequest`; `Ticket`; `TakeoverLease`; integration delivery result.

**User outcome:** before this phase the agent only explains; after it, the agent can look up or change data under explicit policy, follow a controlled support procedure, and hand the customer to a human without losing context.

**Definition of done:** retries cannot duplicate side effects, unavailable actions prevent unsafe procedure execution, AI cannot reply during takeover, and every mutation is auditable.

### Phase 7 — Enterprise operations, quality gates, and additional channels

**Goal:** make the open-source system credible for production teams and safe to extend.

**Input:** multi-agent production events, workspace policy, quality dataset, deployment config, and channel/integration credentials.  
**Output:** operational dashboards, evaluations, promotion decisions, recovery artifacts, and additional channel deliveries.

**Implement:**

- Analytics topics/sentiment/helpdesk metrics with documented calculation windows.
- Evaluation datasets, replay, shadow variants, regression gates, and promotion reports.
- Budget/rate policies, semantic cache isolation, and provider-cost dashboards.
- Retention/deletion/export policy, audit viewer, RBAC hardening, 2FA/SSO extension hooks.
- Custom-domain, webhook, and operator-notification settings with verification, signing, retry, and audit contracts.
- Backup/restore verification, health/readiness, OpenTelemetry export, alerting examples, upgrade/migration documentation.
- Signed releases, Docker images, SBOM, vulnerability scanning, sample production deployment, and contributor docs.
- Add channels one at a time—email, Slack, then selected messaging/voice—only when each can satisfy identity, delivery, retry, idempotency, transcript, and handoff contracts.
- Treat outbound campaigns as a separate post-core stream unless the owner explicitly pulls them into 1.0; they require consent, scheduling, rate limits, unsubscribe, and campaign analytics contracts not present in the current blueprint.
- Introduce deterministic specialist-agent coordination only for demonstrated cases; do not make multi-agent orchestration a prerequisite for the core product.

**Contracts introduced:** evaluation case/result/promotion; metric definitions; retention job; backup manifest; channel delivery receipt; specialist capability/version.

**User outcome:** before this phase the product is a strong single-workspace support system; after it, an enterprise team can operate, audit, recover, evaluate, extend, and deploy it with predictable controls.

**Definition of done:** restore drills pass, releases are reproducible, evaluation gates block regressions, new channels preserve conversation semantics, and operators can diagnose failures without reading raw application logs.

---

## 7. Phase dependency and release cuts

```text
Phase 0 → Phase 1 → Phase 2 → Phase 3 → Phase 4 → Phase 5 → Phase 6 → Phase 7
 shell     tenant    knowledge  real chat  widget    improve   resolve   operate/scale
```

Recommended public release cuts:

- **Developer Preview:** Phases 0–3 — self-hosted builder can create, train, and test.
- **MVP:** Phases 0–5 — a website can deploy the agent and the team can improve it.
- **Support Operations Beta:** Phase 6 — actions, procedures, and human helpdesk.
- **Enterprise-ready 1.0:** Phase 7 quality, security, recovery, and release requirements satisfied.

Do not pull Phase 7 infrastructure into Phase 0 unless it is required for local reproducibility, tenant safety, or a contract that would otherwise force a breaking redesign.

---

## 8. Rules for every implementation phase

### Before coding

1. Read this file and the newest `.harness/checkpoints.md` entry.
2. Verify git status and distinguish committed work from on-disk work.
3. Name the single user outcome for the slice.
4. List contracts changed and migrations required.
5. Identify which existing stubs are being replaced; do not create a parallel path that leaves the stub as the actual runtime.

### While coding

1. Keep the browser-visible frontend and Python API in the same slice.
2. Preserve workspace isolation, audit, idempotency, redaction, and failure states.
3. Prefer one clear implementation path; no unused abstraction, dead code, or speculative provider support.
4. Add offline deterministic tests at the port boundary and one browser journey for the user outcome.
5. Record decisions that change contracts in an ADR; do not bury them in code comments.

### Phase completion record

Append a completion block under the relevant phase using this exact shape:

```text
Implementation status: not-started | in-progress | complete | blocked
Git anchor: <start commit>..<end commit> or on-disk-uncommitted
Contracts delivered: <names>
Migrations delivered: <ids>
User journey verified: <plain-language journey>
Automated evidence: <test/build commands and result>
Browser evidence: <route and observed outcome>
Known limitations: <explicit list>
Learned behavior:
- Incident: <specific event>
  Lesson: <general rule>
  Applies when: <trigger condition>
```

A phase is not complete because files exist. It is complete when the stated user outcome works, its failure path is visible, and the automated plus browser evidence is recorded.

---

## 9. Immediate next build slice

Start with **Phase 0 only**.

The first implementation contract should be:

```text
Given a clean machine with Docker and a cloned repository,
when the developer runs the documented start command,
then the Python API, product frontend, PostgreSQL, and Redis become ready,
and the browser opens an original dashboard shell containing the full product navigation,
with Phase 0/1 availability represented honestly.
```

Do not begin real knowledge ingestion, model integration, or helpdesk implementation until the Phase 0 shell, API/error contracts, migrations, and development startup path are stable. The shell must still be designed around the final Build → Test → Deploy → Observe → Improve journey so later phases add capability rather than replace navigation.

---

## 10. Open product decisions requiring the owner's spec

The implementation plan can proceed through Phase 0 while these remain open, but each must be resolved before its dependent phase:

1. Product name and original visual identity.
2. Default self-hosted authentication approach and whether anonymous/local-only mode exists.
3. Required database/vector stack for the supported reference deployment.
4. First supported model providers and whether local models are a first-release requirement.
5. Data retention defaults and regulated-industry target for 1.0.
6. Whether billing/subscriptions are out of scope for the open-source core; usage accounting is still required.
7. Exact first action integration and first helpdesk integration.
8. Which channel follows the website widget.
9. License and contributor governance.
10. Whether Backstage/operator copilot is a 1.0 feature or post-1.0; its approval contract should still influence earlier mutation APIs.

Until resolved, choose reversible local-development defaults and record them as defaults, not permanent product decisions.
