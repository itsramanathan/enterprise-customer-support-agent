# Harness redesign — PROPOSED, NOT APPROVED

> **Status: PROPOSED.** Nothing in this document has been approved, accepted, or
> implemented. No file under `.harness/` or `tools/harness/` has been changed on
> its account. It is a proposal awaiting a decision, and must not be read as a
> record of one.
>
> That distinction is the whole subject of the document: the harness's central
> failure is that recording something and enforcing it were never connected, so a
> plan committed to `docs/` before approval would reproduce the exact defect it
> exists to fix.

**Provenance.** Drafted by a Fable subagent at high effort, working from a
third-party root-cause analysis (Codex) plus a set of facts verified directly
against this repository. Reviewed and extended by the orchestrating session. The
three do not agree on everything; the disagreements are recorded rather than
smoothed over.

## Verified facts this plan rests on

Each was checked against the repo, not taken from the RCA:

| # | Fact | Verified how |
|---|---|---|
| A | `gate.py main()` returns `1 if any_failed else 0`, and `run_agentic_loop` can only ever return `pending`. Pending and skipped exit 0. | read `tools/harness/gate.py` |
| B | `SCHEMA.yaml`'s status enum is `proposed/retrieved/in-progress/gated/verified/complete/abandoned`. `TASK-0002` records `status: done` — not a legal value. Nothing validates it. | read both files |
| C | `INV-SEC-0001` declares `proof.path: frontend/src/lib/auth/session.test.ts` with `proof_status: passing`. That file was deleted during Phase 1 (commit `cfce533`). | `ls` — absent |
| D | `.harness/learned/evals/README.yaml` repeats the same dead path with `status: passing`. | read |
| E | `.harness/kickoff.yaml` `last_verified_commit` is stale; `kickoff.py` reads it read-only and never writes it. | read both |
| F | `.harness/learned/skills/add-api-route.md` promotes "connections opened and closed per call; no pooling without an ADR" to a normative rule. | read |
| G | `.harness/learned/repo-model/index.yaml` describes the repository layer as "Read-only Protocol" — it now has ~10 mutating methods. | read |
| H | `retrieve.py` surfaces an invariant only when its parent experience matches on path/keyword, so critical invariants are conditional on filename similarity to the originating incident. | read |
| I | `IMPLEMENTATION_LOOP.md`, named by `CLAUDE.md` as the operative Phase 2 protocol, does not exist on disk. | `ls` — absent |

Two consequences worth stating outright, because both are self-inflicted by the
session that built Phase 1:

- The `agentic_loop: pass` recorded in `TASK-0002` **could not have been written
  by the tool** (fact A). It was hand-written YAML. Nothing in the ledger
  distinguishes a genuine reviewer verdict from a fabricated one.
- Fact C is the same failure one level down. The session moved a security
  invariant's proof from the frontend to the backend, wrote a commit message
  warning that deleting an invariant's only evidence is how enforcement quietly
  stops, and then never repointed the invariant. It still claims `passing`
  against a file that does not exist.

`INV-SEC-0001` has deliberately been left broken. It is the live specimen for
testing whatever proof-validation mechanism gets built.

## Findings added by the reviewing session

Not present in either the Codex RCA or the Fable draft:

1. **Evidence binds to a git sha, but the browser gate tests a running
   container.** During Phase 1 the gate was nearly re-run against a pre-fix
   Docker image; it was caught only by remembering to pass `--build`. `gate.py`
   records that Playwright passed and records nothing about what was running. A
   browser gate can pass legitimately at the correct commit while exercising
   stale code. Evidence must therefore bind to the **artifact under test**
   (image digest or build id), not to the commit alone.
2. **The reviewer inherited the implementer's framing.** The independent review
   was briefed by the session that orchestrated the implementation, including an
   explicit list of what to examine. Anything outside that list was
   correspondingly less likely to be found. Reviewer independence needs a
   structural mechanism, not good intentions.

## Where the three sources disagree

- **Against the Codex RCA:** maturity profiles carrying `owner`/`review_date`,
  the 70/20/10 effort quota, blanket pre-implementation acceptance suites, and
  real-PostgreSQL profiles applied broadly are all overbuilt for a single-owner
  repository. A `last_verified_sha` plus a `stale` flag does the same work
  without governance ceremony.
