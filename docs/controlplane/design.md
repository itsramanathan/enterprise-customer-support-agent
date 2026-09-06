# Dark Factory Control Plane — design (v1, read-only observer)

Status: design authored 2026-08-29 by the orchestrating session, before any code.
Source directive: "MASTER DIRECTIVE — DARK FACTORY CONTROL PLANE + DASHBOARD"
(sections cited as §N). Reconnaissance inputs: `docs/controlplane/architecture-map.md`.

## 0. Principle (§3, §20, §22)

The control plane **observes**; it never writes to `.harness/`. Every displayed
state is one of three kinds and is labelled as such in the UI and in the JSON:

| kind | meaning | source |
|---|---|---|
| `claim` | what a record *says* | `status:` on the task YAML, `gates.*.status`, `proof_status` on INV records, `kickoff.yaml` |
| `observed` | what the control plane can check cheaply and deterministically **right now** | git (ancestry, diff-tree, `git diff` sha256), file presence, provenance-field completeness, timestamps |
| `verified` | what `tools.harness.check.run_all(write=False)` reported, at a stated HEAD and time | the harness's own verification engine (slow, cached, background) |

Anything not derivable from those is rendered `unavailable` with a reason, never
invented (§15, §25).

## 1. Package layout (§30 — zero new dependencies)

```
tools/controlplane/
  __init__.py
  __main__.py      # python3 -m tools.controlplane [--root PATH]... [--host 127.0.0.1] [--port 8765] [--once] [--json]
  model.py         # dataclasses: Factory, Project, Task, Agent, Run, Event, GateObservation, Verification, EvidenceItem, AttentionItem, Limitation, HealthMetrics, FailureClassification
  ledger.py        # read-only loaders over .harness/ (tasks, risk, analysis, invariants, experiences, limitations, sanctioned-exceptions, kickoff). Reuse tools.harness._store loaders where they exist; NEVER call any writer.
  gitview.py       # git queries: HEAD, branch, worktrees, log for a path, diff-tree, is-ancestor, diff sha256, commit metadata. Every function takes repo_root explicitly.
  events.py        # event READ-MODEL: derive the normalized Event list from git + ledger (see §5 below)
  derive.py        # state machine + claim/observed/verified merge + failure classification (see §3, §4)
  verifier.py      # background/cached wrapper around tools.harness.check.run_all(write=False) keyed by (HEAD, max ledger mtime)
  snapshot.py      # build_snapshot(factory_config) -> Factory  (fast path; attaches verifier result if available)
  server.py        # FastAPI app: JSON API + server-rendered HTML (stdlib string.Template + html.escape; NO jinja2)
  views/           # one .py per view returning HTML fragments; theme.css inline
tests/controlplane/
  conftest.py      # tmp git repo + minimal .harness ledger fixture builder
  test_*.py        # §32 categories, see §8 below
```

Constraints (binding on implementers):
- `tools.harness.check.run_all(write=True)` is forbidden (mutates the ledger). Grep-test it.
- `jinja2` is not a declared dependency; use `string.Template` / f-strings + `html.escape`.
- Default bind `127.0.0.1` (loopback-by-default is a repo invariant class, TASK-0007).
- Repo root is always a parameter; nothing hardcodes the checkout path (open limitation LIM-gate-repo-root-hardcoded is the same class — do not re-create it).
- Run tests with `python3 -m pytest`, never bare `pytest`. Run `python3 -m mypy tools/controlplane` locally; CI mypy scope must be extended to include it.
- CI does not trigger on `phase-2`; local verification is the only verification. Do not claim CI coverage.
- Nothing under `tools/harness/` is modified in v1.

## 2. Data model (§4, §24)

Multi-project from day one. `.harness/factory.yaml` (new, deliberate — §20 record):

```yaml
version: 1
projects:
  - id: enterprise-support-agent
    name: Enterprise Customer Support Agent
    root: .            # relative to factory.yaml
    default_branch: dev
    ledger: .harness
```
Source of truth: this file, hand-written. Readers: controlplane only. If absent, the
control plane treats the repo it is run in as the single project (derived id from
`basename(root)`) and shows limitation `factory.yaml absent — single-project mode`.

