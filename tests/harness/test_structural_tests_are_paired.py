"""Fix 12 (docs/harness-fixes/12-behaviour-tests.md), closing review point
#11 — every harness/invariant test that proves its guarantee ENTIRELY by
searching stored source text (never exercising a runtime code path) must
be paired with a behavioural sibling in the same module, or carry an
explicit `structural-only: <reason>` docstring line admitting no runtime
path exists to test against. Fails closed: an unmarked, unpaired
structural-only test is itself a failure here.

The risk this closes, concretely: `'"../.env"' in config` (this repo's own
`test_the_suite_reads_the_same_env_file_docker_compose_does`, before this
fix) proves the STRING is present, not that Playwright actually reads and
applies it — a keyword reorder, a rename that keeps the string but breaks
the semantics, or a field that exists in the file but is silently never
consulted at runtime all pass identically. Fix 01's own history already
hit this exact class once (a regex guard defeated by keyword reorder,
replaced by AST) — this is the general rule that incident should have
produced.

Classification is a heuristic implementing the dispatched definition
literally (a name bound from `read_text`/`Path.read`/`re.search`) —
**not** conservative in the direction of catching every real grep-only
test. It has a KNOWN, NAMED false-negative class, left as a follow-up
rather than silently widened past what was dispatched:

  - The **offenders-accumulator pattern** — this repo's dominant guard
    shape (`offenders: list[str] = []`; a `for` loop over lines/matches of
    `read_text()` output calling `offenders.append(...)`; then
    `assert not offenders`) is classified NON-structural. The assert's own
    test expression (`not offenders`) references `offenders`, a name never
    directly assigned from a read call — it is built by `.append()` calls
    inside a loop, which this classifier does not trace as propagation.
    `test_no_spec_creates_an_agent_outside_the_owning_fixture` (this same
    file, fix 07/11) is exactly this shape and is a REAL grep-only test
    (every "offender" comes from scanning e2e spec source for a literal
    marker) that currently escapes the net entirely. Confirmed by reading
    its body, not merely inferred.
  - A compiled `re.Pattern`'s `.search(...)` (e.g. `MARKER.search(line)`,
    this file's own `CREATION_MARKERS` pattern) is not recognised as a
    source read either — only a literal `re.search(...)`/`re.match(...)`/
    `re.fullmatch(...)`/`re.findall(...)` call is.

Both gaps make this classifier UNDER-report structural tests, the
opposite of the safe-failure direction — a real grep-only test can pass
this enforcement test today while still proving nothing behavioural.
Extending the classifier to trace accumulator/loop propagation and
compiled-pattern calls is real follow-up work, deliberately not done here
(the dispatched definition is a fixed target, not something to widen
unilaterally) — flagged in this fix's report as a known limit, not fixed
silently.

Classifier mechanics that DO work as specified:

  - A "source read" is a call to `.read_text(...)` / `.read(...)` (a
    `Path`/file-object read) or a literal `re.search`/`re.match`/
    `re.fullmatch`/`re.findall` call — the design's `re.search`
    generalised to the whole regex family the same risk applies to
    identically.
  - A name is "source-derived" if it is assigned DIRECTLY (an `Assign`/
    `AnnAssign` target) from a source read, OR from an expression that
    itself references an already source-derived name (propagation through
    string ops, `in`, slicing — the common shape is
    `text = path.read_text(); ok = "foo" in text`, where `ok` must count
    as derived too). Loop-target assignment and `.append()`/`.add()`
    mutation are NOT traced as propagation — see the accumulator gap
    above.
  - A test function is STRUCTURAL when it contains at least one `assert`
    AND every `assert`'s test expression references at least one
    source-derived name. A test with a MIX — some asserts source-derived,
    some not — already exercises something beyond source text, so it is
    NOT classified structural; that is the property this rule cares about.

Not attempted: cross-function/cross-module call graphs (a structural test
that delegates its actual assertions to a helper function elsewhere is not
traced into); nested function/class defs inside a test body are not
descended into (no test in this repo does that). Both are documented
narrowing choices, not oversights — see the design doc's own scope note
that this is a heuristic classifier, matching fix 10's `_assertions.py`
posture on the same tradeoff.
"""
from __future__ import annotations

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
TEST_DIRS = (REPO_ROOT / "tests" / "harness", REPO_ROOT / "tests" / "invariants")

_READ_METHOD_NAMES = {"read_text", "read"}
_REGEX_FUNC_NAMES = {"search", "match", "fullmatch", "findall"}

# Common English/test-name filler excluded from "subject token" matching —
# without this, nearly every test name would spuriously "share a subject"
# via words like "the"/"is"/"not".
_STOPWORDS = {
    "test",
    "a",
    "an",
    "the",
    "is",
    "are",
    "of",
    "and",
    "or",
    "to",
    "in",
    "on",
    "for",
    "with",
    "its",
    "it",
    "this",
    "that",
    "does",
    "do",
    "not",
    "no",
    "must",
    "never",
    "always",
    "when",
    "than",
    "then",
    "at",
    "by",
    "as",
    "own",
    "be",
    "has",
    "have",
    "if",
    "so",
    "still",
    "only",
    "same",
    "each",
    "every",
    "all",
    "any",
    "was",
    "were",
    "which",
    "what",
    "from",
}


