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
e2e spec.
"""
from __future__ import annotations

from pathlib import Path

from ._frontend_discovery import (
    PageRoute,
    iter_page_routes,
    page_renders_persisted_data,
    read_e2e_sources,
)


def _route_is_covered(url_path: str, e2e_sources: str) -> bool:
    # RED stub (INV-QA-0001 universal proof): deliberately never reports a
    # route as covered, so test_a_data_rendering_page_with_no_covering_spec_is_detected_red
    # below fails until this is implemented for real — proving the RED
    # fixture actually exercises the detection logic instead of vacuously
    # passing.
    return False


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