`Project`: id, name, description (from kickoff.yaml `project`, labelled claim), repository (git remote), current_head, branch, worktrees, status (derived aggregate, §3.3), active_tasks, active_agents, progress (§3.4), created_at (first commit), updated_at (HEAD commit date).

`Task`: task_id, project_id, title, objective (`user_outcome`), phase, status_claim (YAML), status_derived (state machine), assigned_agent (`agent:`), created_at/updated_at (YAML), started_at (author date of `commits[0]`, else unavailable), completed_at (commit date of the ledger commit that first set status complete/verified, from task-file git history), current_commit (`commits[-1]`), verified_commit (min over required gates of `head_sha` when all pass fresh; else null), last_activity (max of gate `ran_at`, `updated_at`, last ledger-file commit date), blocking_reason, risk (from `.risk.yaml`: surfaces count, production_impacting, blocking claims count, accepted-risk count), gates: list[GateObservation], reconciliation present?, analysis tier/kind/attestation.

`GateObservation` (per gate): name, required, status_claim, provenance_complete (bool + missing fields), fresh (FreshnessResult from `tools.harness._gate_provenance.recorded_head_is_fresh_detailed`), offending_commit, offending_path, diff_sha256_matches (agentic_loop only), reason_code, ran_at, reviewer, implementer, base_sha, head_sha, evidence_excerpt (first 400 chars), evidence_artifacts.

`Agent`: agent_id (string as it appears in the ledger), project_id, task_ids, role (`executor` if it is a task's `agent`/`implementer`; `reviewer` if it is a gate's `reviewer`; `verifier` for `gate.py`/`check.py` when they are the recorded actor), model: unavailable, status: `unavailable`, started_at/last_activity: from earliest/latest gate `ran_at` or commit authored by that id (git author name match, best effort), current_objective/current_tool/current_file: **unavailable** (no telemetry in v1 — §15), worktree/branch: from `git worktree list` only if the worktree path is recorded on the task, parent_agent: unavailable.

`Run`: one per task in v1 (`run_id = task_id`), from first event to last event; duration; the event list. Note limitation: real per-execution run ids (`E2E_RUN_ID`) exist only for browser gate failures and are gitignored.

`Event` (§5): event_id (sha256 of source tuple, stable), timestamp, project_id, task_id, agent_id, event_type, repository, commit_sha, branch, payload, source (`git|ledger-history|gate-block|invariant|checkpoint`), provenance_kind (`observed|claim`).

`Verification` (§11): current_head, verified_sha, status (FRESH/STALE/NONE/BROKEN), reason (human sentence built from FreshnessResult: "commit `5c3efe9` touches `docs/learning/...md`, which is not attestation-only"), affected_evidence (gates whose head_sha ≠ HEAD), unaffected_evidence (invariants whose proof.path is untouched since `last_verified_sha`, from `git diff --name-only`).

`EvidenceItem` (§12): claim text, kind (unit|api|e2e|infra|invariant|review|gate), status (claim/observed/verified), source, timestamp, commit, agent, run, test/proof path, artifact, environment. Sources: risk YAML `evidence[]` (claim → verified if `verified_sha` present and == an ancestor-fresh sha), gate blocks, INV records.

`Limitation` (§23): from `.harness/sanctioned-exceptions.yaml` limitations + open `LIM-*` + control-plane's own limitations list (static, in code, shown on every page footer, filtered by relevance tag but never fully hidden).

`AttentionItem` (§13): what happened / why the factory cannot resolve it / what was tried / decision required / if nothing is done.

## 3. State machine (§7) — derivation rules

States: PLANNED, READY, RUNNING, WAITING, BLOCKED, VERIFYING, AUDITING, VERIFIED, FAILED, STALE, NEEDS_HUMAN, SHIPPED, plus ABANDONED (terminal; the ledger has it).

Valid transitions (encoded as a table in `derive.py` and unit-tested):
PLANNED→READY, READY→RUNNING, RUNNING→{VERIFYING,BLOCKED,FAILED,WAITING}, WAITING→RUNNING, VERIFYING→{AUDITING,FAILED,BLOCKED}, AUDITING→{VERIFIED,FAILED}, VERIFIED→{STALE,SHIPPED}, STALE→VERIFYING, BLOCKED→RUNNING, FAILED→RUNNING, any→NEEDS_HUMAN, NEEDS_HUMAN→{RUNNING,VERIFYING}, any→ABANDONED.
The derived state is computed from conditions, not from the previous state; the transition table is used to flag `illegal_transition` in the event read-model when two consecutive ledger-history states are not connected (surfaced as an observation, §21 INV-011 spirit).

