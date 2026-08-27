# Fix 05 — One proof-runner outcome model: isolation, targeting, reason codes

Closes D4 and review points #6, #9, #14 together — they are one change:
every proof execution in the harness returns the same structured outcome,
and every consumer (risk.py verify, check.py proof liveness, gate.py
developer_loop) records it instead of a bool.

## Problem (as it is at HEAD)

- `risk.py` `_pytest/_vitest/_browser_collects_and_passes` return
  `(bool, str)`; `check.py`'s proof liveness has its own
  `_collect_and_run_playwright`; `gate.py` folds everything into
  `all_passed`. Three implementations, one bit of information each.
- `_browser_collects_and_passes`: `playwright test --list <file>` reports
  `0 tests` for the whole suite when *any* spec fails to import; the runner
  cannot tell "this proof is broken" from "a neighbour is broken" (D4).
- `_proof_file(proof)` strips `::nodeid` for browser and vitest, so a
  narrowed proof runs the whole file; and nothing requires narrowing when a
  file holds many tests (#9).
- A runner crash (`npx` missing, timeout, config error) and a product
  failure both surface as `fail`; an infra-unreachable skip is `fail` with
  prose (#14).

## Design

### 1. `tools/harness/_proof_runner.py` (new) — the single runner

```python
class Outcome(str, Enum):
    PASS = "pass"; FAIL = "fail"; BLOCKED = "blocked"; ERROR = "error"

class ReasonCode(str, Enum):
    proof_passed
    proof_failed                 # ran, assertions failed
    proof_skipped                # ran, ≥1 skipped (fails closed)
    proof_not_collected          # target collected 0 tests
    proof_import_failed          # THIS file failed to import
    unrelated_suite_import_failed # suite-level collection broke elsewhere
    proof_too_broad              # whole-file proof over a multi-test file
    runner_unavailable           # npx/pytest/vitest not found
    runner_error                 # runner exited abnormally, timeout, config
    infrastructure_unavailable   # SKIPPED-BLOCKING marker / DB unreachable
    proof_file_missing

@dataclass(frozen=True)
class ProofRun:
    outcome: Outcome
    reason: ReasonCode
    runner: Literal["pytest", "vitest", "browser"]
    target: str            # exactly what was executed (file, nodeid, grep)
    collected: int | None  # tests the target collected
    passed: int | None
    skipped: int | None
    output_tail: str       # last N lines, redacted
    detail: str            # one human sentence

def run_proof(proof: str, repo_root: Path, *, require_narrow: bool = True) -> ProofRun
```

Outcome ↔ reason mapping is fixed and tested: `PASS` only with
`proof_passed`; `FAIL` with `proof_failed`/`proof_skipped`/`proof_too_broad`;
`BLOCKED` with `infrastructure_unavailable`/`unrelated_suite_import_failed`;
`ERROR` with `runner_*`/`proof_import_failed`/`proof_not_collected`/
`proof_file_missing`. A `BLOCKED` or `ERROR` is never a pass and is never
reported as a product failure.

### 2. Targeting — the nodeid is honoured by every runner

| runner | proof form | executed as |
|---|---|---|
| pytest | `path::test_name` | `pytest path::test_name` (unchanged) |
| vitest | `path::title` | `vitest run path -t "<title>"` |
| browser | `path::title` | `playwright test path --grep "<title>"` (title escaped for regex) |

Collection step per runner reports `collected` for the *target*:
pytest `--collect-only -q` count; vitest `--reporter=json` (or `--list` if
available in the installed version — Sonnet checks `npx vitest --version`);
playwright `--list path --grep title` parsed from `Total: N tests in M
files`.

### 3. Isolation — D4 closed

For browser: if `--list <file>` yields 0, run `--list` for the whole suite.
Parse the error text: if it names the proof file → `proof_import_failed`
(ERROR); if it names another file → `unrelated_suite_import_failed`
(BLOCKED) with that file in `detail`; if the suite lists >0 but the target
0 → `proof_not_collected`. Same shape for vitest. Pytest already isolates
per file; its collection error text is parsed the same way for uniformity.

### 4. Narrowness — #9

With `require_narrow=True` (the default, used by risk.py verify): a proof
without a nodeid is accepted only if the file collects exactly one test;
otherwise `proof_too_broad` (FAIL) with the collected count and the first
three test ids in `detail` so the author can pick one. `check.py` proof
liveness on invariants passes `require_narrow=False` — an invariant's proof
is a whole universal file by design.

### 5. Consumers

- `risk.py`: `_collects_and_passes` → `run_proof`. `ClaimResult` gains
  `outcome`, `reason`, `target`. `verified_sha` written only on `PASS`.
  Output lines show `[pass|fail|blocked|error] reason_code`.
- `check.py` proof liveness: `_collect_and_run_playwright` and the pytest
  path deleted; uses `run_proof(require_narrow=False)`. `proof_status`
  stamps: `passing` on PASS, `broken` on FAIL/ERROR, and a new value
  `blocked` on BLOCKED (with `proof_reason: <code>`), which is a blocking
  finding `proof.blocked` distinct from `proof.broken`.
- `gate.py` developer_loop: each command's result gets a `reason_code`; the
  gate block gains `reason_code` (worst of its commands, by the order
  ERROR > BLOCKED > FAIL > PASS) next to `status`. `status` vocabulary in
  SCHEMA.yaml is unchanged (`pass|fail|skipped|pending`) — `BLOCKED` and
  `ERROR` both map to `status: fail` for entailment purposes, and the
  reason code is what tells them apart. Document in SCHEMA.yaml.

### 6. Documentation

`docs/harness-design.md`: new section "Proof outcomes" with the two enums,
the mapping table, and the narrowness rule. `RISK-SCHEMA.yaml`: `proof:`
comment gains the vitest/browser `::title` forms and the narrowness rule.

## Tests — RED first, own commit

`tests/harness/test_proof_runner.py` (new): fake runners via `monkeypatch`
of `_run` returning canned outputs — one case per ReasonCode per runner
where applicable (pytest/vitest/browser × collected-zero, import-failed-
here, import-failed-elsewhere, skipped, failed, passed, runner-missing,
timeout, too-broad, narrow-ok). Outcome↔reason mapping exhaustiveness
test. Title-escaping test for `--grep`.

`tests/harness/test_risk_proof_dispatch.py`, `test_proof_liveness_rejects_
skips.py`, `test_risk_kind_matches_proof.py`: keep green; extend with
`outcome`/`reason` assertions.

`tests/harness/test_gate_fail_closed.py`: developer_loop with a
SKIPPED-BLOCKING command records `reason_code: infrastructure_unavailable`,
`status: fail`; a missing `npm` records `runner_unavailable`.

Real-runner smoke (not mocked, offline): `run_proof` on one existing pytest
proof with a nodeid → PASS; on a whole multi-test file with
`require_narrow=True` → `proof_too_broad`; with `False` → PASS.

## Commits

1. `harness(fix05): RED — proof runner outcomes, targeting, isolation, reason codes`
2. `harness(fix05): GREEN — _proof_runner, all three consumers routed through it`

No gate runs. Report per-ReasonCode test coverage table, vitest version and
which collection mechanism was used, counts, mypy, shas, files.

## Non-goals

Changing SCHEMA's `status` vocabulary; TASK-0005 risk-claim re-attachment
(fix 13 uses this runner).
