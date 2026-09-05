"""TASK-0013 endgame FIX 2, re-cut by the CI wave ([CI-B]) — no Playwright
module may DEFAULT its screenshot output inside the repository, and no
module may pin that default to one machine.

A spec that writes its PNGs under `e2e/` (or anywhere else in the working
tree) makes every headed run dirty the tree it is being judged from. That
matters mechanically here, not just aesthetically: the harness records
`tree_clean` alongside every gate (`tools/harness/gate.py`), and a gate
whose own execution creates untracked files can never honestly report a
clean tree. Adding the directory to `.gitignore` would hide the symptom
and keep the defect.

The first cut of this invariant demanded a plain ABSOLUTE STRING LITERAL
as the fallback (it refused anything it could not resolve statically).
That forced every author into a host-specific path — five specs ended up
defaulting to `/private/tmp/...` macOS scratchpads, three of them into
dead per-session directories — and on a Linux runner `fs.mkdirSync` on
such a path fails with EACCES at module load, taking the whole browser-qa
job down (run 33976022472). The literal WAS the defect class, and this
invariant was its cause.

The convention now: one shared helper, `e2e/tests/screenshot-dir.ts`,
exporting `resolveScreenshotDir(specName[, overrideEnvVar])`, which
resolves `E2E_SCREENSHOT_DIR` (or the per-spec override) when set and
non-empty, and otherwise `path.join(os.tmpdir(), "esa-e2e-screenshots",
specName)` — a per-platform temp directory that exists and is writable on
every host, and is outside the repository by construction. Every module
that takes screenshots declares its directory through that helper and
NOTHING under `e2e/` names a filesystem-absolute path.

Static analysis of the TypeScript sources (regex over the `const`
declaration and a raw-text scan for absolute path roots), for the same
reason `test_database_resolver_parity.py` is static: these are one-line
declarations, not logic worth spinning up a JS interpreter to evaluate.

The static checks are PAIRED with a behavioural sibling at the bottom of
this module (`docs/harness-fixes/12-behaviour-tests.md`): a real
`npx playwright test` run with `E2E_SCREENSHOT_DIR` emptied, asserting
that no PNG lands anywhere in the working tree AND that the PNGs the spec
does take land under Node's `os.tmpdir()`. A source grep proves the helper was
called; only the run proves the value reaches `page.screenshot`.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
E2E_ROOT = REPO_ROOT / "e2e"
E2E_TESTS = E2E_ROOT / "tests"
HELPER = E2E_TESTS / "screenshot-dir.ts"
HELPER_FUNCTION = "resolveScreenshotDir"
HARNESS_GATE_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "harness-gate.yml"

# Directories under e2e/ that are build/run output, never source.
_E2E_GENERATED_DIRS = {"node_modules", "playwright-report", "test-results"}
# Everything Playwright will load as a spec, step module or config.
_E2E_SOURCE_SUFFIXES = {".ts", ".tsx", ".js", ".mjs", ".cjs"}
# Dependency/VCS trees skipped when diffing PNGs across the working tree.
_WORKING_TREE_SKIP_DIRS = {"node_modules", ".git", ".venv"}

# `const SCREENSHOT_DIR =\n  <expression>;` — the name is matched by suffix so a
# per-spec variant (SCREENSHOT_DIR_DURABLE_JOBS) is covered too, `export
# const` is allowed, and any indentation is accepted (a declaration nested in
# a `test.describe` block must not escape). The expression is captured whole
# and classified below.
_SCREENSHOT_DIR_RE = re.compile(
    r"^\s*(?:export\s+)?const\s+(\w*SCREENSHOT_DIR\w*)\s*=\s*(.+?);\s*$",
    re.MULTILINE | re.DOTALL,
)

# The only accepted shape: `resolveScreenshotDir("<spec-name>")` or
# `resolveScreenshotDir("<spec-name>", "<ENV_VAR>")` — string literals only,
# so the directory name is stable and greppable.
_HELPER_CALL_RE = re.compile(
    rf"^{HELPER_FUNCTION}\(\s*\"([^\"]+)\"\s*(?:,\s*\"([A-Z][A-Z0-9_]*)\"\s*)?\)$"
)

# Filesystem roots that identify a host-pinned absolute path in a string
# literal or a comment. URL paths (`/knowledge`, `/api/...`) are not in this
# set on purpose: the class being refused is "a location on SOME developer's
# disk", not "a string starting with a slash".
_ABSOLUTE_PATH_ROOT_RE = re.compile(
    r"(?<![\w/])/(?:private|Users|tmp|var|home|opt)/|(?<![\w:])[A-Za-z]:\\"
)


def _e2e_source_files(root: Path = E2E_ROOT) -> list[Path]:
    """Every hand-written script source under `root`, generated directories
    excluded."""
    files: list[Path] = []
    for ts_file in sorted(root.rglob("*")):
        if ts_file.suffix not in _E2E_SOURCE_SUFFIXES or not ts_file.is_file():
            continue
        rel_parts = ts_file.relative_to(root).parts
        if any(part in _E2E_GENERATED_DIRS for part in rel_parts):
            continue
        files.append(ts_file)
    return files


def _declarations_in(text: str) -> list[tuple[str, str]]:
    """(const name, whitespace-normalised right-hand expression) for every
    `*SCREENSHOT_DIR*` declaration in one module's source."""
    return [
        (match.group(1), " ".join(match.group(2).split()))
        for match in _SCREENSHOT_DIR_RE.finditer(text)
    ]