Derivation order (first match wins). Inputs: `claim` = YAML status; `G` = required gates; `fresh(g)`, `pass(g)` = claim pass AND provenance complete; `dev`/`agentic`/`browser` names.

1. claim `abandoned` → **ABANDONED**.
2. claim `proposed` → **PLANNED**. claim `retrieved` → **READY**.
3. Any required gate with `reason_code ∈ {infrastructure_unavailable, runner_unavailable, unrelated_suite_import_failed}` on its latest record → **BLOCKED**, failure_class per §4.
4. Any required gate `status: fail` → **FAILED**, failure_class per §4.
5. `agentic_loop` claims pass but `diff_sha256` does not match recomputation → **FAILED**, class PROVENANCE, confidence HIGH.
6. claim `in-progress` → **RUNNING** (if no commits and no gates: WAITING is *not* inferred — we cannot observe waiting; stays RUNNING with `last_activity`).
7. claim `gated`: all `pass(g)` but `agentic_loop` not yet pass → **AUDITING**; otherwise → **VERIFYING**.
8. claim `verified`/`complete`:
   - all `pass(g) ∧ fresh(g)`; if `complete` and commits reachable from `default_branch` → **SHIPPED**; else → **VERIFIED**.
   - some `pass(g)` but `¬fresh(g)` → **STALE**, reason from FreshnessResult (offending commit + path), affected = stale gates.
   - some gate not `pass(g)` (provenance incomplete / pending / skipped) → **NEEDS_HUMAN** (record contradicts entailment rule; a human set or left the status).
9. Overlay (applies after 1–8, promotes to NEEDS_HUMAN and records the reason) when the verifier's cached findings for this task include a **blocking** code outside `{gate.unprovenanced_pass, entailment.verified, entailment.complete}` whose cause is the same staleness already shown (those three are explained by STALE); e.g. `commits.*`, `record.*`, `schema.*`, `entailment.complete_reconciliation`, `proof.dead_path` (for invariants the task owns), `limitation.overdue`.

Project status (§9) = worst of its non-terminal tasks by severity NEEDS_HUMAN > BLOCKED > FAILED > STALE > RUNNING > VERIFYING > AUDITING > READY > PLANNED; if all terminal → VERIFIED/SHIPPED; empty ledger → `unknown`.

Progress (§9): **ledger-only**, labelled so: `verified_or_shipped / (tasks − abandoned)` as "N of M ledger tasks", plus the text "scope beyond the ledger unknown; next planned: TASK-0013 (no record)" when kickoff/docs name a next task that has no record. Never a bare percentage.

## 4. Failure classification (§16) — `reason_code` → class, with confidence

| observed | class | confidence | note |
|---|---|---|---|
| `proof_failed` | TEST | HIGH | test executed and failed |
| `proof_skipped`, `proof_not_collected` | VERIFICATION | HIGH | **TEST DID NOT RUN** — must never render as failed test |
| `proof_too_broad` | VERIFICATION | HIGH | proof shape refused |
| `proof_import_failed` | CODE | MEDIUM | the proof's own module fails to import |
| `unrelated_suite_import_failed` | ENVIRONMENT | HIGH | collection contamination (D4 class) — INFRASTRUCTURE-like, not a test failure |
| `runner_unavailable`, `infrastructure_unavailable` | INFRASTRUCTURE | HIGH | |
| `runner_error` | UNKNOWN | LOW | |
| `proof_file_missing` | PROVENANCE | HIGH | |
| gate stale (fresh=false) | VERIFICATION | HIGH | not a failure of the code; evidence no longer bound to HEAD |
| `diff_sha256` mismatch | PROVENANCE | HIGH | |
| browser gate fail with `evidence_artifacts` present | TEST | MEDIUM | artifacts exist, but the gitignored dir may be gone → `artifact_available: false` |
| gate fail with no reason_code (agentic_loop / browser_qa) | UNKNOWN | LOW | shown with evidence excerpt |

