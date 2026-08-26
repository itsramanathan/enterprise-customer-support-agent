# Adversarial review — harness redesign (79d5d4b..HEAD, 118 commits)

> **RE-PROBE ROUND (2026-08-25, HEAD 81a542a): see the final section "Re-probe verdict" —
> every original finding re-tested against the fixes; all [EXECUTED]. Summary: the fixes
> hold under the original probes AND under new probes aimed at the fixes themselves;
> 0 findings is now substantially earned, with two named residuals.**

Reviewer: fable-reviewer. Every finding is tagged [EXECUTED] (I ran the probe; scripts in this
directory: `probe_i2.py`, `probe_gate.py`) or [READ] (inferred from code). Mid-flight units
(U8 fixtures, U11 atomicity, migrations/0005) are marked as such, not reported as broken.

Baseline runs [EXECUTED]:
- `python3 -m tools.harness.check` → exit 0, 0 findings, **in 0.09 s** (load-bearing — see F1)
- `python3 -m pytest -q` → first run 1 failed (new atomicity invariant catching a real
  `duplicate_agent` TOCTOU), later run 270 passed / 10 skipped — U11 fixing mid-flight
- infra suite: 10 passed with `DATABASE_URL=...55432`, 10 skipped (exit 0) without

---

## F1 (CRITICAL) — check.py executes ZERO invariant proofs at HEAD; `proof_kind: static` is an execution bypass, and the flip that engaged it also cleared the blocking finding

[EXECUTED] `python3 -m tools.harness.check` completes in **0.09 seconds**. It cannot have run
any of the three pytest proof commands (each ≥1 s). Cause: `check.py:371-377` — the
`proof_kind == "static"` branch skips collect+run entirely, treats "proof.path exists" as the
whole proof, **and restamps `proof_status: passing` under `--write`**. All three invariant
records (`.harness/learned/invariants/INV-*.yaml`) declare `proof_kind: static`.

- The records contradict the harness's own contract: `.harness/learned/README.md:207-211`
  instructs the backfill to be INV-SEC-0001: `browser` ("use the STRONGER kind present") and
  INV-QA-0001: `browser`. On disk: `static`, `static`, `static`.
- [EXECUTED] `git log` on INV-QA-0001.yaml: commit **385d1bf** "repoint INV-QA-0001 at its
  universal proof, mark passing" flips `proof_kind: browser -> static` in the same change that
  made the brief's known blocking finding disappear. The repointed proof (the AST coverage
  test) is genuinely stronger in scope — but the flip's side effect is that check.py stopped
  executing it. A proof that is a pytest test **that can fail** (an uncovered page fails the
  assertion) is not "a static check with no runtime".
