"""Route/dependency enumeration shared by every check in this directory.

This is the mechanism the whole suite depends on for being level-2
("universally checked") rather than level-3 ("a test for this route"):
every invariant below calls `iter_api_routes` (or a filter built on it)
instead of naming routes by hand, so a route added next phase is covered
automatically — no edit here, no new test.

FastAPI 0.141 wraps an `app.include_router(...)`-mounted router in an
internal `_IncludedRouter`, so `app.routes` does not directly yield
`APIRoute` objects for included routers — it has to be unwrapped via
`original_router.routes`. Verified against this repo's `create_app()` at
HEAD: 17 `APIRoute`s total, 10 with `{workspace_id}` in their path.
"""
from __future__ import annotations

import ast
import inspect
import re
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any, NamedTuple

from fastapi import FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute

MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def iter_api_routes(app_or_routes: FastAPI | Iterable[object]) -> Iterator[APIRoute]:
    """Yields every `APIRoute` reachable from `app`, recursing through
    `_IncludedRouter.original_router` for any `include_router`-mounted
    sub-router (arbitrarily deep, though this app is one level)."""
    routes = app_or_routes.routes if isinstance(app_or_routes, FastAPI) else app_or_routes
    for route in routes:
        original_router = getattr(route, "original_router", None)
        if original_router is not None:
            yield from iter_api_routes(original_router.routes)
        elif isinstance(route, APIRoute):
            yield route


def is_workspace_scoped(route: APIRoute) -> bool:
    return "{workspace_id}" in route.path


def route_methods(route: APIRoute) -> set[str]:
    """`APIRoute.methods` is typed `set[str] | None` (only None before a
    route is fully constructed by FastAPI); every route this suite
    enumerates has already been through `include_router`, so it's always
    populated in practice — this just gives mypy that fact."""
    return route.methods or set()


def is_mutating(route: APIRoute) -> bool:
    return bool(route_methods(route) & MUTATING_METHODS)


def iter_dependants(dependant: Dependant) -> Iterator[Dependant]:
    """Flattens a route's dependency tree (a route's own `Dependant` plus
    every `Depends(...)` it declares, recursively — a dependency can itself
    depend on other dependencies, e.g. `require_membership`'s inner
    function depends on `get_repository_for_tenancy`)."""
    yield dependant
    for sub in dependant.dependencies:
        yield from iter_dependants(sub)


def route_id(route: APIRoute) -> str:
    methods = ",".join(sorted(route_methods(route) - {"HEAD", "OPTIONS"}))
    return f"{methods} {route.path}"


# =============================================================================
# Fix 02 (docs/harness-fixes/02-discovery-categories.md) — canonical discovery
# categories beyond routes and repository methods.
#
# A component shape with no discovery function here is invisible to every
# invariant: a new background job or state machine could ship with zero
# universal coverage and nothing would complain. `CANONICAL_CATEGORIES`
# below is the registry `.harness/learned/repo-model/index.yaml`'s
# `discovery_categories` block and `tools/harness/check.py`'s
# `check_discovery_declaration`/`check_discovery_coverage` both key off —
# see docs/harness-design.md's "Discovery categories" section for the full
# design.
# =============================================================================


class Discovered(NamedTuple):
    """One instance of a discovered category. `path`/`line` point at the
    source location that justifies the finding (a file path relative to the
    repo root, and a line number — 1 when the shape isn't tied to one exact
    line, e.g. a whole discovered module)."""

    category: str
    identifier: str
    path: str
    line: int


def _iter_source_files(root: Path) -> Iterator[Path]:
    """Every `*.py` under `root`, `__pycache__` excluded, sorted for
    determinism. `root` not existing (a synthetic test tree that never
    creates it) yields nothing — never an error."""
    if not root.is_dir():
        return
    for f in sorted(root.rglob("*.py")):
        if "__pycache__" in f.parts:
            continue
        yield f


def _parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


# --- repository_classes: moved here from test_read_then_write_atomicity.py,
# behaviour unchanged — that test now imports it from here instead of
# defining it locally. -------------------------------------------------------