Recovery attempted / last attempt / next action (§16, §17): v1 shows `recovery: unavailable — no run log` except re-gate counts, which are observable: number of `harness(gates): TASK-NNNN gated` commits touching the task file in git log.

## 5. Event read-model (§5, §6, §19) — derived, v1 has no writer

| event_type | source | timestamp | payload |
|---|---|---|---|
| `task.created` | first commit in `git log --diff-filter=A -- .harness/tasks/TASK-NNNN.yaml` | commit date | initial status |
| `task.status_changed` | `git log -p` over the task file; diff of `status:` line between successive revisions | commit date | from, to, commit, author; `illegal_transition` flag per §3 table |
| `commit.created` | each sha in `commits[]` (+ `commits_disposition`) | author date | files changed (`diff-tree --name-only`), author, subject |
| `verification.passed/failed/staled` | each gate block: claim status + `ran_at`; `staled` synthesized when `fresh=false` with the offending commit's date as timestamp | `ran_at` / offending commit date | gate, base_sha, head_sha, reviewer, reason_code |
| `audit.passed/failed` | `agentic_loop` block (reviewer ≠ implementer is the audit separation the harness has) | `ran_at` | reviewer, diff_sha256 |
| `proof.created` / `proof.invalidated` | INV records: `last_verified_sha` / `stale: true` | date of `last_verified_sha` commit / unavailable | invariant id, proof path |
| `human_intervention.required` | sanctioned exception / limitation `review_by`; `kickoff.contradiction` | record date | item |
| `checkpoint` | `.harness/checkpoints.md` entries | entry date | text |
| `agent.spawned/finished` | **not derivable** in v1 — omitted; documented limitation | | |

Events are sorted by timestamp; ties by source order. Each carries `provenance_kind`: git-derived = `observed`; YAML-field-derived (`ran_at`, `created_at`) = `claim` (a tool wrote it, but the control plane cannot re-verify a timestamp).

Phase B (not in v1): append-only `.harness/events.jsonl` (gitignored) emitted by gate/review/retrieve; the read-model then merges it. Deferred deliberately so the event shape is learned from reconstruction first (§31).

## 6. Freshness & performance (§20, §34)

- Fast path (`snapshot.build_snapshot`): YAML + git only. Target < 2 s for 12 tasks. Memoized per (HEAD sha, max mtime under `.harness/`). Every page shows `as of <sha> <UTC time>`.
- Verifier (`verifier.py`): runs `tools.harness.check.run_all(write=False)` in a background thread on server start and whenever the fast-path key changes; result cached with its own key; UI shows `verification engine: as of <sha> <time>` | `running (started <time>)` | `unavailable: <reason>`. `--once --json` mode runs it synchronously (for tests and scripting).
- The verifier's exit-1 state at the current HEAD (66 blocking) is **real data** and must render as such (TASK-0011/0012 STALE with offending commit `5c3efe9`, path `docs/learning/harness-comparison-and-road-to-dark-factory.md`).

## 7. Views (§9–§19, §21, §23, §25–§27) and routes

HTML (terminal theme: monospace, dark, box-drawing section rules, no framework) and JSON twins.

| route | JSON | content |
|---|---|---|
| `/` | `/api/factory` | DARK FACTORY header counters (projects, running, blocked, verifying, needs_human, verified_today, active_agents = `unavailable`), project table (STATUS, PROGRESS ledger-only, AGENTS known ids, TASKS, ATTENTION), **done/left ledger** (every task: id, title, claim, derived, verified sha), next planned task note |
| `/p/{pid}` | `/api/p/{pid}` | objective (kickoff claim), state, HEAD/branch/worktrees, known agents, recent events, commits table, tests summary (from gate evidence: discovered/passed/failed/blocked/not-collected where parseable, else `unavailable`; **FAILED vs DID NOT RUN vs INFRASTRUCTURE** distinct), invariants |
| `/p/{pid}/t/{tid}` | `/api/...` | task detail + **VERIFICATION panel** (§11 exact layout) + gates table with claim/observed/verified columns + failure classification + risk summary + analysis attestation |
| `/p/{pid}/evidence` | | evidence explorer (§12) grouped by claim |
| `/attention` | `/api/attention` | §13 queue, five questions each |
| `/agents`, `/agents/{aid}` | | §14 layout with `unavailable` where honest |
| `/events?project=&task=&agent=&type=&since=` | `/api/events` | §18 stream with filters |
| `/runs/{tid}` | | §19 timeline + duration |
| `/invariants` | | §21: INV records + control-plane universal invariants INV-001..012 with an `enforced_by` column (which check.py code, or `not enforced`) |
| `/limitations` | | §23 |
| `/health` | `/api/health` | §26 metrics computable from ledger+git (task durations, stale rate, re-gate counts, human-intervention count = sanctioned exceptions + NEEDS_HUMAN); cost: `Cost tracking unavailable — needs per-run token/tool telemetry (Phase B events)` |
| `/memory` | | §27 experiences as advisory patterns; `seen_count: unavailable` |

