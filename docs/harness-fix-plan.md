# Fable fix plan — 20 harness defects, implementation-ready

Successor to `docs/harness-redesign-plan.md` (Phases A–E + Amendment 1). This plan preserves the amendment's framing: the missing layer is **invariants universally quantified over instances enumerated FROM CODE**, and every mechanism is placed on the enforcement-strength hierarchy (1 impossible-by-construction, 2 universally checked, 3 per-instance tested, 4 reviewed, 5 documented). Every mechanism states what the machine **REFUSES** that it accepts today.

---

## 1. Root causes — 20 defects collapse to 5

Every defect maps to exactly ONE root cause (cross-links noted in prose, not in the mapping).

| RC | Name | Defects | Same-defect groups |
|---|---|---|---|
| **RC1** | **The ledger believes what it is told.** Records are hand-writable YAML: nothing validates schema, binds evidence to commits, distinguishes tool-written from forged, re-executes proofs, or runs enforcement on push. | D1 D2 D3 D4 D5 D6 D12 D19 D20 | **D5≡D6** (D5 is the instance — INV-SEC-0001's dead path; D6 is the class — proofs never revalidated). **D1≡D20** (both are "no enforcement path": exit-0-on-pending locally, gate-never-runs on push in CI — one missing refusal, two doors). D3 and D4 are two halves of one property: evidence provenance (bound to *what state* + *by whom*). |
| **RC2** | **Coverage quantified over declarations, not code.** Retrieval, prediction, and adequacy all range over what someone typed into YAML; the actual diff, the actual route table, the actual claims are never enumerated. | D7 D8 D9 D13 D14 D18 | D13≡D14 at root (one coarse outcome ↔ no claim→evidence decomposition — same missing artifact, the claims list). |
| **RC3** | **Author is the only oracle.** The implementer frames the behavior, the proof, and the verdict; nothing separates roles or timestamps the framing relative to implementation. | D15 | Cross-link: D4's *attribution* half is RC1's provenance fields; its *independence* half is RC3 — one mechanism (review.py) serves both. |
| **RC4** | **Evidence substrate weaker than the claim.** Claims about FK/tenancy/locking/rollback proven on fakes; claims about user outcomes proven on one happy path. | D16 D17 | — |
| **RC5** | **Memory has no truth-maintenance.** Learned records have no applicability boundary, no expiry, no staleness detection; a Phase-0 convention became a defect-generating rule. | D10 D11 | D5/D6 are the invariant-store instance of the same rot — fixed by RC1's mechanism, listed there. |

---

## 2. Mechanisms

Levels per the amendment. "REFUSES" = machine behavior, phrased as what exits nonzero / declines to write.

### M1 — `check.py`: the universal ledger validator
- **Files:** NEW `tools/harness/check.py`, NEW `tests/harness/test_check.py`; check.py also **generates** `.harness/learned/evals/README.yaml` (it stops being hand-kept).
- **Closes:** D2, D5, D6, D12; D10's dead-doc-pointer half (IMPLEMENTATION_LOOP.md). Enables D19's visibility rule (M5) and D11's field enforcement (M7).
- **Level:** 2 (one check ranging over every record discovered by globbing `.harness/**/*.yaml` — a new task file or invariant is covered with no registration).
- **Type:** generative — produces failures for staleness modes nobody enumerated. **Effort:** ~1 day.
- **What it checks:**
  1. Every `.harness/tasks/TASK-*.yaml` validates against SCHEMA.yaml: status in enum, required keys, gate-block shape (D2). **Plus status–gate entailment:** `verified`/`complete` requires every required gate `pass` with full provenance fields at a recorded sha — a legal terminal status hand-set over a `pending` gate (TASK-0002's actual trick, minus the typo) exits 1.
  2. Every ACTIVE invariant with `proof_status: passing`: `proof.path` exists; `proof.command` **collects ≥1 test** (`pytest --collect-only -q` / `vitest list`); **passes at HEAD**; on pass, stamps `last_verified_sha`. Absent/uncollectable/failing → `proof_status: broken`, exit 1 (D5, D6).
  3. `evals/README.yaml` is regenerated from invariants; a hand-edited drift fails (D5's echo in V4).
  4. `kickoff.yaml` consistency: `last_verified_commit` is an ancestor of HEAD; every phase marked `next`/`in-progress` agrees with the task ledger (a closed task in a `next` phase = inconsistency); `kickoff.py` gains a blocking banner when check.py-recorded state is red (D12).
  5. Every doc path named by CLAUDE.md/harness records exists on disk (D10-pointer).
  6. Skills/repo-model records: require `last_verified_sha` + M7 fields; if HEAD touched a record's referenced files since, flag `stale` (feeds M6 exclusion).
- **REFUSES (today accepted):** exits 1 on `status: done`; exits 1 on `status: verified|complete` while any required gate is not a provenance-complete `pass`; exits 1 on a `passing` proof whose file is deleted or whose command collects 0 tests or fails at THIS revision; exits 1 on kickoff/ledger contradiction; exits 1 on a harness-named doc that doesn't exist.

### M2 — fail-closed gates + `review.py` (sole writer of the review verdict)
- **Files:** `tools/harness/gate.py` (modify), NEW `tools/harness/review.py`, `.harness/tasks/SCHEMA.yaml` (gate block gains `reviewer`, `base_sha`, `head_sha`, `tree_clean`, `diff_sha256`, `command`), NEW `tests/harness/test_gate_fail_closed.py`, `tests/harness/test_review.py`.
- **Closes:** D1, D3, D4; D20's local half.
- **Level:** 2. Honest residual, stated plainly: schema-required fields make a bare hand-written `agentic_loop: pass` fail M1 validation, but a **fully-faked record with all fields remains writable by hand**. The defense is not impossibility, it's staleness: `head_sha` binding voids any verdict the moment a commit lands after it, and `diff_sha256` (hash of `git diff base..head`) is computed only by review.py, so a forgery must also forge the hash consistently. This is level 2, not level 1 — do not claim otherwise.
- **Type:** checklist (the floor everything else stands on). **Effort:** ~1 day.
- **Behavior:**
  - `gate.py` exits nonzero unless every required gate is `pass` **with a `head_sha` equal to current HEAD and `tree_clean: true`**. `pending`/`skipped` = failure. No accept-pending flag on the enforcement path.
  - Every gate result records `base_sha`, `head_sha`, `tree_clean`, and the normalized command actually run (D3).
  - `review.py TASK-NNNN --verdict pass|fail --range A..B --reviewer <id>` is the only sanctioned writer of `gates.agentic_loop`; it refuses `--reviewer` equal to the task's `agent` id (implementer ≠ reviewer, D4/RC3 cross-link) and refuses a dirty tree.
- **REFUSES (today accepted):** `gate.py` exits 1 on pending/skipped required gates; refuses to count an agentic `pass` lacking provenance fields or whose `head_sha` ≠ HEAD; `review.py` refuses implementer-as-reviewer and dirty-tree verdicts.

### M3 — enforcement on every integration path
- **Files:** `.github/workflows/harness-gate.yml` (add `push: branches: [main, dev]`), `python-ci.yml` + `frontend-ci.yml` (add a fast `harness-check` job: `python3 -m tools.harness.check`).
- **Closes:** D20 (with M2's local half).
- **Level:** 2. **Type:** checklist. **Effort:** ~2 hours.
- **REFUSES:** a direct push to dev/main that skips the browser gate or carries an invalid ledger — today V9's exact hole.

### M4 — the invariant suite: universally quantified, code-enumerated
- **Files:** NEW `tests/invariants/test_route_authz.py` (the V11 check: enumerate APIRoutes via `route.original_router.routes`, walk `dependant.dependencies` recursively; every workspace-scoped route must carry a membership dependency — ~20 lines, feasibility proven at HEAD: 17 routes, 10 scoped, 0 missing), NEW `tests/invariants/test_mutating_routes_audited.py` (every mutating route writes an audit event — enumerate, not enumerate-by-hand), plus migration-manifest test (exists — the exemplar). Invariant YAMLs gain `kind: universal | per-instance`; a `universal` invariant's proof IS its enumerating test.
- **Closes:** D7's *enforcement* half (see §6 — D7 is misdiagnosed as retrieval). Structurally answers the owner's "new route added later is covered with no YAML edit."
- **Level:** **2 by construction** — the only mechanism in this plan at the amendment's target strength; foreground it. **Type:** generative. **Effort:** ~1 day.
- **REFUSES:** merging a new workspace-scoped route with no membership dependency, or a new mutating route with no audit write — with zero registration anywhere.

### M5 — risk YAML: pre-implementation claims, machine-readable maturity
- **Files:** NEW `.harness/tasks/RISK-SCHEMA.yaml`, NEW `tools/harness/risk.py` (lint + verify), NEW `tests/harness/test_risk.py`; per-task `TASK-NNNN.risk.yaml` from next phase on (worked `publish` example already drafted in the prior plan §B3 — reuse it).
- **Closes:** D13, D14, D15, D18, D19.
- **Level:** 3 checked at level 2 (risk.py ranges over every claim in every risk YAML). **Type:** generative core. **Effort:** ~2 days.
- **Design:**
  - `evidence:` is a list of `{claim, proof, kind, maturity, verified_sha}` — one claim per independent behavior (D13/D14): the coarse `user_outcome` decomposes here, and `design_risks:` entries must each name the evidence id that discharges them (D18).
  - `maturity:` enum per claim: `demonstrated | required_by_release: <phase> | accepted_risk: {owner, date, reason} | blocking` (D19). **accepted_risk is never-pass AND never-silent**: it never counts toward verification, and check.py prints the open accepted_risk register on every run.
  - **D15 ancestry rule, precisely:** the commit that introduces `TASK-NNNN.risk.yaml` (found via `git log --diff-filter=A -- <path>`) must be an ancestor (`git merge-base --is-ancestor`) of the task's **first commit in `commits:`, RED commits included**. Retro exception: tasks already `complete` before this mechanism lands carry `risk_yaml: retro` and are exempt — the rule binds from the next task forward only.
  - `risk.py verify TASK-NNNN`: every claim's proof exists, collects ≥1 test, passes at HEAD; every `blocking` claim demonstrated.
- **REFUSES:** `risk.py verify` exits 1 on any blocking claim without a passing proof, on a design risk naming no evidence id, on accepted_risk counted as pass, and on a risk YAML younger than the first implementation commit.

### M6 — retrieval from the diff + completion reconciliation
- **Files:** `tools/harness/retrieve.py` (modify: `--diff base..head` mode enumerating actually-changed files + their first-degree imports; `risk_tags` matching; stale-record exclusion with a "stale memory withheld: …" listing), SCHEMA.yaml `reconciliation:` block; check.py (owned by M1's unit) enforces it on `complete`.
- **Closes:** D8, D9; D7's context-provisioning half.
- **Level:** 2 over declared+actual surfaces. **Type:** generative. **Effort:** ~1 day.
- **Reconciliation (D9):** at completion, `retrieve.py --reconcile TASK-NNNN` diffs `predicted_files` against `git diff --name-only` over the task's commits; unpredicted-touched files are written into `reconciliation.unpredicted:` and retrieval is re-run over them; a `complete` task without the block fails check.py.
- **D7 note:** with 3 invariants, ranking is premature — **all critical invariants print unconditionally on every retrieval**, and their enforcement doesn't depend on retrieval at all (M4).
- **REFUSES:** check.py exits 1 on a `complete` task with no reconciliation block; retrieve.py refuses to serve a record flagged stale.

### M7 — memory truth-maintenance
- **Files:** schema fields on EXP/INV/skill records: `preconditions`, `not_applicable_when`, `expires_when`, `maturity`, optional `counterexample`; backfill of `add-api-route.md` (pooling rule demoted to "Phase 0 note, superseded where atomicity is declared" — this rule *generated* prior defect #6), `repo-model/index.yaml` ("Read-only Protocol" corrected), `verify-a-user-outcome.md`, `add-migration.md`.
- **Closes:** D10, D11. **Level:** fields are 5; check.py's presence/staleness enforcement lifts to 2. **Type:** checklist enabling M1's generative staleness. **Effort:** ~half day.
- **REFUSES:** check.py exits 1 on a skill lacking applicability fields; retrieval (M6) refuses expired/stale skills.

### M8 — substrate honesty: real infra + adversarial browser floor
- **Files:** NEW `tests/api/conftest.py` marker `infra` + compose-Postgres fixture; NEW `tests/api/test_infra_semantics.py` (FK/tenant constraint violation, rollback-on-error, `SELECT … FOR UPDATE` contention, concurrent version allocation, migration postconditions — against the real compose DB, not fakes); e2e: per critical surface a fixed adversarial trio — role-variant journey, one transport-failure injection (`page.route` abort on the mutating call), keyboard-path on any production-impacting confirmation.
- **Closes:** D16, D17 — **proportionally** (see §5: the full D17 matrix is deliberately not built).
- **Level:** 3, selected by risk YAML `kind: infra` claims. **Type:** checklist floor. **Effort:** ~2 days.
- **REFUSES:** risk.py exits 1 when a claim tagged `kind: infra` points at a fake-backed test (`proof` must live under the `infra` marker); when a `production_impacting: true` surface lacks the adversarial trio.

---

## 3. Work breakdown — parallel Sonnet units

TDD throughout: RED commit (failing test) then GREEN commit (fix), pathspec-scoped (`git commit -- <owned paths>`). No two units share a file.

**U0 — schemas (serial, first; ~half day).**
Owns: `.harness/tasks/SCHEMA.yaml`, NEW `.harness/tasks/RISK-SCHEMA.yaml`, NEW schema-field docs in `.harness/learned/README.md`.
Does: M2's gate-block fields, M5's risk schema, M7's record fields, M6's reconciliation block, `kind:` on invariants. Pure schema/doc — no tool edits.
Accept: schemas parse; every field documented with writer + when-written; no tool behavior changed.

**Wave 1 (parallel, after U0):**
- **U1 — check.py (M1).** Owns `tools/harness/check.py`, `tools/harness/kickoff.py` (blocking banner per M1.4), `tests/harness/test_check.py`. RED: fixture-copy of the live INV-SEC-0001 dead path must make check.py exit 1 (the specimen is the RED case, per V3); plus fixtures for `status: done`, kickoff contradiction, missing doc. Accept: check.py run at repo HEAD **fails** on exactly the known-broken records (INV-SEC-0001, evals README drift, TASK-0002, kickoff, IMPLEMENTATION_LOOP pointer) and nothing else; evals/README generator round-trips.
- **U2 — gate/review (M2).** Owns `tools/harness/gate.py`, NEW `tools/harness/review.py`, `tests/harness/test_gate_fail_closed.py`, `tests/harness/test_review.py`. Accept: gate.py exits 1 on pending/skipped/stale-sha; review.py refuses implementer-as-reviewer, dirty tree; writes all provenance fields.
- **U3 — risk.py (M5).** Owns `tools/harness/risk.py`, `tests/harness/test_risk.py`, worked `TASK-0003.risk.yaml` example. Accept: verify fails on blocking-unproven, accepted-risk-as-pass, ancestry violation (test with a scripted throwaway git repo).
- **U4 — retrieve/reconcile (M6).** Owns `tools/harness/retrieve.py`, `tests/harness/test_retrieve.py`. Accept: `--diff` mode surfaces a record matched only by an actually-touched file; critical invariants always print; stale exclusion listed.
- **U5 — invariant suite (M4). Zero dependencies — dispatch in wave 1; it is the plan's only level-2-by-construction item.** Owns `tests/invariants/`. RED: temporarily-added unprotected route fixture (in-test app instance, not the real app) fails the check. Accept: suite passes at HEAD (17/10/0 per V11); adding a scoped route without membership dep in the test app fails.

**Wave 2 (after U1, U2):**
- **U7 — record repairs.** Owns everything under `.harness/` data (tasks/TASK-0001,0002.yaml, learned/invariants/*, learned/skills/*, learned/repo-model/index.yaml, kickoff.yaml) — no tool files. Does: repoint INV-SEC-0001 to its real backend session test (locate it; if none exists, write it — that's the honest outcome); normalize TASK-0002 with a `retro_normalized: {from: done, by, date}` annotation — status is **entailed by gate reality** (M1.1): if `agentic_loop` gains provenance fields citing the actual review that occurred, `verified`; if it must revert to `pending`, status is `gated`, never `verified`; regenerate evals/README via check.py; update kickoff.yaml; M7 backfill. Accept: `check.py` exits 0 at the end of this unit and **only** at the end.
- **U8 — substrate (M8).** Owns `tests/api/test_infra_semantics.py`, `tests/api/conftest.py` additions, `e2e/tests/adversarial-*.spec.ts`. Accept: infra tests pass against compose Postgres and are skipped-with-failure (not silent) when DB absent locally but required in CI; adversarial trio green on the publish surface.

**Wave 3 (after U7):**
- **U6 — CI (M3).** Owns `.github/workflows/*.yml`. Accept: harness-check job in all three workflows; harness-gate has push triggers; a scripted broken-record branch goes red.

Dependency order: U0 → {U1,U2,U3,U4,U5} → {U7,U8} → U6. **U6 depends on U7**, not merely U1/U2 — CI must not learn to check a ledger that is still knowingly broken.

---

## 4. Migration/rollout — never permanently red

Exact commit sequence (each its own commit, batched locally per push-gating rules):

1. U0 schemas (behavior-neutral).
2. U1 RED: `test_check.py` fixtures encoding the live breakages → U1 GREEN: check.py; **run it at HEAD and record its real failures in the commit message** — the mechanism demonstrably catches the specimen before anyone fixes the specimen (V3's requirement).
3. U2 RED → GREEN: review.py + provenance fields. gate.py fail-closed flips **in this commit and not before** — review.py is the legitimate path to an agentic `pass`; flipping earlier leaves the gate permanently red by construction (gate.py can only write `pending`).
4. U3/U4/U5 land in any order (independent).
5. U7 repairs → check.py exits 0. First actionable run, not a wall: by then the failure list is exactly the five known items, each with a repair in the same commit series.
6. U6 CI: harness-check job first (fast, no browser), then the harness-gate `push:` trigger flip **last** — after a local `check.py` + `gate.py` green run is recorded.

Currently-broken records: none are "fixed" before step 5, and each repair commit references the check.py failure it clears — the specimen's purpose (prove the mechanism) is preserved in history.

---

## 5. What NOT to build; low-priority calls

- **No retrieval sophistication** (embeddings, vector store, ranking tuning). Corpus is ~10 records; print all critical invariants unconditionally. D7's real fix is M4, not better search.
- **No transitive-dependency graph engine for D8.** First-degree imports of changed files is proportionate; a full import-closure walker is framework-building for a solo repo.
- **No full D17 adversarial matrix** (alternate orders × dirty state × roles × transport × viewport × keyboard per route). At developer-preview maturity: the fixed trio on production-impacting surfaces, remainder recorded as `accepted_risk` entries — dogfooding M5's D19 mechanism instead of pretending coverage.
- **No full real-infra migration of the test suite (D16).** Fakes stay for logic tests; only claims tagged `kind: infra` must run against compose Postgres. No testcontainers buildout — the compose stack already exists for e2e.
- **No independent-human-review org process (D15).** Solo repo: independence is mechanical (pre-implementation ancestry + reviewer id ≠ implementer id, distinct agent session). Building more is theater.
- **Low priority:** D17's viewport/keyboard beyond confirmations (accepted-risk register); E5-style interleaving harness from the old plan (deferred until M5 declares contended surfaces for a new phase); kickoff auto-writing (deliberately stays read-only — see §6).

## 6. Misdiagnoses

- **D7/D8 are framed as retrieval-quality defects. The root cause is that enforcement of critical invariants was ever delegated to retrieval.** Retrieval provisions context; only an always-running suite enforces. Best-possible retrieval still leaves invariants at level 4. M4 moves them to level 2; M6 then merely improves context. This is the report's one structural mis-framing.
- **D1 alone is misleading:** fixing the exit code without review.py makes the gate *permanently* red (gate.py can only write `pending` for agentic_loop) — the defect pair is D1+D4, shipped together.
- **D12 is not "kickoff.py should write kickoff.yaml."** Single-writer discipline is correct; the defect is that nothing *checks* the hand-written file against the ledger. Fix is derivation+comparison (M1.4), keeping the file human-owned.
- **D10's IMPLEMENTATION_LOOP.md hole** is a CLAUDE.md doc bug, not memory rot — closed by M1.5's pointer check, not by memory governance.

## 7. Ranking — what ships first

| # | Ship | Why |
|---|---|---|
| 1 | U0 + U1 + U2 (validate, fail-closed, provenance) | Every later mechanism presumes the ledger can refuse; ~2.5 days kills RC1's core (D1–D6, D12) |
| 2 | U5 invariant suite | Highest strength-per-line in the plan; the amendment's thesis made real (~1 day) |
| 3 | U7 repairs + U6 CI | Turns local honesty into enforcement on every push (D20) |
| 4 | U3 risk.py | RC2/RC3: claims, maturity, ancestry (D13–D15, D18, D19) |
| 5 | U4 retrieval + U8 substrate | Context quality and substrate honesty (D8, D9, D16, D17) |