def _is_repository_class(cls: ast.ClassDef) -> bool:
    """A class has "repository shape" if some method's body either (a)
    opens a raw asyncpg connection (`asyncpg.connect(...)`) — the Phase 0
    shape — or (b) acquires from a connection pool held as a `pool`
    attribute (`self.pool.acquire()`, `<anything>.pool.acquire()`) — the
    TASK-0004 shape `AsyncpgWorkspaceAgentRepository` moved to
    (`test_repository_py_is_discovered_at_head`'s docstring anticipated
    exactly this: "a refactor to a pooled connection with no
    `asyncpg.connect(...)` call site left" would otherwise silently zero
    out discovery). Both shapes stay recognized rather than one replacing
    the other: `test_discovery_categories.py`'s synthetic
    `repository_classes` fixture still plants the literal
    `asyncpg.connect(...)` shape and must keep matching it, and a future
    module could legitimately use either."""
    for node in ast.walk(cls):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "connect"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "asyncpg"
        ):
            return True
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "acquire"
            and isinstance(node.func.value, ast.Attribute)
            and node.func.value.attr == "pool"
        ):
            return True
    return False


def iter_repository_classes(root: Path) -> list[tuple[str, ast.ClassDef, dict[str, str]]]:
    """Every (module-relative-path, ClassDef, module-string-constants) with
    repository shape under `root`, sorted for determinism. Walks the whole
    tree rather than naming `repository.py` — a sibling module with the
    same shape is picked up without an edit here."""
    found: list[tuple[str, ast.ClassDef, dict[str, str]]] = []
    for path in sorted(root.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        tree = _parse(path)
        constants = _module_string_constants_for_discovery(tree)
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and _is_repository_class(node):
                found.append((str(path.relative_to(root)), node, constants))
    return found


def _module_string_constants_for_discovery(tree: ast.Module) -> dict[str, str]:
    """Minimal, local copy of test_read_then_write_atomicity.py's own SQL-
    string-constant resolver — that module's version stays the single
    source of truth for the atomicity checker's own use (it also needs
    `+`/f-string resolution this function doesn't); this one only needs to
    hand back module-level string constants for the (module, class,
    constants) tuple shape `iter_repository_classes` has always returned."""
    constants: dict[str, str] = {}
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            constants[node.targets[0].id] = node.value.value
    return constants


def discover_repository_classes(repo_root: Path) -> list[Discovered]:
    src = repo_root / "src"
    out: list[Discovered] = []
    for rel_path, cls, _constants in iter_repository_classes(src):
        out.append(Discovered("repository_classes", cls.name, str((src / rel_path).relative_to(repo_root)), cls.lineno))
    return out


# --- page_routes -------------------------------------------------------------


def discover_page_routes(repo_root: Path) -> list[Discovered]:
    from ._frontend_discovery import iter_page_routes

    app_dir = repo_root / "frontend" / "src" / "app"
    out: list[Discovered] = []
    for pr in iter_page_routes(app_dir):
        try:
            rel = str(pr.page_file.relative_to(repo_root))
        except ValueError:
            rel = str(pr.page_file)
        out.append(Discovered("page_routes", pr.url_path, rel, 1))
    return out


# --- api_routes / authorization_decisions: the REAL app, not a synthetic
# tree — FastAPI route registration is not parametrised by an arbitrary
# filesystem root, only by the actual installed package. `repo_root` is
# accepted on both functions purely for CANONICAL_CATEGORIES signature
# uniformity (`Callable[[Path], list[Discovered]]`) and is used only to
# make discovered paths relative; it never scopes WHAT gets discovered.
# See test_discovery_categories.py's real-app non-vacuity guards for how
# these two are tested instead of via a synthetic tree. ---------------------


def _build_real_app() -> FastAPI:
    from enterprise_support_agent.api.config import Settings
    from enterprise_support_agent.api.main import create_app

    return create_app(Settings(session_secret="x" * 40))


def _endpoint_location(endpoint: Any, repo_root: Path) -> tuple[str, int]:
    try:
        source_file = inspect.getsourcefile(endpoint)
        _, lineno = inspect.getsourcelines(endpoint)
    except (TypeError, OSError):
        return "", 0
    if source_file is None:
        return "", 0
    try:
        rel = str(Path(source_file).resolve().relative_to(repo_root.resolve()))
    except ValueError:
        rel = source_file
    return rel, lineno


def discover_api_routes(repo_root: Path) -> list[Discovered]:
    app = _build_real_app()
    out: list[Discovered] = []
    for route in iter_api_routes(app):
        path, line = _endpoint_location(route.endpoint, repo_root)
        out.append(Discovered("api_routes", route_id(route), path, line))
    return out


def _dependency_name(call: Callable[..., Any] | None) -> str | None:
    """The callable's own name, stripped of any `<locals>` closure suffix —
    `require_membership(...)` returns a fresh closure per call whose
    `__qualname__` is `require_membership.<locals>.dependency`; only the
    prefix identifies which factory produced it (see test_route_authz.py's
    `_MEMBERSHIP_DEPENDENCY_QUALNAME` for the same technique, applied to one
    specific factory instead of the general rule used here)."""
    if call is None:
        return None
    qualname = getattr(call, "__qualname__", None) or getattr(call, "__name__", None)
    if not qualname:
        return None
    return qualname.split(".<locals>")[0]


def discover_authorization_decisions(repo_root: Path) -> list[Discovered]:
    app = _build_real_app()
    out: list[Discovered] = []
    for route in iter_api_routes(app):
        for dependant in iter_dependants(route.dependant):
            name = _dependency_name(dependant.call)
            if name and name.startswith("require_"):
                path, line = _endpoint_location(dependant.call, repo_root)
                out.append(Discovered("authorization_decisions", f"{name} @ {route_id(route)}", path, line))
    return out


# --- migrations / persistent_entities ----------------------------------------


def discover_migrations(repo_root: Path) -> list[Discovered]:
    versions_dir = repo_root / "migrations" / "versions"
    if not versions_dir.is_dir():
        return []
    out: list[Discovered] = []
    for f in sorted(versions_dir.glob("*.py")):
        if f.stem == "__init__":
            continue
        out.append(Discovered("migrations", f.stem, str(f.relative_to(repo_root)), 1))
    return out


_CREATE_TABLE_RE = re.compile(r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(\w+)", re.IGNORECASE)


def _resolve_string_expr(expr: ast.expr, constants: dict[str, str]) -> str | None:
    """Resolves a literal string, a module-level constant reference, `+`
    concatenation, or an f-string of those — the same shape
    test_read_then_write_atomicity.py's `_resolve_sql_expr` handles for SQL
    call-site text, reimplemented minimally here (this module owns
    discovery; that module owns the atomicity checker's own richer
    resolution, tied to ITS call-site/table-classification needs)."""
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return expr.value
    if isinstance(expr, ast.Name):
        return constants.get(expr.id)
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
        left = _resolve_string_expr(expr.left, constants)
        right = _resolve_string_expr(expr.right, constants)
        if left is None or right is None:
            return None
        return left + right
    if isinstance(expr, ast.JoinedStr):
        parts: list[str] = []
        for value in expr.values:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                parts.append(value.value)
            elif isinstance(value, ast.FormattedValue):
                resolved = _resolve_string_expr(value.value, constants)
                parts.append(resolved or "")
            else:
                return None
        return "".join(parts)
    return None


def discover_persistent_entities(repo_root: Path) -> list[Discovered]:
    """Table-creation call sites across migrations, matched TWO ways (fix
    02b — the original `op.create_table(...)`-only rule was blind to every
    table in this repo, all of which are created via raw
    `op.execute("CREATE TABLE ...")` SQL instead):

    - `op.create_table("<name>", ...)` — AST `ast.Call` with func attr
      `create_table`, first arg `ast.Constant` (kept: a future migration
      COULD use Alembic's structured helper instead of raw SQL).
    - `op.execute(<sql>)` whose resolved SQL text (literal, module
      constant, `+` concatenation, or f-string of those) matches
      `CREATE TABLE (IF NOT EXISTS )?<name>` (case-insensitive).

    One entry per distinct table name, first occurrence wins."""
    versions_dir = repo_root / "migrations" / "versions"
    if not versions_dir.is_dir():
        return []
    seen: dict[str, Discovered] = {}
    for f in sorted(versions_dir.glob("*.py")):
        if f.stem == "__init__":
            continue
        tree = _parse(f)
        constants = _module_string_constants_for_discovery(tree)
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            if (
                node.func.attr == "create_table"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            ):
                name = node.args[0].value
                if name not in seen:
                    seen[name] = Discovered("persistent_entities", name, str(f.relative_to(repo_root)), node.lineno)
            elif (
                node.func.attr == "execute"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "op"
                and node.args
            ):
                sql = _resolve_string_expr(node.args[0], constants)
                if sql is None:
                    continue
                match = _CREATE_TABLE_RE.search(sql)
                if match and match.group(1) not in seen:
                    name = match.group(1)
                    seen[name] = Discovered("persistent_entities", name, str(f.relative_to(repo_root)), node.lineno)
    return sorted(seen.values(), key=lambda d: d.identifier)


# --- audit_events --------------------------------------------------------------


def discover_audit_events(repo_root: Path) -> list[Discovered]:
    """Call sites of `write_audit_event` anywhere under `src/` (AST)."""
    src = repo_root / "src"
    out: list[Discovered] = []
    for f in _iter_source_files(src):
        tree = _parse(f)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and (
                (isinstance(node.func, ast.Name) and node.func.id == "write_audit_event")
                or (isinstance(node.func, ast.Attribute) and node.func.attr == "write_audit_event")
            ):
                out.append(
                    Discovered(
                        "audit_events", f"{f.relative_to(repo_root)}:{node.lineno}", str(f.relative_to(repo_root)), node.lineno
                    )
                )
    return out


# --- status_enums --------------------------------------------------------------


def _has_enum_base(cls: ast.ClassDef) -> bool:
    return any(
        (isinstance(b, ast.Name) and b.id == "Enum") or (isinstance(b, ast.Attribute) and b.attr == "Enum")
        for b in cls.bases
    )


def discover_status_enums(repo_root: Path) -> list[Discovered]:
    """Classes under `src/` with `Enum` in bases (AST), excluding
    `api/config.py` — the state-machine seed; a transition-table rule can
    extend it later."""
    src = repo_root / "src"
    out: list[Discovered] = []
    for f in _iter_source_files(src):
        if f.name == "config.py" and f.parent.name == "api":
            continue
        tree = _parse(f)
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and _has_enum_base(node):
                out.append(Discovered("status_enums", node.name, str(f.relative_to(repo_root)), node.lineno))
    return out


# --- provider_adapters -----------------------------------------------------


def _public_method_names(cls: ast.ClassDef) -> set[str]:
    """Method names declared directly on `cls` (not inherited), excluding
    dunder/private (`_`-prefixed) — the surface a caller actually invokes
    through the type, which is what a `Protocol` structurally checks."""
    return {
        n.name
        for n in cls.body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and not n.name.startswith("_")
    }


def discover_provider_adapters(repo_root: Path) -> list[Discovered]:
    """Classes under `src/**/adapters/**` that satisfy a `Protocol` class
    defined under `src/**/ports/**` (AST over both trees), matched EITHER
    way (fix 02b — the original explicit-inheritance-only rule was blind to
    every adapter in this repo, none of which declares its port as a base
    class; Python's `Protocol` is structurally typed, and duck-typing is
    how conformance actually happens here):

    - explicit inheritance: the adapter class names the Protocol as a base
      (kept as a match path in its own right — a class CAN both subclass a
      Protocol and duck-type it, and either alone is sufficient evidence)
    - structural (duck-typed): the adapter class's own public method names
      (not inherited) are a SUPERSET of the Protocol's non-empty public
      method names. A Protocol with zero public methods matches nothing
      structurally (there's no surface to be a superset of) — it can still
      match via explicit inheritance."""
    src = repo_root / "src"
    protocol_methods: dict[str, set[str]] = {}
    for f in _iter_source_files(src):
        if "ports" not in f.parts:
            continue
        tree = _parse(f)
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and any(
                (isinstance(b, ast.Name) and b.id == "Protocol") or (isinstance(b, ast.Attribute) and b.attr == "Protocol")
                for b in node.bases
            ):
                protocol_methods[node.name] = _public_method_names(node)

    out: list[Discovered] = []
    for f in _iter_source_files(src):
        if "adapters" not in f.parts:
            continue
        tree = _parse(f)
        for node in tree.body:
            if not isinstance(node, ast.ClassDef):
                continue
            base_names = {b.id for b in node.bases if isinstance(b, ast.Name)}
            base_names |= {b.attr for b in node.bases if isinstance(b, ast.Attribute)}
            class_methods = _public_method_names(node)

            for port_name in sorted(protocol_methods):
                port_methods = protocol_methods[port_name]
                explicit = port_name in base_names
                structural = bool(port_methods) and port_methods <= class_methods
                if explicit or structural:
                    out.append(
                        Discovered(
                            "provider_adapters", f"{node.name} -> {port_name}", str(f.relative_to(repo_root)), node.lineno
                        )
                    )
    return out


# --- background_jobs / scheduled_work / queue_consumers ---------------------


def _decorator_name(dec: ast.expr) -> str | None:
    if isinstance(dec, ast.Name):
        return dec.id
    if isinstance(dec, ast.Attribute):
        return dec.attr
    if isinstance(dec, ast.Call):
        return _decorator_name(dec.func)
    return None


def discover_background_jobs(repo_root: Path) -> list[Discovered]:
    """(a) modules under `src/` whose name ends `_runner.py` or `_worker.py`;
    (b) any `asyncio.create_task(`, `BackgroundTasks`, or `@celery`/`@task`-
    style decorator call site (AST). Identifier-seeded for (b)'s decorator
    half — see module-level docstring note on idempotency_boundaries/
    provenance_flows for what that means."""
    src = repo_root / "src"
    out: list[Discovered] = []
    for f in _iter_source_files(src):
        if f.stem.endswith("_runner") or f.stem.endswith("_worker"):
            out.append(Discovered("background_jobs", f.stem, str(f.relative_to(repo_root)), 1))

        tree = _parse(f)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                if (
                    (isinstance(func, ast.Attribute) and func.attr == "create_task")
                    or (isinstance(func, ast.Name) and func.id == "BackgroundTasks")
                    or (isinstance(func, ast.Attribute) and func.attr == "BackgroundTasks")
                ):
                    out.append(
                        Discovered(
                            "background_jobs", f"{f.stem}:{node.lineno}", str(f.relative_to(repo_root)), node.lineno
                        )
                    )
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for dec in node.decorator_list:
                    name = _decorator_name(dec)
                    if name in ("celery", "task"):
                        out.append(
                            Discovered(
                                "background_jobs", f"@{name} {node.name}", str(f.relative_to(repo_root)), node.lineno
                            )
                        )
    return out


def discover_scheduled_work(repo_root: Path) -> list[Discovered]:
    """Imports of `apscheduler`, `schedule`, `croniter`, or a
    `*_scheduler.py` module under `src/`."""
    src = repo_root / "src"
    out: list[Discovered] = []
    for f in _iter_source_files(src):
        if f.stem.endswith("_scheduler"):
            out.append(Discovered("scheduled_work", f.stem, str(f.relative_to(repo_root)), 1))
        tree = _parse(f)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] in ("apscheduler", "schedule", "croniter"):
                        out.append(Discovered("scheduled_work", alias.name, str(f.relative_to(repo_root)), node.lineno))
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module.split(".")[0] in ("apscheduler", "schedule", "croniter"):
                    out.append(Discovered("scheduled_work", node.module, str(f.relative_to(repo_root)), node.lineno))
    return out


def _docstring_constant_ids(tree: ast.AST) -> set[int]:
    """`id()`s of `ast.Constant` nodes that are docstrings — the first
    statement of a module/class/function body, when it's a bare string
    expression. Used to exclude "mentions SKIP LOCKED in prose" from
    `discover_queue_consumers`'s fix-10d SKIP LOCKED rule below, so a
    docstring/comment describing the technique is never mistaken for a
    real call site (comments never reach the AST at all; docstrings do,
    which is the actual false-positive risk here)."""
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                ids.add(id(body[0].value))
    return ids


def discover_queue_consumers(repo_root: Path) -> list[Discovered]:
    """Imports of `aio_pika`, `kafka`, `redis.asyncio` `consume`/`xread`, or
    a `*_consumer.py` module. A bare `redis.asyncio` import used only for a
    ping (no `.consume(`/`.xread(` call site) does NOT count — see
    test_discovery_categories.py's health.py-shaped false-positive guard.

    TASK-0010 group (d) (fix 10d, review of fix 02/02b): a Postgres-table
    consumer (`claim_next_job`'s `FOR UPDATE SKIP LOCKED`, `api/
    repository.py`) is a queue consumer too — it just uses a table as the
    queue instead of a broker. A string constant containing `FOR UPDATE
    SKIP LOCKED` under `src/` counts, EXCLUDING any such constant that is
    itself a module/class/function docstring (see `_docstring_constant_ids`
    above) — the same "the NAME/call site, never prose describing it"
    discipline `idempotency_boundaries`/`provenance_flows` already use."""
    src = repo_root / "src"
    out: list[Discovered] = []
    for f in _iter_source_files(src):
        if f.stem.endswith("_consumer"):
            out.append(Discovered("queue_consumers", f.stem, str(f.relative_to(repo_root)), 1))

        tree = _parse(f)
        redis_asyncio_imported = False
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] in ("aio_pika", "kafka"):
                        out.append(Discovered("queue_consumers", alias.name, str(f.relative_to(repo_root)), node.lineno))
                    if alias.name == "redis.asyncio" or alias.name.startswith("redis.asyncio."):
                        redis_asyncio_imported = True
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module.split(".")[0] in ("aio_pika", "kafka"):
                    out.append(Discovered("queue_consumers", node.module, str(f.relative_to(repo_root)), node.lineno))
                if node.module == "redis.asyncio" or node.module.startswith("redis.asyncio."):
                    redis_asyncio_imported = True
        if redis_asyncio_imported:
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in (
                    "consume",
                    "xread",
                ):
                    out.append(
                        Discovered(
                            "queue_consumers",
                            f"redis.asyncio.{node.func.attr}",
                            str(f.relative_to(repo_root)),
                            node.lineno,
                        )
                    )

        docstring_ids = _docstring_constant_ids(tree)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and "FOR UPDATE SKIP LOCKED" in node.value
                and id(node) not in docstring_ids
            ):
                out.append(
                    Discovered(
                        "queue_consumers",
                        f"{f.stem}:SKIP LOCKED",
                        str(f.relative_to(repo_root)),
                        node.lineno,
                    )
                )
    return out


