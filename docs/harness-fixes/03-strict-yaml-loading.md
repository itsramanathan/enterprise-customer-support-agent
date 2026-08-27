# Fix 03 — Reject duplicate keys at any depth, before any loader

Closes review point #8, and retires the "escaped-quote key" residual from
`docs/harness-defects-2026-08-26.md`.

## Problem (as it is at HEAD)

`check.py:220` `duplicate_top_level_keys` is a raw-text scanner: column-zero
keys only, with hand-rolled block-scalar tracking. `check_duplicate_ledger_
keys` (`:260`) applies it to three directories (`tasks/`, `learned/invariants/`,
`learned/experiences/`). Everything else — `learned/evals/`, `learned/repo-
model/index.yaml`, `kickoff.yaml`, `sanctioned-exceptions.yaml`,
`attestation-paths.yaml`, `*.risk.yaml`, `SCHEMA.yaml` — is loaded by
`_store.load_yaml` (`_store.py:21`) or `check.py:155` straight through
`yaml.safe_load`, which keeps the last duplicate silently. A duplicated
`gates.browser_qa:` inside a task, or a duplicated `exceptions:` in the
sanctioned file, is invisible.

## Design — one loader, duplicate-aware, used everywhere

### 1. `tools/harness/_yaml.py` (new) — built on `ruamel.yaml`

Decision: implement on **ruamel.yaml** (`YAML(typ="rt")`,
`allow_duplicate_keys=False`), not a PyYAML `SafeLoader` subclass. Reasons:
ruamel already raises `DuplicateKeyError` with line/column at any depth
(no hand-rolled mapping stack); and fix 07 needs its round-trip loader for
comment preservation — one library, one module, two entry points. Add
`ruamel.yaml>=0.18` to `pyproject.toml` (installed locally at 0.18.16,
undeclared).

```python
class DuplicateKeyError(Exception):      # wraps ruamel's, normalised
    path: Path | None; key: str; line: int; column: int; parent: str  # parent best-effort

def load_strict(text: str, *, path: Path | None = None) -> Any   # plain dict/list, for readers
def load_strict_file(path: Path) -> Any
def load_roundtrip(path: Path) -> CommentedMap                     # fix 07 uses this
```

`load_strict` converts ruamel's `CommentedMap`/`CommentedSeq` to plain
`dict`/`list` so every existing reader keeps its `isinstance(x, dict)`
assumptions. Timestamps: ruamel parses unquoted ISO dates to `datetime`
like PyYAML — verify existing readers (`created_at` etc.) still get the
same types; add a test on one real record.

### 2. Every loader routes through it

- `_store.load_yaml` → `load_strict_file`. This covers tasks, experiences,
  invariants, evals, and anything else that uses `_store`.
- `check.py:155` (schema load) → `load_strict_file`.
- `gate.py`, `review.py`, `retrieve.py`, `risk.py`, `compile_experience.py`,
  `_gate_provenance.load_attestation_allowlist`, `load_sanctioned_exceptions`:
  every `yaml.safe_load` call under `tools/harness/` is replaced. A universal
  test asserts (AST) that no module under `tools/harness/` calls
  `yaml.safe_load` / `yaml.load` directly except `_yaml.py`.

### 3. `check.py` surfaces it as a finding, not a crash

`check_duplicate_ledger_keys` becomes `check_strict_yaml(harness_dir)`:
walks **every** `*.yaml` under `.harness/` recursively, calls
`load_strict_file`, and turns `DuplicateKeyError` into a blocking finding
`record.duplicate_key` whose message is
`"<relative path>:<line>: key '<key>' repeated under '<parent>'"`. It still
runs first in `run_all`, before schema conformance, for the same reason as
today. Other YAML errors (parse failures) → blocking `record.unparseable`
with file and line.

`run_all` must not abort on the first bad file: it loads every file via the
strict loader, collects findings, and continues with the loadable subset —
so one corrupt experience record does not hide a stale gate elsewhere.

### 4. Delete the raw-text scanner

`duplicate_top_level_keys` and `_TOP_LEVEL_KEY_RE` are removed. Their tests
in `tests/harness/test_duplicate_ledger_keys.py` are **migrated**, not
deleted: every existing case (quoted, single-quoted, hyphenated, same key
quoted and unquoted, colon inside a scalar, block scalar) must hold against
`load_strict`. Add: nested duplicate under `gates:`, duplicate inside a
list item mapping, duplicate at depth 3, escaped quote inside a key, and a
clean record with the same key under two different parents (must pass).

### 5. Tool behaviour on a duplicate-keyed file — a contract, not a crash

`gate.py`, `review.py`, `risk.py`, `retrieve.py`, `compile_experience.py`:
on `DuplicateKeyError` the tool prints `refuse: <path>:<line>: key '<key>'
repeated` and exits non-zero **without writing anything**. A tool must never
write into a record it could not load faithfully. Tested per tool.

### 6. `run_all` loads per file

`run_all` currently calls `load_tasks`/`load_invariants`/`load_experiences`
once each; one bad file would raise before any check runs. Restructure: a
`load_ledger(harness_dir) -> (records_by_kind, findings)` helper loads each
file individually, converts `DuplicateKeyError`/`YAMLError` to findings,
and returns only the loadable records. `check_strict_yaml` is then this
helper's finding output, not a second pass.

### 7. Parent path is best-effort

`DuplicateKeyError.parent` (dotted path) is best-effort — PyYAML gives no
mapping stack for free, and a hand-rolled one must not balloon. `path`,
`line`, `key` are the load-bearing fields and are tested exactly; `parent`
may be `""` when not cheaply known.

Line numbers cited above (`check.py:220`, `:260`) predate fix 02's edits to
`check.py` — locate by symbol name, not line.

## Tests — RED first, own commit

`tests/harness/test_strict_yaml.py` (new): the migrated + new cases above;
`DuplicateKeyError` carries correct line/parent.
`tests/harness/test_no_direct_safe_load.py` (new): the AST rule from §2.
`tests/harness/test_check_strict_yaml.py` (new): temp harness with a
duplicate at depth in `kickoff.yaml`, in `learned/evals/README.yaml`, in a
`*.risk.yaml`, and in `sanctioned-exceptions.yaml` — each produces exactly
one `record.duplicate_key` with the right path/line; plus `run_all` still
reports an unrelated finding from a different, loadable file.

The parametrised real-ledger test (`test_no_ledger_record_has_duplicate_
top_level_keys`) stays, widened to every `.harness/**/*.yaml`.

## Commits

1. `harness(fix03): RED — strict YAML loading rejects duplicate keys at any depth`
2. `harness(fix03): GREEN — StrictLoader, all harness loaders routed through it`

No gate runs. Report counts, mypy, shas, files, and the list of
`yaml.safe_load` sites replaced.

## Non-goals

Round-trip / comment preservation (fix 07). Schema validation of values.
