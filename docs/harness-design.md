# The harness: what it is, how it works, and what it cannot do

Written 2026-08-26, after the Step 0 repairs (D1, D2, D9, and the conditions
gate). Describes the harness **as it actually behaves today**, not as it was
originally planned. Where a rule has a known limit, the limit is stated next to
the rule rather than in a footnote.

Audience: whoever picks this up next, including a future session that has none
of today's context.

---

## 1. The one-sentence version

The harness is a **notary, not an investigator**. It checks that recorded
evidence is real, fresh, and passing. It does not generate evidence, and until
this session it never checked the conditions evidence was gathered under.

Understanding that sentence explains both what it is good at (refusing forged,
stale, or self-reviewed claims) and what it missed this session (three real
defects, all found by a reviewer who ran the software).

---

## 2. The pieces

| File | Job | Writes |
|---|---|---|
| `tools/harness/check.py` | Validator. Reads the whole ledger, reports findings, exits non-zero on any blocking one. | Nothing (except `--write` for eval README) |
| `tools/harness/gate.py` | Runs developer_loop and browser_qa, records results with provenance. | `gates.developer_loop`, `gates.browser_qa` |
| `tools/harness/review.py` | Sole writer of the human-judgment gate. | `gates.agentic_loop` |
| `tools/harness/risk.py` | Lints and verifies the risk YAML — claims, actors, proofs. | `TASK-NNNN.risk.yaml` |
| `tools/harness/retrieve.py` | Surfaces relevant memories before work; reconciles predictions after. | `retrieval`, `reconciliation` |
| `tools/harness/_gate_provenance.py` | The single definition of "a genuine pass", shared by gate.py and check.py. | Nothing |

The shared-definition point matters: `gate_is_valid_pass` lives in one place
specifically so a gate cannot be "pass enough" for one tool and not another.

---

## 3. The ledger

`.harness/tasks/TASK-NNNN.yaml` is the record of one task. Schema in
`SCHEMA.yaml`. The fields that carry weight:

- **`status`** — derived, never hand-set. `verified` is legal only when every
  required gate is a provenance-complete pass at the task's current head.
  `complete` additionally needs the reconciliation block.
- **`predicted_files`** — written BEFORE any code exists. Its value is being
  wrong in an interesting way; see §7.
- **`commits`** — binds the record to history. TASK-0002's is empty, which is a
  real gap: its gate provenance has nothing to anchor to.
- **`gates`** — three of them, described next.

`.harness/tasks/TASK-NNNN.risk.yaml` is the pre-implementation thinking:
surfaces, actors who can and cannot reach them, illegal transitions,
interleavings, and one claim per property with a proof attached.

`.harness/learned/` holds experiences, invariants, skills and the repo model.
Records carry applicability fields (`preconditions`, `not_applicable_when`,
`expires_when`, `last_verified_sha`) so a rule can expire instead of accruing
forever.

---

## 4. The three gates

**`developer_loop`** — runs `pytest`, `mypy`, and the frontend's lint,
typecheck and tests. Fails closed. A `SKIPPED-BLOCKING` infra test fails this
gate even though pytest exits 0: an untested claim is not a passing one.

**`agentic_loop`** — a verdict on a diff, written only by `review.py`. It
refuses a reviewer whose id equals the task's `agent`, refuses a dirty tree,
and computes `diff_sha256` over the stated range itself rather than trusting
what it is told.

**This is the single most valuable rule in the harness.** Every defect found
this session was found by the reviewer that rule forces to exist.

**`browser_qa`** — runs the Playwright suite against the live compose stack.
Since this session it also records `conditions`: a row count per table before
and after the run. A pass whose conditions could not be observed is
**downgraded to fail**.

That downgrade is sharp enough to cut the wrong way, and did: the first version
resolved the database port from bare environment variables, so a developer who
had never exported `POSTGRES_PORT` got no conditions and a genuine pass
recorded as a failure. It now reads the repo-root `.env`, the same file compose
and `playwright.config.ts` use. Worth remembering when adding any further
"refuse unless observed" rule — the failure mode of an over-strict gate is a
confident false negative.

---

## 5. Provenance: why a gate goes stale

Every gate records `base_sha`, `head_sha`, `tree_clean`, `command`, `evidence`,
`evidence_digest`, `ran_at`. A recorded pass stays fresh only while HEAD is
reachable from it through commits that are **ATTESTATION-only**: every file
each intervening commit touches matches either the unconditional floor —
`.harness/tasks/TASK-NNNN.yaml` (`_gate_provenance.LEDGER_TASK_RECORD_RE`) —
or a pattern declared in `.harness/attestation-paths.yaml` (fix 01,
`docs/harness-fixes/01-attestation-freshness.md`). Attestation means
"records evidence or learning about the code" (a gate/verdict write, an
experience record, a checkpoint, a dream doc, a harness design/defect/fix
doc) as opposed to implementation (anything that changes the code the
verdict is actually about).

**Unclassified = stale, fail closed.** If the allowlist file is missing,
unreadable, malformed, or declares `version != 1`, freshness falls back to
the floor only — `check.py` additionally raises a blocking
`attestation.allowlist_unloadable` finding so the degradation is visible,
not silent. A declared pattern is refused outright — excluded from the
effective allowlist, `check.py` raises `attestation.forbidden_pattern` —
if it could match anything under `src/`, `tests/`, `tools/`,
`frontend/src/`, `e2e/`, `migrations/`, or the harness's own defining
records (`SCHEMA.yaml`, `RISK-SCHEMA.yaml`, any `*.risk.yaml`,
`sanctioned-exceptions.yaml`, or `attestation-paths.yaml` itself — a
pattern permitted to rewrite its own gate would be a self-widening trust
surface). This is what closes D6 without adding a new dependency-impact
classifier: the allowlist is declared, repo-local, and mechanically
checked, not inferred.