# --- cross_service_calls -----------------------------------------------------


def discover_cross_service_calls(repo_root: Path) -> list[Discovered]:
    """`httpx`/`aiohttp` client construction sites under `src/` (AST,
    excluding tests — satisfied structurally: only `src/` is scanned)."""
    src = repo_root / "src"
    out: list[Discovered] = []
    for f in _iter_source_files(src):
        tree = _parse(f)
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            value = node.func.value
            if not isinstance(value, ast.Name):
                continue
            if value.id == "httpx" and node.func.attr in ("Client", "AsyncClient"):
                out.append(
                    Discovered("cross_service_calls", f"httpx.{node.func.attr}", str(f.relative_to(repo_root)), node.lineno)
                )
            elif value.id == "aiohttp" and node.func.attr == "ClientSession":
                out.append(
                    Discovered("cross_service_calls", "aiohttp.ClientSession", str(f.relative_to(repo_root)), node.lineno)
                )
    return out


# --- idempotency_boundaries / provenance_flows: identifier-seeded ------------
#
# These two (and the decorator half of background_jobs above) find
# VOCABULARY, not behaviour — the same weakness review point #11 names.
# They are seeds so a future task has a slot to fill; strengthen to a
# structural rule when the first real instance lands. The other categories
# in this module are structural (AST shape, filesystem convention,
# dependency tree), not identifier matching.


