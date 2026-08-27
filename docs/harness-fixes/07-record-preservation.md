# Fix 07 — Tools preserve what humans wrote

Closes D7 and review point #7. Builds directly on fix 03's `_yaml.py`
(which is why 03 is specified on ruamel — one loader for strictness and
round-trip) and fix 06's `write_yaml_atomic`.

## Problem (as it is at HEAD)

Five tools rewrite ledger records through `yaml.safe_dump(data, sort_keys=
False)`: `check.py --write`, `gate.py`, `retrieve.py reconcile`,
`review.py`, `risk.py verify`. `safe_dump` discards comments, blank-line
grouping, quote style, and block-scalar style. **Evidence at HEAD:**
`TASK-0005.yaml` was authored with a header block of DEC-0005-A..G decision
comments; it now has 0 comment lines — eaten by the gate/review rewrites
during Step 0. `TASK-0001.yaml`, `INV-QA-0001.yaml`: 0 comment lines. The
human context is gone from the records that are supposed to carry it.

## Design

### 1. One round-trip loader — `tools/harness/_yaml.py` (from fix 03)

`ruamel.yaml` (`YAML(typ="rt")`, `preserve_quotes=True`, `width=88`,
`allow_duplicate_keys=False` — ruamel raises `DuplicateKeyError` with
line/column on its own, which is fix 03's strict rule for free). Add
`ruamel.yaml>=0.18` to `pyproject.toml` dependencies (it is installed
locally but undeclared). Keep PyYAML only if something outside
`tools/harness/` needs it; `tools/harness/` uses `_yaml` exclusively.

API:

```python
load_strict(text|path)   -> plain dict (for readers: check, retrieve, risk verify reads)
load_roundtrip(path)     -> CommentedMap (for writers)
dump_roundtrip(path, cm) -> writes via write_yaml_atomic
```

### 2. Writers mutate in place, never rebuild

Each writer loads with `load_roundtrip`, changes **only the keys it owns**,
and dumps the same object:

| tool | keys it may touch |
|---|---|
| `gate.py` | `gates.developer_loop`, `gates.browser_qa`, `updated_at` |
| `review.py` | `gates.agentic_loop`, `updated_at` |
| `retrieve.py reconcile` | `reconciliation`, `updated_at` |
| `risk.py verify` | `surfaces[*].evidence[*].verified_sha` |
| `check.py --write` | invariant `proof_status`, `last_verified*`, `stale*`, `interpreter`, `python_version`; `learned/evals/README.yaml` (fully generated — exempt) |

Universal test: for every writer, load a fixture record containing header
comments, inline comments, a blank-line-separated section, a `>`-block
scalar and single-quoted strings; run the writer; assert every comment line
and every non-owned key's *text* survives byte-for-byte (compare the file
with the owned keys' blocks masked out).

### 3. Dry-run is byte-preserving; validation is read-only

- `--dry-run` on every writer prints the semantic change (a unified diff of
  the owned block, old vs new) and leaves the file hash unchanged (tested).
- `check.py` without `--write` must not write anything (hash all of
  `.harness/**` before/after — tested).
- A writer whose load raises (`DuplicateKeyError`, parse error) refuses and
  writes nothing (fix 03 §5).

### 4. The real ledger round-trips cleanly

`test_real_ledger_round_trips_byte_identical`: for every `.harness/**/*.yaml`,
`dump_roundtrip(load_roundtrip(f))` == original bytes. This will be RED for
files that `safe_dump` previously normalised in ways ruamel renders
differently (quote style, flow vs block on empty lists, timestamp quoting).
The GREEN commit includes **one** mechanical normalisation pass over the
ledger (`python3 -m tools.harness.check --write` is NOT that pass — write a
throwaway script, run it once, do not keep it) so the invariant holds from
then on. That normalisation commit touches only `.harness/**` records and
is attestation-only under fix 01 **except** `SCHEMA.yaml`/`RISK-SCHEMA.yaml`/
`*.risk.yaml`/`sanctioned-exceptions.yaml`/`attestation-paths.yaml` (forbidden
probes) — if those need normalising, say so in the report; expected.

### 5. Restore what was lost — only what git still has

`TASK-0005.yaml`'s DEC-0005-A..G header comments exist in git history
(the commit that introduced the file). Restore that header block verbatim
from `git show <sha>:.harness/tasks/TASK-0005.yaml` into the current file
(comments only — no value changes), with a one-line comment noting the
restoration and source sha. Do the same for any other record whose first
committed version had comments that the current version lacks — find them
mechanically (`git log --diff-filter=A --name-only -- .harness/`, compare
comment-line counts then vs now); list what was restored and what could
not be. Do not invent comments.

### 6. Documentation

`docs/harness-design.md` "what it cannot do" D7 entry → resolved; new
subsection "Record ownership" with the table in §2. `IMPLEMENTATION_LOOP.md`:
one sentence — human-authored comments in ledger records survive tool
writes; put decisions in comments, they are kept.

## Tests — RED first, own commit

`tests/harness/test_record_preservation.py` (new): §2 per-writer
preservation, §3 dry-run hash, §3 check-without-write hash, §4 real-ledger
round-trip. `tests/harness/test_no_direct_safe_load.py` (fix 03) extended:
no `yaml.safe_dump` in `tools/harness/` outside `_yaml.py`.

## Commits

1. `harness(fix07): RED — tool writes preserve comments, order, and style`
2. `harness(fix07): GREEN — round-trip loader, in-place writers, ledger normalised, TASK-0005 comments restored`

No gate runs. Report: files normalised (and which were forbidden-probe
files), comments restored per file with source sha, counts, mypy, shas.

## Non-goals

Splitting machine state into sibling files — not needed once round-trip
holds; revisit only if §4's invariant proves unmaintainable.