Consequences, before this fix (still true for anything NOT on the
allowlist):

- A code commit — or any commit that touches even one unclassified file
  alongside an attestation path — re-stales **every** prior task's gates.
- `tree_is_clean` exempts only the task's OWN ledger file, so gating several
  tasks in a row requires committing each before running the next.
- `developer_loop` runs `test_check.py`, which fails while any gate anywhere is
  stale. So the first task gated sees the others stale and fails. **Gating
  converges only by iteration** — two full rounds, in practice. The
  `harness(gates): TASK-000N post-convergence` commits in the git log are the
  residue of exactly this.

**Practical rule: finish all code first, then gate, then commit only
`TASK-NNNN.yaml` files (or another attestation-allowlisted path) until you
are done.**

---

## 6. The risk YAML and its proofs

`risk.py lint` checks structure. `risk.py verify` runs each claim's proof and
requires every blocking claim to be proven at HEAD.

Repaired this session:

- **Proofs dispatch by runner** (`proof_kind_for`). A `.ts` proof goes to
  Playwright, everything else to pytest. Before this, every proof went through
  pytest, so a browser proof could never be attached to a claim at all — and
  Phase 2's definition-of-done claims are browser-observable by construction.
- **`kind:` must agree with the proof** (`kind_matches_proof`). Dispatch is by
  extension because a label cannot change what program loads a file; this is
  the other half, so the label cannot describe evidence that never ran.
- **Amendments are declared, then checked** (`amendment_is_declared` plus,
  since fix 10, `classify_amendment` — see below). A proof edited more than
  once during a task must say so with a reason. The declaration is then
  checked against what the commits actually did.

The two-layer shape is deliberate. The declaration carries the human reason a
reviewer needs; the diff check refuses the lazy bad-faith case automatically.
Neither alone is enough — a declaration can be talked around, and (before
fix 10) a line count could not tell whether an assertion is any good.

**Fix 10 (`docs/harness-fixes/10-amendment-classifier.md`) replaced the diff
check.** `tools/harness/_assertions.py`'s `inventory()` extracts a per-TEST
assertion inventory (Python: `ast` — `ast.Assert`, `pytest.raises`,
`assert_*` helper calls, each attributed to its lexically enclosing
function; TS: a brace-depth tokenizer over `expect(...)` chains, reusing
`tests/invariants/_frontend_discovery.py`'s comment/skipped-block
stripping); `classify_amendment(before, after, path)` diffs two inventories
per test into `strengthened_assertion` / `narrowed_expectation` / `weakened`
/ `structural_only` / `added_scenario`. `verify_risk` now accepts a declared
`direction: strengthened` only when nothing weakened; refuses `weakened`
unconditionally (declared or not) with the exact assertion before/after and
line numbers; and — the friction the review named — needs NO declaration at
all for `structural_only` (a comment/formatting-only second touch).
`count_assertions`/`amendment_is_consistent_with_diff` are deleted.

**A proof targets one test, not a whole file (fix 05).** `risk.py verify`
requires a bare path (no `::title`/`::nodeid`) to collect exactly one test;
a file collecting more is `proof_too_broad` (FAIL) until narrowed. Before
fix 05, `risk.py` ran the whole file and required at least one passing test
and zero skips, so a claim's proof was only as precise as the file was
narrow — a file covering two claims proved neither specifically. See
§6a below for the full outcome model this narrowness rule is part of.
`check.py`'s invariant proof liveness is the one exception: it passes
`require_narrow=False`, since an invariant's proof is deliberately a whole
universal file.

**Known limit (fix 10):** `classify_amendment` is a heuristic over textual
assertion subjects, not a semantic-equivalence checker — it recognises a
fixed, small set of "operand unchanged, matcher/operator changed" shapes
(`assert x` -> `assert x == 1`; `toBeTruthy()` -> `toEqual(v)`; `toContain`
-> `toEqual`). A genuinely equivalent rewrite phrased in an unrecognised
shape reports `weakened`, fail-closed, the same posture as the rule it
replaced. TS parsing is a brace-depth tokenizer, not a real parser — see the
design doc's own "Non-goals."

---

## 6a. Proof outcomes (fix 05)

Before fix 05, `risk.py` verify, `check.py` proof liveness, and `gate.py`
developer_loop each had their own hand-rolled collect-and-run logic per
runner, each one only distinguishing "passed" from "failed" — a runner
crash, a broken import, a missing docker service, and a genuine assertion
failure all collapsed into the same bare `False`. `tools/harness/
_proof_runner.py` is the one place that logic now lives:
`run_proof(proof, repo_root, *, require_narrow)` dispatches by the proof
path's location to pytest, vitest (`frontend/**/*.test.ts(x)`), or
Playwright (`e2e/**/*.ts` and any other `.ts`/`.tsx`/`.js`/`.mjs`), and
returns a `ProofRun` carrying one `Outcome` and one `ReasonCode`.

**The two enums.**

```
Outcome:    PASS | FAIL | BLOCKED | ERROR
ReasonCode: proof_passed, proof_failed, proof_skipped, proof_not_collected,
            proof_import_failed, unrelated_suite_import_failed,
            proof_too_broad, runner_unavailable, runner_error,
            infrastructure_unavailable, proof_file_missing
```

The mapping (`OUTCOME_FOR_REASON`) is fixed, not per-call:

| Outcome | Reason codes |
|---|---|
| PASS | `proof_passed` |
| FAIL | `proof_failed`, `proof_skipped`, `proof_too_broad` |
| BLOCKED | `infrastructure_unavailable`, `unrelated_suite_import_failed` |
| ERROR | `runner_unavailable`, `runner_error`, `proof_import_failed`, `proof_not_collected`, `proof_file_missing` |

