"""INV-QA-0001 (universal proof): any route that renders persisted data must
have a browser-level assertion, not just typecheck/lint/build/unit-test
coverage.

Why this exists: this repo once shipped a phase where 249 backend tests, 29
frontend unit tests, and 7 happy-path browser tests were all green over a UI
that told users a version was live after they had archived it
(`.harness/learned/experiences/EXP-0002` et al). Green automated gates are
not evidence a user-facing outcome works; only a browser actually rendering
the page is. The invariant's previous proof
(`e2e/tests/agents-list.spec.ts`) was `quantification: per-instance` — one
spec proving one page, with nothing enforcing that the NEXT data-rendering
page anyone adds gets a spec too. This file is the universal proof: it
enumerates every `page.tsx` in the app from disk (never from a hand-written
list — a list someone must remember to update fails the moment they forget),
decides which ones render persisted data, and asserts each has a covering
e2e spec. Two judgment calls this file bakes in, both load-bearing:

1. "Renders persisted data" (`page_renders_persisted_data`, in
   `_frontend_discovery.py`) is scoped to the page module's OWN transitive
   local-import closure — it deliberately does NOT walk up through
   `layout.tsx` ancestors, even though `(dashboard)/layout.tsx` and
   `(dashboard)/agents/[agentId]/layout.tsx` both call `apiClient`
   themselves (to render the workspace header / agent sidebar). Every
   dashboard page inherits those, so an ancestor-inclusive definition would
   flag all 33 pages uniformly and stop distinguishing anything. The
   page-module-only definition is what keeps a `ComingNextState` page
   (static copy, no fetch) from being flagged — which it must not be, since
   flagging static pages is exactly the false-positive failure mode that
   kills trust in this check.

2. "Covered" (`_route_is_covered` below) matches by the route's trailing
   static path segments (`route_static_suffix`, e.g. `/build/instructions`
   for `/agents/[agentId]/build/instructions`), because every spec in
   `e2e/tests/**` navigates dynamic routes via a runtime value spliced into
   a template literal (`` `${href}/build/instructions` ``), never a literal
   `[agentId]` placeholder. Matching the static tail is the only substring
   that can appear verbatim in spec source for a dynamic route. The search
   is corpus-wide across all of `e2e/tests/**`, not per-spec-file:
   `helpers.ts`'s `signIn` is what actually navigates to `/login` on behalf
   of every spec that calls it, so requiring the literal to live in the same
   file as the `test(...)` block would miss real coverage.
"""
from __future__ import annotations

from pathlib import Path

from ._frontend_discovery import (
    PageRoute,
    iter_page_routes,
    page_renders_persisted_data,
    read_e2e_sources,
    route_static_suffix,
)


def _route_is_covered(url_path: str, e2e_sources: str) -> bool:
    return route_static_suffix(url_path) in e2e_sources


def uncovered_data_rendering_routes(
    routes: list[PageRoute], src_root: Path, e2e_sources: str
) -> list[PageRoute]:
    """The check itself, factored out so the RED fixture and the real app
    tree run the identical logic — proving the fixture actually exercises
    what GREEN will rely on, not a look-alike."""
    return [
        r
        for r in routes
        if page_renders_persisted_data(r.page_file, src_root) and not _route_is_covered(r.url_path, e2e_sources)
    ]


_REPO_ROOT = Path(__file__).resolve().parents[2]
_APP_DIR = _REPO_ROOT / "frontend" / "src" / "app"
_SRC_ROOT = _REPO_ROOT / "frontend" / "src"
_E2E_DIR = _REPO_ROOT / "e2e" / "tests"


