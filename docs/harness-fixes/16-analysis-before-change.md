# Fix 16 — Analysis before change (root cause + impact, for every task)

Status: APPROVED 2026-08-27; building in the harness batch of 2026-09-04 — see
the Status table at the end.

## Problem in one sentence

The harness proves that code was *tested* and *reviewed*; it does not prove
that anyone understood *why* the change was needed or *where else* the same
change belongs before the first line was written. Fixes 01–15 demonstrated
the cost: five of them solved their own instance and stopped at the edge of
the tool they touched (HD-001/006/008/011/015), because no step asked.

## What the owner asked for

Every change — defect fix, design change, incremental feature — goes through:
(1) root cause / motivation, (2) impact analysis, (3) only then
implementation, at the class level, not the instance. Mechanically enforced,
not prose.

## Design

### 1. Where it lives: `TASK-NNNN.analysis.yaml`

Sibling file, same pattern as `TASK-NNNN.risk.yaml`. (Alternative: extend the
task schema in place. Rejected — the task record is written by five tools; a
separate file has one writer and one reader, and the risk file precedent
already works.)

```yaml
id: TASK-0004
tier: full                       # exempt | light | full — see §3
kind: feature                    # defect | design_change | feature
why:                             # root cause (defect) or motivation (feature)
  statement: >
    ...
  evidence: [ "docs/...", "EXP-0006", "HD-008" ]
class: >                         # the GENERAL pattern this change belongs to
  ...
impact:
  sites:                         # every place the class lives
    - path: tools/harness/review.py
      role: primary
      in_scope: true
    - path: tools/harness/gate.py
      role: sibling               # same class, different tool
      in_scope: true
    - path: tools/harness/kickoff.py
      role: sibling
      in_scope: false
      reason: "phase 3 — recorded as LIM-..."   # required when false
  contracts: [ ... ]             # must ⊇ task.contracts_touched
  invariants_affected: [ INV-API-0001 ]
  adrs: [ ADR-0012 ]
  sole_instance: false           # true only with `reason`
strategy: >                      # how the class is closed, not the instance
  ...
reviewer_attestation:            # written by review.py, never by hand
  reviewer: null
  head_sha: null
  agreed: null                   # true | false
  notes: null
```

### 2. The one rule that has teeth

**A task's first non-attestation commit is refused unless a complete,
reviewer-attested analysis exists at an ancestor sha.**

Everything needed already exists:
- "non-attestation commit" — fix 01's classifier (`attestation-paths.yaml`).
- "ancestor sha" / ordering — fix 04's commit anchors.