The BLOCKED/FAIL split is the point of the redesign: a collection failure
that names the proof's OWN file is `proof_import_failed` (ERROR — the proof
itself is broken); one that names a DIFFERENT file — a neighbour that
failed to import while the whole suite was being collected — is
`unrelated_suite_import_failed` (BLOCKED — this proof is not what's
broken). Pytest is exempt from that distinction: it isolates collection
per target file already, so a pytest collection failure is always
`proof_import_failed`, never the "unrelated" variant. `infrastructure_
unavailable` is the same idea applied to environment rather than a sibling
file (a missing compose Postgres service, an unreachable runner) — the
proof did not run at all, and that is not the same claim as "the proof ran
and failed."

**Narrowness (`require_narrow`).** With `require_narrow=True` (risk.py
verify's default): a proof without a `::nodeid`/`::title` is accepted only
if its file collects exactly one test; otherwise `proof_too_broad` (FAIL),
with the collected count and the first three test ids in `detail` so the
author can pick one. `check.py` proof liveness passes
`require_narrow=False` — an invariant's proof is a whole universal file by
design, not a single claim.

**Targeting per runner:** pytest uses `path.py::test_name`; vitest uses
`-t <escaped title>`; Playwright uses `--grep <escaped title>`. Titles are
regex-escaped before being handed to `-t`/`--grep` so a title containing
regex metacharacters targets literally, not as a pattern.

**Consumers.** All three route through `run_proof` now:
- `risk.py` verify: `ClaimResult` carries `outcome`, `reason`, `target`
  fields (not just a bare `passed: bool`); `verified_sha` is written only
  on `PASS`.
- `check.py` proof liveness: `proof_status` stamps `passing` on PASS,
  `broken` on FAIL/ERROR, and `blocked` on BLOCKED (with a sibling
  `proof_reason: <code>` field) — `blocked` is a new, distinct value from
  `broken`, and produces its own blocking finding `proof.blocked` rather
  than being folded into `proof.broken`. This replaces the earlier
  proof_kind-based NOT-REPRODUCIBLE heuristic (browser/infra run-failures
  read as `proof.not_reproducible`) with an outcome-based one driven by
  the ReasonCode the runner actually reported.
- `gate.py` developer_loop: each command in the loop gets a per-command
  reason code; the gate block's own `reason_code` is the worst of its
  commands' (`ERROR > BLOCKED > FAIL > PASS`, via `OUTCOME_FOR_REASON`).
  `status` stays the existing `pending|pass|fail|skipped` vocabulary
  (SCHEMA.yaml unchanged) — BLOCKED and ERROR both map to `status: fail`
  for entailment purposes; `reason_code` is what tells them apart. See
  SCHEMA.yaml's `vocabularies.gate_status` note.

---

## 6b. Record ownership (fix 07)

Before fix 07, every writer under `tools/harness/` (`check.py --write`,
`gate.py`, `retrieve.py reconcile`, `review.py`, `risk.py verify`) loaded a
record with the plain-dict reader, rebuilt the WHOLE thing, and dumped it
back with `yaml.safe_dump` — which has no concept of comments, blank-line
grouping, quote style, or block-scalar style, so all of that was silently
discarded on every write. Evidence: `TASK-0005.yaml`'s DEC-0005-A..E
decision-comment block, present while the task was in progress, had 0
comment lines by the time this fix landed.

**One round-trip loader.** `tools/harness/_yaml.py` adds
`load_roundtrip(path) -> CommentedMap` (ruamel's `YAML(typ="rt")`,
`preserve_quotes=True`, `width=88` — kept in a separate `_make_rt_yaml()`
constructor from the plain-dict `load_strict`/`load_yaml` path, so turning
on `preserve_quotes` for writers can never change what a READER gets back)
and `dump_roundtrip(path, data)`, which writes atomically via
`_store._atomic_write` (the same core `write_yaml_atomic` uses — fix 06).
No module under `tools/harness/` calls `yaml.safe_dump` any more, `_yaml.py`
included: ruamel's dumper serializes a plain `dict` exactly as well as
PyYAML's did, so `write_yaml_atomic` (for a writer with nothing to
preserve — a fresh record, or a fully-regenerated one like
`evals/README.yaml`) is now a thin wrapper over `dump_roundtrip` too.

**Writers mutate in place, never rebuild.** Each writer loads with
`load_roundtrip`, changes ONLY the keys it owns, and dumps the same object
back — every comment, blank line, and quote style on every OTHER key
survives byte-for-byte:

| tool | keys it may touch |
|---|---|
| `gate.py` | `gates.developer_loop`, `gates.browser_qa`, `updated_at` |
| `review.py` | `gates.agentic_loop`, `updated_at` |
| `retrieve.py reconcile` | `reconciliation`, `updated_at` |
| `risk.py verify` | `surfaces[*].evidence[*].verified_sha`, `updated_at` |
| `check.py --write` | invariant `proof_status`, `last_verified*`, `stale*`, `interpreter`, `python_version`; `learned/evals/README.yaml` (fully generated — exempt from round-trip preservation, since it has no prior human authorship to preserve) |

