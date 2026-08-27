# Assessment of the 15-point harness review (2026-08-26)

Plain-English verdict on an external 15-point review of the harness, checked
against the code at HEAD (`dev`, 100 local commits ahead). Nothing here has
been changed — this document is the analysis the owner asked for before any
fix is approved.

Headline: **11 of 15 points are valid.** 5 restate defects we already found and
documented (D2, D3, D4, D6, D7). 4 are partly built already and the review
missed it. 2 are real but heavyweight design decisions that need the owner's
call. 1 must land *before* TASK-0004 or Phase 2 ships blind.

Evidence pointers are `file:line` at HEAD. "D-n" refers to
`docs/harness-defects-2026-08-26.md`.

## Verdict table

| # | Review point | Verdict | Evidence | What is actually missing |
|---|---|---|---|---|
| 1 | Repair command interface | **Valid — known (D3)** | `tools/harness/retrieve.py:465-477`: `task_id` is a positional on *both* the parent parser and the `reconcile` subparser, so `retrieve.py TASK-0001` mis-parses. Writes at `:416` use plain `open("w")` — a crash mid-dump truncates the task record. | CLI tests through real argv (help examples, missing/invalid ids, dry-run); atomic write (tmp + rename). |
| 2 | Impact-aware freshness | **Valid diagnosis — known (D6). Proposed fix is a design decision.** | `_gate_provenance.py:147`: any commit touching a file outside `LEDGER_TASK_RECORD_RE` (only `.harness/tasks/TASK-NNNN.yaml`) stales every gate in the repo. The dream-doc commit proved it. | A full dependency-impact classifier is a *new trust surface* in a deliberately mechanical harness. Narrow first step: allowlist of attestation-only paths (`docs/dreams/`, `docs/harness-*.md`, `.harness/learned/`). Anything unclassified stays "stale" (fail-closed). |
| 3 | Bound the review surface | **Valid — same root as #2.** | `review.py:178` refuses any range not ending at current HEAD, so the reviewed range grows with every unrelated commit. | Record `first_impl_commit` / `last_impl_commit` per task; review range = that span; later metadata-only commits do not move it. Depends on the #2 allowlist to define "metadata-only". |
| 4 | Self-contained infra config | **Half fixed.** | Gate side fixed this session (`gate.py` `_env_file_value` reads `.env`; D5). Pytest side still exports nothing: `tests/api/conftest.py:50-62` skips SKIPPED-BLOCKING unless `DATABASE_URL` is set — a clean checkout gets a loud skip, not a pass, but still needs a manual export. Secrets already redacted (`gate.py` `_redact`). | One resolver (CLI → env → `.env` → compose → default) shared by `api/config.py`, `gate.py`, `e2e/fixtures.ts`. Today there are three. |
| 5 | Browser runs own their state | **Partly valid; one part collides with an owner decision.** | Fixtures already own created rows (`e2e/fixtures.ts`), gate records row counts before/after (`gate.py:491`). But `e2e/tests/helpers.ts:11,16` hard-code seed ids `…0002`/`…0004`, and `adversarial-publish.spec.ts:127-164` relies on a seeded archived agent. | The seeds are a *deliberate protected baseline* (owner's "never delete production rows"), not drift — keep them. Real gap: the dependence is silent. Fix = specs declare `requiresSeed: [...]` and the fixture verifies the seed exists in the expected state, plus a per-run name namespace. |
| 6 | Proof-runner isolation | **Valid — known (D4), still open.** | `risk.py:699-730`: `playwright test --list <file>` — one bad import anywhere in `e2e/` reports `0 tests in 0 files` for every proof. Also `:385` strips `::nodeid`, so the browser runner runs the whole file even when a narrower target was declared. | Distinct outcomes: `proof_not_collected`, `proof_import_failed`, `unrelated_suite_import_failed`, `runner_error`, `proof_failed`, `proof_passed`, `proof_skipped`. Playwright `--grep` on title for targeting. |
| 7 | Preserve authored records | **Valid — known (D7).** | Five tools round-trip through `yaml.safe_dump` (`check.py:357`, `gate.py:444`, `retrieve.py:416`, `review.py:94`, `risk.py:957`); comments and key order are lost. `--dry-run` exists only in `gate.py` and `risk.py`. | Either ruamel round-trip loading, or split machine state (`gates:`, `verified_sha`) into a sibling file the tools own and leave the human-authored file untouched. Atomic writes everywhere. |
| 8 | Reject duplicate keys recursively | **Valid — new, cheap.** | `check.py:220` `duplicate_top_level_keys` is top-level only; `:272` scans only `tasks/*.yaml`. A duplicated `gates.browser_qa:` would silently collapse. | Recursive raw-text scan via a duplicate-detecting YAML constructor, applied to every ledger directory, with file/key/line in the message. |
| 9 | Proof-to-claim granularity | **Partly built — review missed it.** | `RISK-SCHEMA.yaml:124` already accepts `path::nodeid`; the pytest runner passes it through (`risk.py:658`). Gap: browser/vitest runners drop it (#6), and nothing *requires* narrowing when a file holds many tests. | Enforce: whole-file proof allowed only when the file collects exactly one test; otherwise require nodeid / title. |
| 10 | Strengthen vs weaken | **Valid diagnosis — known (D2). Current rule is stricter than the review assumes.** | `RISK-SCHEMA.yaml:135-143`: only `direction: strengthened` is accepted; weakening is *refused outright*, not "declare + justify". `count_assertions` is the sole classifier. | Six-way classification is right in spirit; an AST-level diff of assertions per test is the honest mechanism. Keep "weakening needs owner approval" — do not make it merely declarable. |
| 11 | Verify behaviour not vocabulary | **Valid, partly already done.** | AST guard exists (`tests/harness/test_gate_does_not_read_the_ledger.py`); but several harness tests still grep source (`'"../.env"' in config`, fixture-disposal string checks). | Convert grep-style tests to behaviour: invoke CLIs with dirty/clean git fixtures, run an amendment through `risk.py verify`, remove `conditions` and assert downgrade. |
| 12 | Discovery beyond routes | **Valid and timing-bound — must precede TASK-0004.** | `tests/invariants/_discovery.py:26` (routes), `_frontend_discovery.py:81,90` (pages/layouts), `test_read_then_write_atomicity.py:261` (repository classes). Nothing discovers jobs, state machines, adapters, audit events. TASK-0004 introduces `IngestionJob`, `ingestion_runner.py`, provider adapters, activation state machine (`TASK-0004.yaml:45-53`). | Add discovery categories with a project-level declaration (`.harness/repo-model`) of which categories exist; each category asserts non-empty when declared. |
| 13 | Valid commit anchors | **Valid — new, cheap.** | `TASK-0002.yaml:177` `commits: []` while `status: verified`; `check.py` has no emptiness/existence/reachability check on `commits`. | Check: non-empty when verified, every sha resolves, reachable from branch, declared range contains the task's actual diff. Legacy tasks get an explicit `commits_disposition: migrated` rather than silence. |
| 14 | Separate failure categories | **Partly built.** | Gate statuses already include `pass/fail/pending/skipped` and conditions-downgrade with a free-text reason (`gate.py:384,409,495`); pytest side has SKIPPED-BLOCKING. Reasons are prose, not codes. | Add `reason_code` enum next to status; runner errors become `error`, not `fail`. |
| 15 | Explicit limitations | **Partly built.** | `.harness/sanctioned-exceptions.yaml` is a disposition ledger with owner + dead-entry detection, and downgraded findings still print as non-blocking (`check.py:165-193`). Missing: review dates, "required before phase N", and the six open limits live only in `docs/harness-defects-2026-08-26.md`, invisible to `check.py`. | Move open limits into the exceptions file with `disposition` + `review_by`/`before_phase`; `check.py` prints them every run and blocks when a bound is passed. |

## What the review got wrong or overstated

- **#5** treats seed rows as contamination. They are the owner's protected baseline. Fix the *silent* dependence, keep the seeds.
- **#9, #14, #15** describe mechanisms that already exist in part. The gaps are enforcement and surfacing, not absence.
- **#10** says weakening should be "declarable with justification". Today it is refused. Loosening to "declarable" would be a regression unless approval is a gate, not a field.
- **#2's** full impact model is more machinery than the repo needs right now and would itself need trusting. Allowlist first.

## Fix order (awaiting approval — nothing started)

Each item: RED commit, then GREEN commit, reviewer ≠ implementer, gates re-run once at the end (not per commit — every commit outside the ledger stales gates until #2 lands, so #2 goes first to stop the churn).

1. **#2 allowlist + #3 first/last impl commit** — stops the staling churn that makes every other fix cost a full re-gate.
2. **#12 discovery categories** — hard prerequisite for TASK-0004.
3. **#8 recursive dup keys, #13 commit anchors** — cheap, mechanical.
4. **#6 + #9 + #14 together** — one runner-outcome enum, per-runner targeting, reason codes.
5. **#1 + #7** — CLI contract tests, atomic writes, comment-preserving records.
6. **#4** — single config resolver across Python / gate / e2e.
7. **#15** — limits ledger with dates/phase bounds; retire `harness-defects` doc as source of truth.
8. **#11, #10, #5** — behaviour-style tests, assertion-AST classifier, declared seed dependence.

How it improves the harness: today a `verified` status means "all gates passed at some HEAD and nobody has committed since". After 1–3 it means "the behaviour this task changed was proven, at the commits that changed it, and Phase-2 components cannot exist undiscovered". After 4–7 a failure tells you *why* (runner vs infra vs product) and the tools stop rewriting what humans wrote.