- Consequence: check.py's docstring claim ("re-derives a fact ... a real test run") is false
  for 3/3 invariants. If `tests/invariants/test_page_routes_have_browser_coverage.py` goes red
  tomorrow, check.py still exits 0 and `--write` still restamps `passing`. CI's plain pytest
  run does execute the tests, so the *code* stays enforced — but the *ledger* can now assert
  `proof_status: passing` over a red proof. That is RC1 ("the ledger believes what it is
  told") resurrected one layer up, in the exact record (INV-SEC-0001's successor) whose
  file-existence-as-proof failure motivated this whole redesign.
- Failure scenario: delete every test function body from `test_session_token_path.py` (file
  still exists) → check.py: 0 findings; `--write` restamps INV-SEC-0001 `passing`.

Fix shape: `static` should still run `proof.command` when one is declared; reserve the no-run
branch for records with no command at all — and make that state loud, not silent.

## F2 (CRITICAL) — gate.py's fail-closed check accepts wholly forged gates; provenance is only enforced for a status no task can durably hold

[EXECUTED] In a temp repo I hand-wrote a task file whose three gates were
`{status: pass, head_sha: <HEAD>}` — no evidence, no command, no reviewer, no diff_sha256, no
tree_clean. `gate._required_gates_pass_fresh("TASK-0009")` → `ok=True, reason=''`.
`gate.py:290-316` checks only `status == "pass"` + head freshness; `GATE_PROVENANCE_FIELDS`
(`check.py:79`) is enforced *only* inside `check_status_gate_entailment`, which fires *only*
for `status: verified` tasks. A task left at `gated` with three forged `pass` gates exits 0
from gate.py and produces zero findings from check.py.

Compounding it, `verified` is a state that self-destructs:

- [EXECUTED] `check_status_gate_entailment` demands `head_sha == current HEAD` **exactly**
  (`check.py:211`), with no ledger-only-ancestor exemption. I built a task with perfect
  provenance at commit A, then committed the verdict itself (a `.harness/`-only commit):
  3 blocking `entailment.verified` findings. So promoting any task to `verified` goes red the
  moment the promotion is committed — gate.py and check.py disagree about the one freshness
  rule the design hinges on. The practical equilibrium is what the ledger already shows:
  everything sits at `gated` forever, which is precisely the state where F2's forgery is
  invisible. The only deeply-validated status is unreachable.
- [READ] `review.py`'s `diff_sha256` is write-only: review.py computes it, and nothing —
  gate.py, check.py, CI — ever re-reads or re-verifies it. The docstring's "raises the cost of
  a deliberate forgery to 'reproduce a real diff's hash'" is hollow: the cheap path is to not
  write a diff_sha256 at all. The docstring's honest-limits paragraph is genuinely honest
  about tamper-proofness; it just overstates what the hash buys.
- [READ] review.py's self-review refusal compares `--reviewer` (free text) to the task's
  `agent` field; `--reviewer bob2` defeats it. Known-by-design, worth stating.

## F3 (HIGH) — the ledger-only freshness exemption exempts the schema and the risk evidence

[EXECUTED] (`probe_gate.py`, temp repos): `_recorded_head_is_fresh(A, HEAD)` with one
intervening commit:

| intervening commit touches | fresh? | verdict |
|---|---|---|
| `.harness/tasks/TASK-0001.yaml` | True | intended |
| **`.harness/tasks/SCHEMA.yaml`** | **True** | **hole** — rewriting the vocabulary/entailment rule that defines what "pass" means does not invalidate evidence produced under the old rules |
| **`.harness/tasks/TASK-0003.risk.yaml`** | **True** — hole: flipping a risk row from `blocking` to `accepted-risk` after the gates ran preserves the verdict |
| `src/code.py` | False | correct |
| `tools/harness/gate.py` | False | correct — tool changes invalidate |
| merge commit w/ side-branch code change | False | correct — rev-list traverses side commits |
| empty commit | True | harmless |

`LEDGER_PATH_PREFIX = ".harness/tasks/"` (`gate.py:186`) is one directory too coarse. The
exemption should be `TASK-NNNN.yaml` records only (the `_store.load_tasks` glob already knows
how to say this); SCHEMA.yaml and `*.risk.yaml` are contract and evidence, not ledger stamps.

## F4 (HIGH) — SANCTIONED_EXCEPTIONS is a one-way ratchet: the CI gate pre-forgives a recurrence of the exact defect it was built around

[READ, verified against live output] `tests/harness/test_check.py:1082-1122` asserts only
`seen - SANCTIONED != ∅` fails. check.py currently produces **0** blocking findings
[EXECUTED], so all three sanctioned entries are stale — and nothing asserts a sanctioned entry
still fires. Consequence: if INV-QA-0001's proof breaks again (`proof.not_reproducible`) or
either quantification mismatch regresses, CI's *enforcing* step passes silently, because those
exact keys are allowlisted forever. The mechanism designed to prevent "permanently red gate"
has produced "permanently forgiven finding". Fix: assert set equality (each sanctioned key
must currently fire, else the entry must be deleted). Also stale: `harness-check.yml`'s
header still narrates "check.py exits 1 at HEAD right now" — it doesn't.

## F5 (HIGH) — I2 (indistinguishability) cannot represent the state difference it claims to test; its real-app detection works by accident

The two scenarios (`ELSEWHERE` vs `UNKNOWN`) differ only in a string stored on
`_RefusesEverythingRepository`, which no code reads (`test_route_indistinguishability.py:56-63`).
For the real app, `client_factory(scenario)` builds two byte-identical systems — the test can
only ever detect nondeterminism, not membership-existence leakage.

[EXECUTED] (`probe_i2.py`) I grafted the docstring's own bug — a route calling
`repository.workspace_exists()` pre-gate — onto the real app. I2 **did** flag it, but the
mismatch reason is the tell: the AssertionError became a 500 whose JSON body embeds a fresh
`request_id` that ignores the pinned `X-Request-ID` header. Detection rests entirely on that
incidental nondeterminism. If anyone "fixes" the 500 handler to honor the pinned request id
(a perfectly reasonable cleanup), I2 goes silent on every pre-gate repository touch: both
scenarios 500 identically and pass. I2 also never asserts the response is a 404 at all — a
route that deterministically 500s or 200s in both scenarios satisfies "indistinguishable".
Recommendation: (a) assert status == 404 for scoped routes under the refusing repository;
(b) make `get_membership`/existence answers actually depend on scenario so the axis being
tested exists in the fixture.

## F6 (MEDIUM) — vacuity holes inside check.py itself, the tool built to kill vacuity

- **kickoff contradiction check is dead against the current file.** `check.py:742` matches
  `phase_status == "next"` only. [EXECUTED] `.harness/kickoff.yaml` now uses
  `complete/in-progress/not-started` — "next" was renamed away in f9ff680 (the very fix the
  check commemorates). A passing gate appearing in a `not-started` phase tomorrow produces no
  finding. EXP-0006's shape (guard keyed to a value that drifted), inside check.py.
- **`check_stale_memory` silently skips garbage shas.** `check.py:623-624`: if
  `git diff <sha> HEAD` fails (forged/unresolvable `last_verified_sha`), rc != 0 → no finding.
  A hand-written sha buys permanent freshness. Missing `last_verified_sha` is also silently
  fine. Compounds with F1: for `static` records, neither liveness nor staleness ever
  re-verifies anything.
- **README/behavior drift:** README.md:216 says "an invariant missing `proof_kind` fails
  check.py validation"; `_infer_proof_kind` (`check.py:249`) silently infers instead.
- **No schema validation for invariant records at all** — `proof_status: definitely-fine` or a
  bogus `severity` passes conformance (only task status/gate_status are checked). Note
  `severity` gates retrieve.py's unconditional-critical printing, so a typo'd severity
  silently demotes a critical invariant. [READ]
- One-directional kickoff check even where alive: `complete` with zero passing tasks is never
  flagged. [READ]

## F7 (MEDIUM) — skips count as passes in every local proof path

[EXECUTED] Bare `pytest -q` (exactly gate.py's `developer_loop` command) at HEAD without
`DATABASE_URL`: 10 infra tests print "SKIPPED-BLOCKING ... this is not a pass" — and exit 0;
gate.py records `developer_loop: pass`. The loud skip banner is enforced only by
`python-ci.yml`'s grep step (which is well built: `python3 -m pytest`, pipefail, real
Postgres service, `exit 1` on skip). The local gate has no equivalent, so the gate's recorded
evidence routinely asserts less than it appears to. Same hole in `check.py`'s
`_collect_and_run_pytest` and `risk.py`'s `_collects_and_passes`: a proof whose selected tests
all skip collects ≥1 and exits 0 → counted as a passing proof. A `pytest.skip` inside a proof
test is a full bypass of proof liveness. [READ for the tool paths, EXECUTED for the suite
behavior]

## F8 (MEDIUM) — retrieval: stale criticals vanish again (in a named way), and reconcile's contract check is dead

- `retrieve.py:_unconditional_critical` withholds a stale/broken **critical** invariant
  entirely — the statement is not printed, only a one-line "withheld" note. D7's defect
  ("critical rule vanishes because of proof bookkeeping") is reproduced in softened form: the
  agent about to touch session code does not see "tokens must be signed", it sees
  `INV-SEC-0001: proof_status: broken`. Printing the statement in the withheld section costs
  nothing. [READ]
- `_contract_stems` (`retrieve.py:435`) matches `src/contracts/` — [EXECUTED] that directory
  does not exist post-pivot (TS era moved to `tmp/typescript-era/`). Reconcile's
  `unpredicted_contracts` is structurally always empty: an EXP-0006-shaped vacuous sub-check
  shipped inside this very redesign.
- `retrieve.py` keyword matching drops `must` as a stopword while check.py's
  `UNIVERSAL_MARKERS` treats it as load-bearing — harmless, just inconsistent. [READ]

## F9 (LOW-MEDIUM) — evasion routes through the AST/static invariants (what a NEW module can get away with)

All [READ]; each is a real gap but materially better than what preceded it:

- **I1**: keys on the literal `{workspace_id}`. A new route using `{ws_id}` is invisible to
  `is_workspace_scoped`; only the hardcoded `len(routes) == 17` tripwire fires, and the
  mechanical fix ("bump 17 to 18") is exactly what a hurried agent will do. The tripwire is
  also a per-route maintenance tax: every legitimate route addition reds the invariant suite.
- **I1** checks the dependency is *present*, not that `require_membership` works — fair
  (unit tests cover it), but worth saying.
- **I6**: one hop, textual. `write_audit_event` in dead code (`if False:`) satisfies it; a
  route that calls one audited repo method plus a second *unaudited* mutating method passes
  (`any()`, not per-mutation); mutation through anything other than the
  `WorkspaceAgentRepository`-typed param (a second service dependency) is invisible unless the
  route has no repo param at all.
- **I3**: `request.stream()` is missing from `_RAW_BODY_METHOD_NAMES`; helper-function
  aliasing (`await parse(request)`) evades, as the docstring admits.
- **I7**: the (b) routing check whitelists per-module, not per-read — one legitimate
  `verify_session(raw1)` call in a module makes a second, hand-split cookie read in the same
  module pass. (a) forbids `hmac`/`base64` but not `binascii`/`codecs`, which decode base64
  fine. `non-member` tokenizes to `{member}` in risk.py's coverage matcher
  (`len(w) > 2` drops "non"), so an evidence claim about members "covers" non-member rows —
  a precision bug in an authz lint specifically.
- **INV-QA-0001 coverage**: see F11 — upgraded to an executed finding.

## F10 (LOW) — record honesty, verified

- **TASK-0002 `gated` not `verified`**: TRUE and correctly honest — its three `pass` gates
  carry no provenance fields, `retro_normalized` documents the `done` repair. [EXECUTED read]
- **INV-QA-0001 "one open blocking finding"**: no longer true at HEAD — resolved mid-flight by
  385d1bf, with the F1 caveat that resolution also disengaged proof execution. [EXECUTED]
- **EXP-0006 `times_prevented: 2`**: all cited commits exist with the claimed RED→GREEN
  ordering (02837a6→f3c3459→38a29f4; bd5188a→ddd0c2d) [EXECUTED]. But the field name is wrong
  by the record's own accounting: both counted instances *shipped* and were later fixed —
  that is detection/repair, not prevention; the record's comment concedes "broadcast is not
  the same as prevented" and then counts them anyway. Should be `times_prevented: 0` with a
  `times_caught_after_ship: 2`, or renamed. Also the mistake narrative mislabels the
  `eval_str` instance as "a session-token-path introspection check" — it was the
  audit-completeness check (I6). [READ]
- The new atomicity invariant (U11, mid-flight) failed at HEAD on a **real** unlocked
  read-then-write in `duplicate_agent` — the harness catching an un-enumerated instance of a
  learned class. Best single piece of evidence for generativity in this review. [EXECUTED,
  observed before U11's fix landed mid-review]

## F11 (HIGH) — INV-QA-0001's "coverage" was string presence — CORRECTED after U10's fix, with residue

**Correction (2026-08-25, re-verified by me at HEAD, not transcribed):** the comment-only
result below predates U10's ad8139c/bb46252, which added `extract_goto_targets` (strips
comments and `test.skip`/`describe.skip` bodies, extracts `page.goto(...)` arguments) before
the substring match. [EXECUTED] at current HEAD through the new pipeline: comment-only,
block-comment, and inside-test.skip corpora now all correctly yield 4/4 violations; real
`goto` literals yield 0/4. The headline adversarial case is closed.

Three residues, all [EXECUTED] at current HEAD:
- **Suffix degeneracy still open (dispatched):** `route_static_suffix('/x/[id]')` is `'/'`,
  and `_route_is_covered('/x/[id]', targets)` is True against a corpus whose only navigation
  is `goto("/anything")` — any route ending in a dynamic segment remains unconditionally
  covered by construction.
- **Navigation ≠ assertion:** a spec that navigates and asserts nothing still covers its
  route (probe: goto-without-expect → covered). The invariant's statement says "browser-level
  assertion"; the mechanism now proves "browser-level navigation". Materially narrower gap
  than before, but the wording and the proof still disagree.
- **New footgun introduced by the fix's API shape:** `uncovered_data_rendering_routes(routes,
  src_root, navigable_targets)` takes the extracted targets as a plain `str`. Passing raw
  e2e sources instead — exactly what my first re-probe did by accident — type-checks, runs,
  and silently reverts to the old string-presence semantics. The RED-shares-GREEN-logic
  guarantee does not span the extraction step; extraction should happen inside the checker
  (or targets should be a `set[str]` so a raw corpus cannot be substituted).

The original executed record is kept below for provenance; its comment-corpus numbers no
longer hold at HEAD.

[EXECUTED] Against the real app tree (4 data-rendering pages at HEAD:
`/agents/[agentId]/build/instructions`, `/agents/[agentId]/playground/overview`, `/agents`,
`/login`):

- e2e corpus = the single line `// TODO one day maybe test /build/instructions
  /playground/overview /agents /login` → `uncovered_data_rendering_routes` returns
  **0 violations**. Control (corpus with no route strings) correctly returns all 4.
- Degeneration: a fully dynamic route (`/x/[id]`) has static suffix `"/"`, which matches any
  corpus containing a slash — such a route is **unconditionally covered**, forever, by
  construction (`_frontend_discovery.py:route_static_suffix`).

So the invariant's enforced claim is "each data page's trailing path string occurs somewhere
in `e2e/tests/**/*.ts`" — satisfiable by a comment, a disabled `test.skip` block, an
unrelated helper string, or a `goto` with no assertion after it. That is materially weaker
than INV-QA-0001's statement ("must have a **browser-level assertion**"), and the gap is the
same genre as the original defect: the record says "browser-proved", the mechanism checks
text presence in a file. It will still catch the honest-forgetting case (nobody writes the
path string at all), which is the common failure — but it is trivially satisfied by the
lazy-compliance case (paste the path into any file), and lazy compliance under deadline is
exactly when the check is needed. Minimum honest fix: match only string literals passed to
`page.goto(...)` / template literals in navigation calls, per spec file that contains at
least one `expect(`; better, parse specs and require an assertion after the navigation.

**Layout exclusion — my call: right line for pages, but it leaves layouts as a named,
uncovered class.** The exclusion is correct for its stated purpose: ancestor-inclusive
classification flags all 33 pages uniformly and discriminates nothing (verified the two
apiClient-calling layouts exist as described). But the consequence is real, not
hypothetical: a future page whose only persisted data arrives from its layout (via context/
children, which cross the layout boundary without an import edge) is invisible to this
check. The fix is not ancestor-inclusion — it is treating `layout.tsx` as a first-class
covered unit: enumerate every apiClient-calling layout and require each to have its rendered
surface asserted somewhere (a layout renders on every child route, so one spec each). Today
the workspace header / agent sidebar have coverage only incidentally. [READ for the
layout-flow mechanism; EXECUTED for the classifier behavior]

## F12 (HIGH) — I4 (read-then-write atomicity) is genuinely order-aware and constant-resolving, but all four probed evasions pass silently

Mid-flight context honored: the suite-red at HEAD is I4 **working** — it found a real
unlocked `SELECT name` → `INSERT` in `duplicate_agent` (repository.py), the fourth instance
of the TOCTOU class, and the fix is authorized. The checker's positives are real: DFS
source-order traversal (write-then-read correctly exempt), module-level SQL constants,
`+`-concatenation and f-strings resolved, ABBA lock-order cycle detection across methods,
RED fixtures that discriminate five shapes. Within its declared scope it is the strongest of
the six invariants.

[EXECUTED] Four evasion probes against `find_read_then_write_violations` (control case
flagged correctly in the same run):

| probe | result |
|---|---|
| E1 read moved into a same-class helper method (`await self._load(connection, ...)`) | **missed** — ops are collected per-method with no call-graph hop, so the write sees no preceding read |
| E2 `FOR UPDATE` read **outside** the transaction, write inside its own `transaction()` | **missed** — `locked = has_tx and any(preceding.for_update)` checks "a tx block exists somewhere in the method" + "some prior read had FOR UPDATE", never that read and write share one transaction span. Under asyncpg autocommit the row lock releases immediately: this is a real TOCTOU that satisfies the checker, and it contradicts the invariant's own statement ("hold a lock for the span, inside one transaction") |
| E3 cross-table: read `agents`, write `agent_config_versions` derived from it | **missed** — `preceding_reads` filters `o.table == op.table`; only same-table hazards are modeled, though the original publish bug family was cross-table |
| E4 SQL built via `.format()` | **missed** — `_resolve_sql_expr` returns None, the op is silently dropped; same for %-format, method parameters, or any dynamic construction. There is no "unresolvable SQL in a repository method" warning, so resolution failures are indistinguishable from no SQL at all |

E2 is the one I'd fix first (it falsifies the stated property, not just the coverage);
E4 deserves at least a loud skip (an unresolvable SQL argument in a repository-shaped class
is itself a finding, per this repo's own EXP-0006 rule). E1/E3 are honest scope limits worth
documenting in the module docstring the way I3 documents its aliasing limit. Also [READ]:
ABBA tracking models only `SELECT ... FOR UPDATE` locks — `UPDATE`-then-lock orderings
(writes take row locks too) are outside the edge set.

## Anti-overfit judgment (the owner's question 4)

Generative (would catch unknown-unknowns): I1's enumeration ([EXECUTED]: a grafted
unprotected route was flagged by the shared checker logic), I3's body-param walk, I7's
module sweep, INV-QA-0001's page enumeration, the RED-shares-GREEN-logic pattern throughout
(genuinely good discipline — the fixtures exercise the same functions the real assertions
use), and U11's atomicity scan, which already paid out. No domain-term branching in tool
logic — `archive`/`publish`/`workspace` grep hits in `tools/harness/` are docstrings only
[EXECUTED].

Checklist dressed as machinery: I2's real-app comparison (F5 — the axis it claims to test
does not exist in its fixture); risk.py's lint coverage matching (token-subset — one
kitchen-sink evidence claim covers every row); INV-QA-0001's substring "coverage"; the
hardcoded count tripwires (17/10/80/20/3), which convert every legitimate addition into a red
that trains count-bumping; SANCTIONED_EXCEPTIONS (F4) as currently written; check.py's
kickoff and doc-pointer checks (registry of one).

## Verdict

Substantially real, not theatre — the fail-closed defaults, evidence provenance, RED-proof
discipline, non-vacuity floors, CI trigger fix, and universal enumeration are all genuine
mechanisms, several of which I watched work. But I would not yet trust this harness on its
central promise, for three specific reasons:

1. **The verification layer does not verify.** check.py executes zero of the three invariant
   proofs at HEAD (F1) and its only deep gate-provenance check guards a status (`verified`)
   that self-destructs when committed (F2). The ledger's `proof_status`/gate `pass` values are
   once again assertions, enforced only by the ordinary CI pytest run — which is fine until
   the first proof that isn't part of the plain suite (a browser or infra proof), which is
   exactly the kind that went silently disarmed last time.
2. **The forgiveness paths are one-way.** SCHEMA.yaml and risk-sidecar edits don't invalidate
   evidence (F3); sanctioned exceptions never expire (F4); skips count as passes locally (F7).
   Each is the same shape: a state that once entered, nothing pushes back out.
3. **Three of the six universal invariants enforce materially less than they advertise** —
   I2 by construction (F5), INV-QA-0001's coverage satisfied by a comment [EXECUTED, F11],
   and I4's stated same-transaction-span property unverified (E2, F12). I1/I3/I6/I7 are real
   with named evasion routes.

On the team-lead's "0 findings" question directly: the clean ledger is only partly earned.
The claims-strengthened-not-weakened story checks out where I verified it (INV-SEC-0001's
statement restored in 43c257c, quantification now genuinely universal) — but "0 blocking
findings" is also structurally guaranteed right now, because the three checks that could
fire on a rotting proof never execute one (F1), the entailment check guards an unreachable
status (F2), and the kickoff check matches a retired vocabulary value (F6). A clean report
from a checker that runs in 0.09 seconds is a claim about the records' internal consistency,
not about reality.

What I would trust it to catch today: a forgotten membership dependency, an untyped body, an
unaudited mutating route, a raw cookie decode, an uncovered data page, an unlocked
read-then-write, a stale verdict across a real code commit, and schema-vocabulary drift in
task records. What I would not: a proof that rots while its file survives, a forged gate on a
`gated` task, a schema edit under a standing verdict, a recurrence of any already-sanctioned
finding, and any tenancy leak whose only symptom is response *content* rather than a pre-gate
repository call.

---

# Re-probe verdict (2026-08-25, HEAD 81a542a) — all [EXECUTED]

Every probe below was re-run against the fixes, plus new probes aimed at the fixes
themselves (per the entry-point-substitution lesson from U10's first fix).

## Original probes, re-run

| finding | probe | result |
|---|---|---|
| F1 | failing test injected into INV-SEC-0001's proof, in a clone | `[FAIL] proof.broken`, exit 1. Baseline runtime 1.57s (was 0.09s) |
| F1b (new) | proof neutered via `pytest.skip` in every test — pass-by-skip | `[FAIL] proof.broken ... a skip is not a pass, it verified nothing`, exit 1 |
| F2 | forged bare gates `{status: pass, head_sha: HEAD}` | refused: missing provenance fields |
| F2b | fully-populated forged gates, reviewer == implementer | refused: self-review |
| F2c (new) | fully-populated, distinct reviewer, garbage diff_sha256 | refused: recompute-and-compare mismatch — diff_sha256 is now load-bearing, not write-only |
| F2d (verified self-destruct) | provenance-complete `verified` stamp, then its own ledger-only commit | entailment now CLEAN across the commit — gate.py and check.py share `_gate_provenance` (both import it, verified) |
| F3 | SCHEMA.yaml edit under a standing verdict | freshness=False — evidence invalidated |
| F3b | `TASK-*.risk.yaml` edit under a standing verdict | freshness=False |
| F4 | injected dead SANCTIONED_EXCEPTIONS entry | hard FAIL ("no longer correspond to a live finding") — ratchet is bidirectional; allowlist is empty at HEAD and both properties pass |
| I4 E2 | FOR UPDATE read outside the write's transaction | flagged |
| I4 E2b/E6 (new) | lock and write in two separate txs; write after tx closes | both flagged — tx-span identity is real, not a keyword count |
| I4 E4 | `.format()`-built SQL | flagged via `find_unresolved_sql_calls`, and `test_no_unresolvable_sql_calls_at_head` asserts that channel at HEAD, so it is pipeline-enforced, not a sibling function nobody calls |
| I4 E1/E3 | helper-split read; cross-table read-then-write | still missed — but now documented in the module docstring as named scope limits with the E3-is-the-original-publish-shape caveat, which is what I recommended |
| QA suffix | `route_static_suffix('/x/[id]')` | `None`; not covered by an unrelated goto — fails closed |
| QA layouts | fixture: apiClient-calling layout + static page | uncovered without navigation, covered when its subtree is navigated — layouts are genuinely first-class units now |
| QA footgun | raw-str corpus substituted for `NavigableTargets` | still RUNS at runtime with the weak semantics (NewType is erased — inherent), but is a mypy `incompatible type` error; I timed the positive-control test's own mypy calls standalone (0.15s, status 1, exact error) to confirm the 0.08s suite pass was a warm-cache reality, not a short-circuit; CI mypy now covers `tests/` |
| kickoff vocabulary / garbage sha / skips in check.py dispatchers | covered by baseline: 3 consecutive check.py runs exit 0; full suite 304 passed + 10 infra-skips locally (314 with live Postgres per team-lead, consistent); mypy clean 134 files |

## Residuals — the honest remainder

- **R1 (real, dispatched to nobody yet): gate.py's `run_developer_loop` still records `pass`
  on exit code alone** (`gate.py:88`, bare `pytest -q`, no DATABASE_URL, no skip detection).
  The skips-are-not-passes fix landed in check.py's two proof dispatchers, not in gate.py's
  developer gate — so a locally-recorded `developer_loop: pass` still silently excludes the
  10 infra tests. CI's python-ci guard covers pushes, but the ledger's recorded gate evidence
  is produced locally by gate.py. Same shape one door over.
- **R2 (design boundary, worth one line in SCHEMA.yaml): entailment remains verified-only.**
  A `gated` task with forged `pass` gates produces no check.py finding unless gate.py is
  actually run against it; a forger's cheapest remaining move is to never run the tool. The
  cost of forgery is now "full provenance + correct recomputed diff hash + an invented
  reviewer id distinct from `agent`" — I confirmed that maximal forgery still passes, which
  is exactly review.py's documented honest limit (a ledger in the repo it certifies cannot be
  tamper-proof against write access). The boundary is unchanged; the cheap paths to it are
  all closed.
- NewType protects only mypy-checked callers (all current callers are; out-of-tree scripts
  revert to weak semantics at runtime). Inherent to the mechanism, documented in the test.

## Is "0 findings" earned now?

**Substantially yes — and I say that as the reviewer who called the last 0 structural.**
The difference is concrete: last round, 0 findings was guaranteed by construction (no proof
executed, the only deep check guarded an unreachable status, the kickoff check matched a
retired vocabulary). This round, every one of those guarantees is gone and I could not
reconstruct a silent-pass path: injected failure -> exit 1; injected skip -> exit 1; forged
records refused on four escalating shapes; dead allowlist entries refuse; the checker's
runtime is consistent with actually running the proofs. The fixes also survived probes aimed
at them specifically (E2b/E6, dead-entry injection, raw-corpus substitution, the mypy
positive control), which is the anti-overfit property the owner wanted: these mechanisms now
produce failures for cases nobody enumerated, not just for my original probe inputs.

What 0 findings still does NOT claim: that gate.py's local developer gate proves the infra
suite (R1 — it does not), that a determined forger with write access can be stopped (R2 —
documented limit), or that E1/E3-shaped TOCTOUs are detected (named scope limits). Those
three are now stated boundaries rather than silent gaps, which is the difference between a
weak check and an honest one.