Footer on every page: `as of` stamps + relevant limitations (never fully hidden) + mode badge `live` / `fixture` (§31 — fixture mode only when `--root` points at a test fixture; never default).

## 8. Tests (§32, §33) — `tests/controlplane/`

Fixture: `conftest.make_repo(tmp_path)` creates a real git repo with `.harness/tasks/SCHEMA.yaml` copied from this repo, N task records, commits, optional attestation-paths. Tests:
- `test_state_machine.py`: one case per derived state incl. RUNNING/BLOCKED/FAILED/VERIFYING/AUDITING/VERIFIED/STALE/NEEDS_HUMAN/SHIPPED/ABANDONED; transition-table legality; illegal transition flagged from ledger history.
- `test_events.py`: given a constructed history, event list is deterministic (run twice, equal; stable event_ids); ordering.
- `test_provenance.py`: displayed verified_sha equals a gate `head_sha` that exists in git; evidence item → real path.
- `test_freshness.py`: commit a non-attestation file after a fresh VERIFIED → STALE with that commit+path as reason; commit an attestation-only file → still VERIFIED (adversarial: second gate, second task, second path pattern — §33).
- `test_failure_handling.py`: `infrastructure_unavailable` → BLOCKED/INFRASTRUCTURE not FAILED/TEST; `proof_not_collected` → "did not run".
- `test_missing_data.py`: no factory.yaml, no kickoff, task with no commits, gate with no ran_at → `unavailable`, never a fabricated value; agents always `activity unavailable`.
- `test_multi_project.py`: two fixture repos in one factory.yaml → isolated ids, counters, no cross-contamination; same task id in both.
- `test_agent_isolation.py`: same agent id across two projects → two Agent entries keyed (project, id).
- `test_server.py`: FastAPI TestClient over fixture: every route 200, JSON twins match HTML data, default host loopback, `--once --json` output.
- `test_no_writes.py`: grep forbids `write=True` and any import of harness writer functions; run snapshot over the real repo and assert `.harness/` mtimes unchanged.
- `test_real_repo_smoke.py`: snapshot over this repository; asserts TASK-0001..0012 present and that any task whose gates are stale reports the offending commit (no hardcoded sha).

## 9. Control-plane's own limitations (shown in UI, §23)

- Agent telemetry unavailable: roles/ids only, no live activity (Phase B).
- Runs are per-task synthetic; no per-execution run ids except gitignored browser evidence.
- Test counts parsed from truncated (4000-char) gate evidence text; may be `unavailable`.
- `evidence_digest` is write-only in the harness (not recomputed) — shown as claim.
- Verifier is slow (>120 s); its result may lag HEAD.
- Cost tracking unavailable.
- CI does not run on `phase-2`; `harness-check.yml` references a test nodeid that no longer exists (recorded discrepancy).
- Progress is ledger-only.

## 10. Build phases

A1 (parallel): architecture map doc (from recon) · engine (`model/ledger/gitview/events/derive/verifier/snapshot`) with tests, RED-first.
A2: server + views + server tests; `__main__`; CI mypy scope.
A3: independent review by a separate agent re-running every command; adversarial cases (§33).
B (later, separate): event writers in gate/review/retrieve; agent telemetry; one re-gate pass of the product ledger (owner decides attestation policy for `docs/learning/`).