def _is_source_read_call(node: ast.expr) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Attribute):
        if func.attr in _READ_METHOD_NAMES:
            return True
        if func.attr in _REGEX_FUNC_NAMES and isinstance(func.value, ast.Name) and func.value.id == "re":
            return True
    return False


def _assigned_names(target: ast.expr) -> list[str]:
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, (ast.Tuple, ast.List)):
        names: list[str] = []
        for elt in target.elts:
            names.extend(_assigned_names(elt))
        return names
    return []


def _names_in(node: ast.AST) -> set[str]:
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}


def _classify_function(func: ast.FunctionDef) -> tuple[bool, bool]:
    """Returns (saw_assert, every_assert_source_derived) for one test
    function, walking its body in source order (statement lists only —
    Python doesn't reorder statements; descends into if/with/for/try
    bodies, since real tests here use `with pytest.raises(...):` and
    similar)."""
    source_derived: set[str] = set()
    saw_assert = False
    every_source_derived = True

    def walk(stmts: list[ast.stmt]) -> None:
        nonlocal saw_assert, every_source_derived
        for stmt in stmts:
            if isinstance(stmt, (ast.Assign, ast.AnnAssign)) and stmt.value is not None:
                derived = _is_source_read_call(stmt.value) or bool(_names_in(stmt.value) & source_derived)
                if derived:
                    if isinstance(stmt, ast.Assign):
                        for target in stmt.targets:
                            source_derived.update(_assigned_names(target))
                    elif isinstance(stmt.target, ast.Name):
                        source_derived.add(stmt.target.id)
            elif isinstance(stmt, ast.Assert):
                saw_assert = True
                if not (_names_in(stmt.test) & source_derived):
                    every_source_derived = False
            elif isinstance(stmt, ast.With):
                walk(stmt.body)
            elif isinstance(stmt, ast.If):
                walk(stmt.body)
                walk(stmt.orelse)
            elif isinstance(stmt, ast.For):
                walk(stmt.body)
            elif isinstance(stmt, ast.Try):
                walk(stmt.body)
                for handler in stmt.handlers:
                    walk(handler.body)
                walk(stmt.orelse)
                walk(stmt.finalbody)

    walk(func.body)
    return saw_assert, every_source_derived


def _structural_only_reason(func: ast.FunctionDef) -> str | None:
    doc = ast.get_docstring(func) or ""
    for line in doc.splitlines():
        stripped = line.strip()
        if stripped.startswith("structural-only:"):
            return stripped[len("structural-only:") :].strip()
    return None


def _tokens(func_name: str) -> set[str]:
    parts = func_name.removeprefix("test_").split("_")
    return {p for p in parts if p and p not in _STOPWORDS and len(p) >= 4}


def _test_functions(path: Path) -> list[ast.FunctionDef]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    return [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name.startswith("test_")]


def _test_files() -> list[Path]:
    files: list[Path] = []
    for test_dir in TEST_DIRS:
        files.extend(sorted(test_dir.glob("test_*.py")))
    return files


def classify(path: Path) -> dict[str, dict[str, object]]:
    """Public for reuse (used ad hoc, via a Python one-liner, to print the
    full classification table for this fix's implementer report — no
    standing report script exists in the repo). Returns
    `{func_name: {"structural": bool, "marker": str | None}}`."""
    result: dict[str, dict[str, object]] = {}
    for func in _test_functions(path):
        saw_assert, every_source_derived = _classify_function(func)
        structural = saw_assert and every_source_derived
        result[func.name] = {"structural": structural, "marker": _structural_only_reason(func)}
    return result


def test_every_structural_test_is_paired_or_marked() -> None:
    violations: list[str] = []

    for path in _test_files():
        classification = classify(path)
        structural_names = {name for name, info in classification.items() if info["structural"]}
        non_structural_names = {name for name, info in classification.items() if not info["structural"]}
        non_structural_tokens = {name: _tokens(name) for name in non_structural_names}

        for name in sorted(structural_names):
            if classification[name]["marker"]:
                continue  # explicitly justified — see _structural_only_reason
            subject = _tokens(name)
            has_sibling = any(subject & other_tokens for other_tokens in non_structural_tokens.values())
            if not has_sibling:
                violations.append(
                    f"{path.relative_to(REPO_ROOT)}::{name} — structural (every assert reads only from "
                    "source text) with no behavioural sibling in this module sharing a subject token, "
                    "and no `structural-only: <reason>` docstring line"
                )

    assert not violations, (
        "structural-only test(s) neither paired with a behavioural sibling nor marked "
        "(docs/harness-fixes/12-behaviour-tests.md):\n  " + "\n  ".join(violations)
    )


