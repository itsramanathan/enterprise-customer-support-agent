# Phase 2 remaining-work launch prompt — TASK-0011 (file storage foundation)

Trigger in a new session with: `git checkout phase-2, then read docs/phase2-task-0011-launch-prompt.md and execute it exactly.`

---

Continue the Phase 2 remaining work per `docs/phase2-remaining-plan.md` (revision 2): task 2 of 7,
**TASK-0011 file storage foundation** (§3). TASK-0010 (durable jobs) is `complete` on branch
**`phase-2`** at `85816dc` (or later, if the owner pushed/committed transcripts); `check` exits 0
there. Never commit Phase 2 work to `dev` (baseline `ab5d8a0`). Tree clean; **not pushed** unless
the owner did it — check `git status -sb`.

## Roles — non-negotiable
- **Fable (you)**: plan, design, root-cause analysis, contract amendments, ADRs, ledger records,
  invariant records, review. You never write product code or tests yourself.
- **Sonnet subagents**: ALL implementation, one implementer at a time, RED commit then GREEN
  commit, pathspec-scoped, scope fence + claim→test mapping in every dispatch. Commit messages
  must not claim a different task/fix number.
- **Fable reviews every group by re-running**: check out each RED at its parent and prove it red
  (migration REDs via `alembic downgrade <prev>` with `DATABASE_URL` from `.env`, then upgrade);
  re-run pytest, `-m infra`, mypy, vitest, headless AND headed Playwright; inspect the diff;
  **grep test names against every risk claim the group was mapped to** — a report saying "covered"
  is not a node id (TASK-0010 group b2 said covered; two claims had no test).

## First
```
export PYTHONPATH=/Users/Ramanathan_1/Projects/OrgOS/platform/core
python3 -m orgos.cli.main session-start
export TMPDIR=<this session's scratchpad>
```
`TMPDIR` before ANY pytest. Never `rm -rf tmp*/` in the repo (`tmp/` is tracked). Untracked
`docs/transcripts/*` files block `review.py` (dirty tree): if present and the owner has not decided,
add them to `.git/info/exclude` — never commit or read them.

## Orient (in order)
1. `IMPLEMENTATION_LOOP.md`
2. `docs/phase2-remaining-plan.md` — §1 sequence/ownership table, **§3 spec for TASK-0011**, §10, §12
3. `docs/specs/phase2-contracts.md` — frozen; **§11 is TASK-0010's amendment (the plan's "§8")**.
   TASK-0011's amendment is the next free number, **§12** (the plan's "§9"), with the plan mapping
   in its heading. Migration is `0009_knowledge_files_and_blobs` (plan table) — 0008 is applied and
   now immutable (MANIFEST in `tests/harness/test_migration_immutability.py`).
4. `ADR/0038-durable-job-execution-and-worker-posture.md` — the worker/queue/system-actor model
   every later job kind builds on (blob reconciler = a job kind; parse = TASK-0012)
5. `docs/releases/phase2-slice1-release-notes.md` §9, `docs/dreams/` (latest), `.harness/learned/experiences/EXP-0012.yaml`
6. `.harness/tasks/TASK-0010.yaml` (group notes = the review record), `TASK-0010.risk.yaml`, `TASK-0010.analysis.yaml` — the shapes to mirror
7. `.harness/learned/invariants/INV-KNOW-0002..0004.yaml`; `tests/invariants/_discovery.py` (discovery rules — name new modules so the rule sees them, e.g. `*_worker.py`, `*_scheduler.py`; `persistent_entities` parses `op.execute("CREATE TABLE …")`)

Run `python3 -m tools.harness.check` before believing any status. **Expected: 0 blocking** at
`85816dc`. Every non-attestation commit re-stales all nine gates; TASK-0011's endgame re-gates once.