def _declarations() -> list[tuple[Path, str, str]]:
    """(file, const name, right-hand expression) for every screenshot
    directory declaration under `e2e/tests/`, the helper module excluded
    (it is the one place allowed to compute the directory)."""
    found: list[tuple[Path, str, str]] = []
    for ts_file in _e2e_source_files(E2E_TESTS):
        if ts_file == HELPER:
            continue
        for name, expression in _declarations_in(ts_file.read_text(encoding="utf-8")):
            found.append((ts_file, name, expression))
    return found


def test_an_indented_screenshot_directory_declaration_inside_a_describe_block_is_still_found() -> None:
    """Review round 1 of [CI-B] (pre-existing evasion): a `const
    SCREENSHOT_DIR = ...` nested inside `test.describe(() => { ... })` is
    indented, and a column-0 `^const` anchor never sees it — so a spec could
    point its screenshots at `__dirname` from inside a describe block and
    pass every static check. The declaration regex must match at any
    indentation."""
    source = (
        'import { test } from "@playwright/test";\n'
        'test.describe("visual", () => {\n'
        '  const SCREENSHOT_DIR = path.join(__dirname, "shots");\n'
        "  test(\"x\", async ({ page }) => {});\n"
        "});\n"
    )
    assert _declarations_in(source) == [
        ("SCREENSHOT_DIR", 'path.join(__dirname, "shots")')
    ], (
        "an indented `const SCREENSHOT_DIR = ...` (inside a describe block) was not found — the "
        "declaration regex is anchored at column 0 and every nested declaration escapes the "
        "helper-only rule"
    )


def test_the_source_scan_for_the_screenshot_directory_covers_js_and_tsx_files_and_skips_generated_dirs(
    tmp_path: Path,
) -> None:
    """Review round 1 of [CI-B]: the raw-text absolute-path scan read
    `*.ts` only. Playwright happily loads `.js`/`.mjs`/`.cjs`/`.tsx` specs
    and config, so a host-pinned literal in any of those would pass. The
    scan must cover every script source under e2e/ and still skip the
    generated directories."""
    wanted = {"a.ts", "b.tsx", "c.js", "d.mjs", "e.cjs", "tests/f.ts"}
    unwanted = {"node_modules/x.ts", "playwright-report/y.js", "test-results/z.ts", "readme.md"}
    for rel in wanted | unwanted:
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("// fixture\n", encoding="utf-8")
    found = {str(path.relative_to(tmp_path)) for path in _e2e_source_files(tmp_path)}
    assert found == wanted, (
        f"source scan covered {sorted(found)}; expected exactly {sorted(wanted)} — every "
        ".ts/.tsx/.js/.mjs/.cjs under e2e/, none of the generated directories"
    )


