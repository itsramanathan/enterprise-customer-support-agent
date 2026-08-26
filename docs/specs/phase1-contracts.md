# Phase 1 frozen contracts — TASK-0002

Frozen before implementation so parallel slices cannot disagree. Any change here is a
decision, not an edit: state it in the task ledger.

## 0. The hole this phase closes

Today `/api/v1/workspaces/{workspace_id}/agents` has **no authentication**. `workspace_id`
is a path parameter the backend trusts blindly, and the frontend supplies it from
`DEMO_WORKSPACE_ID`. Anything that can reach port 8000 can read any workspace.

**Decision: the backend owns identity.** FastAPI issues and verifies the session and
resolves membership itself. A backend that trusts an identity *header* from Next.js cannot
distinguish Next.js from any other caller on that port — that is the same fail-open hole
with extra steps. The path `workspace_id` is a **claim to be checked against membership**,
never a fact.

## 1. Session token

Format (unchanged from the frontend's, so the cookie name and shape stay stable):

    ecsa_session = <base64url(payload_json)>.<base64url(HMAC-SHA256(payload, SESSION_SECRET))>

- payload: `{"user_id": <uuid>, "email": <str>, "issued_at": <epoch>, "expires_at": <epoch>}`
- `SESSION_SECRET` from env, **minimum 32 chars**. Missing or short → refuse to issue *and*
  refuse to verify. Never degrade to unsigned. (INV-SEC-0001, EXP-0001)
- Verify with `hmac.compare_digest`. A length mismatch is a failed verification, not a 500.
- **No `workspace_id` in the token.** Membership is resolved from the database per request,
  so revoking access takes effect immediately instead of at cookie expiry.
- Cookie flags: `httpOnly`, `sameSite=lax`, `secure` when `ENVIRONMENT != development`.
- **Logout clears the cookie; it does not revoke the token.** The session is stateless HMAC
  with a TTL, so a cookie copied before logout stays valid until it expires. This is a
  property of the design, accepted for this phase and recorded here so it is not mistaken for
  an oversight. Closing it requires server-side session state (a revocation list or a
  per-user token version), which is a deliberate Phase 2+ decision, not a patch.

Required backend tests (this is where INV-SEC-0001's proof now lives; the existing
frontend tests in `frontend/src/lib/auth/session.test.ts` stay until these pass):
(a) well-formed but unsigned cookie rejected, (b) tampered payload with stale signature
rejected, (c) valid signed cookie accepted, (d) secret missing/under 32 chars refuses to
issue and to verify.

## 2. Identity provider

Port `IdentityProvider.authenticate(email, secret | None) -> UserRecord | None`.
Dev implementation `SeededIdentityProvider` reads seeded users — offline, no network.

**Fail closed in production:** `ENVIRONMENT=production` with the seeded stub selected must
refuse to start the app, same discipline as the session-secret rule.

## 3. Tenancy and roles

Dependency `require_membership(workspace_id, role_at_least=...)` on every workspace-scoped
route.

**Non-membership returns 404, not 403** — identical body to an unknown workspace. A 403
distinguishes "exists but not yours" from "does not exist", which is a workspace
enumeration oracle.

**A member whose role is too low for the route gets 403, not 404.** The two cases are
different and the distinction is deliberate: a non-member must not learn the workspace
exists, but a member already knows it exists — they can read it — so 403 leaks nothing a
successful GET has not already told them, and it gives them an actionable error instead of
a confusing "not found" for a resource they can see. 404 is for "you have no business
knowing"; 403 is for "you're in, but not for this."

Role matrix (`viewer < editor < admin < owner`):

| Action | viewer | editor | admin | owner |
|---|---|---|---|---|
| read agents / config / versions | yes | yes | yes | yes |
| create / rename / duplicate agent | no | yes | yes | yes |
| archive / restore an agent that has NEVER published | no | yes | yes | yes |
| **archive / restore an agent with `active_version_id` set** | no | no | yes | yes |
| edit draft config | no | yes | yes | yes |
| **publish a version** | no | no | yes | yes |
| manage members | no | no | yes | yes |
| delete workspace, transfer ownership | no | no | no | yes |

**Roles gate by production impact, not by verb.** Archiving an agent that is live takes it
out of production, and restoring it puts it back — the same impact as publishing and
unpublishing, reached through a different verb. Leaving those at editor tier while publish
requires admin would let an editor unpublish anything they could not have published. So the
check is on the agent's state, not the endpoint's name: an agent with `active_version_id`
set requires admin to archive or restore; one that has never published stays editor tier,
because archiving it changes nothing a user can see.

Implement this by escalating inside the route after loading the agent, not with a second
static dependency — the required role is not known until the agent's state is.


## 4. Agent config versioning — "no effect until published"

    agent_config_versions(
      id uuid pk,
      agent_id uuid not null references agents(id) on delete cascade,
      workspace_id uuid not null references workspaces(id) on delete cascade,  -- denormalized for the tenancy filter
      version_number int not null,          -- monotonic per agent, starts at 1
      instructions text not null default '',
      model_id text not null,               -- resolved through config/env, never a literal at a call site
      temperature numeric(3,2) not null default 0.20,
      guardrails jsonb not null default '{}'::jsonb,
      status text not null check (status in ('draft','published','archived')),
      created_by uuid not null references users(id),
      created_at timestamptz not null default now(),
      published_at timestamptz null,
      unique (agent_id, version_number)
    )
    -- at most one draft per agent:
    create unique index on agent_config_versions (agent_id) where status = 'draft';

    alter table agents add column active_version_id uuid null references agent_config_versions(id);

Rules:
- Editing config writes to the **draft** row only. Production reads
  `agents.active_version_id`, so a draft edit provably cannot change served behavior.
- Publish: draft `status -> 'published'`, stamp `published_at`, point
  `agents.active_version_id` at it. One transaction.

  **Deferred, deliberately: publish carries no expected-version token.** Publish takes
  whatever the draft holds when it acquires its lock. An editor's save that lands between the
  moment an admin loads the diff and the moment they click Publish is what goes live, so the
  admin approves a version number, not the exact bytes they read. The underlying race is
  closed — publish locks the draft row and mutates it in one transaction — but "the approver
  saw precisely what shipped" is a stronger guarantee that needs an ETag or expected-version
  parameter the client sends back. That is a product decision about the approval contract
  (and touches DEC-10's future approval layer), not a patch, so it is recorded here rather
  than improvised in this phase.
- The next edit after a publish **forks a new draft** copied from the active version with
  `version_number + 1`. Published rows are immutable.
- **Production serves the active version only while the agent is `published`.** Reading
  `active_version_id` alone is not sufficient: archiving sets `status='archived'` but leaves
  the pointer in place so that restore can bring the agent back exactly as it was. Any serving
  path — and `GET .../config` today — must therefore treat an archived agent as having no
  active config. Without this, archive would not actually take an agent out of production,
  which would silently re-create the editor-archive-as-unpublish privilege gap that §3's
  escalation rule exists to close.
- `agents.status` derives: no `active_version_id` → `draft`; set → `published`; explicit
  archive → `archived`. Allowed transitions: draft→published, draft→archived,
  published→archived, archived→draft (restore). Anything else → 409.

  `draft→archived` is explicitly allowed: abandoning an agent that never published is an
  ordinary thing to do, the UI offers archive on every row, and refusing it would 409 in the
  browser for a user who simply changed their mind. Restore re-derives status from
  `active_version_id` rather than forcing `draft`, so an agent that was published before
  being archived returns as `published` — which is precisely why restore is admin-gated
  above.

## 5. Audit event — DEC-10's approval contract

DEC-10 default: **Backstage/operator copilot is post-1.0, but its approval contract lands
now.** Every mutating endpoint carries an actor and an optional reason and emits one audit
event **per mutation** — in the same transaction as that mutation — so an approval layer can
wrap them later without reshaping the endpoints.

Per mutation, not per request: a `PATCH` that changes a name and a status performs two
mutations and writes two events. That is the more useful granularity anyway, since an
approval layer approves changes, not HTTP verbs.

    audit_events(
      id uuid pk,
      workspace_id uuid not null,
      actor_user_id uuid not null,
      action text not null,          -- 'agent.create' | 'agent.rename' | 'agent.duplicate'
                                     -- | 'agent.archive' | 'agent.restore'
                                     -- | 'agent_config.draft_update' | 'agent_config.publish'
                                     -- | 'member.add' | 'member.role_change' | 'member.remove'
      resource_type text not null,   -- 'agent' | 'agent_config_version' | 'membership'
      resource_id uuid not null,
      reason text null,              -- request body `reason`
      before jsonb null,
      after jsonb null,
      request_id text not null,      -- from RequestIdMiddleware
      created_at timestamptz not null default now()
    )

## 6. API surface (frozen — the frontend slice may code against this before it exists)

    GET    /api/v1/auth/me                                     -> {user, workspaces:[{id,name,role}]}
    POST   /api/v1/auth/login          {email, secret?}        -> sets cookie, same body as /me
    POST   /api/v1/auth/logout                                 -> 204, clears cookie
    GET    /api/v1/workspaces                                  -> {workspaces:[{id,name,role}]}  (caller's memberships only)
    GET    /api/v1/workspaces/{ws}/agents                      -> {agents:[Agent]}
    POST   /api/v1/workspaces/{ws}/agents      {name, reason?} -> {agent}                        201
    GET    /api/v1/workspaces/{ws}/agents/{id}                 -> {agent}
    PATCH  /api/v1/workspaces/{ws}/agents/{id} {name?, status?, reason?} -> {agent}
    POST   /api/v1/workspaces/{ws}/agents/{id}/duplicate {name?, reason?} -> {agent}             201
    GET    /api/v1/workspaces/{ws}/agents/{id}/config          -> {config: <active published version> | null}
    GET    /api/v1/workspaces/{ws}/agents/{id}/config/draft    -> {config: <draft version> | null, defaults: {...}}
    PUT    /api/v1/workspaces/{ws}/agents/{id}/config/draft
             {instructions, model_id, temperature, guardrails, reason?}   -> {config: <draft>}
    POST   /api/v1/workspaces/{ws}/agents/{id}/config/publish  {reason?}  -> {config: <published>}
    GET    /api/v1/workspaces/{ws}/agents/{id}/config/versions -> {versions:[...]}

`GET .../config` deliberately keeps returning the **active published** version — that is
what "does not affect production until published" means, and it is what the UI displays.

`GET .../config/draft` returns `{"config": null, "defaults": {...}}` when no draft exists —
**not** 404, and it never creates one. A read must not write, and "no draft yet" is a normal
state on a freshly created agent, not an error; 404 would make the ordinary first-edit path
indistinguishable from a genuinely missing agent. `PUT .../config/draft` is what materializes
a draft: it forks from the active published version when one exists, otherwise from the
defaults below.

**The backend always supplies `defaults`; the frontend never fabricates a config version.**
`defaults` carries `{instructions, model_id, temperature, guardrails}` and the client renders
`config ?? defaults`. Without this the frontend would have to invent a `model_id` and keep a
second copy of §4's default values in a different codebase — two places to drift, and a model
identifier chosen in frontend source, which the home routing rule forbids outright.

`model_id`'s default comes from `DEFAULT_AGENT_MODEL_ID` in the environment, **with no
fallback literal in application source** — the same fail-closed shape as `SESSION_SECRET` (§1) and the
production identity stub (§2). When it is unset, draft materialization and the `defaults`
payload refuse rather than substituting a guess. `.env.example` carries an example value; no
model identifier appears in Python or TypeScript source. `ClaudeReference/model-routing.md`
prescribes no key for a product-level default, so this one is new; the value it points at
must be a model id from that table.

The `${DEFAULT_AGENT_MODEL_ID:-...}` fallback in `docker-compose.yml` is deliberate and is
**not** a violation of the rule above. `ClaudeReference/model-routing.md` explicitly sanctions
`os.environ.get(KEY, default)`-style fallbacks whose value matches its table, and that compose
file is the local development path — it already carries a dev-only `SESSION_SECRET` on the
same terms. The rule the fail-closed contract actually protects is that *application source*
never picks a model; a developer's `docker compose up` resolving to the canonical id is the
intended experience, and production does not deploy from this file.

Agent JSON gains two fields on top of Phase 0's shape:
`active_version_id: string | null`, `active_version_number: number | null`.

Errors use the existing envelope (`{code, message, request_id}`).
`not_found` 404 · `validation_error` 422 · `conflict` 409 · `unauthenticated` 401 ·
`forbidden` 403.
401 only when there is no valid session at all. Non-membership is always 404; 403 is
reserved for an authenticated member whose role is insufficient.

### 6.1 Amendment (2026-08-26): `GET .../agents` pagination

**Decision, not an edit** (per the framing note at the top of this document): `GET
/api/v1/workspaces/{ws}/agents` gains optional `?limit=&offset=` query parameters. This is
additive — no bump to the frozen shape above, because the no-params behavior is unchanged
byte-for-byte:

    GET /api/v1/workspaces/{ws}/agents                    -> {agents:[Agent]}              (unchanged)
    GET /api/v1/workspaces/{ws}/agents?limit=N             -> {agents:[Agent], total:number}
    GET /api/v1/workspaces/{ws}/agents?limit=N&offset=M    -> {agents:[Agent], total:number}

Why this was needed: with no cap, a workspace that accumulated enough agents shipped its
entire table in one response, and the dashboard page built on it became unusable — a newly
created agent could be unreachable on it. This broke six of ten browser specs during the
Phase 2 handoff (docs/phase2-plan.md addendum B).

Rules:
- No `limit` and no `offset` -> exactly today's response, every row, no `total` key. Every
  caller that exists today sends no params, so it cannot observe this change.
- `limit` present (with or without `offset`) -> a bounded window in the existing
  `created_at` order (now tie-broken by `id` for stable paging — see
  `api/repository.py`'s `list_agents`), plus an additive `total` carrying the full
  workspace count, for page-count UI.
- `limit` must be a positive integer; `0`, negative, or non-numeric is rejected with
  `validation_error` 422 — never silently dropped. A dropped `limit` is exactly the
  unbounded-response defect this amendment closes, reintroduced through the back door.
  `offset` past the end of the table is a normal empty page (200), not an error.
- `limit` has a **server-owned maximum** (`MAX_PAGE_SIZE`, currently 200, in
  `api/routes/v1.py`); above it the request is rejected 422, not silently clamped. A
  caller-chosen page size with no upper bound is not pagination — `?limit=1000000` pulls the
  whole table and the response is unbounded again. Rejecting rather than clamping is
  deliberate: a caller that asked for a million rows and silently received 200 would page
  wrongly, believing it already held everything.
- **`offset` requires `limit`** (added 2026-08-26, DEC-0005-G): `?offset=N` alone is 422.
  `MAX_PAGE_SIZE`'s ceiling constrains a `limit` that is present and never fires when one is
  absent, so an offset-only request degenerated to "every row from N to the end" while still
  carrying `total` — measured before the guard: `?offset=5` against 59 agents returned 54
  rows with `total: 59`. Rejected rather than given a default limit, for the same reason an
  over-large limit is rejected rather than clamped: a caller handed a bounded page it never
  asked to be bounded cannot tell it holds a fragment.
- **The two paths order differently, deliberately** (added 2026-08-26, DEC-0005-F). No-params
  is oldest-first — unchanged, which is what makes it byte-identical. The paginated path is
  **newest-first** (`created_at DESC, id DESC`), so page 1 holds the most recently created
  agents. Oldest-first plus a window puts a just-created agent on the *last* page, invisible
  on the page the dashboard lands on: a regression pagination itself introduced, since before
  it every row rendered. It broke 8 of 12 browser specs and leaked a row per failure before
  being caught in review. The asymmetry is stated here rather than left to be discovered; it
  was available only because nothing paginated before this change, so the paginated surface's
  order was still ours to define.
- Tenancy and role behavior are unchanged: `require_membership("viewer")` still gates the
  route, and a cross-tenant `workspace_id` is still the standard 404 not-found surface. The
  new params carry no tenancy meaning of their own.

## 7. Migrations

`migrations/versions/0002_*.py` is applied and therefore **immutable** (INV-DB-0001,
enforced by `tests/harness/test_migration_immutability.py`). New revisions only:

- `0003_identity_tenancy_audit` — `users`, `workspace_memberships`, `audit_events`
- `0004_agent_config_versions` — `agent_config_versions`, `agents.active_version_id`

Split by slice so two agents never edit one migration file (EXP-0004).

## 8. Browser QA (INV-QA-0001)

Playwright assertions in `e2e/tests/` are part of done, not polish:
1. a member of workspace A requesting workspace B's agent gets the not-found surface;
2. saving a draft does **not** change the displayed active published version;
3. after publish, the UI displays the new active version number.
