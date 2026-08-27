# Root-cause analysis — second external harness review (HD-001…HD-015)

Date: 2026-08-27. Repo HEAD 0dcc713 (`dev`). Method: an Opus subagent verified
each item by executing real checks (grep, probes, clean-env pytest); every
load-bearing claim was then re-run independently by the session before this
document was written. Nothing in the tracked ledger was modified.

## Verdict table

| ID | Claim | Verdict | One-line reason |
|----|-------|---------|-----------------|
| HD-001 | Kickoff `last_verified_commit` stale (6830694 vs 0dcc713) | **VALID** | Field has zero readers in `tools/` or `tests/`; `check_kickoff_consistency` inspects phases only. |
| HD-002 | Playwright ignores repo `.env` | **PARTIALLY VALID** | `loadEnv({path:"../.env"})` is `process.cwd()`-relative + `override:false`; from repo root it silently no-ops, exported shell vars win. Works on documented `cd e2e` path and the harness runner path. |
| HD-003 | Documented retrieve/reconcile forms don't parse | **INVALID (fixed, fix 06)** | Two standalone parsers dispatched on `argv[0]=="reconcile"`; documented form parses at HEAD. Reviewer's observation most likely HD-006 (raw `ModuleNotFoundError`) misread as parse failure. |
| HD-004 | One bad import zeroes Playwright collection | **PARTIALLY VALID** | Upstream behaviour real, recorded as `LIM-e2e-collection-import-failure` (review 2027-02-27). Consequence mitigated: runner re-lists whole suite and emits `unrelated_suite_import_failed` / `proof_import_failed` / `proof_not_collected` → ERROR, never PASS (verified by code-read, not execution). |
| HD-005 | Python infra checks need external config | **INVALID** | `env -i PATH HOME python3 -m pytest tests` → 822 passed, 0 skipped. Python side has the richer 4-level resolver; `.env` is gitignored so a clean checkout falls to compose defaults on both sides. |
| HD-006 | Missing ruamel → raw ModuleNotFoundError | **VALID** | `_yaml.py:26` unguarded top-level import; ruamel in `[dev]` extra only, no core dep, no preflight message. |
| HD-007 | Evidence lifetime is one commit | **PARTIALLY VALID — recorded owner decision** | Fix 01 exempts attestation-only commits (allowlist, 6 patterns). Residue: binary attestation-vs-implementation, no path→proof impact analysis. Assessment row 2 chose this deliberately (fail-closed, "impact classifier is a new trust surface"). |
| HD-008 | Restamp review range unbounded | **PARTIALLY VALID — genuine miss** | Head end bounded (fix 01 §2). Base end unbounded: `_parse_range` accepts any resolvable sha; no `first_impl_commit`/`last_impl_commit` in SCHEMA or review.py although assessment row 3 prescribed them. |
| HD-009 | `risk verify` loses comments | **INVALID (fixed, fix 07)** | Mutate+dump on a scratch copy of TASK-0005.risk.yaml: sole diff is the added `verified_sha` line; all 63 comment lines survive. |
| HD-010 | Browser proof depends on shared/accumulated state | **PARTIALLY VALID** | Fix 11: per-run namespace, declared `requiresSeed`, namespace-scoped teardown. Residue: (a) seed dependence declared not removed — recorded owner decision (protected baseline); (b) other-run rows only swept when `E2E_SWEEP_STALE_HOURS` set, so dev DB still accumulates by default. |
| HD-011 | Recorded conditions don't prove ownership | **PARTIALLY VALID (architectural)** | Row counts + fingerprint are descriptive by design. Missing: cross-check of recorded delta against this run's own `e2e-<RUN_ID>-*` namespace. Never scoped by any fix. |
| HD-012 | Proof scope is file-level | **PARTIALLY VALID** | Risk claims: 13/13 narrow (`::nodeid`/`::title`), `require_narrow=True` enforced. Invariants: all 9 file-level by design (`require_narrow=False`, universal proofs); INV-QA-0002 is a directory. Split not surfaced as a limitation. |
| HD-013 | Assertion count as strength signal | **INVALID (fixed, fix 10)** | `classify_amendment` is identity-based per test id; removed id → `weakened`; any weakened test poisons the amendment. Count never the verdict. |
| HD-014 | Discovery omits jobs/state/workflows/provenance/adapters | **INVALID (fixed, fix 02)** | 15 canonical categories incl. `background_jobs`, `status_enums`, `scheduled_work`, `queue_consumers`, `provenance_flows`, `provider_adapters`; absent ones declared `{present:false}` with reason. |
| HD-015 | Limitations not surfaced in ordinary runs | **PARTIALLY VALID** | check.py prints 5 `limitation.open` every run. gate/review/risk/retrieve mention limitations 0 times — including the two limitations that name those very tools. |