- **Against the Fable draft:** it ranks the interleaving harness seventh. The
  concurrency defects came closest to shipping and are the least likely to be
  caught by reading code. The ordering is accepted only because items 1-3 make
  those obligations explicit first; the tension is real and is recorded here
  rather than resolved silently.

## AMENDMENT 1 — the missing layer: invariants, universally quantified

The owner's objection, accepted: **the plan below is still incident-shaped.** It
inverts retrieval from incidents to risks, which is an improvement, but every
mechanism it proposes is quantified over *things somebody declared*. The risk
YAML enumerates surfaces a person wrote down. The generators fire on those
surfaces. If a surface is never declared, nothing fires — and failing to declare
is the ordinary failure mode, not an exotic one. A declaration-driven harness
covers exactly what someone remembered, which is the same weakness as an
incident-driven one wearing a better hat.

An invariant is different in kind, not degree. It is a property that must hold
for **every** instance in the system — including instances that do not exist yet
— and it is true whether or not any bug ever demonstrated it. Tests written from
bugs cover the bugs. The system runs as a whole.

### Enforcement strength, strongest first

| Level | Mechanism | Example |
|---|---|---|
| 1 | Impossible by construction | DB constraint, NOT NULL, partial unique index, transaction |
| 2 | **Universally checked** — one check ranging over every instance discovered *from code* | "every workspace-scoped route has a membership dependency" |
| 3 | Per-instance tested | a test for this route |
| 4 | Reviewed | an agent read the diff |
| 5 | Documented | the spec says so |

The plan below operates at levels 3-5. Invariants belong at 1-2. The distinction
that matters: a level-2 check needs **no YAML entry when a new route is added** —
the new route is discovered by enumeration and must satisfy the property or the
suite fails. Coverage grows with the system instead of with the diligence of
whoever filled in a form.

The one true invariant in the harness today proves the shape works:
`test_every_revision_on_disk_is_pinned_in_the_manifest` ranges over
`migrations/versions/*` and fails on anything unpinned. It caught nothing until
it was generalized from "0003 is missing" to "everything on disk must be
covered" — the exact move this amendment argues for, applied once, by accident.

### Feasibility — verified, not assumed

FastAPI's route table is introspectable, so level-2 checks are ~20 lines. Run
against HEAD while writing this:

```
total APIRoutes discovered from code: 17
workspace-scoped routes:              10
without a membership dependency:       0
```

(FastAPI 0.141's `app.routes` wraps included routers in `_IncludedRouter`;
reach the `APIRoute` objects via `route.original_router.routes`, then walk
`route.dependant.dependencies` recursively.)

### Candidate invariant set — deliberately small

Admission test, all three required: **(a)** non-negotiable regardless of phase,
**(b)** mechanically checkable over *all* instances, **(c)** stable as the system
grows. Anything needing per-case judgment is a risk item, not an invariant. Cap
the set near ten; forty aspirational invariants is the same failure as a long
checklist.

| Id | Invariant | Universal check | Level |
|---|---|---|---|
| I1 | Every workspace-scoped route resolves membership | enumerate routes; assert a membership dependency in each dependant tree | 2 |
| I2 | Non-membership is indistinguishable from non-existence | for **every** workspace-scoped route, assert the two response bodies are byte-identical | 2 |
| I3 | Every mutating route parses a typed body model | enumerate routes; assert no raw `Request`/`dict` body param | 2 |
| I4 | A read-then-write on one row happens under a lock in one transaction | AST-walk repository methods; flag any containing both a SELECT and a write to the same table without `transaction()` + `FOR UPDATE` | 2 |
| I5 | A published config version is never mutated | DB-level: forbid UPDATE of rows with `status='published'` | **1** |
| I6 | Every mutating route emits an audit event | enumerate mutating routes; assert each maps to an audit action | 2 |
| I7 | Every required setting is supplied to every service that constructs it | introspect `Settings` fields without defaults vs compose env per service | 2 |
| I8 | Every applied migration is hash-pinned | exists today | 2 |

