"""TASK-0009 (P2-038): every literal classname a component wears must resolve
to a rule in the frontend's single hand-written stylesheet.

Why this exists (TASK-0009.analysis.yaml): `frontend/src/app/globals.css` is
the ONLY design layer — a hand-written BEM stylesheet with no build-time or
lint-time mechanism binding a component's `className="..."` literal to the
selector that styles it. Nothing in lint, typecheck, vitest, or the browser
suite notices a classname with no matching rule, because functionality is
unaffected — only the rendered page looks bare. This is the same "names
without implementations" shape as fix 16's placeholder detection: a reference
(the classname a consumer relies on) is only as real as the definition it
resolves to (a CSS rule).

Structural-only (no rendering, no DOM) — regex-based discovery over the
`.tsx` source and the stylesheet text, mirroring `_frontend_discovery.py`'s
role for INV-QA-0001. `clsx()` calls, template-literal classnames, and
conditional expressions (`className={...}`) are deliberately excluded per
the stated rule in TASK-0009.analysis.yaml — only literal
`className="..."` string attributes are in scope.

No allowlist: this test asserts EVERY discovered token resolves. A gap fixed
today and a gap introduced tomorrow both fail the same way.
"""
from __future__ import annotations

from pathlib import Path

from tests.invariants._frontend_discovery import (
    extract_css_selector_classes,
    extract_literal_classnames,
    iter_tsx_files,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
FRONTEND_SRC = REPO_ROOT / "frontend" / "src"
GLOBALS_CSS = FRONTEND_SRC / "app" / "globals.css"


def _discover_classnames_by_file() -> dict[Path, set[str]]:
    by_file: dict[Path, set[str]] = {}
    for tsx_file in iter_tsx_files(FRONTEND_SRC):
        tokens = extract_literal_classnames(tsx_file.read_text())
        if tokens:
            by_file[tsx_file] = tokens
    return by_file


def test_discovery_finds_a_meaningful_corpus():
    """structural-only: parses .tsx source text for literal className
    attributes and counts them — calls no application/runtime behaviour, and
    is the fails-closed non-vacuity guard for the resolution test below (its
    behavioural sibling): if the regex-based discovery ever stops matching
    anything (a markup convention change, a moved stylesheet), this test
    fails LOUD instead of the classname-resolution test below silently
    passing with zero tokens checked. Thresholds (>=50 tokens, >=10 files)
    are well under the current corpus — this is a floor, not a target."""
    by_file = _discover_classnames_by_file()
    all_tokens = {token for tokens in by_file.values() for token in tokens}
    assert len(by_file) >= 10, f"expected >=10 files with literal classnames, found {len(by_file)}"
    assert len(all_tokens) >= 50, f"expected >=50 distinct classname tokens, found {len(all_tokens)}"
    assert GLOBALS_CSS.is_file(), f"expected a stylesheet at {GLOBALS_CSS}"


def test_every_literal_classname_resolves_to_a_globals_css_rule():
    """structural-only: text/regex comparison of two static source artifacts
    (the .tsx corpus's classname tokens vs. globals.css's selector tokens) —
    no rendering, no DOM, no application code executed. Paired with
    test_discovery_finds_a_meaningful_corpus above (same module, same
    `_discover_classnames_by_file`/`extract_css_selector_classes` subject) as
    its non-vacuity guard."""
    css_classes = extract_css_selector_classes(GLOBALS_CSS.read_text())
    by_file = _discover_classnames_by_file()

    unresolved_by_file: dict[str, list[str]] = {}
    for tsx_file, tokens in sorted(by_file.items()):
        missing = sorted(tokens - css_classes)
        if missing:
            unresolved_by_file[str(tsx_file.relative_to(REPO_ROOT))] = missing

    if unresolved_by_file:
        lines = ["Classnames with no matching rule in globals.css:"]
        for file_path, missing in sorted(unresolved_by_file.items()):
            lines.append(f"  {file_path}:")
            for token in missing:
                lines.append(f"    .{token}")
        raise AssertionError("\n".join(lines))