def test_every_data_rendering_page_at_head_has_a_covering_e2e_spec() -> None:
    routes = iter_page_routes(_APP_DIR)
    e2e_sources = read_e2e_sources(_E2E_DIR)

    # Non-vacuity floor (.harness/learned/experiences/EXP-0006: this exact
    # shape of silent-empty-pass has broken checks in this repo four times
    # already). If either count drops to (near) zero, the enumeration
    # mechanism itself is broken and must be looked at before trusting a "0
    # violations" result. Verified counts at HEAD: 33 page.tsx files
    # discovered, 4 of them data-rendering, e2e/tests/**/*.ts source well
    # over 1000 characters.
    assert len(routes) >= 20, f"expected at least 20 page.tsx routes, found {len(routes)}: {[r.url_path for r in routes]}"
    assert len(e2e_sources) >= 1000, f"expected substantial e2e/tests source, found only {len(e2e_sources)} chars"

    data_pages = [r for r in routes if page_renders_persisted_data(r.page_file, _SRC_ROOT)]
    assert len(data_pages) >= 3, (
        f"expected at least 3 data-rendering pages (apiClient-calling), found {len(data_pages)}: "
        f"{[r.url_path for r in data_pages]}. If this dropped to 0, the apiClient-detection regex "
        "or import resolution is broken, not that the app stopped fetching data."
    )

    violations = uncovered_data_rendering_routes(routes, _SRC_ROOT, e2e_sources)

    assert not violations, (
        "Route(s) that render persisted data (their page.tsx, or a local component/helper it "
        "imports, calls apiClient.<method>(...)) with no covering e2e spec — no file under "
        "e2e/tests/** contains their static path suffix "
        f"({[route_static_suffix(r.url_path) for r in violations]}): "
        f"{[r.url_path for r in violations]}. Add a Playwright spec under e2e/tests/ that "
        "navigates to this route (directly via page.goto, or through a helper that does) and "
        "asserts on what it renders — a typecheck or unit-test pass is not evidence this page "
        "works in a browser."
    )


def test_a_data_rendering_page_with_no_covering_spec_is_detected_red(tmp_path: Path) -> None:
    """RED case, proved on a throwaway fixture tree — never on the real
    app. Three fixture pages exercise the three cases the check must
    discriminate between, or it's decorative:
      - `covered/page.tsx`   fetches data, HAS a covering spec  -> not flagged
      - `uncovered/page.tsx` fetches data, has NO covering spec -> flagged
      - `static/page.tsx`    renders no persisted data at all   -> not flagged
    """
    app_dir = tmp_path / "app"
    src_root = tmp_path / "src"
    e2e_dir = tmp_path / "e2e"

    (app_dir / "covered").mkdir(parents=True)
    (app_dir / "covered" / "page.tsx").write_text(
        'import { apiClient } from "@/lib/api-client";\n'
        "export default async function Page() { const x = await apiClient.getMe(); return null; }\n"
    )
    (app_dir / "uncovered").mkdir(parents=True)
    (app_dir / "uncovered" / "page.tsx").write_text(
        'import { apiClient } from "@/lib/api-client";\n'
        "export default async function Page() { const x = await apiClient.getMe(); return null; }\n"
    )
    (app_dir / "static").mkdir(parents=True)
    (app_dir / "static" / "page.tsx").write_text(
        'import { ComingNextState } from "@/components/states/ComingNextState";\n'
        "export default function Page() { return <ComingNextState />; }\n"
    )

    (src_root / "lib").mkdir(parents=True)
    (src_root / "lib" / "api-client.ts").write_text("export const apiClient = {};\n")
    (src_root / "components" / "states").mkdir(parents=True)
    (src_root / "components" / "states" / "ComingNextState.tsx").write_text(
        "export function ComingNextState() { return null; }\n"
    )

    e2e_dir.mkdir(parents=True)
    (e2e_dir / "covered.spec.ts").write_text('test("x", async ({ page }) => { await page.goto("/covered"); });\n')

    routes = iter_page_routes(app_dir)
    assert len(routes) == 3  # fixture sanity: all three pages actually discovered

    e2e_sources = read_e2e_sources(e2e_dir)
    violations = uncovered_data_rendering_routes(routes, src_root, e2e_sources)

    assert [r.url_path for r in violations] == ["/uncovered"]