def discover_idempotency_boundaries(repo_root: Path) -> list[Discovered]:
    """Identifier-seeded. Functions/params with `idempotency` in the
    identifier (AST — the NAME, never a docstring or string literal), and
    header access `Idempotency-Key`."""
    src = repo_root / "src"
    out: list[Discovered] = []
    for f in _iter_source_files(src):
        tree = _parse(f)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if "idempotency" in node.name.lower():
                    out.append(Discovered("idempotency_boundaries", node.name, str(f.relative_to(repo_root)), node.lineno))
                for arg in list(node.args.args) + list(node.args.kwonlyargs):
                    if "idempotency" in arg.arg.lower():
                        out.append(
                            Discovered(
                                "idempotency_boundaries",
                                f"{node.name}({arg.arg})",
                                str(f.relative_to(repo_root)),
                                node.lineno,
                            )
                        )
            elif (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and node.value == "Idempotency-Key"
            ):
                out.append(
                    Discovered(
                        "idempotency_boundaries", "Idempotency-Key header", str(f.relative_to(repo_root)), getattr(node, "lineno", 0)
                    )
                )
    return out


def discover_provenance_flows(repo_root: Path) -> list[Discovered]:
    """Identifier-seeded. Classes/functions with `provenance` in the
    identifier under `src/` (AST — the NAME, never a docstring)."""
    src = repo_root / "src"
    out: list[Discovered] = []
    for f in _iter_source_files(src):
        tree = _parse(f)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and "provenance" in node.name.lower():
                out.append(Discovered("provenance_flows", node.name, str(f.relative_to(repo_root)), node.lineno))
    return out


