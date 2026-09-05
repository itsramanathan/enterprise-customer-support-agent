# Fix 16 — Impact assessment and implementation plan

Companion to `16-analysis-before-change.md` (the design). This document is
fix 16 applied to itself: why, what class, every site the class touches,
what is deliberately left alone, how each unit is built and accepted, and
what it costs. Written 2026-08-27 for owner review before implementation
resumes.

State at time of writing: U1 RED commit `98b665f` is on `dev` (tests +
schema skeleton). U1 GREEN is half-written and **uncommitted**
(`tools/harness/analysis.py` 367 lines, `ANALYSIS-SCHEMA.yaml` edited). The
implementer was stopped on owner request. Nothing else changed.

---

## 1. Why (root cause of the gap this fix closes)

The harness certifies three things about a change: it was tested
(developer_loop), reviewed (agentic_loop), and seen in a browser
(browser_qa). It certifies nothing about the *thinking before the change*:
whether the author found the root cause, whether they looked for every
other place the same problem lives, whether the fix closes the class or the
instance.

Evidence this is a real gap, not a theoretical one:
- `docs/harness-rca-2026-08-27.md`: 5 of 15 hardening fixes (HD-001, 006,
  008, 011, 015) solved the named instance and stopped at the boundary of
  the one tool they touched. Nothing in the loop asked "where else?".
- `compile_experience.py:144` emits `root_cause: "PLACEHOLDER — requires
  human/reviewing-agent judgment"` and nothing rejects it. Root causes are
  written after the fix, optionally, and can stay blank forever.
- Task schema has no `kind`. A bug fix and a feature are indistinguishable
  to every tool.

## 2. Class

"A change can reach GREEN without a recorded, second-party-checked
statement of why it is needed and where else it applies." Every task is an
instance of this class. Fixing it for defects only would itself be an
instance fix — the owner asked for the class (design changes and features
included), with a proportionality carve-out for cosmetic edits.

## 3. Impact — every site the class touches

Sites enumerated by grep over `tools/`, `tests/`, `.harness/`, docs.
`role`: primary = the change lives here; sibling = same class, must move in
step; consumer = reads what changes, must not break; doc = must describe
the new loop.

### 3.1 New files (primary)

| Path | What | Unit |
|---|---|---|
| `.harness/tasks/ANALYSIS-SCHEMA.yaml` | field-by-field schema, tiers, kinds, refusal rules (skeleton exists at 98b665f) | U1 |
| `tools/harness/analysis.py` | `new` / `lint` / `sync` subcommands (half-written, uncommitted) | U1 |
| `tools/harness/_cosmetic.py` | behaviour-preserving classifier: Python AST equality with docstrings stripped, TS token-stream comparison, path allow/deny lists | U9 |
| `tests/harness/test_analysis.py` | U1 tests (exists at 98b665f, 372 lines) | U1 |
| `tests/harness/test_check_analysis_entailment.py` | rules §5.2, §5.3 | U2–U4 |
| `tests/harness/test_cosmetic_classifier.py` | U9 | U9 |
| `tests/harness/test_gate_localized_scope.py` | U10 | U10 |

### 3.2 Existing files modified (primary / sibling)

| Path | Role | Change | Why it is in scope | Unit |
|---|---|---|---|---|
| `tools/harness/check.py` (1925 loc, 19 `check_*`) | primary | +4 checks: `analysis.incomplete`, `analysis.missing_before_impl`, `analysis.site_untouched`, `analysis.tier_understated`, `analysis.predicted_files_drift`; wired into `run()` | the ledger validator is the only place a refusal has teeth | U2, U3, U4, U5, U9 |
| `tools/harness/review.py` (300 loc) | primary | `--attest-analysis` writes `reviewer_attestation` block; reuses `non_blank_id`, provenance writer, reviewer≠implementer rule | attestation must be tool-written, never hand-written | U6 |
| `tools/harness/retrieve.py` (652 loc) | sibling | reconcile reads `impact.sites`; unpredicted-touched files must be classified as sibling/not; `invariants_affected` feeds retrieval | already owns `predicted_files` reconciliation — the fourth-list drift risk lives here | U5 |
| `tools/harness/gate.py` (661 loc) | sibling | `developer_loop` gains `scope: localized` for `tier: cosmetic` — lint + typecheck + only proofs whose path is in the diff | owner's amendment; provenance must show the narrower run | U10 |
| `tools/harness/compile_experience.py` | sibling | for `kind: defect`, draft EXP from `why`/`class`/`strategy` instead of PLACEHOLDER | closes the "root cause written after, optionally" half of the gap | U7 |
| `tools/harness/_gate_provenance.py` | consumer | no change; `recorded_head_is_fresh_detailed` reused as the "first non-attestation commit" oracle | reuse, not modify | U3 |
| `.harness/tasks/SCHEMA.yaml` | primary | task record gains `tier`, `kind`, `analysis: TASK-NNNN.analysis.yaml`, `analysis_disposition: {kind: predates}`; `predicted_files` marked *derived* | every tool reads this schema | U1, U8 |
| `.harness/tasks/TASK-0001/0002/0005.yaml` | consumer | `analysis_disposition: {kind: predates}` | grandfather without retrofit | U8 |
| `.harness/tasks/TASK-0004.yaml` | consumer | `tier: full`, `kind: feature`, `analysis:` pointer (file authored when TASK-0004 starts, not now) | first task under the new loop | U8 |
| `.harness/tasks/TASK-0003.yaml` | consumer | `tier: exempt` (tombstone) | keep check.py quiet on it | U8 |
| `.harness/attestation-paths.yaml` | sibling | add `^\.harness/tasks/TASK-\d{4}\.analysis\.yaml$` | an analysis file commit must not itself count as the "first implementation commit" | U3 |
| `IMPLEMENTATION_LOOP.md` | doc | steps 1b Analyse, 1c Attest; step 8 reconcile against sites; step 10 auto-draft | operators follow this file | U8 |
| `CLAUDE.md` (repo) | doc | one line pointing at the analysis step | session bootstrap | U8 |
| `.harness/learned/repo-model/index.yaml` | consumer | add `analysis.py`, `_cosmetic.py` to the harness component map | doc-pointer check (`check_doc_pointers`) fails on unmapped tools | U8 |

