"""Frontend route/coverage enumeration for INV-QA-0001.

Mirrors `_discovery.py`'s role for the backend: nothing here names a route or a
spec by hand. `iter_page_routes` walks `frontend/src/app/**/page.tsx` on disk
(the Next.js App Router file-convention IS the route table — there is no
runtime router object to introspect the way FastAPI gives one), so a route
added next phase is discovered the moment its `page.tsx` exists, with no edit
to this file or to a hand-maintained list.

Two judgment calls this module bakes in, both explained where they're used:

1. "Renders persisted data" (`page_renders_persisted_data`) is scoped to the
   page module's OWN transitive local-import closure — it deliberately does
   NOT walk up through `layout.tsx` ancestors, even though
   `(dashboard)/layout.tsx` and `(dashboard)/agents/[agentId]/layout.tsx` both
   call `apiClient` themselves (to render the workspace header / agent
   sidebar). Every dashboard page inherits those, so an ancestor-inclusive
   definition would flag all 33 pages uniformly and stop distinguishing
   anything. The page-module-only definition is what keeps a `ComingNextState`
   page (static copy, no fetch) from being flagged — which it must not be,
   since flagging static pages is exactly the false-positive failure mode
   that kills trust in this check.

2. "Covered" (`route_static_suffix` + `extract_goto_targets`) matches by the
   route's trailing static path segments (e.g. `/build/instructions` for
   `/agents/[agentId]/build/instructions`) appearing inside the ARGUMENT of an
   actually-executed `page.goto(...)` call — not anywhere in spec source. A
   plain substring search over raw file text is satisfied by a route path
   sitting in a comment, inside a `test.skip(...)`/`test.fixme(...)` block
   that never runs, or in any unrelated string literal; none of those prove a
   browser visited the route. `extract_goto_targets` strips comments and
   skipped-test bodies first, then pulls out only `page.goto(...)` call
   arguments, so the corpus it returns is "strings a browser was actually
   driven to." Every dynamic route in this repo is navigated via a runtime
   value spliced into a template literal (`` `${href}/build/instructions` ``),
   never a literal `[agentId]` placeholder — matching the static tail inside
   that argument is what recognises the indirection without requiring the
   caller to resolve `href`.

   Known residual gap, deliberately not solved here: a `page.goto(...)` call
   inside a helper function that itself is never called by any test would
   still count as coverage — that requires call-graph reachability across
   files, which risks new fragility (indirect calls, re-exports) for a case
   this repo doesn't currently have (both navigation helpers in `helpers.ts`,
   `signIn` and `createAgent`, are called by every spec that imports them).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

_IMPORT_RE = re.compile(r"""from\s+["']([^"']+)["']""")
_API_CLIENT_CALL_RE = re.compile(r"\bapiClient\.\w+\(")
_LOCAL_EXTENSIONS = (".tsx", ".ts")
_GOTO_CALL_RE = re.compile(r"\bpage\.goto\s*\(([^)]*)\)")


@dataclass(frozen=True)
class PageRoute:
    page_file: Path
    url_path: str  # e.g. "/agents/[agentId]/build/instructions"


def iter_page_routes(app_dir: Path) -> list[PageRoute]:
    """Every `page.tsx` under `app_dir`, converted to its URL path per the
    Next.js App Router convention: directories are path segments, a
    `(group)` segment is elided (it affects file organization only, never
    the URL), and `[param]` segments are kept literally (routes are matched
    by static suffix, not by resolving the param)."""
    routes = []
    for page_file in sorted(app_dir.rglob("page.tsx")):
        rel_parts = page_file.relative_to(app_dir).parent.parts
        segments = [p for p in rel_parts if not (p.startswith("(") and p.endswith(")"))]
        url_path = "/" + "/".join(segments) if segments else "/"
        routes.append(PageRoute(page_file=page_file, url_path=url_path))
    return routes


def route_static_suffix(url_path: str) -> str:
    """The trailing run of literal (non `[param]`) segments, as a `/`-joined
    path fragment. For an all-static route this is the whole path."""
    segments = [s for s in url_path.split("/") if s]
    tail: list[str] = []
    for segment in reversed(segments):
        if segment.startswith("[") and segment.endswith("]"):
            break
        tail.insert(0, segment)
    return "/" + "/".join(tail)


def _resolve_local_import(spec: str, from_file: Path, src_root: Path) -> Path | None:
    if spec.startswith("@/"):
        base = src_root / spec[len("@/") :]
    elif spec.startswith("."):
        base = (from_file.parent / spec).resolve()
    else:
        return None  # bare specifier: an npm package, not a local file
    if base.is_file():
        return base
    for ext in _LOCAL_EXTENSIONS:
        candidate = base.with_name(base.name + ext)
        if candidate.is_file():
            return candidate
    for ext in _LOCAL_EXTENSIONS:
        candidate = base / f"index{ext}"
        if candidate.is_file():
            return candidate
    return None


def page_renders_persisted_data(page_file: Path, src_root: Path) -> bool:
    """True if `page_file`, or any local file it imports (transitively,
    following only relative/`@/` imports — never into `node_modules` or
    across a `layout.tsx` boundary, since layouts aren't imported, they're
    convention-applied), calls `apiClient.<method>(...)`. See module
    docstring point 1 for why layout ancestors are deliberately excluded."""
    visited: set[Path] = set()
    stack = [page_file]
    while stack:
        current = stack.pop()
        if current in visited:
            continue
        visited.add(current)
        text = current.read_text()
        if _API_CLIENT_CALL_RE.search(text):
            return True
        for spec in _IMPORT_RE.findall(text):
            resolved = _resolve_local_import(spec, current, src_root)
            if resolved is not None and resolved not in visited:
                stack.append(resolved)
    return False


def read_e2e_sources(e2e_dir: Path) -> str:
    chunks = []
    for f in sorted(e2e_dir.rglob("*.ts")):
        if "node_modules" in f.parts:
            continue
        chunks.append(f.read_text())
    return "\n".join(chunks)


def extract_goto_targets(text: str) -> str:
    # RED stub (INV-QA-0001 coverage tightening): does not strip comments or
    # test.skip(...)/test.fixme(...) bodies first, so a route path that only
    # ever appears inside a comment or a disabled test's page.goto(...) call
    # is wrongly returned as "navigated to" — proving the fixture test below
    # actually exercises the gap instead of vacuously passing.
    return "\n".join(_GOTO_CALL_RE.findall(text))


def read_navigable_e2e_targets(e2e_dir: Path) -> str:
    """The concatenated `page.goto(...)` call arguments across every spec
    file — the corpus `_route_is_covered` matches against. See module
    docstring point 2."""
    chunks = []
    for f in sorted(e2e_dir.rglob("*.ts")):
        if "node_modules" in f.parts:
            continue
        chunks.append(extract_goto_targets(f.read_text()))
    return "\n".join(chunks)
