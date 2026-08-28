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
from typing import NewType

_IMPORT_RE = re.compile(r"""from\s+["']([^"']+)["']""")
_API_CLIENT_CALL_RE = re.compile(r"\bapiClient\.\w+\(")
_LOCAL_EXTENSIONS = (".tsx", ".ts")
_GOTO_CALL_RE = re.compile(r"\bpage\.goto\s*\(([^)]*)\)")
_SKIP_BLOCK_START_RE = re.compile(r"\b(?:test|describe|it)\.(?:skip|fixme)\s*\(")


@dataclass(frozen=True)
class PageRoute:
    page_file: Path
    url_path: str  # e.g. "/agents/[agentId]/build/instructions"


@dataclass(frozen=True)
class LayoutRoute:
    layout_file: Path
    url_path: str  # the subtree root this layout wraps, e.g. "/agents/[agentId]"; "/" for the root layout


def _file_to_url_path(file: Path, app_dir: Path) -> str:
    rel_parts = file.relative_to(app_dir).parent.parts
    segments = [p for p in rel_parts if not (p.startswith("(") and p.endswith(")"))]
    return "/" + "/".join(segments) if segments else "/"


def iter_page_routes(app_dir: Path) -> list[PageRoute]:
    """Every `page.tsx` under `app_dir`, converted to its URL path per the
    Next.js App Router convention: directories are path segments, a
    `(group)` segment is elided (it affects file organization only, never
    the URL), and `[param]` segments are kept literally (routes are matched
    by static suffix, not by resolving the param)."""
    return [PageRoute(page_file=f, url_path=_file_to_url_path(f, app_dir)) for f in sorted(app_dir.rglob("page.tsx"))]


def iter_layout_routes(app_dir: Path) -> list[LayoutRoute]:
    """Every `layout.tsx` under `app_dir`, converted to the URL path of the
    subtree it wraps (same convention as `iter_page_routes`). A layout has
    no page of its own — its `url_path` is the root of everything nested
    under its directory, including that directory's own `page.tsx` if one
    exists."""
    return [
        LayoutRoute(layout_file=f, url_path=_file_to_url_path(f, app_dir)) for f in sorted(app_dir.rglob("layout.tsx"))
    ]


def route_static_suffix(url_path: str) -> str | None:
    """The trailing run of literal (non `[param]`) segments, as a `/`-joined
    path fragment. For an all-static route this is the whole path.

    Returns `None` when the route's LAST segment is dynamic (e.g.
    `/agents/[agentId]`, or `/[a]/[b]`) — there is no static tail at all in
    that case, and treating the resulting empty tail as the path `'/'` was a
    real bug (found in review): `'/'` is a substring of nearly every
    `page.goto(...)` argument, so such a route was unconditionally reported
    covered regardless of what any spec actually navigated to. `None` forces
    callers to fail closed instead — see `_route_is_covered` in
    `test_page_routes_have_browser_coverage.py`."""
    segments = [s for s in url_path.split("/") if s]
    tail: list[str] = []
    for segment in reversed(segments):
        if segment.startswith("[") and segment.endswith("]"):
            break
        tail.insert(0, segment)
    if not tail:
        return None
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


def page_renders_persisted_data(source_file: Path, src_root: Path) -> bool:
    """True if `source_file`, or any local file it imports (transitively,
    following only relative/`@/` imports — never into `node_modules` or
    across a `layout.tsx` boundary, since layouts aren't imported, they're
    convention-applied), calls `apiClient.<method>(...)`. See module
    docstring point 1 for why layout ANCESTORS are deliberately excluded
    when this is called with a `page.tsx`. The check itself is generic over
    any single `.tsx` entry point — it's also called with a `layout.tsx`
    directly (a layout's OWN `apiClient` calls, e.g. `(dashboard)/layout.tsx`
    rendering the workspace header) to check the layout as its own unit; see
    `iter_layout_routes` and the layout-coverage test."""
    visited: set[Path] = set()
    stack = [source_file]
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


def _strip_comments(text: str) -> str:
    """Removes `/* ... */` and `// ...` comments, so a `page.goto(...)` call
    only present as commented-out code can't satisfy coverage.

    String/template-literal aware: a `//` or `/* ... */` sequence sitting
    inside a `'...'`/`"..."`/`` `...` `` literal is left untouched. The old
    version was a plain regex pair and claimed that was safe because "no
    e2e spec's string/template literals contain `//`" — false at HEAD:
    `e2e/tests/agents-pagination.spec.ts` and
    `e2e/tests/fixture-disposal.spec.ts` both contain
    `?? "http://localhost:8000"`. The naive `_LINE_COMMENT_RE` matched
    `//localhost:8000"` as a line comment and stripped it, leaving an
    UNTERMINATED string literal — everything after it in the file then
    read as "inside a string" to any downstream consumer that tracks quote
    state (found via `tools.harness._assertions`'s TS tokenizer, which
    depends on this function: both real spec files produced an empty
    assertion inventory even though each has real `test(...)`/`expect(...)`
    blocks). See tests/harness/test_frontend_discovery_string_safety.py."""
    out = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c in ("'", '"', "`"):
            quote = c
            j = i + 1
            while j < n:
                if text[j] == "\\" and j + 1 < n:
                    j += 2
                    continue
                if text[j] == quote:
                    j += 1
                    break
                j += 1
            out.append(text[i:j])
            i = j
            continue
        if text[i : i + 2] == "/*":
            end = text.find("*/", i + 2)
            i = n if end == -1 else end + 2
            continue
        if text[i : i + 2] == "//":
            nl = text.find("\n", i)
            i = n if nl == -1 else nl  # stop at (not past) the newline, same as the old regex
            continue
        out.append(c)
        i += 1
    return "".join(out)


