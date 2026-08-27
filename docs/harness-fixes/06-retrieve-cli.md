# Fix 06 — `retrieve.py` command interface parses as documented; writes are atomic

Closes D3 and review point #1.

## Problem (as it is at HEAD)

`tools/harness/retrieve.py` `main()`: `add_subparsers(dest="command")` with
a `reconcile` subparser that declares positional `task_id`, **and** the
parent parser declares positional `task_id` (`nargs="?"`). argparse
resolves `retrieve.py TASK-0002` by trying to match `TASK-0002` as a
subcommand name → "invalid choice". `retrieve.py reconcile TASK-0002
--range A..B` also mis-binds because both parsers own `task_id`/`--repo`/
`--harness-dir`. The module docstring documents four invocations; at most
one (`--files`) works. `IMPLEMENTATION_LOOP.md:45` documents a fifth form
(`--reconcile`) that never existed.

`reconcile()` writes the task record with `task_path.open("w")` +
`safe_dump` — a crash mid-dump truncates the file. Same pattern in
`check.py`, `gate.py`, `review.py`, `risk.py`.

## Design

### 1. Parser: one dispatcher, two independent parsers

```python
def build_retrieve_parser() -> argparse.ArgumentParser   # prog "retrieve"
def build_reconcile_parser() -> argparse.ArgumentParser  # prog "retrieve reconcile"
def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "reconcile":
        return run_reconcile(build_reconcile_parser().parse_args(argv[1:]))
    return run_retrieve(build_retrieve_parser().parse_args(argv))
```

No shared positional between the two; no `add_subparsers`. `--help` on the
top-level parser lists both forms in its epilog with the exact documented
invocations. `main(argv)` takes argv so tests drive it in-process **and**
via `subprocess` (both — the subprocess path is what the user runs).

Task-id normalisation (`0002` → `TASK-0002`) stays; an id that does not
match `^TASK-\d{4}$` after normalisation is a parse error (exit 2, message
names the expected shape), not a "no task found" (exit 1).

### 2. Atomic writes — `_store.write_yaml_atomic(path, data)`

Write to `path.with_suffix(".tmp-<pid>")` in the same directory, `fsync`,
`os.replace`. Every YAML writer under `tools/harness/` uses it (`check.py`,
`gate.py`, `retrieve.py`, `review.py`, `risk.py`, `compile_experience.py`).
Universal test (AST): no module under `tools/harness/` opens a `.yaml` path
with mode `"w"` except `_store.py`. Fix 07 changes *what* is dumped
(round-trip); this fix changes *how* it lands on disk.

### 3. Failed commands do not partially modify

`reconcile()` computes the whole block first, then writes once. Any
exception before the write leaves the file byte-identical (tested by
hashing before/after a forced failure). `--dry-run` on `reconcile` prints
the block and writes nothing.

### 4. Documentation

`IMPLEMENTATION_LOOP.md:45` → `python3 -m tools.harness.retrieve reconcile
TASK-NNNN --range BASE..HEAD`. `docs/harness-design.md` D3 row → fixed;
its `retrieve.py` section lists the four forms. Module docstring unchanged
(it was already right — the code was wrong).

## Tests — RED first, own commit

`tests/harness/test_retrieve_cli.py` (new) — every case runs via
`subprocess.run([sys.executable, "-m", "tools.harness.retrieve", ...])`
against a temp harness dir, asserting exit code and stdout/stderr:

- `TASK-0002` → exit 0, report printed
- `0002` → same
- `--files a.py b.py` → exit 0
- `TASK-0002 --diff A..B` → exit 0 (temp git repo)
- `reconcile TASK-0002 --range A..B` → exit 0, `reconciliation:` written
- `reconcile TASK-0002 --range A..B --dry-run` → exit 0, file hash unchanged
- no args → exit 2, usage
- `TASK-9999` (absent) → exit 1, names the dir searched
- `NOTATASK` → exit 2, names expected shape
- `--help` → exit 0, contains all four documented forms
- `reconcile --help` → exit 0
- every invocation literally listed in the module docstring parses (parse
  the docstring's indented `python3 -m ...` lines and run each with a
  fixture) — this is the "documented commands must parse" rule as a test,
  so a future docstring edit is checked too.

`tests/harness/test_atomic_writes.py` (new): AST rule from §2; forced
failure inside `write_yaml_atomic` leaves no `.tmp-*` file and the
original intact; `reconcile` failure leaves the task file byte-identical.

## Commits

1. `harness(fix06): RED — retrieve CLI contract, atomic ledger writes`
2. `harness(fix06): GREEN — dispatcher parsers, write_yaml_atomic, docs corrected`

No gate runs. Report counts, mypy, shas, files.

## Non-goals

Retrieval scoring changes; round-trip preservation (fix 07).
