# Architecture Map — Dark Factory Control Plane (§2)

Status: recon synthesis, 2026-08-29, branch `phase-2`, HEAD `5c3efe9` at time of
recon. Read-only — no `.harness/` state was written to produce this document.
Sources: `recon-harness.md`, `recon-stack.md`, `recon-limits.md` (full text
folded in below), cross-referenced against `docs/controlplane/design.md` so
terminology matches (`claim`/`observed`/`verified`, state-machine names,
`Agent`/`Run`/`Event` model). This document does not restate the design; it
records what exists today, per repo, for the design to observe.

---

## 1. The chain: Projects → Tasks → Agents/Workers → Worktrees/Branches → Commits → Tests → Proofs → Evidence → Verification → Audit → Final state

| Link | Where it lives today | Status |
|---|---|---|
| **Projects** | `.harness/kickoff.yaml` (`project`, `phases[]`, `open_decisions[]`) + `.harness/product_build_memory.md` §6 (phase plan, parsed by `kickoff.py`'s `PHASE_HEADING_RE`) | **Partial, stale.** `updated: 2026-08-25`, four days behind HEAD; `git.branch: dev` while actual branch is `phase-2`; `active_tasks: [TASK-0001, TASK-0002]` only, though TASK-0004..0012 have since landed (recon-harness §8.7). No multi-project concept exists pre-design — design.md introduces `.harness/factory.yaml` (§2) as new. |
| **Tasks** | `.harness/tasks/TASK-NNNN.yaml`, schema `.harness/tasks/SCHEMA.yaml` | **Present, strong.** 12 records (0001–0012, 0003 abandoned). 5 writer tools (gate.py, review.py, risk.py, retrieve.py --reconcile, analysis.py sync) all mutate one file in place — no history except via `git log -p` on that path (recon-harness §6, row 3). |
| **Agents/Workers** | **MISSING as a first-class entity.** Closest surrogates: free-text `task.agent` string (e.g. `"sonnet implementer t12-file-processing, orchestrated by fable-5 (session 01S1F3b9)"`), `gates.*.implementer` (a copy of it), `gates.agentic_loop.reviewer`, `risk.property_framing.property_author`, `analysis.reviewer_attestation.reviewer` | **MISSING.** No agent registry, no identity, no capability record, no cryptographic binding. `review.py`'s only agent-level check is string inequality `reviewer != implementer` (recon-harness §7, row "Agent"). No worktree/orchestration tooling in-repo either — `git worktree list` shows one entry only; "subagent" appears only in docs/transcripts, never as code (recon-stack §4). |
| **Worktrees/Branches** | `git worktree list`, `git branch` | **Exists via git only, not tracked in the ledger.** One worktree (the main checkout) at recon time. `task.worktree` is a real SCHEMA key (SCHEMA.yaml:151), present as null on TASK-0001..0004, never populated by any tool. |
| **Commits** | git, mirrored into `task.commits[]` | **Yes, strongest link after Verification.** `check_commit_anchors` resolves reachability, topological order, attestation-only exclusion, and range/file-set overlap with `predicted_files`/`reconciliation.actual_files` (recon-harness §3.4(e), §7 row "Commit"). Commit-subject conventions are decoded and consistent: `harness(gates): …`, `harness(review): …`, `test(TASK-NNNN x): …` / `feat(TASK-NNNN x): …`, all carrying `Co-Authored-By` + `Claude-Session` trailers — **the only place a session/run identity is recorded anywhere in the system, and nothing reads it** (recon-harness §9, last paragraph). |
| **Tests** | Filesystem: `tests/**`, `e2e/**`, `frontend/**/*.test.ts` | **Partial/indirect.** No test-result record exists. `_proof_runner.run_proof` dispatches by file extension of `proof.path`; outcomes exist only as truncated text (`EVIDENCE_LIMIT = 4000` chars) inside `gates.*.evidence`. No pass/fail counts, no per-test rows, no durations, no history (recon-harness §7 row "Test"). `risk.py::proof_output_shows_a_test_ran` regex-scrapes `(\d+) passed`/`(\d+) skipped` out of stdout as the only structured signal. No JUnit XML, no `--json-report`, no coverage output anywhere in CI (recon-stack §3, last bullet). |
| **Proofs** | (a) `.harness/learned/invariants/INV-*.yaml` (`proof: {path, command}`, `proof_kind`, `proof_status`); (b) `RISK.surfaces[].evidence[].proof` (nodeid string) | **Yes, two kinds, both re-executable.** (a) stamped by `check.py --write`; (b) `verified_sha` stamped only by `risk.py verify`. Both are re-verifiable by re-execution at HEAD, not by sha comparison alone (recon-harness §3.4(c), §7 row "Proof"). |
| **Evidence** | `gates.*.evidence` (+ `evidence_digest`), `gates.browser_qa.evidence_artifacts`, risk evidence rows | **Yes, but weak.** Only `diff_sha256` (agentic_loop) is re-verified at check time; `evidence_digest` is written but **never** re-checked against the evidence text it claims to certify (recon-harness §8.5 — "write-only provenance field is worse than none," the exact failure `_diff_sha256_matches` was built to avoid, recurring on a sibling field). Browser-QA artifact directories are gitignored and not reconstructable from git history (recon-harness §4 table, §6 row `.harness/evidence/`). |
| **Verification** | `tools/harness/_gate_provenance.py::gate_is_valid_pass` — the single shared definition, imported by both `gate.py` and `check.py` so they cannot disagree | **Yes — the strongest entity in the system** (recon-harness §7, row "Verification"). Aggressively stale-by-design: any HEAD movement outside the attestation allowlist stales every gate. Four independent sha-comparison mechanisms feed it — see §3 below. |
| **Audit** | Product: `adapters/governance/audit.py`, enforced by `INV-AUDIT-0001` (`tests/invariants/test_mutating_routes_audited.py`). Harness: **MISSING** | **Split.** The product's own mutating routes are universally audited. The harness's own ledger writes have **no audit trail** beyond raw git commits, and nothing parses commit subjects to reconstruct one (recon-harness §7, row "Audit"). |
| **Final state** | `task.status` (`vocabularies.status`: `proposed \| retrieved \| in-progress \| gated \| verified \| complete \| abandoned`), derived-never-hand-set per `check_status_gate_entailment` | **Present but currently contradicted at HEAD.** Commit `db1a249` claims TASK-0012 "complete — all gates pass at HEAD"; two later commits re-staled every gate, and `python3 -m tools.harness.check` at HEAD (`5c3efe9`) exits 1 with 66 blocking findings — the ledger prose is wrong, the mechanical check is right (recon-harness Headline, §8.1). |

---

## 2. Datum table

Base: recon-harness §7 ("Data-model mapping table"), extended with stack/CI facts from recon-stack.

| Datum | Source of truth | Writer(s) | Reader(s) | Can go stale | Independently verifiable | Reconstructable from events |
|---|---|---|---|---|---|---|
| **Project** | `.harness/kickoff.yaml` + `product_build_memory.md` §6 | hand | `kickoff.py`, `check_kickoff_consistency` | **Yes — 4 days stale today** | Only against the task ledger (`kickoff.contradiction` finding) | No |
| **Task** | `.harness/tasks/TASK-NNNN.yaml` | 5 tools + hand | check.py, gate.py, kickoff.py, retrieve.py, risk.py, analysis.py | Yes | Yes — `check_schema_conformance` + `check_status_gate_entailment` + `check_commit_anchors` | Partly (git history of the file, no tool does it automatically) |
| **Agent** | — | — | — | — | — | — (MISSING; see §1) |
| **Run** | — | — | — | — | — | — (MISSING; `gate._e2e_run_id()` is the only real run id, ephemeral, scoped to browser-QA namespacing, and its evidence dir is gitignored) |
| **Commit** | git, mirrored into `task.commits[]` | agent appends | `check_commit_anchors`, `risk.py` ancestry, `retrieve.py reconcile`, `compile_experience.py` | Yes (mirror can drift from git) | **Yes** — resolvability, HEAD-reachability, topo order, attestation-only exclusion, range/file-set overlap | **Yes** |
| **Test** | Filesystem (`tests/**`, `e2e/**`, `frontend/**/*.test.ts`) | developers | `_proof_runner.run_proof` (dispatch by extension), risk.py, `check_proof_liveness` | N/A | Yes — by execution | N/A. No test-result record; outcomes are truncated text inside `gates.*.evidence`. Machine-readable results (JUnit/`--json-report`/coverage): **none produced anywhere in this repo** (recon-stack §3). |
| **Proof** | (a) `INV-*.yaml.proof`; (b) `RISK.surfaces[].evidence[].proof` | (a) hand, stamped by `check.py --write`; (b) hand, `verified_sha` by `risk.py verify` | check.py, risk.py, retrieve.py, evals README | Yes — `stale`, `memory.stale`, `proof_status` | **Yes — by re-execution at HEAD** | Partly |
| **Evidence** | `gates.*.evidence` (+ `evidence_digest`), `gates.browser_qa.evidence_artifacts`, risk evidence rows | gate.py, review.py, risk.py | check.py, humans | Yes | Only `diff_sha256` re-verified; `evidence_digest` **not** re-checked; artifact dirs gitignored | No |
| **Verification** | `_gate_provenance.gate_is_valid_pass` applied to `gates.*` | gate.py, review.py, risk.py | gate.py, `check_status_gate_entailment`, `check_gate_unprovenanced_pass` | **Yes, aggressively — by design** | **Yes** — freshness walk + diff-hash recompute + reviewer≠implementer check | Yes (freshness is derived from the commit graph) |
| **Audit** | Product: `adapters/governance/audit.py` + INV-AUDIT-0001. Harness: MISSING | — | — | — | — | — |
| **CI enforcement state** | `.github/workflows/harness-check.yml` | GitHub Actions | humans (when triggered) | Yes | **No** — the designated enforcing pytest nodeid does not exist in the repo (recon-harness §8.13); the diagnostic step is `continue-on-error: true`. Push triggers are `[main, dev]` on python-ci/frontend-ci/harness-gate; harness-check.yml has no direct trigger (`on: workflow_call`, harness-check.yml:33). `pull_request` on python-ci.yml:11 and frontend-ci.yml:11 is *unfiltered*, so a PR from `phase-2` would trigger CI — none has been opened. | Only via workflow-run history on GitHub, not from this repo's git alone |
| **Test/build tooling versions** | `pyproject.toml`, `frontend/package.json` | hand | pip/npm, CI | Yes (declared vs. installed can diverge — e.g. local anaconda 3.14 vs. declared `>=3.11`, CI's 3.12) | Yes, by re-running `pip show`/`npm ls` | Yes (git history of the manifest files) |
| **`run_id` (browser QA only)** | `gate.py::_e2e_run_id()` → `E2E_RUN_ID` env var | gate.py | Playwright fixtures, `_preserve_browser_qa_failure_artifacts` | N/A (ephemeral) | Only for the duration of one gate run | No — not persisted in git; the evidence dir it names is gitignored |

---

## 3. Verification model summary — the four sha-comparison mechanisms

**(a) Gate freshness** (`_gate_provenance.recorded_head_is_fresh_detailed`). Compares a gate's recorded `head_sha` against the current HEAD in three steps: exact match is fresh; otherwise `git merge-base --is-ancestor` must hold or it's immediately stale; otherwise every commit strictly between `recorded_head` and current HEAD is walked with `git diff-tree --name-only`, and every changed path in every such commit must match either the unconditional floor pattern (`^\.harness/tasks/TASK-\d{4}\.yaml$`) or an entry in `.harness/attestation-paths.yaml` — the first path that matches neither makes the gate stale, and the offending `(commit, path)` pair is named in the result. This is the mechanism that produced the 66-finding red state at HEAD: commit `5c3efe9` touched `docs/learning/harness-comparison-and-road-to-dark-factory.md`, which matches no attestation pattern, staling every gate on every task in one commit.

**(b) `diff_sha256` recomputation** (`_diff_sha256_matches`, agentic_loop only). Re-runs `git diff base_sha..head_sha` at check time and compares `sha256(diff)` against the value `review.py` recorded when it wrote the verdict. This is what makes the reviewed-diff hash load-bearing rather than decorative — it's the one evidence field in the whole system that gets recomputed and compared rather than merely checked for presence. `evidence_digest` (the sibling field on every gate) is explicitly **not** treated this way, which recon-harness §8.5 flags as the same class of bug the diff-hash mechanism was built to prevent, recurring on a field nobody wired up.

**(c) Invariant proof liveness** (`check_proof_liveness`). Does not compare any sha at all — it re-executes the proof itself via `run_proof(path, repo_root, require_narrow=False)`. A missing `proof.path` is `proof.dead_path`; an `infra`-kind proof with unavailable infrastructure is `proof.skipped_blocking` (blocking, never a silent pass); a `BLOCKED` outcome is `proof.blocked`; anything else non-passing is `proof.broken`. Under `--delegate-proof-kinds infra,browser` (the CI form, batch S1) a proof of a named kind is not executed at all and is reported as non-blocking `proof.delegated`, naming the CI job that does run it — the flag is refused together with `--write`, so delegation can never stamp `proof_status`. On an actual PASS under `--write`, it restamps `proof_status`/`last_verified_sha`/interpreter info — except for `browser`/`infra` proof kinds, where only `last_verified_sha` advances and `proof_status` is deliberately left for a human, because one lucky green run isn't reproducibility. Only `proof_kind: infra` is environment-gated (`_infra_available`); `proof_kind: browser` is not, so its verdict silently depends on whether Docker happens to be running on the machine running `check.py` (recon-harness §8.11(b)).

**(d) Memory (invariant) staleness** (`check_stale_memory`). Runs `git diff --name-only <last_verified_sha> HEAD -- <proof.path>`: a nonzero git exit is `memory.unverifiable_sha` (blocking, and never used to set/clear staleness); nonempty output is `memory.stale` (warning, and under `--write` stamps `stale`/`stale_reason`); empty output under `--write` clears an existing `stale` flag — unless the proof is `browser`/`infra` kind and `proof_status` isn't already `passing`, in which case the stale flag is deliberately left in place pending human confirmation.

A fifth mechanism worth naming alongside these (recon-harness §3.4(e)) is **commit-anchor checking** (`check_commit_anchors`): for verified/complete tasks, every entry in `commits[]` must resolve, be HEAD-reachable, be topologically ordered, not be attestation-only, and the commit range must overlap the task's declared file set. It doesn't compare a sha value the way (a)–(d) do, but it's the mechanism that keeps the `commits[]` mirror honest against git.

---

## 4. Event sources table

(From recon-harness §6, verbatim structure.)

| Source | Writer | Reader | Append-only? | Staleness risk | Reconstructable from git? |
|---|---|---|---|---|---|
| `git log` | git | check.py, `_gate_provenance`, risk.py, `retrieve.py --diff`, `compile_experience.py` | Yes | None — the only true event log | **It IS git** |
| `harness(...)` commit subjects | humans/agents by convention | Nothing parses them | Yes | Convention only, unenforced | Yes |
| `.harness/tasks/TASK-*.yaml` gate blocks | gate.py, review.py, risk.py, `retrieve.py --reconcile`, `analysis.py sync` (5 writers, 1 file) | check.py, gate.py, kickoff.py | **No — mutated in place** | **High**: current state only; history lives only in git | Yes (via `git log -p`), but no tool does it |
| `.harness/checkpoints.md` | hand | humans; `kickoff.yaml.last_checkpoint` | Yes | **Very high — 2 commits, dead since 2026-08-22** | Yes |
| `.harness/learned/experiences/EXP-*.yaml` | hand (drafted into `_candidates/` by `compile_experience.py`) | `retrieve.py` | Nominally | Medium — `last_verified` is a date, no sha, no re-verification | Yes |
| `.harness/learned/invariants/INV-*.yaml` | `check.py --write` (`_stamp_invariant`), hand | check.py, retrieve.py, evals README | No — in-place stamps | Low (mechanically re-verified every run) | Yes |
| `.harness/learned/evals/README.yaml` | `check.py --write` only | `check_evals_drift` | No — regenerated | Low (drift is blocking) | Derived |
| `.harness/evidence/<task>-<run_id>/` | gate.py on browser_qa FAIL | humans | Yes | **Gitignored — vanishes with the checkout** | **No** |
| `.harness/kickoff.yaml` | hand | kickoff.py, `check_kickoff_consistency`, `check_limitations` (`before_phase`) | No | **High — 4 days behind HEAD** | Yes |
| `.harness/sanctioned-exceptions.yaml` | hand | check.py | Appended | Medium — date comparisons are deterministic (`git log -1 --format=%cs HEAD`), never wall-clock | Yes |
| `.harness/product_build_memory.md` | hand | kickoff.py (phase-narrative regex) | Appended | Medium | Yes |
| `docs/dreams/*.md` | hand/agent | nothing mechanical | Yes | N/A (attestation-allowlisted) | Yes |

**There is no run log, no per-execution record, and no timestamped event stream other than git itself.** Every `ran_at`/`created_at`/`updated_at` is a field on a mutable record, overwritten on the next write — which is exactly why `design.md` §5 proposes deriving an `Event` read-model from git + ledger diffing rather than trusting any stored timestamp as an append-only log.

---

## 5. Discrepancies: documentation vs. implementation (mandatory, §1 of the directive)

### From recon-harness §8 (all 14)

1. **§8.1 — The ledger's own top-line claim is false at HEAD.** Commit `db1a249` says TASK-0012 "complete — all gates pass at HEAD." Commits `f3efaa8` (allowlisted) and `5c3efe9` (`docs/learning/harness-comparison-and-road-to-dark-factory.md`, **not** allowlisted) re-staled everything after that. `python3 -m tools.harness.check` at HEAD: exit 1, 66 blocking findings, all traced to the same offending commit/path. The mechanical check is correct; the commit-message prose is wrong.

2. **§8.2 — `docs/learning/` is not in the attestation allowlist.** `.harness/attestation-paths.yaml` lists `^docs/dreams/[^/]+\.md$`, `^docs/harness-[^/]+\.md$`, `^docs/harness-fixes/[^/]+\.md$`, but no `docs/learning/` pattern. Commit `5c3efe9` introduced a new doc class without extending the allowlist — a judgment call the file's own header (`FORBIDDEN_PROBE_PATHS`) deliberately refuses to paper over with a broad `^docs/.*` pattern, so the result is a whole-ledger red nobody recorded as sanctioned.

3. **§8.3 — `gates.*.conditions` is written but undocumented.** `grep -n 'conditions' .harness/tasks/SCHEMA.yaml` has no match, yet `gate.py:692` writes `conditions` into both `developer_loop` and `browser_qa` blocks on every recent task, and `tests/harness/test_browser_qa_records_conditions.py` pins the behavior. SCHEMA.yaml's header claims all its field names are load-bearing; this one isn't listed.

4. **§8.4 — `reviewer_attestation` has never been written on any analysis file.** All 8 `TASK-*.analysis.yaml` files have `reviewer_attestation.reviewer: None`. `ANALYSIS-SCHEMA.yaml` names `review.py --attest-analysis` as the sanctioned writer, but `review.py --help` has no such flag — its options are exactly `--verdict --range --reviewer --evidence --repo-root`. The promised check.py entailment for analysis attestation is also absent — no `analysis.*` finding code exists among check.py's 51 codes.

5. **§8.5 — `evidence_digest` is written but never re-verified.** SCHEMA.yaml describes it as protecting against hand-edits, but `_gate_provenance.gate_is_valid_pass` checks only presence, not recomputation — only `diff_sha256` gets that treatment. The same failure mode `_diff_sha256_matches`'s docstring warns against, recurring on a sibling field.

6. **§8.6 — `SCHEMA.yaml` has no `analysis:` pointer field.** There's a `risk:` field but no equivalent for the analysis file, so `TASK-NNNN.analysis.yaml` is discoverable only by filename convention. `commits_disposition` is likewise documented only in comments, never as an actual key.

7. **§8.7 — `.harness/kickoff.yaml` is 4 days stale and factually wrong.** `git.branch: dev` (actual: `phase-2`), `git.last_verified_commit: 6830694`, `active_tasks: [TASK-0001, TASK-0002]` only. Phase 2 narrative says "TASK-0004 has NOT started"; TASK-0004 is `complete`. `check_kickoff_consistency` doesn't fire because it only detects the opposite drift direction (a phase marked `next` with a passing gate), not a narrative overtaken by events.

8. **§8.8 — `SCHEMA.yaml`'s and `RISK-SCHEMA.yaml`'s own headers are out of date.** Both still say check.py/risk.py are "landing in a later unit" and that the schema is "documentation, not yet a machine-checked contract" — both tools have long since landed and do enforce these schemas.

9. **§8.9 — `IMPLEMENTATION_LOOP.md` step 3 uses retired vocabulary.** It says risk.py lints "claims, evidence, maturity," but RISK-SCHEMA.yaml explicitly retired that word for this context (reserved for the unrelated `.harness/learned/` `maturity: draft|trusted|deprecated` field). The actual field is `disposition`.

10. **§8.10 — `docs/harness-fix-plan.md` §M5 describes a superseded schema.** It specifies `evidence: {claim, proof, kind, maturity, verified_sha}` with a `maturity` enum; the shipped shape is `{claim, proof, kind, disposition, required_by, verified_sha}`. Also names the field `risk_yaml: retro`; the actual field is `risk:` carrying the literal string `"retro"`.

11. **§8.11 — `INV-QA-0002`'s record is pessimistically stale (resolved by recon, not by the harness).** The record claims `proof_status: broken` + `stale: true`, but check.py raised no `proof.*` finding at recon time because the full docker-compose stack was up, so the browser proof ran and passed. Two structural consequences: (a) `check.py --write` won't self-heal this — the browser/infra caution branch advances `last_verified_sha` but leaves `proof_status` for a human; (b) only `proof_kind: infra` is environment-gated, so `proof_kind: browser` reports `broken`/`blocked` rather than an honest `skipped_blocking` on a machine without the compose stack — the verdict depends on whether Docker happens to be running, with no signal that this happened.

12. **§8.12 — CI does not cover the working branch.** Push triggers are `[main, dev]` on python-ci/frontend-ci/harness-gate; harness-check.yml has no direct trigger (`on: workflow_call`, harness-check.yml:33). `pull_request` on python-ci.yml:11 and frontend-ci.yml:11 is *unfiltered*, so a PR from `phase-2` would trigger CI — none has been opened. All of TASK-0004..0012's work lives on `phase-2`. Combined with the home-CLAUDE.md "push only when asked" rule, no CI run has ever executed against this work — because no PR has been opened, not because of a branch filter.

13. **§8.13 — CI's designated enforcing step references a test that no longer exists; nothing in CI currently enforces ledger validity (most serious CI finding).** `.github/workflows/harness-check.yml:55` runs `pytest -q tests/harness/test_check.py::test_check_against_real_repo_produces_no_findings_beyond_sanctioned_exceptions` — a nodeid that doesn't exist anywhere (`pytest --collect-only` errors; zero grep matches in any `.py` file outside the workflow line itself). `tests/harness/test_check.py:1706` documents why it was removed: running check.py over the real ledger from inside pytest made a gate's own verdict a function of ledger state and deadlocked (`status: verified` requires `developer_loop` to pass → `developer_loop` runs this test → the test fails because `verified` has no passing `developer_loop` yet). The workflow was never updated to match. Net effect: the Enforce step exits 4 (pytest usage error, unrelated to ledger content) and the Report step is `continue-on-error: true` — so **no CI step currently evaluates check.py's findings against the sanctioned allowlist.** The enforcement logic itself still exists in-process (`check_sanctioned_exceptions_shape`, `apply_sanctioned_exceptions`) but only fires when someone runs check.py locally. Compounded by finding 12: no PR has been opened from `phase-2`, so this has never surfaced in practice.

14. **§8.14 — `repo-model/index.yaml` `last_verified: 2026-08-25`** while TASK-0006..0012 landed 2026-08-27..29, several adding new discovery categories (`queue_consumers`, `scheduled_work`, `background_jobs`, `provenance_flows`) not reflected in that stamp.

### From recon-limits and recon-stack (additional discrepancies, with file:line)

15. **CI nodeid missing is the same root cause named twice from two angles.** recon-stack §3 independently confirms: `harness-check.yml` "deliberately splits enforce vs report: the gate is the pytest property test `tests/harness/test_check.py::test_check_against_real_repo_produces_no_findings_beyond_sanctioned_exceptions`... because check.py exits 1 at HEAD on one honestly-open finding (INV-QA-0001)." That stated reason ("one honestly-open finding, INV-QA-0001") is itself stale — INV-QA-0001 now reads `proof_status: passing, stale: false`, and `sanctioned-exceptions.yaml`'s `exceptions:` list is empty (recon-harness §8.13, final paragraph).

16. **`kickoff.yaml` staleness recorded twice, independently, as HD-001 in the external review.** `docs/harness-rca-2026-08-27.md` — status VALID — flags "kickoff `last_verified_commit` stale, zero readers." This is the same fact as discrepancy 7 above, arrived at via independent external review rather than this recon. Remediation is filed (recon-limits §2 item 3, "HD-001 ancestor/head_sha check," in the fix-16-adjacent backlog, priority 2) but not yet landed as of this recon.

17. **`.harness/checkpoints.md` is dead — effectively abandoned since 2026-08-22.** Only 2 entries exist, both dated 2026-08-22 (recon-harness §1.1, row `checkpoints.md`; recon-limits §4 confirms independently: "no checkpoint since"). `kickoff.yaml.last_checkpoint` still points at this file as if it were current.

18. **Root `checkpoint.md` and `.harness/checkpoints.md` are two unrelated series** — the former is the pre-harness TypeScript-design-era log (per the repo's own `CLAUDE.md`), the latter is the harness-era session log. recon-limits §4 confirms both exist and neither continues the other; a control-plane view must not merge them.

19. **`docs/harness-rca-2026-08-27.md` HD-006** (VALID): missing `ruamel` dependency produces a raw, unguarded `ModuleNotFoundError` at `tools/harness/_yaml.py:26` rather than a helpful error. Remediation filed as priority-3 fix-16-adjacent work, not yet landed.

20. **HD-008 — "sharpest genuine miss" per the RCA itself** (`docs/harness-rca-2026-08-27.md:57`): restamp review base-end is unbounded. Filed as priority-1 remediation (highest in the backlog), landing as `review.py` base-range bound under fix-16-adjacent work — status per recon-limits §2 item 19: filed, not confirmed landed by this recon.

21. **HD-011 — recorded browser-QA `conditions` (row counts) are never cross-checked against the run namespace (`E2E_RUN_ID`).** Marked "never scoped by any fix" in recon-limits §2 — i.e., this is a known, currently-unaddressed gap, distinct from and additional to the `conditions` schema-documentation gap in discrepancy 3 above.

22. HD-001's fix was pulled out of fix 16 and filed as the first `kind: defect` task under the new analysis-before-change loop (`16-impact-assessment-and-plan.md:99`). Separately, `:26` records HD-001/006/008/011/015 as the five fixes that stopped at the boundary of the tool they touched — the gap fix 16 exists to close. Fix 16 itself landed only U1; U2–U10 are explicitly parked (recon-limits §3, last bullet) — a scope discrepancy between what fix 16 was originally scoped to cover and what actually shipped under that name.

---

## 6. Known limitations + external review findings

### Registered open limitations (`.harness/sanctioned-exceptions.yaml`, surfaced in `docs/releases/phase2-slice1-release-notes.md` §7)

- **`LIM-knowledge-cross-tenant-reverse-leg`** — no workspace-B member seeded; the B-member→A-sources leg is API-proven only, not browser-proven. Accepted; review by 2026-11-30.
- **`LIM-e2e-builder-journey-flake-2026-08-28`** — one unexplained 322ms pre-assertion failure during a rev-2 gate run of the builder journey. rev-3 fixed the same read-before-state shape and serialized the suite, but the original diagnostic was lost. Accepted; review by 2026-11-30.
- **`LIM-e2e-collection-import-failure`** (from HD-004) — one bad import zeroes an entire Playwright collection. Mitigated (runner re-lists the whole suite, emits `unrelated_suite_import_failed`/`proof_import_failed`/`proof_not_collected` → always ERROR, never a silent PASS) but not eliminated. Review 2027-02-27.
- By design, not defects: deterministic embeddings give meaningless similarity scores (D4); Q&A bounds are contract literals (D5); the failure-injection flag is armed only in dev compose and refused elsewhere (D6); job status is stored, not derived (D7). D1 (unstyled page) and D2 (raw error text) were closed as TASK P2-038/P2-037.
- Deferred beyond Phase 2 (release notes §6): reranking/freshness/Bayesian authority (Phase 3); real embedding providers (open decision DEC-04, a Phase-3 entry blocker); train→admin escalation; Notion/ticket imports.
- Deferred within Phase 2 (§5, ADR 0041), explicitly punted to **TASK-0013**: warm parser pool; streaming into the child process; automatic deactivation of a flagged active version; OCR; per-type parse limits; upload/scan-status UI.

### External review — HD-001..HD-015 (`docs/harness-rca-2026-08-27.md`)

- **VALID**: HD-001 (kickoff `last_verified_commit` stale, zero readers — see discrepancy 16 above), HD-006 (missing `ruamel` import guard at `_yaml.py:26` — discrepancy 19).
- **INVALID (fixed)**: HD-003 (fix 06), HD-009 (fix 07), HD-013 (fix 10), HD-014 (fix 02).
- **INVALID**: HD-005 (Python infra checks don't need external config).
- **PARTIALLY VALID**:
  - HD-002 (Playwright ignores repo `.env`; fixed in `playwright.config.ts` per-project).
  - HD-004 → recorded as `LIM-e2e-collection-import-failure` above.
  - HD-007 (evidence lifetime — recorded owner decision; fix 01 exempts attestation-only commits).
  - HD-008 (restamp review base-end unbounded — "sharpest genuine miss," see discrepancy 20).
  - HD-010 (browser proof shared state — fix 11 namespacing landed; seed dependence remains a recorded owner decision).
  - HD-011 (recorded conditions don't cross-check run namespace — never scoped by any fix, see discrepancy 21).
  - HD-012 (invariant proofs are file-level by design, not currently surfaced as a limitation).
  - HD-015 (limitations aren't surfaced in ordinary tool runs — only `check.py` prints them).
- **Remediation backlog** (RCA lines 79–87, priority order): 1. HD-008 bound review base · 2. HD-001 ancestor/head_sha check · 3. HD-006 import guard · 4. HD-002 `__dirname`-relative `.env` · 5. HD-015 print limitations in gate/review/risk/retrieve · 6. HD-011 cross-validate row_counts vs. run namespace · 7. HD-010b default for other-run sweep · 8. HD-012 record file-level proofs as a limitation · 9. HD-004, no action until review date.
- HD-001's fix was pulled out of fix 16 and filed as the first `kind: defect` task under the new analysis-before-change loop (`16-impact-assessment-and-plan.md:99`). Separately, `:26` records HD-001/006/008/011/015 as the five fixes that stopped at the boundary of the tool they touched — the gap fix 16 exists to close.

### Next work

- **TASK-0013** is next; no ledger YAML exists for it yet. Per release notes §6: "Upload → train → latest-vs-active preview → storage UI, headed, accessible." No migration listed.
- Fix 16 (analysis-before-change) landed only unit U1; U2–U10 are explicitly parked to run as a separate batch between product tasks — not yet done as of this recon.
- `check.py`: 0 blocking findings at `db1a249` (the `complete` promotion commit); the two doc commits after it deliberately re-stale the eleven gates, and **TASK-0013's endgame is expected to re-gate once**.

---

## 7. Stack decision record

Three alternatives were compared for the control-plane dashboard renderer (recon-stack §7).

### (a) Derived-state engine — `tools/controlplane/` importing the harness readers directly

Chosen unconditionally regardless of the renderer question: a pure module (`state.py`/`snapshot.py`) that **imports** `tools.harness._store` (TASK/EXP/INV loading), `tools.harness.check.run_all(...)` (findings — it returns a list; `main()` is only the printer), and `tools.harness._gate_provenance` (freshness), plus `subprocess`/git for commit facts — rather than shelling out to the harness's CLIs. This reuses the harness's own "is this a genuine pass" semantics instead of re-implementing them a second time, which is exactly the drift `_gate_provenance.py` itself was created to eliminate. Two binding cautions: call `run_all(..., write=False)` always — `--write` mutates ledger records, and a dashboard that refreshes must never do that; and CI's mypy scope is `src tools/harness tests` — a new `tools/controlplane` package is **not** type-checked unless that scope is explicitly extended, which is called out as work to land in the same change.

### (b) FastAPI sub-app with server-rendered HTML — **the winner**

Zero new dependencies, since `fastapi`/`uvicorn` are already declared runtime deps for the product. Served from its own module (`tools/controlplane/server.py`) on its own port, deliberately **not** mounted into `api/main.py`'s `create_app()` — that's the product surface governed by route-level invariants (e.g. `INV-QA-0001`'s "every page route needs browser coverage"), and mounting the dashboard there would inherit that obligation. `HTMLResponse` is built from stdlib f-strings/`string.Template` with one inline `<style>`; a monospace/dark/box-drawing terminal theme needs no framework to hand-write.

- **Trap caught in recon:** `jinja2` **is not a declared project dependency.** The 3.1.6 that imports locally in the recon environment comes from `/opt/anaconda3/lib/python3.14/site-packages` — it will not exist in CI or a clean venv. `design.md` §1 already commits to avoiding templating entirely (`string.Template` + `html.escape`, explicitly "NO jinja2") rather than adding an optional-dependency group for it.
- **Trap caught in recon:** CI's mypy invocation is scoped to `src tools/harness tests` (from `python-ci.yml`) — a bare `tools/controlplane` addition is silently unchecked by CI unless that scope line is edited in the same change (echoed in `design.md` §1: "CI mypy scope must be extended to include it").

### (c) A Next.js route inside `frontend/` reading a JSON API — rejected

Two concrete, non-taste costs: (1) `tests/invariants/test_page_routes_have_browser_coverage.py` obligates every product-frontend page route to real Playwright coverage — a dev-only dashboard route would inherit that invariant and need either genuine e2e specs or a carved-out exemption; (2) the frontend sits behind `middleware.ts` + backend-issued session auth, so the dashboard would need authentication it has no actual reason to carry. It would also fight the frontend's existing hand-written "warm editorial paper" theme (serif body font, `--paper-0` off-white, burnt-orange accent, BEM-ish classnames, no Tailwind, no component library) — the opposite of the requested terminal aesthetic, which would have to be overridden wholesale. Recon notes this *is* the strongest option if the dashboard is ever meant to ship to end users; it is the wrong one for an internal harness observer.

### (d) A pure-Python TUI (`rich`/`textual`) — rejected

Both `rich` and `textual` `ImportError` in this environment — either would be a new dependency in a repo whose dependency list is kept deliberately small and annotated (recon-stack §1). "Terminal theme" is satisfiable as a visual choice inside a browser page; a real TUI would additionally give up hyperlinks, copy-paste of shas, and screenshot-ability for evidence — all of which the harness's existing workflow (evidence artifacts, `sha256` comparisons meant to be eyeballed) already leans on.

**Net:** (b) wins on the stated criteria — zero new dependencies, no inherited product invariants, no auth surface, correct aesthetic — provided the jinja2 and mypy-scope traps are both handled explicitly rather than discovered later, which `design.md` §1 already does.

---

## Cross-reference to design.md

Every entity named above corresponds 1:1 to a `design.md` §2 model field: `Project`/`Task`/`Agent`/`Run`/`Event`/`GateObservation`/`Verification`/`EvidenceItem`/`Limitation` all trace to a row in §1 or §2 of this map. The `claim`/`observed`/`verified` three-way split in `design.md` §0 is this map's own vocabulary for §1's "Present"/"Partial"/"MISSING" column, applied consistently. The state-machine derivation rules in `design.md` §3 consume exactly the five verification mechanisms in §3 above (freshness walk, diff-hash recompute, proof re-execution, memory staleness, commit-anchor checking) as their raw inputs, and the failure-classification table in `design.md` §4 consumes the `reason_code` vocabulary documented in §2.1 of the harness recon (not reproduced again here to avoid duplication).