### 3.3 Tests that must keep passing (consumers, expected to change)

Every test that reads `predicted_files` or the task schema:
`test_retrieve.py`, `test_retrieve_cli.py`, `test_check_commit_anchors.py`,
`test_record_preservation.py` (byte-identical round-trip of the real
ledger — U8's ledger edits must be made through the round-trip writer),
`test_atomic_writes.py`, `test_cli_id_validation.py`, `test_check.py`,
`test_review.py`, `test_gate.py`, `test_compile_experience.py`,
`test_structural_tests_are_paired.py` (new structural tests need
`structural-only:` markers or a paired behaviour test),
`test_developer_loop_ci_parity.py` (U10's localized scope must not break
the CI-parity assertion — localized is a *declared narrower* run, recorded
as such, not a silent one).

### 3.4 Deliberately out of scope (in_scope: false, with reason)

| Site | Reason |
|---|---|
| `tools/harness/kickoff.py` | HD-001 fix; separate defect, will be the first `kind: defect` task under the new loop |
| `tools/harness/_yaml.py` import guard | HD-006; same |
| `review.py` base-range bound | HD-008; same |
| `risk.py` | analysis and risk stay separate files with separate concerns (properties vs. impact); risk.py reads nothing from analysis. Merging them was considered and rejected — risk claims are per-property and attach proofs; analysis is per-task and attaches sites |
| Frontend / backend product code | none touched; harness-only change |
| ADRs | no architectural decision about the product changes. A short ADR-style note for the harness itself is *not* added — the harness's design record is `docs/harness-fixes/`, per `docs/harness-fix-plan.md` |
| Invariants (`INV-*`) | none affected. `check_discovery_coverage` categories unchanged |

### 3.5 What existing checks could break, and how each is handled

| Existing check | Risk | Handling |
|---|---|---|
| `check_attestation_allowlist` / forbidden probes | analysis files under `.harness/tasks/` match `^\.harness/tasks/TASK-\d{4}\.yaml$`? No — the pattern is anchored on `.yaml`, not `.analysis.yaml`. Must add a pattern explicitly (U3). Probe test added for `TASK-0004.analysis.yaml` |
| `check_record_id_mismatch` | filename stem `TASK-0004.analysis` ≠ `id: TASK-0004` | extend stem parser to strip `.analysis` the way it strips `.risk` |
| `check_doc_pointers` | new tools unmapped in repo-model index | U8 adds them |
| `test_record_preservation` (byte-identical real ledger) | U8 ledger edits | edits via `dump_roundtrip`; test re-baselines only if diff is exactly the added fields |
| `test_structural_tests_are_paired` | new structural tests | mark or pair |
| `check_kickoff_consistency` | unchanged | — |
| Fix 04 `check_commit_anchors` | an analysis-only commit inside a task's `commits:` list would trip `metadata_only` | attestation pattern (U3) makes it exempt, same as verdict commits |

## 4. Enforcement rules — precise statements

R1 **Analysis before implementation.** For a task with `tier ∈ {light,
full}`: let C₀ be the first commit in `commits:` that is not attestation-only
(fix 01 classifier). check.py FAILs `analysis.missing_before_impl` unless
`TASK-NNNN.analysis.yaml` exists at some ancestor of C₀ (`git cat-file -e
<sha>:<path>`), lints clean at that sha, and its `reviewer_attestation.agreed
== true` with `reviewer ≠` the task's implementer identity and
`head_sha` an ancestor of C₀.

R2 **Every declared site touched.** At `status ∈ {complete, verified}`:
`git diff --name-only C₀^..Cₙ` ⊇ `{s.path | s.in_scope}`. Missing → FAIL
`analysis.site_untouched: <path>`.

R3 **Tier honesty.** `light` whose diff touches a contract, migration,
`SCHEMA*.yaml`, or > 2 files → FAIL `analysis.tier_understated`.
`cosmetic` whose diff fails the behaviour-preserving classifier → FAIL
`analysis.tier_understated: <file>: <first differing token>`. Unclassifiable
file type → never cosmetic (fail-closed).

R4 **Single source of file lists.** `predicted_files == [s.path | s.in_scope]`
else FAIL `analysis.predicted_files_drift`. `impact.contracts ⊇
contracts_touched` else FAIL.

R5 **Defects.** `kind: defect` ⇒ `tier: full`, `why.reproduction` is a test
nodeid that exists at the RED sha (fix 05 runner `--collect-only`).

R6 **No hand-written attestation.** `analysis.py lint` FAILs
`attestation.hand_written` if the block is non-null in a file that has no
review.py-written provenance (`head_sha`, `diff_sha256` of the analysis file
at attestation time).

Limit (unchanged from design §8): R1–R6 verify presence, ordering, coverage,
identity. Truth of the root cause is the reviewer's judgement.

## 5. Plan — units, order, acceptance

Each unit: RED commit (tests only, failing count in body) → GREEN commit.
One Sonnet implementer. Fable reviews each unit by re-running its claims
**plus a sibling sweep**: grep every other call site of the thing the unit
changed; list them in the review note as touched / not-needed-because.

| # | Unit | Depends on | Acceptance (what I re-run) |
|---|---|---|---|
| U1 | schema + `analysis.py new/lint/sync` | — (RED landed) | `pytest tests/harness/test_analysis.py`; `lint` on a hand-broken file names every finding; `sync --dry-run` on scratch copy of TASK-0004 shows correct `predicted_files`; full suite + mypy clean |
| U2 | check.py `analysis.incomplete` + placeholder detection; `check_record_id_mismatch` stem fix | U1 | real ledger: check.py exit 0 (no task has an analysis yet, so no findings); scratch ledger with a PLACEHOLDER analysis → FAIL |
| U3 | R1 `analysis.unattested_before_impl` (planned here as `analysis.missing_before_impl`); attestation pattern; forbidden-probe test | U2 | scratch repo: task with impl commit before analysis → FAIL; analysis commit then impl → pass; analysis-only commit is not `metadata_only` under fix 04 |
| U4 | R2 `site_untouched` + R3 light-tier `tier_understated` | U3 | scratch repo: 3 sites declared, 2 touched → FAIL naming the third |
| U5 | R4 drift + reconcile against sites + `invariants_affected` → retrieve | U1 | `retrieve reconcile --dry-run` on scratch task lists unpredicted file and demands a site role; drift → FAIL |
| U6 | `review.py --attest-analysis` | U1 | reviewer == implementer refused; empty reviewer refused (fix 14); writes provenance; second attest after analysis edit is refused as stale (diff_sha256 mismatch) |
| U7 | R5 + EXP auto-draft | U1, U6 | defect task on scratch: `why.reproduction` nodeid absent at RED sha → FAIL; `compile_experience` output has no PLACEHOLDER in `root_cause` |
| U8 | grandfather + docs + repo-model + ledger field additions | U1–U7 | real ledger: check.py exit 0; `test_record_preservation` passes; IMPLEMENTATION_LOOP.md steps renumbered |
| U9 | `_cosmetic.py` classifier + R3 cosmetic | U4 | fixtures: typo-only Python diff → cosmetic; renamed variable → not; string literal change in `.tsx` → cosmetic; JSX attribute change → not; `pyproject.toml` → never |
| U10 | gate.py localized developer_loop | U9 | gate on a scratch cosmetic task runs only proofs in diff, records `scope: localized`; `test_developer_loop_ci_parity` still passes because scope is declared |

Re-gate at the end (same order that worked for fixes 01–15): rebuild
images → `check.py --write` + `risk verify` → commit → verdicts → gates →
read-only check. TASK-0001/0002/0005 must remain `verified` with
`analysis_disposition: predates`.

## 6. Rollback

Every unit is additive: new checks, new files, new optional fields. If a
unit is abandoned after GREEN, reverting its two commits restores the
previous ledger semantics — no existing task's status depends on the new
fields until U8 writes the dispositions. U8 is therefore the only unit
whose revert touches the ledger, and it is a pure field removal via the
round-trip writer.

## 7. Cost (from `16-analysis-before-change.md`, updated for 10 units)

Measured baseline (fixes 01–15): Sonnet ≈ 83k output / 1.3M cache-write /
87M cache-read per unit incl. 47% bounce rate; Fable ≈ 27k output per unit;
Opus advisor ≈ 50k output per unit.

10 units → Sonnet ≈ 0.85M output / 13M cache-write / 870M cache-read;
Fable ≈ 0.3M output; Opus ≈ 0.5M output. U9 is the least certain (the TS
token-stream comparison is new code, no prior fix to copy); budget one
extra bounce there.

Ongoing per task after landing: cosmetic 0; light +15–30k; full +50–100k
across author + reviewer. Break-even against one avoided bounce per ~3
tasks.

## 8. Decision requested

Approve resuming at U1 GREEN (finish the uncommitted `analysis.py` against
the RED tests already on `dev`), then U2–U10 in the order above. Or amend.