# --- the registry --------------------------------------------------------------

CANONICAL_CATEGORIES: dict[str, Callable[[Path], list[Discovered]]] = {
    "api_routes": discover_api_routes,
    "page_routes": discover_page_routes,
    "repository_classes": discover_repository_classes,
    "migrations": discover_migrations,
    "persistent_entities": discover_persistent_entities,
    "audit_events": discover_audit_events,
    "authorization_decisions": discover_authorization_decisions,
    "status_enums": discover_status_enums,
    "provider_adapters": discover_provider_adapters,
    "background_jobs": discover_background_jobs,
    "scheduled_work": discover_scheduled_work,
    "queue_consumers": discover_queue_consumers,
    "cross_service_calls": discover_cross_service_calls,
    "idempotency_boundaries": discover_idempotency_boundaries,
    "provenance_flows": discover_provenance_flows,
}


# --- reachability from api/main.py -------------------------------------------


def _resolve_module_to_file(module: str, src_root: Path) -> Path | None:
    candidate = src_root.joinpath(*module.split("."))
    file_candidate = candidate.with_suffix(".py")
    if file_candidate.is_file():
        return file_candidate
    init_candidate = candidate / "__init__.py"
    if init_candidate.is_file():
        return init_candidate
    return None


def compute_reachable_modules(entry_file: Path, src_root: Path) -> set[str]:
    """AST-walks `import`/`from ... import ...` statements starting from
    `entry_file` (`api/main.py`), resolving each dotted module path to a
    file under `src_root` and recursing — computed, not asserted (fix 02
    §3). Returns the set of reachable file paths, relative to `src_root`
    (e.g. `"enterprise_support_agent/api/repository.py"`). A module that
    doesn't resolve under `src_root` (a third-party import like `fastapi`)
    is simply not added — this only tracks reachability WITHIN the repo's
    own source tree."""
    src_root = src_root.resolve()
    reachable: set[str] = set()
    stack = [entry_file.resolve()]
    while stack:
        current = stack.pop()
        try:
            rel = str(current.relative_to(src_root))
        except ValueError:
            continue
        if rel in reachable:
            continue
        reachable.add(rel)
        if not current.is_file():
            continue
        tree = _parse(current)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                target = _resolve_module_to_file(node.module, src_root)
                if target is not None:
                    stack.append(target)
                # `from package import submodule` (e.g. `from
                # enterprise_support_agent.api.routes import auth`) names a
                # FILE, not an attribute of the package's __init__ — try
                # each imported name as a submodule of `node.module` too, or
                # it's silently missed (only the package's __init__.py would
                # be recorded as reachable, never `auth.py` itself).
                for alias in node.names:
                    submodule_target = _resolve_module_to_file(f"{node.module}.{alias.name}", src_root)
                    if submodule_target is not None:
                        stack.append(submodule_target)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    target = _resolve_module_to_file(alias.name, src_root)
                    if target is not None:
                        stack.append(target)
    return reachable
