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

   Excluding layout ancestors from a PAGE's own check left layouts
   themselves invisible as a class (raised in review): a page fed persisted
   data ONLY through its layout — via context/children, no import edge —
   would never trip a page-scoped check no matter how the layout's own data
   went stale or wrong. `test_every_data_rendering_layout_at_head_has_a_navigated_subtree`
   below checks layouts as their own first-class unit instead of folding
   them back into the page check: `iter_layout_routes` enumerates every
   `layout.tsx` the same way `iter_page_routes` enumerates pages, and a
   layout that calls `apiClient` itself must have SOME route in its subtree
   navigated to by a spec (a layout has no URL of its own to be "covered"
   at directly — it renders on every request under its directory, so any
   navigated descendant route exercises it).

2. "Covered" (`_route_is_covered` below) matches by the route's trailing
   static path segments (`route_static_suffix`, e.g. `/build/instructions`
   for `/agents/[agentId]/build/instructions`) appearing inside the argument
   of an actually-executed `page.goto(...)` call, not anywhere in spec
   source — `read_navigable_e2e_targets` (in `_frontend_discovery.py`) strips
   comments and `test.skip(...)`/`test.fixme(...)` bodies first, so a route
   path sitting in a comment or a disabled test does not count. Every spec in
   `e2e/tests/**` navigates dynamic routes via a runtime value spliced into a
   template literal (`` `${href}/build/instructions` ``), never a literal
   `[agentId]` placeholder — matching the static tail inside the `goto`
   argument is what recognises that indirection without resolving `href`.
   The search is corpus-wide across all of `e2e/tests/**`, not per-spec-file:
   `helpers.ts`'s `signIn` is what actually navigates to `/login` on behalf
   of every spec that calls it, so requiring the literal to live in the same
   file as the `test(...)` block would miss real coverage. This stops short
   of requiring an assertion after the navigation — see
   `_frontend_discovery.py`'s module docstring for the residual gap that
   leaves (an unreachable helper's `page.goto` would still count) and why it
   isn't solved here.

   A route whose LAST segment is dynamic (e.g. `/agents/[agentId]` itself,
   as opposed to `/agents/[agentId]/build/instructions`) has no static tail
   at all — `route_static_suffix` returns `None` for it, and
   `_route_is_covered` fails closed (`False`) rather than matching against
   an empty/`'/'` tail, which a real bug (caught in review) showed matches
   almost any `page.goto(...)` argument by accident. No current
   data-rendering page ends in a dynamic segment, so this doesn't change
   HEAD's result — it exists so the next one that does can't be silently
   exempted from an invariant that claims to be universal.

   The "navigable targets" corpus `_route_is_covered`/
   `_layout_subtree_is_covered` match against is `NavigableTargets`, a
   `NewType` over `str` (in `_frontend_discovery.py`) — not a plain `str`.
   Before this, a since-deleted `read_e2e_sources(e2e_dir) -> str` returned
   raw, unstripped file text with the exact same type as
   `read_navigable_e2e_targets`'s output (also `str` at the time), so
   passing raw sources where the stripped, goto-only corpus belonged
   type-checked and ran, silently reproducing the pre-tightening "path
   string present anywhere" bug (a reviewer hit this by accident and briefly
   concluded the tightening hadn't worked). Deleting the unused raw-sources
   function and giving the real corpus a distinct type makes that
   substitution a mypy error instead of a footgun one call away from the
   canonical path — see `NavigableTargets`'s docstring for the concrete
   before/after.
"""
from __future__ import annotations

from pathlib import Path

from ._frontend_discovery import (
    LayoutRoute,
    NavigableTargets,
    PageRoute,
    extract_goto_targets,
    iter_layout_routes,
    iter_page_routes,
    page_renders_persisted_data,
    read_navigable_e2e_targets,
    route_static_suffix,
)


def _route_is_covered(url_path: str, navigable_targets: NavigableTargets) -> bool:
    # A route whose last segment is dynamic has no static tail to match
    # against (route_static_suffix returns None) — there is nothing this
    # substring-based mechanism can safely check, so it fails closed rather
    # than silently passing. See route_static_suffix's docstring and
    # test_a_fully_dynamic_route_is_not_auto_covered_by_an_unrelated_goto_red.
    suffix = route_static_suffix(url_path)
    if suffix is None:
        return False
    return suffix in navigable_targets


def _layout_subtree_is_covered(
    layout_url_path: str, page_routes: list[PageRoute], navigable_targets: NavigableTargets
) -> bool:
    """A layout has no URL of its own, so "covered" means something
    different than for a page: since a layout renders on EVERY request to a
    route nested under its directory (including its own directory's
    `page.tsx`, if any), a spec navigating to ANY ONE of those routes
    exercises the layout in a live browser render too — it doesn't matter
    whether that particular route itself renders persisted data.
    `layout_url_path == '/'` (the root layout, and any layout directly
    inside a route GROUP like `(dashboard)`, since a group is elided from
    the URL) matches every page route — correct, since such a layout really
    does wrap the entire app."""
    prefix = layout_url_path.rstrip("/") + "/"
    return any(
        (r.url_path == layout_url_path or r.url_path.startswith(prefix)) and _route_is_covered(r.url_path, navigable_targets)
        for r in page_routes
    )


def uncovered_data_rendering_layouts(
    layouts: list[LayoutRoute], page_routes: list[PageRoute], src_root: Path, navigable_targets: NavigableTargets
) -> list[LayoutRoute]:
    """The layout analogue of `uncovered_data_rendering_routes`: a layout
    that calls `apiClient` itself (its OWN import closure — see
    `page_renders_persisted_data`'s docstring on why this deliberately does
    not walk into descendant layouts or pages) with no navigated route
    anywhere in its subtree."""
    return [
        l
        for l in layouts
        if page_renders_persisted_data(l.layout_file, src_root)
        and not _layout_subtree_is_covered(l.url_path, page_routes, navigable_targets)
    ]


def uncovered_data_rendering_routes(
    routes: list[PageRoute], src_root: Path, navigable_targets: NavigableTargets
) -> list[PageRoute]:
    """The check itself, factored out so the RED fixture and the real app
    tree run the identical logic — proving the fixture actually exercises
    what GREEN will rely on, not a look-alike."""
    return [
        r
        for r in routes
        if page_renders_persisted_data(r.page_file, src_root) and not _route_is_covered(r.url_path, navigable_targets)
    ]


_REPO_ROOT = Path(__file__).resolve().parents[2]
_APP_DIR = _REPO_ROOT / "frontend" / "src" / "app"
_SRC_ROOT = _REPO_ROOT / "frontend" / "src"
_E2E_DIR = _REPO_ROOT / "e2e" / "tests"


def test_every_data_rendering_page_at_head_has_a_covering_e2e_spec() -> None:
    routes = iter_page_routes(_APP_DIR)
    navigable_targets = read_navigable_e2e_targets(_E2E_DIR)

    # Non-vacuity floor (.harness/learned/experiences/EXP-0006: this exact
    # shape of silent-empty-pass has broken checks in this repo four times
    # already). If either count drops to (near) zero, the enumeration
    # mechanism itself is broken and must be looked at before trusting a "0
    # violations" result. Verified counts at HEAD: 33 page.tsx files
    # discovered, 4 of them data-rendering, 15 page.goto(...) calls across
    # e2e/tests/**/*.ts.
    assert len(routes) >= 20, f"expected at least 20 page.tsx routes, found {len(routes)}: {[r.url_path for r in routes]}"
    assert len(navigable_targets) >= 100, (
        f"expected a substantial corpus of page.goto(...) call arguments, found only "
        f"{len(navigable_targets)} chars: {navigable_targets!r}. If this dropped near 0, "
        "extract_goto_targets/read_navigable_e2e_targets is broken, not that every e2e spec "
        "stopped navigating anywhere."
    )

    data_pages = [r for r in routes if page_renders_persisted_data(r.page_file, _SRC_ROOT)]
    assert len(data_pages) >= 3, (
        f"expected at least 3 data-rendering pages (apiClient-calling), found {len(data_pages)}: "
        f"{[r.url_path for r in data_pages]}. If this dropped to 0, the apiClient-detection regex "
        "or import resolution is broken, not that the app stopped fetching data."
    )

    violations = uncovered_data_rendering_routes(routes, _SRC_ROOT, navigable_targets)

    assert not violations, (
        "Route(s) that render persisted data (their page.tsx, or a local component/helper it "
        "imports, calls apiClient.<method>(...)) with no covering e2e spec — either no file "
        "under e2e/tests/** contains their static path suffix in a page.goto(...) call, or the "
        "route has NO static suffix at all (its last segment is dynamic, e.g. /agents/[agentId]) "
        "and so cannot be verified by this mechanism until a spec explicitly navigates there. "
        f"Suffixes: {[route_static_suffix(r.url_path) for r in violations]}; routes: "
        f"{[r.url_path for r in violations]}. Add a Playwright spec under e2e/tests/ that "
        "navigates to this route (directly via page.goto, or through a helper that does) and "
        "asserts on what it renders — a typecheck or unit-test pass is not evidence this page "
        "works in a browser."
    )


def test_every_data_rendering_layout_at_head_has_a_navigated_subtree() -> None:
    """Layout analogue of the page test above (raised in review: a page fed
    persisted data only through its layout — no import edge — is invisible
    to the page-only check; excluding layouts from a PAGE's own closure was
    still the right call, so this checks layouts as their own unit instead).
    """
    layouts = iter_layout_routes(_APP_DIR)
    page_routes = iter_page_routes(_APP_DIR)
    navigable_targets = read_navigable_e2e_targets(_E2E_DIR)

    # Non-vacuity floor. Verified counts at HEAD: 8 layout.tsx files
    # discovered, 2 of them data-rendering ((dashboard)/layout.tsx and
    # agents/[agentId]/layout.tsx).
    assert len(layouts) >= 2, f"expected at least 2 layout.tsx files, found {len(layouts)}: {[l.url_path for l in layouts]}"

    data_layouts = [l for l in layouts if page_renders_persisted_data(l.layout_file, _SRC_ROOT)]
    assert len(data_layouts) >= 1, (
        f"expected at least 1 data-rendering layout (apiClient-calling), found {len(data_layouts)}: "
        f"{[l.url_path for l in data_layouts]}. If this dropped to 0, the detection is broken, not "
        "that the dashboard/agent layouts stopped fetching data."
    )

    violations = uncovered_data_rendering_layouts(layouts, page_routes, _SRC_ROOT, navigable_targets)

    assert not violations, (
        "Layout(s) that render persisted data (their layout.tsx, or a local component/helper it "
        "imports, calls apiClient.<method>(...)) with NO route anywhere in their subtree "
        "navigated to by any e2e spec — so the layout (workspace header, agent sidebar, etc.) has "
        f"never actually been rendered in a browser: {[l.url_path for l in violations]}. Add a "
        "Playwright spec that navigates to any route under this layout's directory."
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

    navigable_targets = read_navigable_e2e_targets(e2e_dir)
    violations = uncovered_data_rendering_routes(routes, src_root, navigable_targets)

    assert [r.url_path for r in violations] == ["/uncovered"]


def test_a_route_mentioned_only_in_a_comment_or_skipped_test_is_not_covered_red() -> None:
    """RED case for the coverage-tightening (raised in review: a plain
    substring search over raw e2e source is satisfied by a route path that
    was never actually navigated to). Both directions must hold or the
    tightening just traded false positives for false negatives:
      - commented-out code containing `page.goto("/build/instructions")`
        must NOT count as coverage — nothing runs it.
      - a `page.goto(...)` call inside a `test.skip(...)` body must NOT
        count — the spec that would drive a browser there never executes.
      - the real indirection every live spec in this repo actually uses —
        page.goto with a template literal built from a variable href — MUST
        still count, or the tightening broke real, working coverage.
    """
    commented_out = (
        "// left here as a note, never actually run:\n"
        '// await page.goto("/build/instructions");\n'
    )
    skipped_test = (
        'test.skip("disabled pending backend work", async ({ page }) => {\n'
        '  await page.goto("/build/instructions");\n'
        "});\n"
    )
    real_indirect_navigation = (
        'test("build instructions renders the draft form", async ({ page }) => {\n'
        '  const href = "/agents/abc-123";\n'
        "  await page.goto(`${href}/build/instructions`);\n"
        "});\n"
    )

    assert "/build/instructions" not in extract_goto_targets(commented_out), (
        "a commented-out page.goto(...) call must not be treated as a browser having "
        "navigated there"
    )
    assert "/build/instructions" not in extract_goto_targets(skipped_test), (
        "a page.goto(...) call inside test.skip(...) must not be treated as coverage — "
        "the spec containing it never runs"
    )
    assert "/build/instructions" in extract_goto_targets(real_indirect_navigation), (
        "a real page.goto(`${href}/build/instructions`) call — the exact pattern this "
        "repo's specs use for dynamic routes — must still be recognised as coverage"
    )


def test_a_fully_dynamic_route_is_not_auto_covered_by_an_unrelated_goto_red(tmp_path: Path) -> None:
    """RED case (raised in review): `route_static_suffix` degenerates to
    `'/'` for a route whose LAST segment is dynamic (e.g. `/agents/[agentId]`,
    or `/[a]/[b]`) — there is no trailing static segment to match against.
    `'/'` is a substring of nearly any `page.goto(...)` argument, so such a
    route was UNCONDITIONALLY reported covered no matter what any spec
    actually navigated to. Doesn't bite today (none of the 4 current
    data-rendering pages ends in a dynamic segment), which is exactly why it
    matters: the next one that does would be silently exempt from a check
    that reports itself universal.

    Fixture: a data-rendering page at a fully-dynamic route, with an e2e
    corpus containing only an UNRELATED page.goto(...) call. A real fix must
    still flag this route — matching on a lone `/` is not evidence anything
    navigated here.
    """
    app_dir = tmp_path / "app"
    src_root = tmp_path / "src"
    e2e_dir = tmp_path / "e2e"

    (app_dir / "workspaces" / "[wsId]").mkdir(parents=True)
    (app_dir / "workspaces" / "[wsId]" / "page.tsx").write_text(
        'import { apiClient } from "@/lib/api-client";\n'
        "export default async function Page() { const x = await apiClient.getMe(); return null; }\n"
    )

    (src_root / "lib").mkdir(parents=True)
    (src_root / "lib" / "api-client.ts").write_text("export const apiClient = {};\n")

    e2e_dir.mkdir(parents=True)
    (e2e_dir / "unrelated.spec.ts").write_text(
        'test("x", async ({ page }) => { await page.goto("/completely/unrelated/route"); });\n'
    )

    routes = iter_page_routes(app_dir)
    assert len(routes) == 1 and routes[0].url_path == "/workspaces/[wsId]"  # fixture sanity

    navigable_targets = read_navigable_e2e_targets(e2e_dir)
    violations = uncovered_data_rendering_routes(routes, src_root, navigable_targets)

    assert [r.url_path for r in violations] == ["/workspaces/[wsId]"]


def test_a_data_rendering_layout_with_no_navigated_route_in_its_subtree_is_detected_red(tmp_path: Path) -> None:
    """RED case for layout coverage (raised in review: a page fed persisted
    data only through its LAYOUT — via context/children, no import edge —
    is invisible to the page-only check above; excluding layouts from
    `page_renders_persisted_data`'s import closure was the right call for
    pages, per that function's docstring, but it leaves layouts themselves
    uncovered as a class). A layout has no URL of its own, so "covered"
    means "some route in its subtree was actually navigated to" — not
    "this layout renders persisted data AND is itself a covered route".

    Three fixture layouts exercise the cases that must be discriminated:
      - `covered/layout.tsx`   fetches data, a page IN ITS SUBTREE is
                                navigated to by a spec  -> not flagged
      - `uncovered/layout.tsx` fetches data, NOTHING in its subtree is
                                navigated to             -> flagged
      - `static/layout.tsx`    renders no persisted data at all -> not flagged,
                                regardless of subtree coverage
    """
    app_dir = tmp_path / "app"
    src_root = tmp_path / "src"
    e2e_dir = tmp_path / "e2e"

    for name in ("covered", "uncovered", "static"):
        (app_dir / name).mkdir(parents=True)
        (app_dir / name / "page.tsx").write_text(
            "export default function Page() { return null; }\n"
        )  # a plain static child page — the layout is what's under test, not this page

    (app_dir / "covered" / "layout.tsx").write_text(
        'import { apiClient } from "@/lib/api-client";\n'
        "export default async function Layout({ children }: { children: React.ReactNode }) {\n"
        "  const x = await apiClient.getMe();\n"
        "  return children;\n"
        "}\n"
    )
    (app_dir / "uncovered" / "layout.tsx").write_text(
        'import { apiClient } from "@/lib/api-client";\n'
        "export default async function Layout({ children }: { children: React.ReactNode }) {\n"
        "  const x = await apiClient.getMe();\n"
        "  return children;\n"
        "}\n"
    )
    (app_dir / "static" / "layout.tsx").write_text(
        "export default function Layout({ children }: { children: React.ReactNode }) { return children; }\n"
    )

    (src_root / "lib").mkdir(parents=True)
    (src_root / "lib" / "api-client.ts").write_text("export const apiClient = {};\n")

    e2e_dir.mkdir(parents=True)
    # Navigates into /covered's subtree (its own page.tsx) but nowhere under /uncovered.
    (e2e_dir / "covered.spec.ts").write_text('test("x", async ({ page }) => { await page.goto("/covered"); });\n')

    layouts = iter_layout_routes(app_dir)
    page_routes = iter_page_routes(app_dir)
    assert len(layouts) == 3 and len(page_routes) == 3  # fixture sanity

    navigable_targets = read_navigable_e2e_targets(e2e_dir)
    violations = uncovered_data_rendering_layouts(layouts, page_routes, src_root, navigable_targets)

    assert [l.url_path for l in violations] == ["/uncovered"]


def test_a_raw_str_corpus_cannot_be_substituted_for_navigable_targets() -> None:
    """Proves the footgun fix (raised in review) mechanically instead of by
    prose: `NavigableTargets` exists specifically so that passing a plain
    `str` — raw file text, an f-string, a resurrected `read_e2e_sources` —
    where the extracted, stripped corpus belongs is a mypy error, not merely
    a convention someone has to remember. `NewType` is erased at runtime
    (`NavigableTargets` IS `str` when the program actually executes), so
    this can't be proven by calling the function and checking for a runtime
    TypeError — there isn't one. It can only be proven by asking the type
    checker, which is what this test does: it writes a throwaway probe
    module INSIDE `tests/invariants/` (a real relative import,
    `from ._frontend_discovery import NavigableTargets`, has to resolve for
    the check to mean anything — a probe file elsewhere would silently
    degrade the import to `Any` and this test would pass for the wrong
    reason), runs mypy against it, and deletes it immediately after. A
    positive-control probe (the correctly-typed call) is checked first, so a
    mypy misconfiguration that made everything "pass" would be caught before
    it could produce a false green on the negative case.
    """
    from mypy import api as mypy_api

    probe_path = Path(__file__).parent / "_footgun_probe_generated.py"
    ok_source = (
        "from __future__ import annotations\n"
        "from ._frontend_discovery import NavigableTargets\n"
        "def _wants_navigable_targets(x: NavigableTargets) -> bool:\n"
        "    return len(x) > 0\n"
        "def _ok(t: NavigableTargets) -> None:\n"
        "    _wants_navigable_targets(t)\n"
    )
    footgun_source = (
        "from __future__ import annotations\n"
        "from ._frontend_discovery import NavigableTargets\n"
        "def _wants_navigable_targets(x: NavigableTargets) -> bool:\n"
        "    return len(x) > 0\n"
        "def _footgun(raw: str) -> None:\n"
        "    _wants_navigable_targets(raw)\n"
    )

    try:
        probe_path.write_text(ok_source)
        ok_stdout, _, ok_status = mypy_api.run([str(probe_path)])
        assert ok_status == 0, (
            "positive control failed: a correctly-typed NavigableTargets call was rejected by "
            f"mypy, so the negative case below can't be trusted. mypy output:\n{ok_stdout}"
        )

        probe_path.write_text(footgun_source)
        footgun_stdout, _, footgun_status = mypy_api.run([str(probe_path)])
    finally:
        probe_path.unlink(missing_ok=True)

    assert footgun_status != 0, (
        "expected mypy to reject passing a plain str where NavigableTargets is required "
        f"(the exact footgun raised in review), but it exited 0 — the type distinction is "
        f"decorative, not load-bearing. mypy output:\n{footgun_stdout}"
    )
    assert "NavigableTargets" in footgun_stdout and "incompatible type" in footgun_stdout, (
        f"expected an incompatible-type error naming NavigableTargets, got:\n{footgun_stdout}"
    )