Score: 5 INVALID (fixed by 01–13), 2 VALID, 8 PARTIALLY VALID — of which 2 are
recorded owner decisions (HD-007, HD-010a), not defects.

## Why the reviewer saw what they saw (for the INVALID items)

- **HD-002**: their controlled `.env` with `POSTGRES_PORT=1` was almost
  certainly consumed on a path where dotenv never found it — invoked from the
  repo root, or with `POSTGRES_PORT`/`DATABASE_URL` already exported in the
  shell. Both reproduce "run succeeded against the wrong port". Fix is one
  line: resolve the path against the config file (`__dirname`), not cwd.
- **HD-003**: the reviewer's environment lacked `ruamel.yaml` (HD-006). Every
  harness command then dies with the same raw traceback, which reads exactly
  like "the documented command doesn't work". Fixing HD-006 removes HD-003's
  observation.

## Why the hardening program missed the valid ones (plain English)

Every fix in 01–13 solved the problem named in its own title and stopped at
the edge of the one tool it touched. Nobody asked, per fix, "where else in the
harness does this same class of problem live?" — which is precisely the
"root cause, not instances" rule the repo's own CLAUDE.md states.

- Fix 01 made **gate** `head_sha` freshness attestation-aware. The kickoff
  file's own `last_verified_commit` (HD-001) is the same kind of field and was
  never touched — it was not on the 15-row assessment at all, even though
  `docs/harness-fix-plan.md` item 4 had asked for an ancestor check.
- Fix 01 §2 bounded the review range's **head**. The assessment (row 3)
  prescribed bounding the **base** too, via `first_impl_commit` /
  `last_impl_commit`. Only the head half was built and nothing tracked the
  dropped half (HD-008). Sharpest genuine miss.
- Fix 03 introduced the ruamel dependency correctly in `[dev]` but added no
  import guard (HD-006). "Dependency preflight" was nobody's fix.
- Fix 09 wired limitations into **check.py** because the assessment named
  check.py by name. The four tools an agent actually runs during a task were
  never in scope (HD-015).
- Fix 11 gave **e2e** run ownership. gate.py's older conditions block was
  never revisited to cross-check against that namespace (HD-011).

The review-before-accept discipline caught rule-literal subagent gaps
*inside* each fix's scope 7 times. It had no step for scanning *outside* the
scope. That is the process root cause.

## Two items the owner should not re-file

HD-007 (impact-aware freshness) and HD-010a (seed dependence) are the owner's
own recorded design decisions in `docs/harness-review-assessment-2026-08-26.md`
rows 2 and 24/38. Re-raising them is a request to reverse a decision, not a
defect report.

## Remaining actionable defects, in priority order

1. HD-008 — bound review base (`first_impl_commit`/`last_impl_commit` per task).
2. HD-001 — check.py: `last_verified_commit` must be an ancestor of HEAD and match a `verified` task's gate `head_sha`, else FAIL.
3. HD-006 — guard `_yaml.py` import; name the `[dev]` extra in the error.
4. HD-002 — `__dirname`-relative `.env` in `playwright.config.ts`.
5. HD-015 — gate/review/risk/retrieve print the limitations that name them.
6. HD-011 — gate.py cross-validates `row_counts` delta against run namespace.
7. HD-010b — decide default for other-run sweep (or record as limitation).
8. HD-012 — record invariant file-level proofs as a limitation.
9. HD-004 — already a limitation; no action until review date.