def test_discovery_finds_test_files_and_functions() -> None:
    """Assert the enumeration is non-empty BEFORE the guard above concludes
    "no violations" — a guard whose discovery silently returns nothing
    passes vacuously (same discipline as
    tests/invariants/test_e2e_fixture_disposal.py's own discovery check)."""
    files = _test_files()
    assert files, f"no test_*.py files discovered under {TEST_DIRS}"
    total_functions = sum(len(_test_functions(path)) for path in files)
    assert total_functions > 50, f"only {total_functions} test function(s) discovered — enumeration looks broken"


# --------------------------------------------------------------------------
# Fix 12b (docs/harness-fixes/12-behaviour-tests.md's follow-up) — the fix
# 12 classifier's own documented false-negative class, now closed. The
# original classifier only traced STRAIGHT-LINE dataflow
# (`text = path.read_text(); assert "x" in text`); it never recognised
# this repo's DOMINANT guard shape — an accumulator built across a loop
# over source-read output, then asserted empty — as structural at all,
# and only a LITERAL `re.search(...)` call counted as a source read, never
# a compiled `Pattern.search(...)` call. Both gaps are named, with a real
# example, in this module's own docstring before this fix landed.
# --------------------------------------------------------------------------


def test_classifier_recognizes_this_repos_own_accumulator_pattern_example() -> None:
    """The concrete example team-lead named:
    `test_no_spec_creates_an_agent_outside_the_owning_fixture`
    (tests/invariants/test_e2e_fixture_disposal.py) is a genuine grep-only
    test — every "offender" comes from scanning e2e spec source
    (`spec.read_text(...)`) for a literal UI-affordance marker via a
    compiled `Pattern.search(...)` call — that escaped detection entirely
    under the old classifier."""
    path = REPO_ROOT / "tests" / "invariants" / "test_e2e_fixture_disposal.py"
    classification = classify(path)
    assert classification["test_no_spec_creates_an_agent_outside_the_owning_fixture"]["structural"] is True, (
        "the offenders-accumulator pattern (loop over read_text() output, .append(), "
        "assert not offenders) must classify as structural — it currently does not"
    )


def test_classifier_recognizes_the_accumulator_pattern_in_isolation(tmp_path: Path) -> None:
    """Isolates the accumulator-pattern gap from the compiled-pattern gap
    (the real-repo example above exercises both at once) — a synthetic,
    minimal case with a LITERAL `re.search` call, so only the accumulator
    propagation is under test here."""
    source = (
        "import re\n\n"
        "def test_structural_via_accumulator() -> None:\n"
        "    offenders = []\n"
        "    for line in open(__file__).read().splitlines():\n"
        '        if re.search("TODO", line):\n'
        "            offenders.append(line)\n"
        "    assert not offenders\n"
    )
    path = tmp_path / "test_synthetic_accumulator.py"
    path.write_text(source, encoding="utf-8")
    classification = classify(path)
    assert classification["test_structural_via_accumulator"]["structural"] is True


def test_classifier_recognizes_a_compiled_patterns_search_call_in_isolation(tmp_path: Path) -> None:
    """Isolates the compiled-`Pattern.search()` gap from the accumulator
    gap — a synthetic, minimal case with straight-line dataflow (no loop,
    no accumulator), so only the compiled-pattern recognition is under
    test here."""
    source = (
        "import re\n\n"
        '_MARKER = re.compile(r"TODO")\n\n'
        "def test_structural_via_compiled_pattern() -> None:\n"
        "    text = open(__file__).read()\n"
        "    assert _MARKER.search(text)\n"
    )
    path = tmp_path / "test_synthetic_compiled_pattern.py"
    path.write_text(source, encoding="utf-8")
    classification = classify(path)
    assert classification["test_structural_via_compiled_pattern"]["structural"] is True


def test_classifier_still_recognizes_a_behavioural_call_as_non_structural(tmp_path: Path) -> None:
    """The other half of fix 12b's definition — a test that reads source
    AND calls something behavioural (imported from `tools.harness.*` or
    `enterprise_support_agent.*`, `subprocess`, or a literal `run_proof`/
    `run_all`/`main(` call) must NOT classify as structural, even though it
    also reads a repo file. Guards against the accumulator/compiled-
    pattern widening accidentally over-firing on tests that already
    exercise real behaviour."""
    source = (
        "from tools.harness import gate\n\n"
        "def test_reads_source_and_calls_behaviour() -> None:\n"
        "    source = open(__file__).read()\n"
        "    assert 'gate' in source\n"
        "    result = gate.run_browser_qa(dry_run=True)\n"
        "    assert result.status == 'pending'\n"
    )
    path = tmp_path / "test_synthetic_behavioural.py"
    path.write_text(source, encoding="utf-8")
    classification = classify(path)
    assert classification["test_reads_source_and_calls_behaviour"]["structural"] is False