**Definition — "first implementation commit" (batch-plan A3, 2026-09-04).**
`.harness/tasks/TASK-NNNN.analysis.yaml` is deliberately NOT on the
attestation allowlist, so committing the analysis is itself a
non-attestation change — read literally, fix 01's classifier would make
the analysis commit the commit that needs a prior attested analysis
(self-refusal). The rule therefore anchors on the task's own record set
instead: the first implementation commit is **the first entry in the
task's `commits:` list (fix 04's order) whose touched files include
anything outside `.harness/tasks/TASK-NNNN.*`** — the task record, its
`.risk.yaml`, `.analysis.yaml`, `.subtasks.yaml` sidecars are the only
paths that do not count. Each entry is enumerated against its FIRST
parent (`git diff-tree --root --diff-merges=first-parent`, the same side
fix 04's `first^..last` range reads), so a merge commit's diff is what the
merge brought onto the mainline and a root commit's is its whole tree — a
task that records only its merge commit anchors on that merge rather than
slipping past the rule (review round 2, 2026-09-04). A commit git cannot
enumerate is blocking `analysis.no_impl_anchor`, never a silent skip: an
absent diff is not evidence of an empty one (`--diff-merges=first-parent`
needs git >= 2.31; on an older git every task with commits is loudly
`no_impl_anchor`, never quietly exempt). Consequences the check
(`check.py check_analysis_attested_before_impl`, U3) spells out in its
message: an analysis committed in the SAME commit as the first source
change has no ancestor carrying it and is refused; the analysis must be
committed, then attested, in earlier commits. The analysis is read AT
the ancestor sha (`git show`), never from the working tree, and lints
with the one shape rule (`attestation.hand_written`, batch integration
R-A): a `reviewer_attestation` block is clean when it is null (the
skeleton) or in exactly the shape `review.py --attest-analysis` writes —
non-blank reviewer, full 40/64-hex `head_sha`, bool `agreed`, str-or-null
`notes`, exactly those four keys; anything else is hand-typed. There is no
longer a `attestation_must_be_null` switch — the same lint judges the
file at every point of its life. (A block hand-typed in exactly the
writer's shape is undetectable by design; that is what identity-binding
and the git history are for.) The analysis is judged as it stands at
`first^`, the parent of the first implementation commit — the latest
state the implementer could have worked from — not at "any qualifying
ancestor": attest at A, rewrite or delete at B, implement at C fails
(review round 2, 2026-09-04).
- "complete" — `compile_experience.py`'s placeholder detection, extended:
  every `>` block non-empty, no `PLACEHOLDER`, `sites` non-empty unless
  `sole_instance: true` with `reason`, every `in_scope: false` has `reason`.
- "reviewer-attested" — fix 14's `non_blank_id`; reviewer ≠ implementer, same
  rule as verdicts.

Second rule, at completion: **the task's commits must touch every
`in_scope: true` site.** Mechanical: `git diff --name-only` over the task's
commits (fix 04 already computes this) ⊇ in-scope paths. Miss one → check.py
FAIL `analysis.site_untouched`. This is the check that catches "you said the
class lives in four places, your diff touched one."

**A malformed analysis is a finding on its task, never a traceback.** Every
reader of an analysis document — `lint_analysis`, `in_scope_paths`, the U3/
U4/U5 rules, `retrieve.py reconcile` — goes through ONE shape walker
(`analysis.AnalysisShape`): a non-mapping `why` / `impact` / `impact.sites[i]`
/ `reviewer_attestation`, a non-list `impact.sites` / `contracts` / `adrs`,
or a list-shaped document is `field_not_mapping <path>` / `field_not_list
<path>` / `document_not_mapping` (a list-shaped OR empty file) from lint,
blocking `analysis.malformed <TASK>` from U5 (the one reporter; U4 reads
the same coerced document), and `unattested_before_impl` (lints dirty) from U3 —
and the check goes on to the next task. Before this (review round 3,
2026-09-04) one `impact: 5` aborted `check.py` with an AttributeError and
hid every other task's findings — fix 03's failure mode.

### 3. Proportionality tiers (so cost tracks impact, not activity)

| Tier | Applies to | Required |
|---|---|---|
| `exempt` | attestation-only commits (ledger, dreams, docs under allowlist) | nothing — fix 01 already exempts them |
| `cosmetic` | typos, spelling, comments, docstrings, wording in markdown / JSX text nodes (not string literals — R-H); **no behaviour change** | no analysis file. Task record carries `tier: cosmetic`. Testing is localized: gate runs only the proofs whose `path` is in the diff (plus lint/typecheck); the full suite is not required. |
| `light` | ≤ 2 files, no contract/ADR/migration/schema touched, no `defect` kind | `why.statement`, `class`, `sole_instance` or ≥1 sibling, reviewer attestation. No `strategy`, no ADR list. |
| `full` | everything else; every `kind: defect` regardless of size | all fields |

Tier is *declared* by the author and *checked* by check.py against the
task's actual diff at completion: a `light` task whose commits touch a
contract, migration, `SCHEMA.yaml`, or >2 files is FAIL `analysis.tier_understated`.

`cosmetic` is checked mechanically as "no behaviour change" (owner's
amendment 2026-08-27 — "we don't want to waste time unnecessarily"):
- Python files: `ast.dump` of before and after, with docstrings stripped,
  must be identical (comments and docstrings are not in the AST; any
  identifier, literal, or structure change breaks equality).
- `.ts`/`.tsx`: diff must be confined to comments, whitespace, or JSX text
  nodes — checked by tokenizing both sides and comparing the token stream
  with comments dropped and JSX text collapsed. A change INSIDE a string or
  template literal is NOT cosmetic (owner decision R-H, 2026-09-04,
  fail-closed: a URL, a key, a user-visible message are behaviour; literal
  tokens are compared verbatim, so a quote-style change is not cosmetic
  either). A JSX attribute value is a string literal, not a text node.
  Two disclosed costs, ACCEPTED by the owner (2026-09-05) as fail-closed
  refusals — both measured at 0 tracked files: (1) a valid division followed
  by a `//` line comment on the SAME line (`a / b; // note`) is refused; (2) a
  regex literal whose body contains two adjacent slashes (`/[//]/`) is
  refused on any line. Either reads as "not proven cosmetic", never as a pass.
- `.md`/`.yaml` under docs, `frontend/**/*.md`, `ADR/`: always cosmetic-eligible,
  EXCEPT `.harness/**/SCHEMA*.yaml`, `.harness/attestation-paths.yaml`,
  `.harness/sanctioned-exceptions.yaml`, `docker-compose*.yml`, `pyproject.toml`,
  `package.json`, `*.config.*` — never cosmetic.
- Migrations, `src/contracts/`, `e2e/`, `tests/`: never cosmetic.
- Attestation-only ride-alongs are EXEMPT from the cosmetic verdict (owner
  ruling 2026-09-05, S9 deviation (a)): paths accepted by
  `_is_attestation_path` — the fix 01 `LEDGER_TASK_RECORD_RE` floor plus the
  `.harness/attestation-paths.yaml` allowlist, exactly the set fix 04 already
  calls "not evidence" — are skipped, so a task's own gate stamp in its own
  commit is not behaviour; an unloadable allowlist exempts only the floor.
Any file failing its rule → FAIL `analysis.tier_understated` naming the
file and the first differing token. Fail-closed: an unclassifiable file
type is never cosmetic.

Localized testing for `cosmetic`: `gate.py` developer_loop runs lint +
typecheck + only proofs whose `proof.path` lies in the task's diff; records
`scope: localized` in the gate provenance so the ledger shows the narrower
run. `verified` still requires the gates; they are simply cheaper.

### 4. Overlap with existing per-task lists — made explicit, not tolerated

A task already carries `predicted_files`, `contracts_touched`, `retrieval:`,
and risk claims. A fourth file list would drift. Resolution:

- `impact.sites` is **authoritative**. `predicted_files` becomes derived:
  `analysis.py sync` writes `predicted_files = [s.path for s in sites if in_scope]`;
  check.py FAILs `analysis.predicted_files_drift` if they differ.
- `impact.contracts ⊇ contracts_touched`, checked.
- Step 8 reconcile (already diffs predicted vs actual) now reconciles against
  `impact.sites` — unpredicted-touched files must be added as sites with a
  role, which forces the "was this a sibling I missed?" question at the
  moment it can still be answered.
- `impact.invariants_affected` feeds `retrieve.py` (critical invariants
  already print unconditionally; affected ones now print too).

### 5. Defects specifically

`kind: defect` additionally requires:
- `why.reproduction: <RED test nodeid>` — must exist at the RED sha
  (fix 05's runner already resolves nodeids).
- Tier forced to `full`.
- On task completion, `compile_experience.py` auto-drafts `EXP-NNNN` from
  `why` + `class` + `strategy` — no more `PLACEHOLDER` root causes.

### 6. Loop change (IMPLEMENTATION_LOOP.md)

Step 1 Propose → **new step 1b Analyse** (`python3 -m tools.harness.analysis
new TASK-NNNN --tier light|full --kind feature|defect|design_change`, author
fills, `analysis lint`, `analysis sync`) → **new step 1c Attest** (`python3
-m tools.harness.review TASK-NNNN --attest-analysis --reviewer <id>
[--agreed | --disagree --notes "..."]`) → step 2 Retrieve (now reads
`impact`) → step 3 Risk → step 4 RED/GREEN (gated by §2) → … → step 8
Reconcile (now against sites) → step 10 Learn (auto-drafted for defects).
Landed in IMPLEMENTATION_LOOP.md by U8 (batch S10, 2026-09-04) with the
flags as argparse actually spells them;
`tests/harness/test_docs_track_check_finding_ids_and_cli_flags.py` holds
every flag that document names to the CLIs' `--help`.

### 7. Grandfathering (widened 2026-09-04, batch-plan D3)

Every task that landed before U3 existed — **TASK-0001, 0002, 0004..0016** —
carries on its task record:

```yaml
analysis_disposition:
  kind: predates
  reason: "landed before fix16 U3 (2026-09-04); analysis exists but retroactive
    attestation at an ancestor of the first impl commit is impossible by construction"
```

(fix 04's `commits_disposition` pattern; SCHEMA.yaml `vocabularies.
analysis_disposition_kind`). The original plan grandfathered only
0001/0002/0005 and named TASK-0004 the first task under the new cycle; the
cliff that made that impossible: twelve analyses (0004, 0006–0016) were
written, but `reviewer_attestation` is null on all of them and the attesting
writer (`review.py --attest-analysis`, U6) did not exist when their first
implementation commits landed — an attestation at an ANCESTOR of a commit
already in history cannot be produced after the fact, by construction. Two
of them (TASK-0014, TASK-0016) are also live A3 cases: their analysis first
appears in the first implementation commit itself. The disposition waives
U3's entailment plus U4's `site_untouched`/`tier_understated` and U5's
`predicted_files_drift` for those records; check.py prints a non-blocking
`analysis.predates` for each, every run. No task proposed after U3 may
carry it — U3 bites on every future task. Stated limit (integration
review, 2026-09-04): because every fix-16 rule skips a `predates` task, a
grandfathered analysis file's CONTENT is never shape-checked by check.py —
a list-root or empty `TASK-NNNN.analysis.yaml` under the disposition
produces only the WARN. `analysis.py lint TASK-NNNN` still judges it on
demand; the twelve grandfathered files lint clean at the batch's tip.

TASK-0003 (tombstone, `abandoned`, `commits: []`) carries no disposition:
the rule already exempts a task with no commits, and "landed before" would
be false — it never landed. U2's "no analysis file" rule must account for
it (abandoned tasks have nothing to analyse).

### 8. What this cannot do — stated plainly

The harness can force you to *write* a root cause, *enumerate* the sites the
class lives in, *touch* every site you declared, and get a second party to
*sign* it. It cannot judge whether the root cause is true or the site list is
complete. That judgement is the reviewer's, which is why the attestation is
identity-bound and refusable. Same limit as every other gate in this harness.

## Work units (each a RED commit then a GREEN commit)

| # | Unit | Reuses |
|---|---|---|
| U1 | `ANALYSIS-SCHEMA.yaml` + `tools/harness/analysis.py` (new/lint/sync) | risk.py structure, `_yaml` round-trip, fix 14 validators |
| U2 | check.py: completeness + placeholder detection | compile_experience `_has_correction` |
| U3 | check.py: first-impl-commit entailment (§2 rule 1) | fix 01 classifier, fix 04 anchors |
| U4 | check.py: sites-touched + tier-understated (§2 rule 2, §3) | fix 04 diff enumeration |
| U5 | predicted_files derivation + drift check + reconcile against sites (§4) | retrieve.py reconcile |
| U6 | review.py `--attest-analysis` | fix 14, verdict writer |
| U7 | defect kind: reproduction nodeid check + EXP auto-draft (§5) | fix 05 runner, compile_experience |
| U8 | grandfather dispositions, IMPLEMENTATION_LOOP.md, SCHEMA.yaml cross-refs, retrofit-free migration | fix 04 disposition |
| U9 | `cosmetic` tier: `tools/harness/_cosmetic.py` behaviour-preserving classifier (AST / token-stream / path rules) + `analysis.tier_understated` for it | fix 10 `_assertions` tokenizer, fix 04 diff enumeration |
| U10 | `gate.py` localized developer_loop for `cosmetic` (`scope: localized` provenance) | fix 05 runner targeting |

Status: APPROVED by owner 2026-08-27 with the cosmetic amendment. Roles:
Fable plans and reviews, Sonnet implements, one implementer at a time.
(Amended 2026-09-04: Fable in every seat for the harness batch.)

### Status (per unit)

| Unit | Status | Where |
|---|---|---|
| U1 | done | `fccd49c` — `analysis.py` new/lint/sync, `ANALYSIS-SCHEMA.yaml` |
| U2 | done | batch unit S2, merged to `batch/integration` (`harness(S2): GREEN — check.py analysis.incomplete / analysis.placeholder; one shared placeholder predicate`); R-E narrowed "no analysis file" to tasks with commits or a work-claiming status |
| U3 | done | batch unit S3 (branch `batch/S3-S4-S5`, `harness(S3): GREEN — analysis.unattested_before_impl rule, SCHEMA tier/analysis_disposition/scope vocab, 15 predates dispositions`; first-parent enumeration + `analysis.no_impl_anchor`; judged at `first^`) |
| U4 | done | batch unit S4 (`harness(S4): GREEN — analysis.site_untouched per in-scope path outside the task diff; analysis.tier_understated for light`); R-B made `check_analysis_tier_understated` the ONE emitter (light bounds, defect below full, cosmetic verdict) |
| U5 | done | batch unit S5 (`harness(S5): GREEN — analysis.predicted_files_drift; reconcile reports unpredicted_sites / untouched_sites`); the one reporter of `analysis.malformed` via `AnalysisShape` |
| U6 | done | batch unit P-U6 (`harness(P-U6): GREEN — review.py --attest-analysis mode writes reviewer_attestation via round-trip; one independence helper for both modes`); R-A replaced the null-switch with the shape rule |
| U7 | done | batch unit S6 (`harness(S6): GREEN — check_analysis_defects (reproduction nodeid at a RED sha, defect tier forced full); compile_experience seeds from the defect analysis`) |
| U8 | done | schema vocab + §7 dispositions in S3; IMPLEMENTATION_LOOP.md steps 1b/1c + real flags, SCHEMA.yaml cross-references, `docs/harness-fix-plan.md` §8 finding-id table (66 ids, held to check.py's AST by test), this table — batch unit S10 (wave 2) |
| U9 | done | batch units P-U9 (`tools/harness/_cosmetic.py`, round 6 — no grammar classification, every non-comment `/` re-lexed by the differential guard) and S9 (`harness(S9): GREEN` — the cosmetic verdict is a reason on `check_analysis_tier_understated`, attestation-only ride-alongs exempt); merged to `batch/integration` 2026-09-05 |
| U10 | done | batch unit P-U10 (`harness(P-U10): GREEN` — gate.py localized developer_loop for `tier: cosmetic`, proofs from the task's own risk sidecar, gate `scope: localized`); gate.py trusts the DECLARED tier and reads no ledger — check.py's `analysis.tier_understated` is the backstop (integration X4 test); merged to `batch/integration` 2026-09-05 |

Plus a per-unit **sibling sweep** step in my review: before accepting a
unit, grep for every other call site of the class it touches. This is the
process fix for the process defect the RCA found.

## Token cost — measured, not guessed

Source: this session's transcript usage records for the fixes 01–15 program
(15 fixes + 7 "b" follow-ups, 8 gate/review agents). Cache-read tokens are
listed separately because they are priced at a fraction of fresh input.

Measured, whole program:

| Role | Model | Requests | Output | Cache-write | Cache-read |
|---|---|---|---|---|---|
| Implementer (all 15 fixes) | Sonnet | 3,404 | 1.24M | 20.1M | 1,312M |
| Designer/reviewer (me) | Fable | 507 | 0.41M | 2.4M | 160M |
| Advisor calls | Opus | 915 | 0.75M | 3.6M | 352M |
| Gate/review/proof agents | Sonnet | ~600 | 0.22M | 8.4M | 124M |

Per fix (÷15, includes the bounce rate — 7/15 needed a "b" round):
Sonnet ≈ 83k output / 1.3M cache-write / 87M cache-read; Fable ≈ 27k output;
Opus advisor ≈ 50k output.

### Build estimate (8 units, same loop)

| Model in implementer seat | Output | Cache-write | Cache-read | Note |
|---|---|---|---|---|
| Sonnet (measured baseline) | ~0.7M | ~11M | ~700M | 47% bounce rate measured |
| Opus | ~0.5M | ~8M | ~500M | assume fewer bounces; unmeasured here |
| Fable | ~0.4M | ~6M | ~400M | assume fewest bounces; unmeasured |
| Haiku | ~0.9M+ | ~14M | ~900M+ | assume higher bounce; not recommended for schema/entailment work |

Design + review seat (Fable, fixed regardless): ~0.25M output, ~90M cache-read.
Advisor (Opus): ~0.4M output, ~190M cache-read.

Token *volume* is roughly model-independent for the same loop; what changes
is price per token and bounce rate. The per-model rows are volume ×
assumed bounce ratio; only the Sonnet row is measured. Convert to money with
the current pricing page — I will not quote Claude 5 prices from memory.

### Ongoing per-task overhead (after build)

| Tier | Author (writing analysis) | Reviewer attestation | Mechanical checks |
|---|---|---|---|
| exempt | 0 | 0 | 0 |
| light | ~5–10k output | ~10–20k (reads analysis + diff) | 0 (local) |
| full | ~20–40k output | ~30–60k | 0 (local) |

That is roughly +5–10% on a full task's measured cost (a fix-sized task was
~100k output all-in). The payback is one avoided "b" round per ~3 tasks,
which at the measured 47% bounce rate is break-even by the second task.
