# Phase 2 remaining-work launch prompt — TASK-0012 (secure file processing)

Trigger in a new session with: `git checkout phase-2, then read docs/phase2-task-0012-launch-prompt.md and execute it exactly.`

---

Continue the Phase 2 remaining work per `docs/phase2-remaining-plan.md` (revision 2): task 3 of 7,
**TASK-0012 secure file processing** (§4). TASK-0011 (file storage foundation) is `complete` on
branch **`phase-2`** at `7cdaeb0` + the revision-5 docs commit (pushed). `check` exits 0 at
`7cdaeb0`; the docs commit after it re-stales all ten gates (expected — TASK-0012's endgame
re-gates once). Never commit Phase 2 work to `dev` (baseline `ab5d8a0`). Check `git status -sb`.

## Roles — non-negotiable
- **Fable (you)**: plan, design, root-cause analysis, contract amendments, ADRs, ledger records,
  invariant records, review. You never write product code or tests yourself.
- **Sonnet subagents**: ALL implementation, one implementer at a time, RED commit then GREEN
  commit, pathspec-scoped, scope fence + claim→test mapping in every dispatch. Commit messages
  must not claim a different task/fix number.
- **Fable reviews every group by re-running** — in a scratchpad `git worktree` at the RED's parent
  with `PYTHONPATH=<worktree>/src` (print `enterprise_support_agent.__file__` first; the editable
  install otherwise resolves HEAD and reports false greens), only when `git status --short` in the
  shared tree is empty (never verify against an implementer's dirty tree); migration REDs via
  `alembic downgrade 0009` with `DATABASE_URL=postgresql://support_agent:support_agent_dev_only@localhost:55432/support_agent`
  (`.env` sets POSTGRES_PORT=55432), then `upgrade head`; re-run the single combined `pytest -q`
  (never accept two `-m`-filtered counts), `-m infra` with worker+scheduler+reconciler live, mypy,
  vitest, headless AND headed Playwright; inspect the diff; **grep test names against every risk
  claim** the group was mapped to. Stand every implementer down before running gates.

## First
```
export PYTHONPATH=/Users/Ramanathan_1/Projects/OrgOS/platform/core
python3 -m orgos.cli.main session-start
export TMPDIR=<this session's scratchpad>
```
`TMPDIR` before ANY pytest. Never `rm -rf tmp*/` in the repo. Untracked `docs/transcripts/*`
block `review.py`: if present and the owner has not decided, add them to `.git/info/exclude`.

## Orient (in order)
1. `IMPLEMENTATION_LOOP.md`
2. `docs/phase2-remaining-plan.md` — §1 table, **§4 spec for TASK-0012**, §8.4 (poisoned-content
   boundary, narrowed per review), §10 R3/R10, §12
3. `docs/specs/phase2-contracts.md` — frozen; **§12 is TASK-0011's amendment** (plan's "§9"): the
   upload protocol's step (5) processing seam, `scan_status`/`scan_engine` (the only mutable
   version columns), the `open_read` allowlist rule, and the reconcile job model. TASK-0012's
   amendment is **§13** (plan's "§10"). Migration `0010_knowledge_scan_metadata`
   (`scan_signature_version`, `scanned_at`; `rescan` job kind CHECK). 0009 is applied and immutable.
4. `ADR/0039-blob-ledger-and-file-storage-posture.md` §2.5 (parse feeds finalize — never `UPDATE
   content`; train on a file source is 409 until this task) and `ADR/0038` (job kinds/queues).
   TASK-0012's ADR is **0040? No — the plan reserves 0040 for the SSRF kernel (TASK-0014); take
   0041 for the isolated-parser posture** and say so in its numbering note.
5. `docs/releases/phase2-slice1-release-notes.md` §4, `docs/dreams/2026-08-29-task-0011-file-storage-dream.md`,
   `.harness/learned/experiences/EXP-0013.yaml` (clock seams, live-service isolation, review method)
6. `.harness/tasks/TASK-0011.yaml` (group notes = the review record; endgame note), `TASK-0011.risk.yaml`
   (clean-file re-proposal pattern: 16 accepted-risk bookkeeping rows), `TASK-0011.analysis.yaml`
7. `.harness/learned/invariants/INV-KNOW-0005.yaml` (raw-bytes boundary — its `open_read`
   allowlist MUST gain the parse module in the same group that adds it, or the proof fails
   closed), `INV-KNOW-0003/0004`; `tests/invariants/_discovery.py` (`background_jobs` sees
   `*_runner.py`/`*_worker.py`; `provider_adapters` is structural — a `MalwareScanner` port
   with `none`/`clamd` adapters flips nothing but is discovered; `status_enums` must stay absent:
   string-constant namespaces, never `enum.Enum`)

Run `python3 -m tools.harness.check` before believing any status. Expected: only stale-gate
findings from the docs commit; 0 at `7cdaeb0`.

## Design questions to settle in the amendment (Fable, before dispatch)
- **Parse as a train stage** (plan §4): the pipeline gains `scan → parse → sanitize` before chunk
  for `source_type=file`; the version row's `content` is written ONCE — decide whether that means
  the version row is created at finalize with `content=''` (as today) and the parse stage writes a
  NEW version, or the trigger gets a one-shot `'' → text` allowance. The immutability trigger and
  INV-KNOW-0002's single CAS write site are the constraints; ADR 0039 §2.5 says "feed finalize".
- **Child-process parser**: `multiprocessing` `spawn`, `resource.setrlimit` (address space, CPU),
  wall-clock kill, output cap; the parent receives `str` or a typed `ParseError` — never an
  exception object, never bytes. The parser is the second (and last) `open_read` caller.
- **Limits** (env, fail-closed, required params never defaulted at call sites):
  `KNOWLEDGE_PARSE_MAX_DECOMPRESSED_BYTES`, `KNOWLEDGE_PARSE_MAX_PAGES`, `KNOWLEDGE_PARSE_MAX_CHARS`,
  `KNOWLEDGE_PARSE_TIMEOUT_S`, `KNOWLEDGE_PARSE_MEMORY_MB`, `KNOWLEDGE_MALWARE_SCANNER`,
  `KNOWLEDGE_MALWARE_UNAVAILABLE_POLICY` (refused outside dev/test unless explicit).
- **Policy**: MIME allow-list + magic agreement; encrypted PDF/DOCX refused; polyglots refused;
  bounded encoding detection; HTML/XML with entity expansion and external entities disabled.
- **`rescan` job kind** (enqueue-only admin route) + `scan_signature_version`/`scanned_at`.
- **Failure kinds** are the closed set in `adapters/knowledge/errors.py`; every parse/scan failure
  is translated (§2.1) — the invariant `test_job_errors_are_translated.py` will see the new sites.

## Plan & design
1. `TASK-0012.yaml` (proposed → `retrieve.py` → hand-filled), `TASK-0012.risk.yaml`
   (`production_impacting: true`; proofs null so `verify` FAILS honestly; kinds vocabulary is
   `unit|api|interleaving|deploy-check|seed-smoke|e2e|infra`; every actor role, illegal-transition
   head, required trust input and contended pair echoed verbatim in one claim),
   `TASK-0012.analysis.yaml` (`analysis.py new --tier full --kind feature` → fill → `lint` → `sync`).
   Normalise every ledger YAML through `tools.harness._yaml.dump_roundtrip(load_roundtrip(p))`.
   **Quote all-digit commit shas** in `commits:` (`risk verify` crashes on YAML ints). Ledger commit.
2. Amendment **§13** + **ADR 0041**. Commit.
3. Stamp `implementation_started_at` (≥ authored_at, ≤ now); status `in-progress`; `agent`. Commit.
4. Advisor before dispatching.

## Implement (Sonnet, sequential; scope fence + claim→test mapping each)
- (a) migration `0010` + repository (scan columns, `rescan` kind, parse-result write path per the
  amendment's decision) — RED first; downgrade recipe for review
- (b) `MalwareScanner` port + `none`/`clamd` adapters + compose `clamd` profile; Settings
- (c) parser child process + policy (magic/MIME/encrypted/polyglot/encoding/XML) + limits;
  `open_read` allowlist extended in the same group
- (d) pipeline stages `scan → parse → sanitize` for file sources; train on file sources un-409'd;
  `rescan` job kind on the worker; translated failures; the API never parses (static invariant)
- (e) invariants + discovery: poisoned-content boundary (§8.4), parser-isolation static proof,
  INV records written by Fable from (e)'s proofs
- (f) frontend: `scan_status` words only if the display helper needs them (UI is TASK-0013)
- (g) e2e: API-driven upload → train → chunks exist → preview shows extracted text; malicious/
  oversized/encrypted refusals; headless via INV-QA-0002's exact command and headed
After each: review by re-running; register commits/sites/proofs; defects RED-first.

## Endgame (in order)
All analysis/site edits BEFORE gate evidence; release notes rev 6 and EXP record BEFORE gates →
`retrieve reconcile TASK-0012 --range <parent-of-first-commit>..HEAD` → `risk verify` (safe_dump
strips comments: copy the file first, restore comments and copy `verified_sha` back; declare
`proof_amended: strengthened` for additive multi-commit proof files; re-propose on a clean file
for anything the classifier calls weakened) → `check --write` → ledger commit → verdicts ×10
(`reviewer-fable`; range ends at HEAD; commit after each) → gates ×10 detached with `nohup`,
committing **only inside `if [ $rc -eq 0 ]`** and staging exactly `.harness/tasks/$T.yaml`
(a missing pathspec stages nothing and the next gate refuses the dirty tree) → promote
`status: complete` by hand only after `check` exit 0 → `orgos learn-extract` + `session-end` →
**ask before push**.

## Discipline (lessons that cost time in TASK-0010/0011)
RED before GREEN, separate commits. Root cause or nothing. Zero tolerance; no skips. No literals
for limits. Sanitize before persist for every DB row; the raw blob is the one recorded exception.
Reject-never-clamp. Per-test `queue` names AND per-test workspace scope for any job a test
dispatches (live worker/scheduler/reconciler share the DB). Never backdate rows — inject `now`.
Tests pin clocks through `create_app(now=)`. e2e is serial (`workers: 1`). Never
`docker compose down -v`. The two flakes recorded in TASK-0011's ledger note (asyncpg
`rejected SSL upgrade`; one `test_infra_semantics` ERROR) get a sanctioned-limitation entry in the
harness batch between tasks — not inside this task. Harness changes (fix 16 U2–U10) are that
separate batch.