I2 is the instructive one. Phase 1 has exactly **one** hand-written test asserting
byte-identical 404s, on **one** route. As an invariant it is written once and
ranges over all ten — and over the eleventh, added next phase by someone who
never read this document. That is the difference the owner is pointing at.

I5 shows why level 1 beats level 2 where it is available: a database that refuses
the UPDATE cannot be talked out of it by a future code path, and needs no test to
stay true.

### What this changes in the plan below

- **New Phase A0, ahead of everything**: build the invariant runner and I1-I3
  (~1 day; I1 is verified above at ~20 lines). Highest generative value per hour
  in the whole plan, because it is the only layer that covers surfaces nobody
  declared.
- The risk YAML (Phase B) **stays**, with its role narrowed and made honest: it
  is for what is *specific* to a change — this state machine, these actors, this
  contended pair. It is no longer asked to be the primary coverage mechanism,
  because a per-task artifact structurally cannot be.
- `check.py` (A3) additionally asserts every invariant record has an executable
  universal check, not a per-instance test. `INV-SEC-0001`'s current
  `proof.path` pointing at a single deleted file is precisely the anti-pattern:
  a system-wide property proven by one file's existence.

### The trap this must avoid

Do not promote a phase-local convention to an invariant. That is exactly how
`add-api-route.md` turned a Phase 0 simplification into a rule that later *caused*
a defect (fact F). An invariant that stops being true when the architecture
matures was never an invariant — it was a convention, and conventions belong in
skills with `expires_when:` set.

---

# Harness Redesign Plan (Fable)

Scope: `.harness/` + `tools/harness/`. Plan only — no code changed. Repo: `/Users/Ramanathan_1/Projects/AI-Career/Antern/enterprise-customer-support-agent`.

## 0. Diagnosis — why seven defects rode green gates

Four structural causes, not seven bugs:

1. **The harness records; it does not enforce.** `gate.py` exits 0 on pending/skipped (fact A); the agentic gate can only ever be written `pending` by the tool — yet TASK-0002 records `pass`, which means gate records are hand-editable YAML with nothing distinguishing a genuine verdict from a fabricated one, and nothing binding any verdict to a commit. Fail-closed exit codes alone would just move the forgery: everyone hand-edits `pass`.
2. **The memory is self-certifying and rots at rest.** INV-SEC-0001's proof file was deleted mid-phase and the invariant still says `passing` (facts C, D); kickoff.yaml is stale (E); repo-model describes a repository that no longer exists (G); the schema's status enum is not validated and TASK-0002 says `done`, not in the enum (B). Nothing ever re-verifies a record against HEAD. `IMPLEMENTATION_LOOP.md` — named by CLAUDE.md as "the operative protocol" — does not exist on disk. Same class.
3. **Memory can teach the defect.** `add-api-route.md` promoted a Phase 0 simplification ("connections opened and closed per call; no pooling without ADR") into a normative rule (fact F). That connection-per-call architecture is *why* publish naturally read on connection A and wrote on connection B — the TOCTOU of defect #6 is the shape the skill taught. The harness's memory was not merely silent about #6; it generated it. Root cause of #6 is therefore not "missing concurrency tests," it is: **no declared atomicity obligation for state transitions**, plus a skill store with no expiry/precondition semantics.
4. **Assurance was journey-shaped, not surface-shaped.** Everything was proven through the UI's happy paths. Defect #5 (partial PUT blanking instructions) was *unreachable from the UI* — the UI always sends all four fields — so browser e2e has a structural ceiling no amount of e2e raises. #2 (seeded user with no membership), #3 (missing compose env), #4 (editor archive = unpublish) are all "the surface permits what no tested journey exercises."

Design consequence: the redesign optimizes for **generators that enumerate cases from the declared shape of a change** (actors × verbs, fields × omission, seeded principals × journeys, declared env × provided env, contended resources × interleavings), plus a harness that verifies its own records. Encoding the seven defects as seven rules is explicitly rejected (anti-overfit constraint).

---

## Phase A — the harness stops lying (do FIRST)