**Known, unavoidable normalisations.** ruamel's round-trip dumper does not
preserve a literal `null` scalar (`key: null` always re-serializes as
`key:`, blank) the way it DOES preserve quote style or block-scalar
style — this is a deliberate ruamel representer choice, not a bug in this
harness. Long lines also re-wrap at `width=88` on ANY round-trip, even one
that touches no data. Both are one-time, semantics-preserving
normalisations (verified: `load_strict(old) == load_strict(new)` for
every file the fix's one-time ledger pass touched), not evidence of a
writer misbehaving.

**Restoring what was lost.** Comments a record had before a
non-round-trip write later erased them are gone from disk but not from
git history. `TASK-0005.yaml`'s DEC-0005-A..E decision block and a few
other records' scattered notes were restored verbatim from the commit
where they last existed, each with a one-line note recording the source
sha — never reconstructed from memory, and never restored where the
underlying claim had since changed (a comment describing a proof
mechanism the record no longer even points to reads as false evidence,
not saved context).

---

## 7. Reconciliation

At completion, `retrieve.py`'s `reconcile` diffs `predicted_files` against what
the task's commits actually touched. The point is not accuracy — it is learning
where prediction fails.

TASK-0005's result: 20 unpredicted files. Most were ledger and evidence,
inherent to doing the work. The genuine misses clustered in one place —
**configuration and environment**: a preflight, a config loader, `.env.example`,
`.gitignore`, a response type. The prediction was accurate about product code
and blind to how the test suite finds the database it talks to, which is also
where most of the task's time went.

**Fixed (fix 06, docs/harness-fixes/06-retrieve-cli.md):** `retrieve.py`'s CLI
is two independent parsers dispatched by literally checking `argv[0] ==
"reconcile"` in `main(argv)` — no `add_subparsers`, no positional shared
between them. Before this fix, the `reconcile` subparser and the top-level
parser both declared a `task_id` positional, so argparse tried to resolve
`retrieve.py TASK-0002` by matching `TASK-0002` as a SUBCOMMAND NAME and
failed ("invalid choice") — 3 of the 4 forms documented in the module
docstring did not parse. All four now do:

```
python3 -m tools.harness.retrieve TASK-0002
python3 -m tools.harness.retrieve --files docker-compose.yml
python3 -m tools.harness.retrieve TASK-0002 --diff BASE..HEAD
python3 -m tools.harness.retrieve reconcile TASK-0002 --range BASE..HEAD
```

`reconcile --dry-run` prints the block and writes nothing. Every YAML write
under `tools/harness/` (this one included) now goes through
`tools.harness._store.write_yaml_atomic` — write to a sibling temp file,
fsync, `os.replace` — so a crash mid-write leaves the original record
byte-identical rather than truncated.

### Commit anchors (fix 04)

`commits:` on a `verified`/`complete` task used to be unchecked, even though
`risk.py`'s ancestry rule and fix 01's `review.py --range` bound-to-`commits[-1]`
rule both depend on `commits[0]`/`commits[-1]` being real. `check.py`'s
`check_commit_anchors` closes that — applies only to `verified`/`complete`
tasks, every condition blocking unless noted:

| condition | code | blocking? |
|---|---|---|
| `commits` empty, no valid `commits_disposition` | `commits.empty` | yes |
| an entry doesn't resolve (`git cat-file -e <sha>^{commit}`) | `commits.unresolvable` | yes |
| an entry is not an ancestor of current HEAD | `commits.unreachable` | yes |
| entries not in topological order | `commits.unordered` | yes |
| an entry is attestation-only under fix 01's rule (no non-attestation file touched) | `commits.metadata_only` | yes |
| `git diff commits[0]^..commits[-1]` shares zero paths with the declared file set (`reconciliation.actual_files`, else `predicted_files`) — only when that set is non-empty | `commits.range_disjoint` | yes |
| declared file set is empty on a task that is NOT `retro_normalized` | `commits.files_undeclared` | yes |
| declared file set is empty on a `retro_normalized` task | `commits.retro_unanchored` | **no** — visible every run |
| `commits_disposition` present but malformed, or present alongside non-empty `commits` | `commits.disposition_invalid` | yes |
| `commits` empty, valid `commits_disposition` present | `commits.migrated` | **no** — visible every run |

`retro_normalized` exempts ONLY the declared-file-set-empty condition
(`commits.files_undeclared`/`range_disjoint` → `commits.retro_unanchored`) —
it does NOT exempt `commits.empty`; only `commits_disposition` does that.
TASK-0002 is both `retro_normalized` and has a non-empty `predicted_files`,
so its literally-empty `commits: []` still needed a real disposition (see
`docs/harness-fixes/04-commit-anchors.md`'s repair report for the recovery
search and its result).

---

## 8. Universal invariants

`tests/invariants/` enumerates from reality rather than a maintained list:

| Test | Enumerates | Asserts |
|---|---|---|
| `test_route_authz` | every `{workspace_id}` route | resolves membership |
| `test_route_indistinguishability` | same | non-member and unknown-workspace responses are identical |
| `test_mutating_routes_audited` | every mutating route | emits an audit event in the same transaction |
| `test_mutating_routes_typed_body` | every POST/PUT/PATCH/DELETE | declares a Pydantic model |
| `test_read_then_write_atomicity` | repository methods | read-then-write holds a lock in one transaction |
| `test_session_token_path` | session-token paths | all go through `api/auth.py` |
| `test_page_routes_have_browser_coverage` | frontend pages | each has a browser assertion |
| `test_e2e_fixture_disposal` | spec files | no agent creation outside the owning fixture |

**The enumeration basis is the limit.** These enumerate HTTP routes, repository
methods and spec files. A defect that is not any of those — database state that
survives between runs, an ingestion job's state machine, a chunk's provenance —
is invisible to all of them by construction. Phase 2 adds exactly those shapes,
which is why `docs/phase2-plan.md` §5 proposes new invariants rather than
assuming the existing seven will stretch.

**Every guard must assert its discovery is non-empty before concluding zero
violations.** A guard that silently finds nothing to check passes vacuously and
reads identical to a real pass.

### Discovery categories (fix 02)

"The enumeration basis is the limit," above, was closed rather than merely
stated: `tests/invariants/_discovery.py`'s `CANONICAL_CATEGORIES` registry is
the single place that owns EVERY component-shape discovery rule this repo
recognizes, keyed by category name, each a `Callable[[Path], list[Discovered]]`
(`Discovered = (category, identifier, path, line)`):

| category | discovery rule |
|---|---|
| `api_routes` | `iter_api_routes(create_app())` — the real app, not a synthetic tree |
| `page_routes` | `iter_page_routes` over `frontend/src/app/**/page.tsx` |
| `repository_classes` | AST: a class with a method body containing `asyncpg.connect(...)` |
| `migrations` | `migrations/versions/*.py`, excluding `__init__` |
| `persistent_entities` | AST `op.create_table("<name>", ...)` calls across migrations, one entry per distinct table |
| `audit_events` | AST call sites of `write_audit_event` anywhere under `src/` |
| `authorization_decisions` | every `Depends(<name>)` in a route's dependant tree whose callable name starts with `require_` |
| `status_enums` | classes under `src/` with `Enum` in bases, excluding `api/config.py` |
| `provider_adapters` | classes under `src/**/adapters/**` whose bases name a `Protocol` class defined under `src/**/ports/**` |
| `background_jobs` | (a) `*_runner.py`/`*_worker.py` modules; (b) `asyncio.create_task(`, `BackgroundTasks`, `@celery`/`@task` call sites |
| `scheduled_work` | imports of `apscheduler`/`schedule`/`croniter`, or a `*_scheduler.py` module |
| `queue_consumers` | imports of `aio_pika`/`kafka`, or `redis.asyncio` + a `.consume(`/`.xread(` call site, or a `*_consumer.py` module |
| `cross_service_calls` | `httpx`/`aiohttp` client construction sites under `src/` |
| `idempotency_boundaries` | identifier-seeded: functions/params named with `idempotency`, or an `Idempotency-Key` header string |
| `provenance_flows` | identifier-seeded: classes/functions named with `provenance` under `src/` |

**Identifier-seeded rules are labelled as such** (`idempotency_boundaries`,
`provenance_flows`, and the decorator half of `background_jobs`): they find
vocabulary, not behaviour, and exist as a slot for a future task to fill —
strengthen to a structural rule when the first real instance lands.

**The two-way declaration rule.** `.harness/learned/repo-model/index.yaml`'s
`discovery_categories` block must carry exactly the keys in
`CANONICAL_CATEGORIES`, no extras, each with a `present: true`/`false`
determined by ACTUALLY RUNNING the discovery at HEAD, never guessed.
`check.py`'s `check_discovery_declaration` is fail-closed both ways: a
missing key is `discovery.category_undeclared`, an extra/typo'd key is
`discovery.category_unknown`. A new universal test,
`test_discovery_matches_declaration.py`, is parametrised over every category
and asserts `present: true ⇒ discovery non-empty` / `present: false ⇒
discovery empty` — so the moment code with a declared-absent shape lands
(e.g. `background_jobs` when a `*_runner.py` module is added), that
category's test fails until the declaration is flipped.

**The coverage rule.** Flipping a declaration is not enough on its own:
`check.py`'s `check_discovery_coverage` requires every `present: true`
category to be named in some ACTIVE invariant's `covers: [...]` list
(`discovery.uncovered_category` otherwise), refuses a `covers` entry naming
something outside `CANONICAL_CATEGORIES` (`discovery.category_unknown`, the
same defect as an unknown declaration key), and refuses a `covers` entry
naming a category that IS canonical but declared `present: false`
(`discovery.covers_absent_category` — a proof over an empty set proves
nothing). Flip the declaration and add/extend a covering invariant in the
SAME commit — see `IMPLEMENTATION_LOOP.md`.

**Disposition, not a dependency-impact classifier.** A category found
present at HEAD is either (a) reachable from `create_app()` — computed by
AST-walking `api/main.py`'s import graph, not asserted — in which case a
covering invariant is written directly, or (b) blueprint-era code the app
doesn't wire up yet, in which case `.harness/sanctioned-exceptions.yaml`
gets one owned, category-scoped entry naming the discovered identifiers it
covers, due when the code is actually wired. At HEAD every `present: true`
category (`api_routes`, `page_routes`, `repository_classes`, `migrations`,
`audit_events`, `authorization_decisions`) fell into case (a); no sanctioned
exception was needed. One finding worth recording: `provider_adapters`
(classes under `adapters/**` explicitly subclassing a `ports/**` `Protocol`)
discovered as EMPTY even though many blueprint-era adapter stubs exist —
they satisfy their Protocol structurally (Python's duck-typed `Protocol`),
never through explicit class inheritance, so the AST rule as specified finds
nothing to sanction. The rule was implemented exactly as designed rather
than loosened to a duck-typing-aware check; this is the kind of gap the
design's "do not guess, run it" instruction exists to surface.

---

## 9. Running it

```bash
# validate the whole ledger — the mechanical check, not the prose
python3 -m tools.harness.check

# gates for one task (needs the compose stack up, and a clean tree)
# POSTGRES_PORT is read from the repo-root .env, so this works with nothing
# exported. Export it only to point at a different database for one run.
python3 -m tools.harness.gate TASK-NNNN

# the human-judgment gate — reviewer must differ from the task's agent
python3 -m tools.harness.review TASK-NNNN --verdict pass --range BASE..HEAD --reviewer "<id>"

# risk YAML
python3 -m tools.harness.risk lint TASK-NNNN
python3 -m tools.harness.risk verify TASK-NNNN --dry-run   # --dry-run: see §10

# retrieval — all four documented forms parse (fix 06)
python3 -m tools.harness.retrieve TASK-NNNN
python3 -m tools.harness.retrieve --files <paths>
python3 -m tools.harness.retrieve TASK-NNNN --diff BASE..HEAD
python3 -m tools.harness.retrieve reconcile TASK-NNNN --range BASE..HEAD
```

`POSTGRES_PORT` lives in the repo-root `.env`, which is what `docker-compose.yml`
interpolates and what `e2e/playwright.config.ts` loads. One value configures
the stack and everything that talks to it — the Python side resolves through
it too now (fix 08, §9a).

---

## 9a. Configuration resolution (fix 08)

Before this fix there were three independent database-endpoint resolvers —
`api/config.py`'s `Settings` (a literal default DSN, wrong port unless
`DATABASE_URL` was exported), `tools/harness/gate.py`'s
`_compose_database_url` (read `POSTGRES_PORT` correctly), and
`e2e/fixtures.ts`'s `databaseUrl()` (also correct) — and `tests/api/
conftest.py`'s infra fixtures inherited `Settings`'s wrong one, so a clean
checkout with a non-default `POSTGRES_PORT` in `.env` needed `DATABASE_URL`
exported by hand before `pytest tests/api` could reach the compose Postgres
at all.

`Settings` is now the one place precedence lives; every other consumer reads
through it (or, for the TypeScript side, a copy pinned equal to it by test —
see below). Highest precedence first:

1. **explicit constructor argument** — `Settings(database_url=...)`
2. **process environment** — `DATABASE_URL`, `POSTGRES_PORT`
3. **repo-root `.env`** — resolved from `api/config.py`'s own `__file__`
   (`REPO_ROOT = Path(__file__).resolve().parents[3]`), not the process's
   CWD, so `pytest` run from any directory sees the same file
   `docker-compose.yml` interpolates and `e2e/playwright.config.ts` loads
4. **compose defaults** — `COMPOSE_POSTGRES_DEFAULTS` (the literal
   user/password/db `docker-compose.yml`'s postgres service declares) with
   `POSTGRES_PORT` substituted into the published host port

Levels 2-4 are pydantic-settings' own source ordering (init > env > dotenv >
default); a `model_validator(mode="after")` supplies level 4 only when
`database_url` is still unset after all three.

**`gate.py`** deletes `_compose_database_url`/`_env_file_value` entirely and
imports `Settings`; `observe_conditions()`'s `database_url` parameter IS
precedence level 1 (an explicit override), and absent that it constructs a
bare `Settings()` for levels 2-4. **`tests/api/conftest.py`**'s
`infra_settings` fixture is unchanged in shape — it resolves correctly now
because `Settings` does.

**Fingerprint, never the DSN.** `Settings.database_fingerprint` is
`host:port/dbname` plus the first 8 hex characters of `sha256(database_url)`
— enough to tell two endpoints apart in a log or a committed ledger record
without ever writing a password into either. `observe_conditions()` records
it in the conditions dict it returns; `conftest.py`'s SKIPPED-BLOCKING
message prints it instead of `settings.database_url!r`.
`tests/harness/test_gate_uses_settings.py` asserts both, plus that no string
`observe_conditions()` or that SKIPPED-BLOCKING message produces ever
contains a real password.

**e2e parity.** `e2e/fixtures.ts` cannot import a Python module, so it keeps
its own `DEFAULT_DATABASE_URL` template — but
`tests/invariants/test_database_resolver_parity.py` parses that template out
of the TypeScript source with a regex and asserts it renders identically to
`render_compose_database_url()` (the one function that turns
`COMPOSE_POSTGRES_DEFAULTS` into a DSN) for the same port. The two copies
cannot drift silently; a change to one side that is not mirrored on the
other fails this test.

`e2e/fixtures.ts` also gains `databaseFingerprint()` (same algorithm:
`host:port/pathname` plus `sha256(dsn)`'s first 8 hex characters), logged by
`e2e/global-setup.ts`'s preflight instead of the raw DSN.

---

## 9b. Limits ledger (fix 09)

Closes review point #15. `.harness/sanctioned-exceptions.yaml` was, before
this fix, only an allowlist for a currently-raised `check.py` finding — a
known limit not bound to any finding (the interrupted-run leak, the 23
unreachable provider-adapter stubs, TASK-0005's `proof: null` claims) lived
only in `docs/harness-defects-2026-08-26.md`, prose that no tool ever reads.
Retires that document as the source of truth for what is still open.

The file is now `version: 2`, with two lists:

- **`exceptions`** — unchanged semantics (bound to a raised finding, dies
  with it, a dead entry is itself blocking via `sanctioned.dead_entry`) but
  now also requires a `disposition` (below); an entry missing one is not
  honored (fail-closed) and is itself a blocking `sanctioned.malformed`
  finding.
- **`limitations`** — a known limit not bound to any finding. Every
  well-formed entry prints `[WARN] limitation.open` every run,
  unconditionally, so it "cannot disappear because unrelated gates pass."

Disposition vocabulary (exactly one `kind` per entry):

| kind | fields | `check.py` behaviour |
|---|---|---|
| `blocking_now` | — | blocking `limitation.blocking` every run |
| `before_phase` | `phase: N` | warn until `kickoff.yaml`'s current phase (the highest phase whose status is not `not-started`) reaches N, then blocking `limitation.overdue` |
| `deferred_until` | `date: YYYY-MM-DD` | warn until the date has passed, then blocking `limitation.overdue` |
| `accepted` | `reason`, `review_by: YYYY-MM-DD` | warn until `review_by` has passed, then blocking `limitation.overdue` |
| `fixed_by` | `fix: <doc path>`, sibling top-level `regression_check` | warn until `regression_check` is set and its proof passes; once it passes the fix has landed and the entry itself becomes the problem — blocking `limitation.stale_fixed` until removed |

`deferred_until`/`review_by` bounds compare against `git log -1 --format=%cs
HEAD` — the HEAD commit's own committer date — never wall-clock "today", so
re-running `check.py` against the same commit always gives the same answer.
A `version: 1` file, or one with no `version` at all, is refused outright
(`sanctioned.version`, blocking): nothing in it is honored until the
migration is explicit.

**Bundled small check: `record.id_mismatch`.** A ledger record's `id:` must
equal its filename stem (tasks, invariants, experiences) — confirmed
missing during fix 06b, which made the filename (not `id:`) the source of
truth every tool loads a record by.

**Bundled small check: `proof_ids.mismatch` (batch S7).** A task that carries
both a `TASK-NNNN.risk.yaml` and a `TASK-NNNN.subtasks.yaml` sidecar restates
its frozen proof ids in several hand-written places; `risk.py verify` only
compares risk ↔ code, so a test that exists under a never-frozen title passes
verify (TASK-0016.1 found exactly that by hand). The check locates the task's
`## N. Amendment (YYYY-MM-DD, TASK-NNNN):` section in
`docs/specs/phase2-contracts.md` and its `### N.M Proofs this amendment
binds` fenced ids, then requires risk test-level ids to EQUAL the frozen
test-level ids (a frozen file-level entry binds any `file::title`) and the
sidecar's test-level ids to be a SUBSET of them; one blocking finding per task
listing `risk-only` / `frozen-only` / `sidecar-unfrozen`. A prose-only Proofs
subsection (§11.5–§15.12 today) is nothing to compare against and is silent.
The contracts doc is the rule's own failure surface: with a task in scope, a
missing doc is blocking `proof_ids.contracts_missing` and a doc that does not
decode as UTF-8 is blocking `proof_ids.contracts_unreadable` (record = the
doc path), never an exception out of `run_all` and never a silently disabled
rule.

---

## 9c. Browser-state ownership (fix 11)

Closes review point #5 (the valid part) and `LIM-e2e-interrupted-run-leak`.
Step 0 gave each spec fixture-owned agents (`e2e/fixtures.ts`'s `agents`
fixture, disposed per-test) and gate.py records row counts before/after —
two gaps remained: silent seed dependence, and an interrupted run's rows
never reaching that per-test disposal.

**Per-run namespace.** `e2e/fixtures.ts` exports `RUN_ID` —
`process.env.E2E_RUN_ID`, or 8 random hex characters per worker process if
unset. `gate.py`'s `run_browser_qa` sets `E2E_RUN_ID` explicitly on the
Playwright subprocess's environment (`_e2e_run_id()`, same fallback), so
its own recorded `conditions.run_id` and the namespace fixtures.ts uses
always agree — a bare `npx playwright test` (no gate) still gets a
well-formed, if merely random, namespace of its own. Every agent the
`agents` fixture creates is named `e2e-${RUN_ID}-<local>`
(`AgentOwner.name`/`.create`); specs pass only a short semantic local name,
never a full literal — `tests/invariants/test_e2e_fixture_disposal.py`'s
`test_no_spec_hardcodes_a_run_namespaced_literal_name` guards this.

**Declared seed dependence.** A spec that reads a seeded row's current
state declares exactly what it expects via
`test.use({ requiresSeed: [{ id, name?, status? }] })`. An `auto` fixture
(`_seedCheck`) runs `checkRequiredSeeds` before every test body, regardless
of whether that test also uses `agents`. The check reads Postgres directly
— not the tenancy-scoped API — deliberately: a declared seed may live in a
workspace the spec's own identity is not a member of
(`cross-tenant.spec.ts`'s `OTHER_AGENT_ID` is exactly this; `seed.py` never
gives any user membership in `OTHER_WORKSPACE_ID`, since that absence IS
the fixture). The API's `require_membership` fail-closed behaviour 404s a
real, undrifted seed the same way it 404s a genuinely deleted one — it
cannot tell "drifted" from "not visible to this identity" apart, which is
exactly the distinction this check exists to make. On mismatch it throws
naming the seed id and the expected vs. actual field, before the test body
runs. `SEEDS` (id/name for the two seeded agents) moved from
`tests/helpers.ts` into `fixtures.ts` as the single owner;
`helpers.ts` re-exports the same three names so existing spec imports
didn't need to change. `tests/invariants/test_e2e_fixture_disposal.py`'s
`test_every_spec_that_imports_a_seed_constant_declares_requires_seed`
guards every spec that imports one of them.

**Interrupted-run sweep.** `e2e/global-teardown.ts` (new, wired as
`playwright.config.ts`'s `globalTeardown`) exports `sweepRunNamespace(runId
= RUN_ID)`: deletes `agents WHERE name LIKE 'e2e-${runId}-%' AND id <> ALL
(PROTECTED)`, logs "leak recovered N" when N > 0 (the steady-state count is
0, since per-test disposal already ran). It also reports, without
deleting, `e2e-%` rows belonging to OTHER run ids (`reportOtherRunAgents`)
— those may be a concurrent run in progress; `E2E_SWEEP_STALE_HOURS=<n>`,
when set, additionally deletes ones older than n hours.
`global-setup.ts` prints the same stale-run report before this run's first
spec creates anything, so a past interrupted run's leak is visible up
front rather than discovered only when someone happens to run the sweep.

`LIM-e2e-interrupted-run-leak`'s `regression_check` was pointed at this
fix's own sweep test once it landed, `check.py` confirmed
`limitation.stale_fixed` fired, and the entry was removed — the fix 09
forcing function, exercised as designed.

---

## 9d. Structural tests must be paired with behavioural ones (fix 12)

Closes review point #11. A test under `tests/harness/` or
`tests/invariants/` that proves its guarantee ENTIRELY by searching stored
source text (`read_text()`/`Path.read()`/a regex search over a repo file,
with every `assert` referencing only text derived that way) is a
"structural" test — a keyword reorder, a rename that keeps the string but
breaks the semantics, or a field that exists but is never consulted at
runtime all pass it identically. `'"../.env"' in config` (this repo's own
example) proves the STRING is present, not that Playwright actually reads
and applies it.

The rule: every structural test must either share its module with a
non-structural (behavioural) test whose name shares a "subject token"
with it, or carry a docstring line `structural-only: <why no runtime path
exists>`. Enforced by
`tests/harness/test_structural_tests_are_paired.py` — an AST classifier
over both test directories (see that module's own docstring for the exact
heuristic and its documented narrowing choices); fails closed on an
unmarked, unpaired structural test. Structural tests stay as SUPPORTING
evidence alongside their behavioural sibling — none were deleted.

Six structural tests were found at fix 12's HEAD; the classification table
(pairing, or the marker + reason) is in that fix's implementer report to
the team lead — not reproduced here, since this doc is not the ledger of
record for a single fix's session output.

**Fix 12b** replaced the classifier's rule entirely after fix 12's report
named two real false negatives it left open: the offenders-accumulator
guard shape (this repo's dominant grep-test pattern, from fix 07/11) and
compiled-`Pattern.search()` calls. The new rule (team lead's exact
dispatch): a test is structural when its body — transitively through
same-module helpers — reads repo source somewhere (`open`/`read_text`/
`read`/`rglob`/`glob`, or `.search`/`.match`/`.fullmatch`/`.findall`/
`.finditer` on any receiver, covering both literal `re.search` and a
compiled pattern) AND calls no behaviour anywhere (nothing imported from
`tools.harness.*`/`enterprise_support_agent.*`, no `subprocess.<x>`, no
`run_proof`/`run_all`/`main`/`TestClient`). Re-running the widened
classifier over both directories surfaced 43 additional structural tests
that had escaped fix 12's narrower dataflow rule; all 43 were marked
`structural-only: <reason>` (no sibling existed for them and none was
manufactured to satisfy the checker) — the full delta table is in fix
12b's implementer report. The new rule's own residual limits (subscripted
`from subprocess import run`, deep aliasing chains, same-module detection
helpers like `check_revisions` not counting as behavioural) are documented
in `tests/harness/test_structural_tests_are_paired.py`'s module docstring,
not silently assumed away. Separately, per the review's
own guarantee → behavioural-test table, one real gap was found and closed
that the classifier's low pairing bar did not already flag: `_write_
results`'s "a browser_qa PASS with unavailable conditions is downgraded to
fail" behaviour (the comment block in
`tests/harness/test_browser_qa_records_conditions.py` explaining the fix
08 postmortem) had never actually been exercised end-to-end — only
described in prose. The other guarantees in the review's table
(status-transition entailment, dirty/clean tree, proof amendments,
fixture disposal) already had real behavioural coverage elsewhere in the
suite (test_check.py, test_gate_fail_closed.py/test_gate_provenance.py,
fix 10's risk.py tests, fix 11's `e2e/tests/fixture-disposal.spec.ts`
respectively) — verified present, not re-added.

---

## 10. Known defects, live

Full detail in `docs/harness-defects-2026-08-26.md`. Status after this session:

| | Defect | Status |
|---|---|---|
| D1 | risk.py ran all proofs through pytest | **fixed** |
| D2 | mutation-surface rule punished strengthening a test | **fixed** — declaration (fix 03b) + assertion-inventory classification (fix 10), replacing the line-count layer |
| D3 | `retrieve.py TASK-NNNN` and `reconcile` do not parse | **fixed** (fix 06) |
| D4 | one bad import zeroes Playwright's suite-wide collection | open, mitigated by an honest message |
| D5 | Python side needs `DATABASE_URL` passed by hand | **fixed** (fix 08) |
| D6 | gate freshness has a half-life of one commit | open, by design |
| D6a | re-stamping a stale gate means re-reviewing everything since | open |
| D7 | `risk.py verify` strips YAML comments | **fixed** (fix 07) |
| D9 | duplicate ledger keys collapsed silently | **fixed** |

D6 and D6a are the ones that scale badly. They are not bugs so much as a
design that cannot distinguish *"this changed"* from *"time passed"*, and it
imposes the cost of the first on every instance of the second.

---

## 11. What this design cannot do, stated plainly

1. **It cannot tell you a test is weak.** Every gate answers "did the recorded
   command pass at this commit with a clean tree" — a question about
   bookkeeping. A vacuous assertion produces impeccable records.
2. **It cannot make an oracle independent.** A fake written by copying the
   implementation agrees with the implementation. Seven green tests certified
   an unbounded-response defect this session because the fake carried the same
   faulty branch.
3. **It cannot vary conditions.** It now RECORDS them (§4), which makes a wrong
   condition visible after the fact. It still will not run your suite against a
   realistic table unless you make it.
4. **It cannot replace review.** The one component that caught every real
   defect this session is the independent reviewer — and the harness's
   contribution was the rule forcing that reviewer to be a different identity.

The correct reading is not "the harness failed". It refused forged passes,
stale evidence, self-review, vacuous discovery, an unresolvable SQL call site,
a kickoff contradiction and a dirty tree — all this session, all correctly.
The gap is narrower and more specific: **it verifies records about behaviour
rather than behaviour under realistic conditions**, and the fix for that is
§4's conditions block plus tests that manufacture their own preconditions.