## Plan & design (Fable, before any implementation commit)
1. `TASK-0011.yaml` (proposed → retrieved via `retrieve.py` output, hand-filled), `TASK-0011.risk.yaml`
   (`production_impacting: true`; lint clean; proofs null so `verify` honestly FAILS; every actor role,
   illegal-transition head, required trust input and contended pair echoed verbatim in one claim),
   `TASK-0011.analysis.yaml` (`analysis.py new --tier full --kind feature` → fill → `lint` → `sync`).
   Normalise every ledger YAML through `tools.harness._yaml.dump_roundtrip(load_roundtrip(p))`
   (byte-identical round-trip test). Ledger commit.
2. Amendment **§12** (file domain: `source_type` enum +`file`, version file columns, `knowledge_blobs`
   ledger + lifecycle, `workspace_storage` + row-locked quota, streaming `BlobStore` port, upload
   protocol reserve→temp key→written→finalize, reconciler as a worker-run job kind on its own
   queue, routes incl. the two storage scopes, filename policy, refused-upload audit shape) +
   **ADR 0039** (blob ledger and storage posture; plan §6's SSRF ADR shifts to 0040). Commit.
3. Stamp `implementation_started_at` (≥ authored_at, ≤ now — never a future time); status
   `in-progress`; `agent` = the Sonnet implementer string. Ledger commit.
4. Advisor call before dispatching.

## Implement (Sonnet, sequential dispatches; each with scope fence + claim→test mapping)
- (a) migration `0009` + repository: blob ledger rows, quota reserve/finalize/release under
  `FOR UPDATE`, version file columns, storage summaries (RED first; downgrade recipe for review)
- (b) `BlobStore` port + local-disk adapter (streaming only, 0700, opaque keys, `O_NOFOLLOW` +
  realpath, atomic rename) + reconciler job kind (worker claims it on its queue; every stage idempotent)
- (c) upload/download/storage routes (multipart streaming, size refusal mid-stream, nosniff,
  RFC 5987 filename, roles, audit incl. `upload_refused` without filename/content)
- (d) invariants + discovery (raw bytes never read after extraction; every DB row derived from
  content sanitized; `persistent_entities` sees the new tables) — Fable writes INV records from
  the proofs (d) lands
- (e) frontend: unchanged for uploads until TASK-0013 — only `Source.file` shape in types + a
  vitest for the display helper if the plan's §3 `Source` JSON change lands here
- (f) e2e headed: API-driven upload journey proofs (browser UI is TASK-0013); quota refusal;
  cross-tenant download 404; run headless via the invariant's exact command too
After each: review by re-running; register commits/sites/proofs; defects RED-first.

## Endgame (in order)
All analysis/site edits BEFORE gate evidence; release notes rev 4 and EXP record BEFORE gates →
`retrieve reconcile TASK-0011 --range <parent-of-first-commit>..HEAD` → `risk verify` (safe_dump
strips comments: restore `verified_sha` into the commented file) → `check --write` → ledger
commit → verdicts ×10 (`reviewer-fable … ≠ agent`; range ends at HEAD; commit after each) →
gates ×10 in a loop committing **only inside `if [ $rc -eq 0 ]`** → `check` exit 0 →
`orgos learn-extract` + `session-end` → **ask before push**.

## Discipline (lessons that cost time in TASK-0010)
RED before GREEN, separate commits. Root cause or nothing. Zero tolerance; no skips. No literals
for limits — Settings/env only, required params, never defaulted (three groups added
`max_attempts=3`/`lease_seconds=60`/`queue="default"`). Sanitize before persist for every DB row;
the raw blob is the one recorded exception. Reject-never-clamp. Per-test `queue` names in infra
tests (a live worker claims anything on `default`). e2e is serial (`workers: 1`) — keep it.
The amendment classifier keys on a REMOVAL EVENT in a proof file's history; move tests only by
adding, or re-propose the claim on a clean file. Never `docker compose down -v` (one implementer
did; dev DB identity changed) — reapply schema via the `migrate` service's downgrade/upgrade.
Harness changes (fix 16 U2–U10) are a separate batch between tasks, never inside one.
