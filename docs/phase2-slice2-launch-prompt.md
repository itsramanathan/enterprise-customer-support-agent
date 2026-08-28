# Phase 2 slice 2 launch prompt (TASK-0010, file sources)

Trigger in a new session with: `Read docs/phase2-slice2-launch-prompt.md and execute it exactly.`

---

Start Phase 2 slice 2 (TASK-0010, file sources) per `docs/phase2-remaining-plan.md`.
Branch `dev`, tree clean, everything pushed (HEAD at or after `32c81f9`).

## Roles — non-negotiable
- **Fable (you)**: plan, design, root-cause analysis, contract amendments, ADRs, ledger
  records, review. You never write product code yourself.
- **Sonnet subagents**: ALL implementation, one implementer at a time, RED commit then
  GREEN commit, pathspec-scoped. Commit messages must not claim a different fix/task
  number.
- **Fable reviews every group by re-running**: check out each RED commit at its parent
  and prove it was red; re-run pytest, mypy, `tests/harness`, headed Playwright; inspect
  the diff. A subagent report is never evidence.

## First
```
export PYTHONPATH=/Users/Ramanathan_1/Projects/OrgOS/platform/core
python3 -m orgos.cli.main session-start
export TMPDIR=<this session's scratchpad>
```
`TMPDIR` before ANY pytest — the sandbox otherwise leaks `tmpXXXX/` into the repo root.
Never `rm -rf tmp*/` there; `tmp/` is tracked.

## Orient (in order)
1. `IMPLEMENTATION_LOOP.md`
2. `docs/phase2-remaining-plan.md` — §2 is the spec for TASK-0010; §4 DoD; §6 notes
3. `docs/specs/phase2-contracts.md` — frozen; extend by dated amendment §8 only
4. `docs/dreams/2026-08-28-phase2-slice1-and-defect-batch-dream.md`
5. `.harness/learned/experiences/EXP-0010.yaml`, `EXP-0011.yaml`
6. `.harness/tasks/TASK-0004.analysis.yaml`, `TASK-0006.analysis.yaml` — the analysis
   shape to mirror
7. `docs/releases/phase2-slice1-release-notes.md`

Run `python3 -m tools.harness.check` before believing any status. **Expected:**
stale-gate findings on TASK-0001/2/4/5/6/7/8/9, caused by the docs commits after the
clean-environment re-gate. Do NOT re-gate first; TASK-0010's endgame re-gates every task
once.

## Plan & design (Fable, before any implementation commit)
1. `.harness/tasks/TASK-0010.yaml` (status `proposed`), `TASK-0010.risk.yaml` (lint
   clean; `verify` must honestly FAIL with `proof: null`; every actor role and
   illegal-transition head token must appear in one evidence claim),
   `TASK-0010.analysis.yaml` (kind `feature`, tier `full`; `analysis.py lint` clean;
   `analysis.py sync` fills `predicted_files`). Ledger commit.
2. `docs/specs/phase2-contracts.md` amendment §8 (file sources: domain, ports, routes,
   limits, validation order, the raw-blob exception stated as a recorded decision) +
   `ADR/0038` (document parsing and malware-scan posture). Commit.
3. Stamp `implementation_started_at` on every risk surface; status `in-progress`;
   `agent` = the Sonnet implementer. Ledger commit.
4. Advisor call before dispatching.

## Implement (Sonnet, sequential dispatches, each with a scope fence and a claim→test mapping)
- (a) ports + adapters: `BlobStore` (local disk), `DocumentParser` set, `MalwareScanner`
  (noop + clamd port)
- (b) migration `0008` + domain + repository methods (RED first, even for repository code)
- (c) upload/download/storage routes, quota, validation order, translated errors
- (d) poisoned-document corpus + invariants
- (e) frontend (upload, file rows, storage usage, filters) — every `className` must have
  a rule
- (f) e2e headed specs + screenshots with reasoning

After each: Fable review by re-running; register commits/sites/proofs in the ledger; fix
defects RED-first before accepting.

## Endgame (in this order)
All analysis/site edits land BEFORE gate evidence (`*.analysis.yaml` is not an
attestation path) → `retrieve reconcile TASK-0010 --range <parent-of-first-commit>..HEAD`
→ `check --write` + `risk verify` → ledger commit → verdicts for all nine tasks
(`reviewer-fable` ≠ `agent` string; range ends at HEAD; commit after each) → gates ×9 —
**promote status only on gate exit 0, never from a script unconditionally** → `check`
exit 0 → EXP record(s) → release notes revision 3 → `orgos session-end` with imperative
lessons → ask before push.

## Discipline
RED before GREEN, separate commits. Root cause or nothing. Zero tolerance for test
failures; no skips ever. No literals for limits — Settings/env only, fail-closed. No
model ids in source. Headed browser QA with screenshots and reasoning.
Reject-never-clamp. Sanitize before persist for every DB row (the blob exception is the
only recorded exception). If a suite fails once, capture `grep ^FAILED` in the same
command that reruns it. Register unprovable legs as sanctioned limitations; never
launder claims. Harness changes (fix 16 U2–U10) are a separate batch between product
tasks, never inside one.