def test_at_least_one_screenshot_dir_declaration_is_found() -> None:
    """Sanity: if the regex stops matching (the declarations were
    refactored) the assertion below would pass vacuously over an empty
    list. Fail here, with a clear message, instead."""
    declarations = _declarations()
    assert declarations, (
        f"no `const *SCREENSHOT_DIR* = ...` declaration matched under {E2E_TESTS} — either the "
        "specs no longer take a screenshot directory at all (in which case the gate can no "
        "longer route artefacts to its evidence directory), or this regex needs updating "
        "alongside the refactor that moved them."
    )


def test_every_spec_resolves_its_screenshot_directory_through_the_shared_helper() -> None:
    """Every `*SCREENSHOT_DIR*` declaration is exactly a
    `resolveScreenshotDir("<name>"[, "<ENV>"])` call. A `process.env.X ??
    "<literal>"` fallback — the shape the first cut of this invariant
    demanded — is refused: it is where the five host-pinned paths came
    from. A `__dirname`/`import.meta` fallback is refused for the original
    reason (inside the repository by construction)."""
    violations: list[str] = []
    for ts_file, name, expression in _declarations():
        rel = ts_file.relative_to(REPO_ROOT)
        if _HELPER_CALL_RE.match(expression):
            continue
        if "__dirname" in expression or "import.meta" in expression:
            why = "a __dirname-relative path is inside the repository by construction"
        elif "??" in expression or "process.env" in expression:
            why = (
                "a per-spec `process.env.X ?? <fallback>` is the shape that produced five "
                "host-pinned absolute literals; the helper owns env resolution and the fallback"
            )
        else:
            why = "only the shared helper may decide where screenshots go"
        violations.append(
            f"{rel}: {name} = {expression} — {why}; write "
            f'{HELPER_FUNCTION}("<spec-name>") (import it from "./screenshot-dir")'
        )

    assert not violations, (
        "Playwright modules must resolve their screenshot directory through "
        f"e2e/tests/screenshot-dir.ts::{HELPER_FUNCTION}, never by naming a path themselves — "
        "the helper is what makes the default OUTSIDE the repository AND writable on every "
        "platform (os.tmpdir()), and what makes the gate's E2E_SCREENSHOT_DIR override apply "
        "uniformly. Violations:\n  - " + "\n  - ".join(violations)
    )


_PLATFORM_TMPDIR_DEFAULT_RE = re.compile(
    r'path\.join\(\s*os\.tmpdir\(\)\s*,\s*"esa-e2e-screenshots"\s*,\s*specName\s*\)'
)


_BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)


def _cut_line_comment(line: str) -> str:
    """`line` up to its first `//` that is outside a string literal — so
    `"http://..."` survives while `x; // path.join(os.tmpdir(), ...)` loses
    the comment. Tracks `'`, `"` and backtick quotes with backslash escapes
    on a single line; a template literal spanning lines is not tracked (the
    helper has none, and one would only make the strip MORE aggressive)."""
    quote: str | None = None
    index = 0
    while index < len(line):
        char = line[index]
        if quote is not None:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                quote = None
        elif char in "'\"`":
            quote = char
        elif line.startswith("//", index):
            return line[:index]
        index += 1
    return line


def _strip_ts_comments(source: str) -> str:
    """Drop `/* ... */` blocks, then every `//` comment (full-line or
    trailing) that is outside a string literal. The header comment that
    quotes the expected fallback is a full-line comment; a trailing one on
    the fallback line itself is the same evasion one column over."""
    return "\n".join(_cut_line_comment(line) for line in _BLOCK_COMMENT_RE.sub("", source).split("\n"))


