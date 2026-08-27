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

Fix 12b (team-lead dispatch, replacing the classifier below entirely, not
widening it) redefined the rule after fix 12's own report named two real
false negatives (the offenders-accumulator pattern and compiled-Pattern
`.search()` calls). The rule is now coarse and dataflow-free:

  A test function is STRUCTURAL when (a) its body — transitively through
  helper functions defined in the SAME module — contains a call that reads
  repo source: `open(...)`, `.read_text(...)`, `.read(...)`, `.rglob(...)`,
  `.glob(...)`, or a call to `.search`/`.match`/`.fullmatch`/`.findall`/
  `.finditer` on ANY object (this deliberately covers both a literal
  `re.search(...)` and a compiled `PATTERN.search(...)`, since only the
  attribute name is checked, not the receiver); AND (b) it makes NO
  behavioural call anywhere in that same transitive walk: nothing bound
  from an `import`/`from ... import` whose module starts with
  `tools.harness` or `enterprise_support_agent`, no `subprocess.<x>(...)`,
  and no call literally named `run_proof`/`run_all`/`main`/`TestClient`.

  This closes both gaps fix 12 left open: the offenders-accumulator shape
  (`test_no_spec_creates_an_agent_outside_the_owning_fixture`, this same
  file) is now correctly STRUCTURAL — condition (a) no longer requires the
  read to flow into the assert via traceable assignment, only that the
  function's body contains a source-read call somewhere and no behavioural
  call anywhere. Likewise a compiled `re.Pattern`'s `.search(...)` now
  satisfies (a) because only the attribute name is inspected.

  The flip side is deliberate: this rule is coarser, so a test that reads
  source for one incidental reason but ALSO calls real behaviour is still
  correctly NON-structural — condition (b) overrides (a) the moment any
  behavioural call appears anywhere in the transitive walk, regardless of
  whether the read and the behavioural call are related.

Residual limits of THIS rule, left open honestly rather than claimed as
covered:

  - `from subprocess import run; run(...)` is not recognised — only the
    attribute form `subprocess.run(...)` is, because behavioural-call
    detection for `subprocess` checks the call's base name against the
    literal string `"subprocess"`, not against names imported out of it.
  - A chained call whose base resolves through more than one hop of
    aliasing is only resolved for the first segment; deeper aliasing
    chains are not followed.
  - Same-module helper functions that themselves implement a detection
    algorithm over product code (`check_revisions`, `find_read_then_write_violations`,
    `session_token_bypass_violations`, and siblings) are never counted as
    "behavioural" even though they import nothing from
    `tools.harness`/`enterprise_support_agent` — package-prefix-based
    detection has no way to know a same-module function IS the thing under
    test rather than a helper reading source on the test's behalf. This is
    why the universal-invariant discovery family (`test_e2e_fixture_disposal.py`,
    `test_session_token_path.py`, `test_read_then_write_atomicity.py`,
    `test_persistent_entities_workspace_scoped.py`,
    `test_migration_immutability.py`) is marked `structural-only:` rather
    than exempted by the classifier itself — fix 12's own non-goal already
    scoped rewriting invariant discovery (AST over PRODUCT code) out of
    this fix.

