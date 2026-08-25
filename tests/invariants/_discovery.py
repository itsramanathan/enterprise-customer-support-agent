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

from collections.abc import Iterable, Iterator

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
