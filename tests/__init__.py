"""Makes `tests/` a real package, not an implicit namespace one.

Root cause of fix 15's mypy failure: `tests/invariants/_discovery.py` does
a package-relative import (`from ._frontend_discovery import
iter_page_routes`). Without this file, mypy resolves that relative import
by walking up from `_discovery.py` only while `__init__.py` files exist —
it stops at `tests/invariants/__init__.py` and never reaches `tests/`
itself, so the file's canonical module name becomes
`invariants._frontend_discovery`. Meanwhile `tools/harness/_assertions.py`
imports the SAME file absolutely, as `tests.invariants._frontend_discovery`
— mypy's own resolution rules for an absolute import over `tests`
(implicit namespace package on this repo's mypy path) land on the
`tests.`-prefixed name regardless. Two different module names for one
file is a hard mypy error ("Source file found twice under different
module names"), and it aborts type-checking entirely at the first file
that triggers it — which is why `python3 -m mypy src tools/harness tests`
(gate.py's own developer_loop command) never reached the rest of the tree.

Adding this file makes `tests/invariants/_discovery.py`'s relative import
resolve the same way the absolute import elsewhere already does —
`tests.invariants._frontend_discovery` — because mypy's walk-up now
continues past `tests/invariants/` through `tests/` before finally
stopping (no `__init__.py` at the repo root, by design). One canonical
name, everywhere.

Deliberately does NOT re-introduce the bare-`pytest`-can't-import-
`tools.harness` problem noted in pyproject.toml's `pythonpath = ["."]`
comment: that fix already puts the repo root on `sys.path` regardless of
whether `tests/` is a package, and every test subpackage already had its
own `__init__.py` (`tests/api`, `tests/domain`, `tests/harness`,
`tests/invariants`) before this file existed — this only extends that
existing chain one level up. No test in this repo imports a sibling test
package by the old bare top-level name (`invariants.foo`, `api.foo`,
etc.) — verified by grep before adding this file — so there is nothing
for the added prefix to break.
"""