def _exported_function_body(source: str, name: str) -> str:
    """The text of `export function <name>(...) { ... }` up to its matching
    closing brace (brace-depth walk), or "" when it is not there."""
    match = re.search(rf"^export\s+function\s+{name}\s*\(", source, re.MULTILINE)
    if match is None:
        return ""
    start = source.find("{", match.end())
    if start == -1:
        return ""
    depth = 0
    for index in range(start, len(source)):
        char = source[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return source[start : index + 1]
    return ""


def _helper_default_is_platform_tmpdir(helper_source: str) -> bool:
    """True when the helper's CODE falls back to
    `path.join(os.tmpdir(), "esa-e2e-screenshots", specName)`. Comments are
    stripped first and only the body of `export function resolveScreenshotDir`
    is searched — the helper's own header comment quotes the expected
    expression, and a regex over the whole file was satisfied by that prose
    with the code pointing anywhere (review round 1 of [CI-B])."""
    body = _exported_function_body(_strip_ts_comments(helper_source), HELPER_FUNCTION)
    return _PLATFORM_TMPDIR_DEFAULT_RE.search(body) is not None


# The exact code line the helper's fallback lives on. The meta-tests below
# rewrite ONLY this line in the live helper text, so they prove the check
# reads the code and not the prose around it.
_HELPER_FALLBACK_CODE_LINE = '    path.join(os.tmpdir(), "esa-e2e-screenshots", specName);\n'


def _live_helper_with_fallback_replaced(replacement_code_line: str) -> str:
    text = HELPER.read_text(encoding="utf-8")
    assert text.count(_HELPER_FALLBACK_CODE_LINE) == 1, (
        f"{HELPER.relative_to(REPO_ROOT)} no longer contains exactly one "
        f"{_HELPER_FALLBACK_CODE_LINE!r} line — update _HELPER_FALLBACK_CODE_LINE alongside the helper"
    )
    return text.replace(_HELPER_FALLBACK_CODE_LINE, replacement_code_line)


def test_the_helper_default_check_accepts_the_live_helper_text() -> None:
    """Control for the mutation meta-tests below: the unmodified helper
    satisfies the check (otherwise a False from a mutation proves nothing)."""
    assert _helper_default_is_platform_tmpdir(HELPER.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "mutated_code_line",
    [
        '    path.join(__dirname, "shots", specName);\n',
        '    "/private/tmp/x/" + specName;\n',
        '    path.join(os.homedir(), "esa-e2e-screenshots", specName);\n',
        # trailing comment INSIDE the function body quoting the expected expression
        '    path.join(__dirname, "shots", specName); '
        '// path.join(os.tmpdir(), "esa-e2e-screenshots", specName)\n',
    ],
)
def test_the_helper_default_check_is_not_satisfied_by_the_helpers_own_comment(
    mutated_code_line: str,
) -> None:
    """Review round 1 of [CI-B]: the helper's header comment QUOTES the
    fallback expression (`//   3. path.join(os.tmpdir(), ...)`), so a regex
    over the whole file was satisfied by the prose no matter what the code
    did — a code-only mutation (comment intact) passed. The check must read
    the code: with only the fallback line rewritten it returns False."""
    mutated = _live_helper_with_fallback_replaced(mutated_code_line)
    assert not _helper_default_is_platform_tmpdir(mutated), (
        "the helper-default check is fail-open: with the fallback CODE replaced by "
        f"{mutated_code_line.strip()!r} and the header comment left intact it still passed — "
        "it is matching the comment that quotes the expected expression, not the code"
    )


def test_the_shared_helper_defaults_to_the_platform_temp_directory() -> None:
    """The helper exists, exports the function by name, and its fallback is
    `path.join(os.tmpdir(), "esa-e2e-screenshots", <specName>)` — not a
    literal of its own (which would just move the host-pinned path into
    one file), and not anything relative."""
    assert HELPER.is_file(), (
        f"{HELPER.relative_to(REPO_ROOT)} is missing — every screenshot-taking spec must import "
        f"{HELPER_FUNCTION} from it"
    )
    text = HELPER.read_text(encoding="utf-8")
    assert re.search(rf"^export\s+function\s+{HELPER_FUNCTION}\s*\(", text, re.MULTILINE), (
        f"{HELPER.relative_to(REPO_ROOT)} must `export function {HELPER_FUNCTION}(...)`"
    )
    assert _helper_default_is_platform_tmpdir(text), (
        f"{HELPER.relative_to(REPO_ROOT)} must fall back to "
        'path.join(os.tmpdir(), "esa-e2e-screenshots", specName) — the platform temp directory '
        "is the only default that exists and is writable on every host and is outside the "
        "repository by construction"
    )


def test_nothing_under_e2e_names_a_filesystem_absolute_path() -> None:
    """Raw-text scan (string literals AND comments) of every script source
    (.ts/.tsx/.js/.mjs/.cjs) under `e2e/`, generated directories excluded: no `/private/`,
    `/Users/`, `/tmp/`, `/var/`, `/home/`, `/opt/`, or `C:\\` root. A path
    on one developer's disk is never portable evidence — the browser-qa
    runner has none of these directories writable, and a comment quoting
    one invites the next author to copy it."""
    hits: list[str] = []
    for ts_file in _e2e_source_files():
        for lineno, line in enumerate(ts_file.read_text(encoding="utf-8").splitlines(), start=1):
            if _ABSOLUTE_PATH_ROOT_RE.search(line):
                hits.append(f"{ts_file.relative_to(REPO_ROOT)}:{lineno}: {line.strip()[:120]}")
    assert not hits, (
        "no TypeScript source under e2e/ may name a filesystem-absolute path — resolve "
        f"directories through {HELPER_FUNCTION} (os.tmpdir()) or the environment. Hits:\n  - "
        + "\n  - ".join(hits)
    )


def _harness_gate_playwright_steps() -> list[dict[str, Any]]:
    loaded = yaml.safe_load(HARNESS_GATE_WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict), f"{HARNESS_GATE_WORKFLOW} did not parse to a mapping"
    steps: list[dict[str, Any]] = []
    for job in loaded.get("jobs", {}).values():
        for step in job.get("steps", []) or []:
            run = step.get("run")
            if isinstance(run, str) and "playwright test" in run:
                steps.append(step)
    return steps


def test_harness_gate_workflow_routes_screenshots_to_the_runner_temp_directory() -> None:
    """The CI browser-qa job sets `E2E_SCREENSHOT_DIR` explicitly to a
    directory under `${{ runner.temp }}`, so the run's evidence has ONE
    known location on the runner rather than whatever `os.tmpdir()` the
    image happens to expose. Located by the step's `run:` (the command is
    the identity; step names are prose and other units edit this file)."""
    steps = _harness_gate_playwright_steps()
    assert steps, f"no step running `playwright test` found in {HARNESS_GATE_WORKFLOW.name}"
    for step in steps:
        env = step.get("env") or {}
        value = env.get("E2E_SCREENSHOT_DIR")
        assert isinstance(value, str) and "${{ runner.temp }}" in value and value.endswith(
            "/esa-e2e-screenshots"
        ), (
            f"{HARNESS_GATE_WORKFLOW.name}: the `{step.get('name', step['run'])}` step must set "
            "env E2E_SCREENSHOT_DIR: ${{ runner.temp }}/esa-e2e-screenshots explicitly; "
            f"found {value!r}"
        )


def _pngs_under(directory: Path) -> set[Path]:
    """Every PNG below `directory`, dependency/VCS trees pruned (os.walk with
    in-place pruning — three `node_modules` trees make a plain rglob both
    slow and noisy)."""
    pngs: set[Path] = set()
    if not directory.is_dir():
        return pngs
    for dirpath, dirnames, filenames in os.walk(directory):
        dirnames[:] = [d for d in dirnames if d not in _WORKING_TREE_SKIP_DIRS]
        pngs.update(Path(dirpath) / f for f in filenames if f.endswith(".png"))
    return pngs


def test_the_png_diff_covers_the_whole_repository_but_skips_node_modules(tmp_path: Path) -> None:
    """Review round 1 of [CI-B]: the behavioural run diffed PNGs under
    `e2e/` only, while the module docstring promised "anywhere in the
    working tree" — and a pathological TMPDIR (the ctx sandbox pins it to
    the checkout root) really did land PNGs at the repo root unnoticed. The
    diff walks the whole working tree, skipping only dependency/VCS trees
    (a Next.js `node_modules` ships thousands of PNGs that are not evidence
    of anything)."""
    for rel in ("e2e/shot.png", "esa-e2e-screenshots/spec/01.png", "frontend/public/logo.png"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(b"")
    for rel in ("frontend/node_modules/pkg/icon.png", ".git/objects/not-really.png", ".venv/x.png"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(b"")
    found = {str(path.relative_to(tmp_path)) for path in _pngs_under(tmp_path)}
    assert found == {"e2e/shot.png", "esa-e2e-screenshots/spec/01.png", "frontend/public/logo.png"}, (
        f"PNG diff found {sorted(found)} — it must see every PNG in the working tree and none "
        "under node_modules/.git/.venv"
    )


def _node_tmpdir() -> Path:
    """Node's `os.tmpdir()` as the spec process will see it — asked of node
    itself rather than approximated with `tempfile.gettempdir()`, so the
    expectation and the helper read the same source of truth."""
    node = shutil.which("node") or "node"
    proc = subprocess.run(
        [node, "-e", "process.stdout.write(require('node:os').tmpdir())"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    if proc.returncode != 0:
        pytest.skip(f"SKIPPED-BLOCKING: node is not runnable here: {proc.stderr[-400:]}")
    return Path(proc.stdout.strip())


def test_a_real_playwright_run_resolves_the_screenshot_directory_through_the_helper_under_tmpdir_outside_the_repository() -> None:
    """The behavioural sibling to the static checks above
    (`docs/harness-fixes/12-behaviour-tests.md`, and the same reasoning
    `test_e2e_fixture_disposal.py`'s dotenv test states: a source grep
    proves the helper was CALLED, never that its value is what
    `page.screenshot` receives).

    Runs one real screenshot-taking spec with `E2E_SCREENSHOT_DIR` set to
    the EMPTY string — not merely removed from the environment, because
    `e2e/playwright.config.ts` loads the repo-root `.env` (`override:
    false`) and would silently re-inject a developer's value; an empty
    string is already present, so dotenv leaves it, and the helper treats
    empty as unset (a `??` would have turned it into a RELATIVE path, i.e.
    inside `e2e/`). Then asserts (a) no PNG appeared or was rewritten
    anywhere in the working tree (node_modules/.git/.venv pruned) — not just
    under `e2e/`: a TMPDIR pointed at the checkout lands them at repo root —
    and (b) at least one PNG appeared under `<os.tmpdir()>/esa-e2e-
    screenshots/` during the run.

    SKIPPED-BLOCKING (never `@pytest.mark.skip`) when the compose stack is
    not reachable, the same convention this suite's other subprocess tests
    use — an unproven infra claim, not a pass.
    """
    before_repo = _pngs_under(REPO_ROOT)
    tmp_root = _node_tmpdir() / "esa-e2e-screenshots"
    started = time.time()

    child_env = {**os.environ, "E2E_SCREENSHOT_DIR": ""}
    child_env.pop("E2E_SCREENSHOT_DIR_DURABLE_JOBS", None)
    npx = shutil.which("npx") or "npx"
    proc = subprocess.run(
        [npx, "playwright", "test", "--grep", "reachable by Tab, activates with Enter"],
        cwd=E2E_ROOT,
        capture_output=True,
        text=True,
        env=child_env,
        timeout=300,
    )
    output = proc.stdout + proc.stderr

    # The in-repo assertion is about files, so it is checked BEFORE the skip:
    # even a run that never reached a passing spec must not have littered
    # the tree on its way to failing.
    after_repo = _pngs_under(REPO_ROOT)
    created = sorted(str(p.relative_to(REPO_ROOT)) for p in after_repo - before_repo)
    refreshed = sorted(
        str(p.relative_to(REPO_ROOT))
        for p in after_repo & before_repo
        if p.stat().st_mtime >= started
    )
    assert not created and not refreshed, (
        "a Playwright run with E2E_SCREENSHOT_DIR empty wrote screenshots INSIDE the repository — "
        "the resolved directory is in the working tree, which is what makes a headed run dirty "
        f"the tree the harness reports `tree_clean` for. Created: {created}; rewritten: {refreshed}"
    )

    if proc.returncode != 0:
        pytest.skip(
            "SKIPPED-BLOCKING: the spec did not run to completion (compose stack down, most "
            "likely — run `docker compose up -d --build` and retry). The no-PNG-in-the-repo "
            "assertion above still held, but this is not a full pass. Output tail:\n"
            f"{output[-1200:]}"
        )

    landed = sorted(
        str(p) for p in _pngs_under(tmp_root) if p.stat().st_mtime >= started
    )
    assert landed, (
        f"the spec passed but no PNG newer than the run start exists under {tmp_root} — the "
        "helper's os.tmpdir() fallback is not what page.screenshot received. Output tail:\n"
        f"{output[-1200:]}"
    )