Not attempted, same as fix 12: nested function/class defs inside a test
body are not descended into (no test in this repo does that) — a
documented narrowing choice matching fix 10's `_assertions.py` posture on
the same tradeoff, not an oversight.
"""
from __future__ import annotations

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
TEST_DIRS = (REPO_ROOT / "tests" / "harness", REPO_ROOT / "tests" / "invariants")

_REGEX_FUNC_NAMES = {"search", "match", "fullmatch", "findall", "finditer"}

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


# Fix 12b (docs/harness-fixes/12-behaviour-tests.md's follow-up) —
# team-lead's replacement definition, closing the accumulator-pattern and
# compiled-Pattern gaps fix 12's dataflow-tracing classifier left open (see
# module docstring above for the concrete example and rationale). NO
# dataflow tracing: a test function is STRUCTURAL when (a) ANYWHERE in its
# body, or transitively in a same-module helper function it calls, there is
# at least one call that reads a repo file, AND (b) NOWHERE in its body (or
# those same helpers) is there a call to anything behavioural. "Reads
# source, calls no behaviour" — deliberately coarser than fix 12's
# straight-line propagation, and deliberately not trying to prove the
# ASSERT itself consumes the read value; a test built this way (this
# repo's own dominant shape) reads source somewhere and asserts something
# derived from it somewhere, without needing to trace exactly how.
_BEHAVIOURAL_IMPORT_PREFIXES = ("tools.harness", "enterprise_support_agent")
_BEHAVIOURAL_LITERAL_CALL_NAMES = {"run_proof", "run_all", "main", "TestClient"}


class _ModuleFacts:
    """One-time, module-level facts `_reads_source_transitively` and
    `_calls_behaviour_transitively` both need: every top-level function
    (for "transitively through helpers defined in the same module") and
    every name imported from a behavioural package (so `gate.run_browser_qa
    (...)` and `run_browser_qa(...)` both resolve, whichever import style
    the file used)."""

    def __init__(self, tree: ast.Module) -> None:
        self.functions: dict[str, ast.FunctionDef] = {
            n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)
        }
        self.behavioural_names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith(_BEHAVIOURAL_IMPORT_PREFIXES):
                self.behavioural_names.update(alias.asname or alias.name for alias in node.names)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith(_BEHAVIOURAL_IMPORT_PREFIXES):
                        self.behavioural_names.add(alias.asname or alias.name.split(".")[0])


def _is_source_read_call(call: ast.Call) -> bool:
    func = call.func
    if isinstance(func, ast.Name) and func.id == "open":
        return True
    if isinstance(func, ast.Attribute):
        attr = func.attr
        if attr.startswith("read_") or attr in ("read", "rglob", "glob"):
            return True
        if attr in _REGEX_FUNC_NAMES:
            # Any object's .search/.match/.fullmatch/.findall — a compiled
            # `Pattern` (`MARKER.search(line)`) counts exactly like a
            # literal `re.search(...)` call now; dataflow tracing is not
            # attempted to confirm the SUBJECT was itself source-derived
            # (the coarser rule this whole definition adopts).
            return True
    return False


def _is_behavioural_call(call: ast.Call, facts: _ModuleFacts) -> bool:
    func = call.func
    if isinstance(func, ast.Name):
        return func.id in facts.behavioural_names or func.id in _BEHAVIOURAL_LITERAL_CALL_NAMES
    if isinstance(func, ast.Attribute):
        if func.attr in _BEHAVIOURAL_LITERAL_CALL_NAMES:
            return True
        base = func.value
        if isinstance(base, ast.Name) and (base.id in facts.behavioural_names or base.id == "subprocess"):
            return True
    return False


def _analyze_function(
    func: ast.FunctionDef, facts: _ModuleFacts, _seen: frozenset[str] = frozenset()
) -> tuple[bool, bool]:
    """Returns (reads_source, calls_behaviour) for `func`, transitively
    through any same-module helper function it calls (`_seen` guards
    against infinite recursion on a helper cycle — not a shape any test in
    this repo has, but cheap to guard against)."""
    if func.name in _seen:
        return False, False
    seen = _seen | {func.name}

    reads_source = False
    calls_behaviour = False
    for node in ast.walk(func):
        if not isinstance(node, ast.Call):
            continue
        if _is_source_read_call(node):
            reads_source = True
        if _is_behavioural_call(node, facts):
            calls_behaviour = True
        callee_name = node.func.id if isinstance(node.func, ast.Name) else None
        if callee_name and callee_name != func.name and callee_name in facts.functions:
            helper_reads, helper_calls = _analyze_function(facts.functions[callee_name], facts, seen)
            reads_source = reads_source or helper_reads
            calls_behaviour = calls_behaviour or helper_calls

    return reads_source, calls_behaviour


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
    `{func_name: {"structural": bool, "marker": str | None}}`.

    `_ModuleFacts` is built from the WHOLE module (every top-level
    function, not just `test_*` ones) so a `test_*` function's call to a
    same-module helper — `_run_one_spec`, `_spec_files`, etc. — is traced
    into for both halves of the rule."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    facts = _ModuleFacts(tree)
    result: dict[str, dict[str, object]] = {}
    for func in _test_functions(path):
        reads_source, calls_behaviour = _analyze_function(func, facts)
        structural = reads_source and not calls_behaviour
        result[func.name] = {"structural": structural, "marker": _structural_only_reason(func)}
    return result


def test_every_structural_test_is_paired_or_marked() -> None:
    """structural-only: this whole module is meta — a tool that reads OTHER
    test files' source and calls its own same-module `classify()` helper
    (never anything imported from `tools.harness.*`/
    `enterprise_support_agent.*`), so every test in it satisfies "reads
    source, calls no behaviour" by construction. There is no non-structural
    sibling this module CAN have without importing product code it has no
    reason to depend on. Every test below carries the same marker for the
    same reason, not repeated per-function beyond a one-line pointer back
    here. (fix 12b)"""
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
                    f"{path.relative_to(REPO_ROOT)}::{name} — structural (reads repo source somewhere "
                    "and calls no behaviour anywhere in its body) with no behavioural sibling in this "
                    "module sharing a subject token, and no `structural-only: <reason>` docstring line"
                )

    assert not violations, (
        "structural-only test(s) neither paired with a behavioural sibling nor marked "
        "(docs/harness-fixes/12-behaviour-tests.md):\n  " + "\n  ".join(violations)
    )


def test_discovery_finds_test_files_and_functions() -> None:
    """Assert the enumeration is non-empty BEFORE the guard above concludes
    "no violations" — a guard whose discovery silently returns nothing
    passes vacuously (same discipline as
    tests/invariants/test_e2e_fixture_disposal.py's own discovery check).

    structural-only: see
    test_every_structural_test_is_paired_or_marked's docstring above — this
    whole module is meta and cannot have a non-structural sibling without
    importing product code it has no reason to depend on."""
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
    under the old classifier.

    structural-only: see
    test_every_structural_test_is_paired_or_marked's docstring above."""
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
    propagation is under test here.

    structural-only: see
    test_every_structural_test_is_paired_or_marked's docstring above."""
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
    test here.

    structural-only: see
    test_every_structural_test_is_paired_or_marked's docstring above."""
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
    exercise real behaviour.

    structural-only: see
    test_every_structural_test_is_paired_or_marked's docstring above."""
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