def _strip_skipped_blocks(text: str) -> str:
    """Removes the full body of every `test.skip(...)`, `test.fixme(...)`,
    `describe.skip(...)`, or `it.skip(...)`/`it.fixme(...)` call — a
    `page.goto(...)` reachable only from a disabled test never actually
    runs, so it isn't coverage. Finds each call's matching closing `)` by
    counting parens from the opening one; this repo's specs never put an
    unbalanced paren inside a string/template literal, so counting every
    `(`/`)` in the body (not just ones outside strings) is safe here."""
    out = []
    i = 0
    for m in _SKIP_BLOCK_START_RE.finditer(text):
        if m.start() < i:
            continue  # nested inside a block already excised below
        out.append(text[i : m.start()])
        depth = 1
        j = m.end()  # just past the call's opening "("
        while j < len(text) and depth > 0:
            if text[j] == "(":
                depth += 1
            elif text[j] == ")":
                depth -= 1
            j += 1
        i = j
    out.append(text[i:])
    return "".join(out)


def extract_goto_targets(text: str) -> str:
    cleaned = _strip_skipped_blocks(_strip_comments(text))
    return "\n".join(_GOTO_CALL_RE.findall(cleaned))


# A distinct nominal type, not a `str` alias (raised in review): before this,
# both this function and a since-deleted `read_e2e_sources(e2e_dir) -> str`
# returned plain `str`, so the coverage checker's `navigable_targets: str`
# parameter accepted either one — passing raw, unstripped e2e source where
# the extracted-and-stripped corpus belonged type-checked, ran, and silently
# reproduced the exact "path string present anywhere" bug the coverage
# tightening removed. `NewType` makes that substitution a mypy error: a
# plain `str` (from `Path.read_text()`, an f-string, anything) can no longer
# be passed where `NavigableTargets` is expected without an explicit,
# visible `NavigableTargets(...)` cast — the mistake has to be deliberate to
# compile, not merely avoided by remembering to call the right function.
NavigableTargets = NewType("NavigableTargets", str)


_LITERAL_CLASSNAME_RE = re.compile(r'className="([^"]*)"')
_CSS_RULE_HEAD_RE = re.compile(r"([^{}]+)\{")
_CSS_CLASS_TOKEN_RE = re.compile(r"\.([A-Za-z_][\w-]*)")
_CSS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)


def iter_tsx_files(src_dir: Path) -> list[Path]:
    """Every `.tsx` file under `src_dir`, for the classname-coverage scan
    (TASK-0009). Sorted for deterministic failure-listing order."""
    return sorted(src_dir.rglob("*.tsx"))


def extract_literal_classnames(text: str) -> set[str]:
    """Every token appearing in a LITERAL `className="..."` attribute value.
    Deliberately excludes `className={...}` (clsx calls, template literals,
    conditional expressions) — those are not the string-literal shape this
    invariant reasons about; see TASK-0009.analysis.yaml's stated exclusion."""
    tokens: set[str] = set()
    for match in _LITERAL_CLASSNAME_RE.finditer(text):
        tokens.update(match.group(1).split())
    return tokens


def extract_css_selector_classes(css_text: str) -> set[str]:
    """Every `.token` appearing in SELECTOR position (the text preceding a
    `{`) across `css_text` — never inside a declaration block (a `.token`-
    looking string inside a property value, e.g. a url() or content string,
    is not a rule and must not count as one). Comments are stripped first so
    a commented-out selector can't satisfy resolution."""
    cleaned = _CSS_COMMENT_RE.sub("", css_text)
    classes: set[str] = set()
    for head in _CSS_RULE_HEAD_RE.findall(cleaned):
        # Skip at-rule bodies like `@keyframes spin` / `@media (...)` headers —
        # they have no leading `.` token themselves, but harmless either way
        # since _CSS_CLASS_TOKEN_RE only pulls text after a literal ".".
        classes.update(_CSS_CLASS_TOKEN_RE.findall(head))
    return classes


def read_navigable_e2e_targets(e2e_dir: Path) -> NavigableTargets:
    """The concatenated `page.goto(...)` call arguments across every spec
    file — the ONLY corpus `_route_is_covered` accepts. See module
    docstring point 2."""
    chunks = []
    for f in sorted(e2e_dir.rglob("*.ts")):
        if "node_modules" in f.parts:
            continue
        chunks.append(extract_goto_targets(f.read_text()))
    return NavigableTargets("\n".join(chunks))