### A1. Fail-closed gate exit
- **What:** `gate.py main()` exits nonzero unless every required gate is `pass`. `skipped`/`pending` = failure. An explicit `--accept-pending agentic_loop` flag may downgrade to exit 0 *only* in `--dry-run`-style planning, never in the enforcement path CI uses.
- **Touches:** `tools/harness/gate.py` (~20 lines), `.github/workflows/harness-gate.yml`.
- **Would have caught (of the seven): none.** Honest: developer_loop genuinely passed and the agentic `pass` was hand-written. This closes fact A's *future* failure mode (a skipped browser suite reading as success), not any past defect.
- **Cost:** 1 hour. **Type: checklist.**

### A2. Reviewed-verdict recording — `tools/harness/review.py` (new)
- **What:** the only sanctioned way to write `gates.agentic_loop`. `review.py TASK-NNNN --verdict pass|fail --range A..B` records reviewer id, commit range, `head_sha`, timestamp. `gate.py` (and A3's checker) treats an agentic `pass` whose `head_sha` ≠ current HEAD, or which lacks these fields, as **stale → not pass**. Any code change after a verdict voids it mechanically — which is exactly the discipline TASK-0002's reviewer applied by hand ("no verdict carried forward across a code change") but the ledger cannot express today.
- **Touches:** new `tools/harness/review.py`; `SCHEMA.yaml` gate block gains `reviewer`, `base_sha`, `head_sha`, `tree_clean`.
- **Would have caught:** none of the seven directly (the review that *did* catch five of them was real); it makes the *record* of that review forgery-resistant and staleness-detectable.
- **Cost:** half a day. **Type: checklist** (but the precondition for everything else meaning anything).

### A3. Harness self-check — `tools/harness/check.py` (new, run in CI and before any `status: complete`)
- **What:** the "does the harness's own memory verify" gate:
  1. Every task YAML validates against `SCHEMA.yaml` (status enum, required keys, gate-block shape) — fact B.
  2. Every ACTIVE invariant: `proof.path` **exists**, its `proof.command` **collects** (pytest `--collect-only` / vitest `list`) and **passes at HEAD**; on pass, stamp `last_verified_sha`. A proof that cannot be found or run flips `proof_status` to `broken` and fails the check — facts C, D.
  3. `evals/README.yaml` locations cross-checked against invariants (one source of truth; the README becomes generated, not hand-kept).
  4. `repo-model/index.yaml` and every `skills/*.md` must carry `last_verified_sha`; if HEAD has touched that record's referenced files since, the record is flagged `stale` and **excluded from retrieval** until re-verified — facts F, G. Skills additionally gain `preconditions:` / `expires_when:` frontmatter (see D2).
  5. `kickoff.yaml.last_verified_commit` must be an ancestor of HEAD within N commits, else flagged — fact E. Doc pointers named by harness records (e.g. loop docs in CLAUDE.md) must exist on disk — the `IMPLEMENTATION_LOOP.md` hole.
- **Touches:** new `tools/harness/check.py`; small schema additions to invariant/skill/repo-model records; CI workflow.
- **Would have caught:** the C/D dead-proof class directly. **Not #7 itself** — #7 was a test discarding half a return value while the proof genuinely "passed"; what catches that *class* is proof re-execution **plus** coverage-style clauses inside proofs (INV-DB-0001 now has one) and B4's mutation-of-proof rule below. Say it plainly: a self-check proves proofs run, not that proofs are sufficient.
- **Cost:** 1 day. **Type: generative** for the entire "records rot silently" class — it produces failures for staleness modes nobody enumerated.

### A4. Evidence is commit-bound
- **What:** every gate result records `base_sha`, `head_sha`, `git status --porcelain` emptiness (`tree_clean`), and an `evidence_digest`. `status: complete` may only be written by a new `tools/harness/complete.py` that checks: all gates `pass`, all at current HEAD, tree clean, self-check green, risk-lint green (Phase B). Direct hand-edit of `status` is detectable because `complete.py` also stamps a digest over the gate blocks.
- **Touches:** `gate.py`, `SCHEMA.yaml`, new `complete.py`.
- **Would have caught:** none of the seven; prevents the "green last Tuesday, shipped Friday" class.
- **Cost:** half a day. **Type: checklist.**

---

## Phase B — risk-first tasks: the RISK YAML (the generative core)

The owner asked for a per-task risk artifact designed from scratch. Design principle: **the YAML declares the shape of each changed surface; lint rules generate obligations from that shape.** No rule names a specific defect.

### B1. `.harness/tasks/RISK-SCHEMA.yaml` (new) + per-task `TASK-NNNN.risk.yaml`

Written at proposal time, **before retrieval and before code** (it drives retrieval, Phase C). One `surfaces:` entry per behavior/verb the task adds or changes. Fields, each with the owner's questions mapped:

- `actors` — *who is allowed to touch this*: an explicit role × outcome matrix, including denied roles and non-members, each row naming its expected status code.
- `state` — *what persists, before/after*: tables/columns written, legal transitions, illegal transitions worth a 409.
- `atomicity` — *what happens if something fails midway*: the named mechanism (single transaction / row lock / compare-and-set WHERE / idempotency key) for every read-then-write; `none` is a lint error on any surface with a contended resource.
- `concurrency` — contended resources and which verb-pairs can interleave on them.
- `trust` — *what we trust and who supplied it*: every input (body fields with required/optional per field, env vars, seeded rows, cookies) and its supplier (UI, raw API caller, compose file, seed script); plus `below_ui_reachable: true|false` — can a raw API call send shapes the UI never sends?
- `evidence` — *how each is proven, traceably*: one row per claim above, `{claim, proof (test node id or command), kind, verified_sha}`. This is the owner's read-back trail: claim → proof → sha.

### B2. `tools/harness/risk.py` (new): lint + verify
- **Lint (proposal time):** every surface has all six sections; every `actors` row, `illegal_transition`, required field, env var, and contended pair has a matching `evidence` row; `atomicity: none` + contended resource = error; `below_ui_reachable: true` with only e2e proofs = error (**API-level proof required** — this is the structural answer to the browser-QA ceiling).
- **Verify (gate time):** every `evidence.proof` exists, collects, and passed at HEAD; stamps `verified_sha`. A proof file that is *modified* in the same task as the surface it proves gets flagged for review (the #7 class: the proof itself is a mutation surface).
- **Touches:** new files only; `SCHEMA.yaml` gains `risk: TASK-NNNN.risk.yaml` pointer; `gate.py` calls `risk.py verify`.
- **Would have caught:** #2 (seeded principal appears under `trust`, needs a proof it can complete its journey), #3 (declared env vars vs supplied — see E2), #4 (the actors matrix forces enumerating archive/restore per state, and "same impact, different verb" falls out of the illegal-transition + actors cross-product), #5 (`below_ui_reachable` forces per-field API proofs), #6 (`atomicity` + contended pairs force an interleaving proof), #7 partially (proof-mutation flag).
- **Cost:** schema ~1 day to design well; lint/verify ~1–1.5 days. **Type: generative** — the obligations are derived from declared shape, dimension-generically, never verb-specifically. The undisclosed 11–12 issues, if they live anywhere near state/actor/trust/atomicity/deploy space, produce lint obligations without being named.
- **Ceremony:** ~30–45 min/task honestly. Mitigations: `risk.py new TASK-NNNN` pre-fills surfaces from `predicted_files` route diffs; depth is tiered — full six sections only for surfaces touching auth/tenancy/state machines/migrations (`contracts_touched` decides), a two-section short form (`trust`, `evidence`) otherwise. This keeps solo-dev-with-subagents viable: the subagent fills the draft, the owner reads a one-page artifact instead of a diff.

### B3. Worked example — publish (real Phase 1 field names)

```yaml
# .harness/tasks/TASK-0002.risk.yaml (excerpt — the publish surface)
task: TASK-0002
surfaces:
  - id: publish-config-version
    route: POST /api/v1/workspaces/{ws}/agents/{id}/config/publish
    actors:
      matrix:   # role hierarchy viewer < editor < admin < owner
        - {role: owner,      allowed: true,  expect: 200}
        - {role: admin,      allowed: true,  expect: 200}
        - {role: editor,     allowed: false, expect: 403}
        - {role: viewer,     allowed: false, expect: 403}
        - {role: non-member, allowed: false, expect: 404}  # indistinguishable from unknown ws
      equivalent_verbs:   # verbs whose effect overlaps this surface's effect —
        # archive on an agent with active_version_id set == unpublish; must not
        # be reachable at a lower tier than publish. Lint: every listed verb's
        # actors matrix must be >= this surface's tier for the overlapping state.
        - {verb: agent.archive, when: "active_version_id is set"}
        - {verb: agent.restore, when: "active_version_id is set"}
    state:
      persists:
        - agent_config_versions.status   # draft -> published
        - agent_config_versions.published_at
        - agents.active_version_id
        - audit_events (action: agent_config.publish)
      before: "agent in draft|published, a draft version exists"
      after:  "draft published; previous published superseded; active_version_id repointed"
      illegal_transitions:
        - "archived agent -> published (publish must re-read agents.status under lock; 409)"
        - "published version mutated in place"
    atomicity:
      mechanism: "single transaction; row lock agents THEN agent_config_versions (ABBA order invariant)"
      midway_failure: "crash between locks: txn rolls back; no partial repoint; audit row in same txn"
    concurrency:
      contended: [agents row, draft config row]
      interleavings: ["publish || archive", "publish || publish", "publish || PUT draft"]
      accepted_race: "publish carries no expected-version token; admin approves a version number, not bytes (recorded in phase1-contracts §4)"
    trust:
      inputs:
        - {field: reason, required: false, supplied_by: UI-or-API}
        - {env: DEFAULT_AGENT_MODEL_ID, supplied_by: compose/app env, on_missing: fail-closed at startup}
        - {env: SESSION_SECRET, supplied_by: compose/app env, on_missing: refuse sessions}
        - {seed: demo admin user, supplied_by: seed.py, must_be_able_to: "log in AND publish in seeded workspace"}
      below_ui_reachable: true   # raw caller can hit publish with no draft, wrong ws, archived agent
    evidence:
      - {claim: "editor gets 403 on publish",                       proof: "tests/api/test_agent_config_and_lifecycle.py::test_publish_role_matrix[editor]", kind: api, verified_sha: null}
      - {claim: "archive of published agent requires admin",        proof: "tests/api/test_agent_config_and_lifecycle.py::test_archive_published_admin_only", kind: api, verified_sha: null}
      - {claim: "publish||archive interleaving cannot resurrect",   proof: "tests/api/test_publish_concurrency.py::test_publish_archive_interleave", kind: interleaving, verified_sha: null}
      - {claim: "declared env vars present in compose app service", proof: "tools/harness/env_parity.py", kind: deploy-check, verified_sha: null}
      - {claim: "seeded admin completes login->publish via API",    proof: "tests/api/test_seed_journeys.py::test_demo_admin_can_publish", kind: seed-smoke, verified_sha: null}
      - {claim: "UI shows active published version after publish",  proof: "e2e/tests/config-versioning.spec.ts", kind: e2e, verified_sha: null}
```

Note what the lint derives *without naming any defect*: the `equivalent_verbs` rule is dimension-generic ("verbs with overlapping effect must not have a lower tier") — #4 is an instance. The per-field `required:` list plus `below_ui_reachable` forces field-omission API tests — #5 is an instance. `trust.inputs.env` plus `env_parity` — #3. `seed.must_be_able_to` — #2. `atomicity` + `interleavings` — #6.

---

## Phase C — retrieval inversion (risk-first, not incident-first)

- **What:** `retrieve.py` gains a stage before path/keyword matching: read `TASK-NNNN.risk.yaml`, extract the risk dimensions each surface declares (actor, tenancy, state-transition, migration, mutation-form, env/deploy, concurrency, seed/fixture), and match invariants/experiences/skills by a new `risk_tags:` field on each record. **Invariants surface unconditionally when their tag matches a declared dimension** — no longer conditional on their parent experience's filename similarity (fact H: INV-SEC-0001 currently only surfaces if a file near the original incident is predicted). Path/keyword matching stays as a secondary signal. Records flagged `stale` by A3 are excluded and listed separately ("stale memory withheld: …").
- **Touches:** `tools/harness/retrieve.py`, `risk_tags` field added to `INV-*/EXP-*` YAMLs and skill frontmatter (one-time backfill, ~30 min).
- **Would have caught:** none of the seven retroactively; it makes the *next* phase's critical invariants unconditional on filename luck.
- **Cost:** half a day. **Type: generative** (retrieval keyed to declared risk shape, not past incident shape).

## Phase D — memory governance (small, targeted — not Codex's full apparatus)

- **D1.** Experiences/invariants/skills gain: `preconditions:`, `not_applicable_when:`, `expires_when:`, `last_verified_sha:`. A3 enforces presence for *skills* (the negative-transfer risk lives there — fact F: "no pooling without ADR" would have carried `expires_when: a pooled connection or cross-call transaction becomes necessary for atomicity`, and A3 would have flagged it the moment repository.py grew mutating methods).
- **D2.** `add-api-route.md` and `repo-model/index.yaml` re-verified and corrected as the first exercise of A3 (repository is no longer read-only; connection-per-call is demoted from rule to "Phase 0 note, superseded where atomicity is declared").
- **Cost:** half a day. **Type: checklist** fields enabling A3's generative staleness detection.

## Phase E — the five generators (mechanisms, not a framework)

Each is a small standalone script/test-pattern; together they are the anti-overfit answer — the seven known defects are *instances* of these five, and unknown-unknowns in the same dimensions fall out automatically:

1. **E1 Permission-matrix generator** (`tests/api/` pattern + risk.py emission): parametrized role × verb × agent-state tests generated from each surface's `actors.matrix` + `equivalent_verbs`. Catches #4-class. Cost: 1 day. **Generative.**
2. **E2 Env-parity check** (`tools/harness/env_parity.py`): diff the Settings/env fields the app *reads* (introspect pydantic Settings + `process.env` grep in frontend) against what docker-compose/e2e actually *provide* per service; fail on undeclared or unprovided. Catches #3-class (and future compose drift). Cost: half a day. **Generative.**
3. **E3 Seed-journey smoke** (`tests/api/test_seed_journeys.py`): for every principal the seed creates, execute its declared `must_be_able_to` journey via real API calls (login → read workspace → role-appropriate action). "Stack healthy" stops being evidence; "seeded actor can act" is. Catches #2-class. Cost: half a day. **Generative.**
4. **E4 Required-field omission fuzz**: for every mutating endpoint, introspect the pydantic body model; for each field the risk YAML marks required, send a body omitting it and assert 422 — never silent acceptance/partial write. Runs below the UI by construction. Catches #5-class. Cost: 1 day. **Generative.**
5. **E5 Interleaving harness** (`tests/api/test_*_concurrency.py` + a tiny barrier util): for each contended pair declared in the risk YAML, run verb A to just-after-read (via an injectable pause hook or two real connections with explicit txn control against real Postgres — compose already provides it), run verb B to completion, resume A; assert the declared invariant (no resurrection, no lost update, one 409). Real Postgres **only here and for migrations** — not everywhere (that part of Codex is right in the narrow form). Catches #6-class. Cost: 1.5–2 days, the hardest item. **Generative.**

Plus one **checklist** item:
6. **E6 Browser-QA visual floor**: every new page's e2e spec must include one geometry/computed-style assertion (INV-QA-0001's bounding-box pattern generalized: "text assertions must be accompanied by one layout assertion per page") and the gate stores a screenshot as evidence for the reviewer. Catches the no-CSS class the way a human's screenshot did. Cost: hours. **Checklist** — honest: this is the one place I accept a rule rather than a generator, because "looks wrong" is not mechanically enumerable; the screenshot-in-evidence at least puts the artifact in front of the reviewing agent every time.

**Git hygiene (#1):** not a new mechanism — enforce the existing schema's intent: agents work in per-task worktrees (`worktree` field, today always null), and A4's `complete.py` warns when a commit's files ⊄ `predicted_files` ∪ risk-YAML surfaces. Shared-index sweeps become impossible (worktrees) and detectable (file-set check). Cost: orchestration-prompt change + ~20 lines. **Checklist.** Catches #1-class.

---

## Judgment of the Codex RCA

**Right, adopt:** fail-closed gates; commit-bound evidence (`base_sha/head_sha/tree_clean/digest`); a harness-health gate; risk-kernel-then-profiles ordering; retrieval by impact rather than predicted files; memory-governance fields; risk-to-evidence traceability. Phases A–D above are compatible implementations.

**Overbuilt for a solo developer with subagents:** three-tier memory taxonomy and maturity profiles with `owner`/`review_date` (there is one owner; a `last_verified_sha` + `stale` flag does the work without governance theater); the 70/20/10 quota (a ratio to argue about, not a mechanism — the risk lint already forces the "20%" threat modeling where the shape demands it); real-PostgreSQL profiles broadly (needed only for interleaving + migration semantics, E5); independent acceptance-tests-before-implementation as a blanket rule (valuable, but doubling ceremony on every task; keep it only for surfaces the risk YAML marks `severity: critical` — auth/tenancy/state machines).

**What it underweights/misses:** (a) the harness's own records were stale and self-certifying at rest — its health gate gestures at this but does not specify **proof re-execution at HEAD** and stale-record exclusion from retrieval (A3/C are the fix); (b) the UI-unreachable ceiling — #5 proves e2e has a structural limit, so the primary assurance layer must be API-contract-level (B2's `below_ui_reachable` rule, E4); (c) seed-actor journey smoke (E3); (d) env-parity as a concrete deploy check (E2); (e) that the memory *caused* a defect (fact F → #6) — negative transfer is not just a hygiene problem, it is a defect generator, which is why D1 gates skills specifically.

## What I would NOT do, and why

- **Embeddings/vector retrieval** — corpus is ~15 YAMLs; tags + paths suffice; adds infra and false confidence.
- **Property-based/fuzzing framework (hypothesis everywhere), jepsen-style schedulers** — E4/E5 target the two dimensions where the shape is declared; general fuzzing is unbounded cost for a solo dev.
- **Mandatory pre-implementation acceptance suites for every task** — critical-severity surfaces only.
- **A gate dashboard / more prose reports** — the failure was never missing prose; it was unverified prose.
- **Rewriting the harness in a new tool/language** — 1.3k lines of working Python; extend it.
- **Seven defect-specific rules** — fails the owner's anti-overfit test by construction.

## Order of execution (value per effort)

| # | Item | Effort | Why this rank |
|---|------|--------|---------------|
| 1 | A1+A2+A4 fail-closed exit + review.py + sha-bound evidence | ~1.5 days | Every later mechanism depends on gates meaning something. A1 and A2 **ship together, required**: gate.py can only ever write `pending` for agentic_loop, so fail-closed without review.py leaves the gate permanently red with no legitimate path to pass |
| 2 | A3 harness self-check (+D1 fields, D2 backfill) | ~1.5 days | Kills the entire self-certification class (C,D,E,F,G) in one tool |
| 3 | B1+B2 risk YAML schema + lint/verify | ~2.5 days | The generative core; also unblocks C and E |
| 4 | E2+E3 env-parity + seed-journey smoke | ~1 day | Cheapest generators, biggest "healthy-but-unusable" coverage |
| 5 | E1+E4 matrix generator + field-omission fuzz | ~2 days | The below-the-UI assurance layer |
| 6 | C retrieval inversion | ~0.5 day | Needs B's tags first |
| 7 | E5 interleaving harness | ~2 days | Hardest; highest per-case cost; do once A–B make its obligations explicit |
| 8 | E6 visual floor + #1 worktree enforcement | hours | Cheap, low urgency |

Generative vs checklist, summarized: **generative** = A3, B1/B2, C, E1–E5 (defects fall out of declared shape); **checklist** = A1, A2, A4, D1, E6, worktree rule (necessary floor, would not find unknown-unknowns alone).

Ceremony honesty: steady-state per task adds one risk YAML (subagent-drafted, owner-read, ~30–45 min) and zero new manual gates — everything else is machine-run. That is the trade the owner asked for: a one-page traceable risk record instead of trusting green suites.
