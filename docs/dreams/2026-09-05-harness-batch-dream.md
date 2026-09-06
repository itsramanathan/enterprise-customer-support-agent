# Dream — 2026-09-05, the harness batch (Sessions A + B) and the day CI first ran

Session: Fable orchestrating the close-plan §5 batch — owner approved 2026-09-04 ~20:45
PDT ("Session A and B, Fable for all seats, headless where possible, ultracode"), complete
2026-09-05 ~13:25 PDT (~17 h wall, ~12 h working; 51 agents, ~14M subagent tokens, 9
workflows) — on branch `phase-2`, code `64ef3d8` → `37588e4`, ledger-only commits to
`ec04b1c`, re-gated green at `79176ac` (check exit 0, 0 blocking / 34 warnings). 179
commits, 108 files, +14,081 / −493. Companion records: checkpoint 006, release notes rev
10 §17, `docs/phase2-close-plan.md` §5 status stamp, `.harness/evidence/regate-2026-09-05/`
(gitignored), the batch's `stage*-results.json` reports in session memory.

## Outcome

- The harness now enforces what it used to ask for. Fix 16 U2–U10 is built: analysis
  completeness and placeholders; first-implementation-commit attestation entailment
  (`analysis.unattested_before_impl`, judged at first^, `analysis_disposition: predates`
  grandfathering all 15 live tasks (TASK-0003 tombstone excepted) — decision D3); sites-touched, tier-understated,
  predicted_files drift, reconcile against sites; the `AnalysisShape` walker; defect
  reproduction nodeid + EXP auto-draft; `proof_ids.mismatch` across risk ↔ sidecar ↔
  contracts §N.M; `commits.chain_unverified` (reported, not enforced — no single rule
  reproduces the 15 historical lists); `review.py --attest-analysis`; the `_cosmetic.py`
  behaviour-preserving classifier; `gate.py` localized developer_loop; INV-API-0002 fake ↔
  Protocol agreement; §16.10 `crawl_config` bounds.
- CI is evidence for the first time. PR #1 `phase-2 → dev` at `ec04b1c`: harness-check ×3
  (0 blocking via `--delegate-proof-kinds infra,browser`), python-ci 2,760 passed on the
  compose stack (6m14s), frontend-ci, harness-gate browser-qa 69/69 (4m15s). Before this
  batch CI had never run past harness-check — a stale pin at `harness-check.yml:55` since
  the fix program deleted the pytest test.
- Suites grew with the mechanisms: backend 2,062 → 2,762 passed (+1 skipped, the macOS
  rlimit one); frontend vitest 253 → 257; mypy 348 → 378 source files clean. Every unit:
  RED then GREEN in separate commits, independent Fable review, reviewer ≠ implementer.

## What the harness taught this time

- **"One more token" is a class signal, not a bug count.** P-U9's regex/division decision
  took SIX review rounds, each finding one more misclassified token (bare CR/U+2028,
  `i++ /`, `x! /`, `cfg.default /`, `x as Foo<Bar> /`, `this.#return /` — the last one
  a reserved-word private name the round-5 allowlist read as the keyword, so a code change
  was classified cosmetic). Round 6 closed it structurally by deleting the grammar
  classification: every non-comment `/` is heuristic, and a differential re-lex refuses
  the file if the opposite reading changes what is ignorable. Two fail-closed costs were
  accepted in exchange for having no fifth counter-example to find.
- **CI that has never failed is not evidence.** Probe #2 showed python-ci's `pytest | tee`
  step was FAIL-OPEN: no `shell:` key ⇒ `bash -e` without pipefail, and the job had
  passed with 1 failed test. Probe #1 had already found 31 failures in 7 classes that the
  local gates never saw (a service-Postgres job migrated but never seeded → 19 FK
  failures; five macOS-only `/private/tmp` literals; a parser-sandbox test pinning an
  arm64 rlimit as universal; Python ≤3.12 `encodings.idna` matching `xn--`
  case-sensitively — a class fix in `url/canonical.py`; an absolute perf budget). Fix:
  `defaults.run.shell: bash` in all four workflows with structural pins, and python-ci
  runs against the same compose stack `gate.py` does (decision D2: delegate infra/browser
  proofs to the jobs that prove them).
- **A "flake" can be a defect the local environment hides.** The storage bar's
  4 KB / 1 GiB fill computed to 0.0046 px → zero-size → "hidden"; the local DB's leftover
  bytes had masked it, and it was misrecorded as a flake in the 0016 carry-forwards.
  A 4 px floor (`storage-bar__fill--nonzero`) plus an assertion that follows the API's
  `used_bytes`, and a retrieval-preview hydration race found alongside it.
- **Attestation boundaries, again.** `kickoff.yaml` written after a re-gate staled
  everything (cc6b44b); the re-gated sha now lives in `checkpoints.md`. The S9 cosmetic
  wiring needed an owner-ratified exemption for attestation ride-along paths, because
  `classify()` fails closed on `.harness/**` and every task commit carries its own stamp.
  R-H: string/template-literal edits in TS are NOT cosmetic; comments, whitespace and JSX
  text are.
- **The host is part of the process.** The Mac slept overnight and killed agents 3–4×
  (~3 h lost) — `caffeinate` thereafter; background gate chunks died for low memory, so
  gates ran one task per foreground call, ~6 min each; a fix agent died on login expiry
  and resumed from the workflow journal. Agent shells here have TMPDIR = repo root, which
  leaked `tmpXXXX/` git repos and `esa-e2e-screenshots/` into the checkout — R-K guards the
  test side. The compose DB held 755 leaked `e2e ` sources, pruned by hand twice
  (transactional DROP/ADD of the blob↔version FK cycle) before `maintenance.prune_e2e` +
  Playwright globalTeardown made it self-cleaning.
- **The flake tax is still priced, and still paid.** TASK-0004 attempt 1 (browser_qa) and
  TASK-0015 attempt 1 (CAS-activation infra test + url-journey 390) — both recorded
  LIM-live-stack-test-races shapes; each passed on the next attempt. The LIM review is
  due 2026-09-30.

## Deferred / scheduled

Carried, not blocking Phase 3: `_proof_runner._run_pytest` labels a dead nodeid as
`proof_import_failed`; P-U10 A1/A2/A6; harness-gate `npm install` → `npm ci`;
`commits.chain_unverified` backlog (8 tasks); LIM review dates 2026-09-30 (url-kernel
advisories, live-stack races); `docs/harness-review/adversarial-review.md:154` wrongly
claims pipefail existed; python-ci runtime ~6 min. Next is owner-only: `git checkout dev
&& git merge --ff-only phase-2 && git push origin dev` (a squash/merge/rebase would mint a
new sha and stale every gate), then Session C — Phase 3 entry (TASK-0017+, playground +
conversation runtime, HARNESSED_LOOP design; R1/R2 hardening precursor; DEC-04 resolved).
