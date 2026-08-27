"""Fix 10 — per-test assertion inventory and behavioural amendment
classification, replacing `risk.py`'s old `count_assertions` (assertion-
bearing LINES, not assertions) and `amendment_is_consistent_with_diff`
(`after >= before` on that line count).

The line-count rule could not distinguish:
  - two `expect()` calls on one line (counted once)
  - `assert resp.json()["total"] == 3` replaced by `assert resp.status_code`
    (a behavioural check replaced by a structural one — same line count)
  - deleting an assertion and adding an unrelated `assert True` elsewhere
    (count unchanged, "not decreasing" and therefore accepted)

`inventory()` extracts WHAT each test asserts (Python: `ast`; TypeScript: a
brace-depth tokenizer, no full parser dependency — see the module's own
"Non-goals" in docs/harness-fixes/10-amendment-classifier.md). `classify_
amendment()` diffs two inventories and labels each touched test.

Scope, stated plainly (matches the design's own "Non-goals"): this is a
heuristic over TEXTUAL assertion subjects, not a semantic-equivalence
checker. It recognises a fixed, small set of "operand unchanged, matcher/
operator changed" shapes; a genuinely equivalent rewrite phrased in an
unrecognised shape (subject textually different for a reason that is not a
regression) reports as `weakened`, fail-closed — the same posture as the
rule it replaces (a proof that "looks different" is guilty until a human
says otherwise; `weakened` is refused unconditionally by risk.py verify,
never auto-accepted, so the human step already exists). Revisit if this
undercounts in practice, per the design's own allowance.
"""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field

from tests.invariants._frontend_discovery import _strip_comments, _strip_skipped_blocks

# --------------------------------------------------------------------------
# inventory
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Assertion:
    test_id: str
    kind: str  # python: assert | pytest.raises | assert_helper
    # ts: expect | expect.not
    subject: str
    line: int


def _is_ts(path: str) -> bool:
    return path.endswith((".ts", ".tsx", ".js", ".mjs"))


def inventory(source: str, path: str) -> dict[str, frozenset[Assertion]]:
    """Dispatches purely on `path`'s extension — same rule `proof_kind_for`
    (`tools/harness/_proof_runner.py`) uses to pick a runner, so a proof
    file's language is decided once, the same way, everywhere."""
    if _is_ts(path):
        return _ts_inventory(source)
    return _python_inventory(source)


# --- Python ------------------------------------------------------------------


def _call_dotted_name(func: ast.expr) -> str | None:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        base = _call_dotted_name(func.value)
        return f"{base}.{func.attr}" if base else func.attr
    return None


def _unparse(node: ast.AST) -> str:
    try:
        return " ".join(ast.unparse(node).split())
    except Exception:  # pragma: no cover - defensive; ast.unparse rarely fails
        return ""


class _PythonAssertionVisitor(ast.NodeVisitor):
    """Attributes every assertion to the LEXICALLY ENCLOSING function —
    whether or not that function's own name starts with `test_`. An
    assertion inside a helper a test calls is attributed to the helper,
    not the caller: the helper is where the assertion textually lives, and
    walking the call graph to re-attribute it to every possible caller
    would need whole-program analysis this module deliberately does not
    do. Document, don't silently drop: `inventory()`'s docstring and
    tests/harness/test_assertion_inventory.py both name this choice."""

    def __init__(self) -> None:
        self.stack: list[str] = []
        self.groups: dict[str, set[Assertion]] = {}

    def _current(self) -> str | None:
        return self.stack[-1] if self.stack else None

    def _add(self, kind: str, subject: str, line: int) -> None:
        test_id = self._current()
        if test_id is None:
            return
        self.groups.setdefault(test_id, set()).add(Assertion(test_id, kind, subject, line))

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    def visit_Assert(self, node: ast.Assert) -> None:
        self._add("assert", _unparse(node.test), node.lineno)
        self.generic_visit(node)

    def visit_With(self, node: ast.With) -> None:
        for item in node.items:
            call = item.context_expr
            if isinstance(call, ast.Call):
                name = _call_dotted_name(call.func)
                if name in ("pytest.raises", "raises"):
                    self._add("pytest.raises", _unparse(call), node.lineno)
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        name = _call_dotted_name(node.func)
        if name is not None:
            leaf = name.rsplit(".", 1)[-1]
            if name == "pytest.fail":
                self._add("pytest.fail", _unparse(node), node.lineno)
            elif leaf.startswith("assert_") and name != "assert_":
                self._add("assert_helper", _unparse(node), node.lineno)
        self.generic_visit(node)


def _python_inventory(source: str) -> dict[str, frozenset[Assertion]]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return {}
    visitor = _PythonAssertionVisitor()
    visitor.visit(tree)
    return {test_id: frozenset(assertions) for test_id, assertions in visitor.groups.items()}


# --- TypeScript ----------------------------------------------------------------

_TS_BLOCK_START_RE = re.compile(r"\b(test\.describe|describe|test)\s*\(\s*(['\"`])((?:\\.|(?!\2).)*)\2")
_TS_ARROW_BODY_RE = re.compile(r"=>\s*\{")
_EXPECT_START_RE = re.compile(r"\bexpect\s*\(")
_CHAIN_RE = re.compile(r"^\s*(\.not)?\s*\.(\w+)\s*\(")


def _find_balanced(text: str, open_pos: int, open_ch: str, close_ch: str) -> int:
    """`open_pos` indexes `open_ch`; returns the index just past its
    matching `close_ch`, counting every occurrence of either character
    (not string/template-literal aware — same assumption `_frontend_
    discovery.py`'s `_strip_skipped_blocks` already makes and documents:
    this repo's e2e specs never put an unbalanced paren/brace inside a
    string or template literal)."""
    depth = 0
    i = open_pos
    n = len(text)
    while i < n:
        c = text[i]
        if c == open_ch:
            depth += 1
        elif c == close_ch:
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return n


def _blank_strings_and_templates(text: str) -> str:
    """Replaces the CONTENTS of every `'...'`/`"..."`/`` `...` `` literal
    with spaces, preserving every other character's position exactly
    (including newlines, so line numbers computed against the result stay
    correct) and the delimiters themselves. Used to build a "safe" parallel
    copy of the source that block-walking and expect-matching search
    against, while subject TEXT (matcher arguments, etc.) is still read out
    of the original, unblanked source at the same offsets. This closes two
    holes at once:

      - `_find_balanced`'s brace/paren counting can no longer be corrupted
        by a literal brace/paren living inside a string or template
        literal (e.g. a test title like `"renders the {invalid} state"`).
      - `expect(...)` text that only ever appears INSIDE a string or
        template literal — never actually executed — can no longer be
        picked up by `_EXPECT_START_RE`/`_CHAIN_RE` as a real assertion.
        This is the exact adversarial shape the now-retired
        `tests/harness/test_risk_amendment_second_layer.py` pinned against
        the old line-counting rule (a template literal reading "we used to
        expect(b).toBe(2) here but that check was removed") — pinned here
        instead as an inventory/classifier property (see
        tests/harness/test_assertion_inventory.py and
        tests/harness/test_amendment_classifier.py).

    Does not fully handle an escaped quote's semantics beyond skipping the
    two-character escape sequence — not a shape any real proof file in this
    repo uses (checked: no `expect`/matcher argument in `e2e/tests/*.spec.ts`
    contains an escaped quote). Under-blanking is conservative in the
    direction that matters: a stray, un-blanked `expect(...)`-shaped
    fragment left over inside what should have been blanked pairs with
    nothing real in `classify_amendment`'s diff, and reads as an
    unexplained addition or removal — never as a silently accepted
    weakening, which is the failure this function exists to prevent.
    """
    out = list(text)
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c in ("'", '"', "`"):
            quote = c
            j = i + 1
            closed = False
            while j < n:
                if text[j] == "\\" and j + 1 < n:
                    j += 2
                    continue
                if text[j] == quote:
                    closed = True
                    break
                j += 1
            content_end = j  # index of the closing quote, or n if unterminated
            for k in range(i + 1, content_end):
                if out[k] != "\n":
                    out[k] = " "
            i = content_end + 1 if closed else n
        else:
            i += 1
    return "".join(out)


def _extract_expect_calls(body: str, safe_body: str, test_id: str) -> list[Assertion]:
    """Locates genuine `expect(...)` chains using `safe_body` (string/
    template contents blanked, see `_blank_strings_and_templates`) so text
    that merely LOOKS like an assertion inside a string can never be
    picked up — but reads the actual subject text (args, matcher args)
    back out of `body`, the original unblanked source, at the same
    offsets, so a real matcher argument like `toHaveText("draft")` keeps
    its real value instead of being blanked into indistinguishable
    whitespace."""
    out: list[Assertion] = []
    for m in _EXPECT_START_RE.finditer(safe_body):
        open_paren = safe_body.index("(", m.start())
        close_paren = _find_balanced(safe_body, open_paren, "(", ")")
        args = body[open_paren + 1 : close_paren - 1]

        rest_safe = safe_body[close_paren:]
        chain = _CHAIN_RE.match(rest_safe)
        if not chain:
            continue  # `expect(x)` with no matcher call yet — incomplete, skip
        not_ = chain.group(1) is not None
        matcher = chain.group(2)
        matcher_open = close_paren + rest_safe.index("(", chain.start(2))
        matcher_close = _find_balanced(safe_body, matcher_open, "(", ")")
        matcher_args = body[matcher_open + 1 : matcher_close - 1]

        subject_args = " ".join(args.split())
        subject_matcher_args = " ".join(matcher_args.split())
        not_part = ".not" if not_ else ""
        subject = f"expect({subject_args}){not_part}.{matcher}({subject_matcher_args})"
        kind = "expect.not" if not_ else "expect"
        line = body.count("\n", 0, m.start()) + 1
        out.append(Assertion(test_id, kind, subject, line))
    return out


def _walk_ts_blocks(
    text: str, safe_text: str, prefix: str, groups: dict[str, set[Assertion]]
) -> None:
    """`text` and `safe_text` are the same length and differ only in that
    `safe_text` has every string/template literal's CONTENTS blanked —
    every character offset computed against one is valid against the
    other. Block-start matching (and title extraction) always reads
    `text`, since a test/describe title is a trusted string argument, not
    adversarial free text; all brace/paren balance-counting and expect-
    chain matching always reads `safe_text`, so neither can be corrupted or
    fooled by text sitting inside an unrelated string or template
    literal."""
    pos = 0
    for m in _TS_BLOCK_START_RE.finditer(text):
        if m.start() < pos:
            continue  # nested inside a block already consumed below
        keyword, title = m.group(1), m.group(3)

        call_open = text.index("(", m.start())
        call_close = _find_balanced(safe_text, call_open, "(", ")")
        call_body_region = safe_text[m.end() : call_close]

        # The body brace is the one that opens the callback's BLOCK, not
        # any brace in its parameter list (`({ page }) => { ... }`
        # destructures `page` before the body even starts) — anchor on
        # `=> {` when the callback is an arrow function (every real spec in
        # this repo), falling back to the first brace for a plain
        # `function () { ... }` callback.
        arrow = _TS_ARROW_BODY_RE.search(call_body_region)
        brace_offset = arrow.end() - 1 if arrow else call_body_region.find("{")
        if brace_offset == -1:
            pos = call_close
            continue
        body_start = m.end() + brace_offset
        body_end = _find_balanced(safe_text, body_start, "{", "}")

        test_id = f"{prefix} > {title}" if prefix else title

        if keyword in ("test.describe", "describe"):
            _walk_ts_blocks(text[body_start:body_end], safe_text[body_start:body_end], test_id, groups)
        else:
            body = text[body_start:body_end]
            safe_body = safe_text[body_start:body_end]
            for assertion in _extract_expect_calls(body, safe_body, test_id):
                groups.setdefault(test_id, set()).add(assertion)

        pos = max(pos, body_end)


def _ts_inventory(source: str) -> dict[str, frozenset[Assertion]]:
    text = _strip_skipped_blocks(_strip_comments(source))
    safe_text = _blank_strings_and_templates(text)
    groups: dict[str, set[Assertion]] = {}
    _walk_ts_blocks(text, safe_text, "", groups)
    return {test_id: frozenset(assertions) for test_id, assertions in groups.items()}


# --------------------------------------------------------------------------
# classification
# --------------------------------------------------------------------------

_VERDICTS = (
    "strengthened_assertion",
    "narrowed_expectation",
    "weakened",
    "structural_only",
    "added_scenario",
)


@dataclass(frozen=True)
class TestVerdict:
    test_id: str
    verdict: str
    detail: str = ""
    before_subject: str | None = None
    after_subject: str | None = None
    before_line: int | None = None
    after_line: int | None = None


@dataclass(frozen=True)
class Amendment:
    overall: str
    per_test: dict[str, TestVerdict] = field(default_factory=dict)
    first_weakening: TestVerdict | None = None


# Python: split a subject on the first (leftmost, longest-match) comparison
# operator. No operator found => the whole subject is a bare/truthy operand
# (`assert x`), which is how "assert x" -> "assert x == 1" is recognised as
# an operand that gained a comparison, not two unrelated subjects.
_PY_OPERATORS = (" is not ", " not in ", "==", "!=", "<=", ">=", " in ", " is ", "<", ">")


def _py_operand_and_op(subject: str) -> tuple[str, str | None]:
    for op in _PY_OPERATORS:
        idx = subject.find(op)
        if idx != -1:
            return subject[:idx].strip(), op.strip()
    return subject.strip(), None


# TS: matchers that assert PRESENCE/truthiness only — no value argument of
# their own. Going from one of these to a value-carrying matcher (toEqual,
# toBe, toHaveText, ...) is a strengthening (a vacuous-shaped check gained a
# concrete expected value); the reverse is a weakening.
_TS_PRESENCE_MATCHERS = frozenset(
    {
        "toBeTruthy",
        "toBeFalsy",
        "toBeNull",
        "toBeUndefined",
        "toBeDefined",
        "toBeVisible",
        "toBeHidden",
        "toBeEnabled",
        "toBeDisabled",
        "toBeChecked",
    }
)

_TS_SUBJECT_RE = re.compile(r"^expect\((.*)\)(\.not)?\.(\w+)\((.*)\)$", re.DOTALL)


def _ts_operand_and_matcher(subject: str) -> tuple[str, bool, str]:
    m = _TS_SUBJECT_RE.match(subject)
    if not m:
        return subject, False, ""
    args, not_, matcher = m.group(1).strip(), bool(m.group(2)), m.group(3)
    return args, not_, matcher


def _classify_pair(before_subject: str, after_subject: str, is_ts: bool) -> str:
    """`strengthened_assertion` | `narrowed_expectation` | `weakened` — the
    only three outcomes a PAIRED (same-operand) before/after subject can
    produce. An unrecognised same-operand change (both sides already had a
    matcher/operator, still different, not a known presence<->value
    transition) defaults to `weakened`: fail-closed, matching the module
    docstring's stated scope."""
    if is_ts:
        b_operand, b_not, b_matcher = _ts_operand_and_matcher(before_subject)
        a_operand, a_not, a_matcher = _ts_operand_and_matcher(after_subject)
        if b_operand != a_operand or b_not != a_not:
            return "weakened"
        b_presence = b_matcher in _TS_PRESENCE_MATCHERS
        a_presence = a_matcher in _TS_PRESENCE_MATCHERS
        if b_presence and not a_presence:
            return "strengthened_assertion"
        if not b_presence and a_presence:
            return "weakened"
        if not b_presence and not a_presence and b_matcher != a_matcher:
            return "narrowed_expectation"
        return "weakened"

    b_operand, b_op = _py_operand_and_op(before_subject)
    a_operand, a_op = _py_operand_and_op(after_subject)
    if b_operand != a_operand:
        return "weakened"
    if b_op is None and a_op is not None:
        return "strengthened_assertion"
    if b_op is not None and a_op is None:
        return "weakened"
    if b_op is not None and a_op is not None and b_op != a_op:
        return "narrowed_expectation"
    return "weakened"


def _classify_test(test_id: str, before: frozenset[Assertion], after: frozenset[Assertion], is_ts: bool) -> TestVerdict:
    before_by_key: dict[tuple[str, str], Assertion] = {(a.kind, a.subject): a for a in before}
    after_by_key: dict[tuple[str, str], Assertion] = {(a.kind, a.subject): a for a in after}

    if set(before_by_key) == set(after_by_key):
        return TestVerdict(test_id, "structural_only")

    removed = {k: v for k, v in before_by_key.items() if k not in after_by_key}
    added = {k: v for k, v in after_by_key.items() if k not in before_by_key}
    unmatched_added = dict(added)

    verdicts: list[TestVerdict] = []
    for removed_key in sorted(removed, key=lambda k: removed[k].line):
        removed_assertion = removed[removed_key]
        paired: tuple[tuple[str, str], Assertion, str] | None = None
        for added_key in sorted(unmatched_added, key=lambda k: unmatched_added[k].line):
            added_assertion = unmatched_added[added_key]
            outcome = _classify_pair(removed_assertion.subject, added_assertion.subject, is_ts)
            if outcome in ("strengthened_assertion", "narrowed_expectation"):
                paired = (added_key, added_assertion, outcome)
                break
        if paired is None:
            return TestVerdict(
                test_id,
                "weakened",
                detail="assertion removed or replaced with an unrelated/weaker one",
                before_subject=removed_assertion.subject,
                before_line=removed_assertion.line,
            )
        added_key, added_assertion, outcome = paired
        unmatched_added.pop(added_key, None)
        verdicts.append(
            TestVerdict(
                test_id,
                outcome,
                before_subject=removed_assertion.subject,
                before_line=removed_assertion.line,
                after_subject=added_assertion.subject,
                after_line=added_assertion.line,
            )
        )

    for added_key in sorted(unmatched_added, key=lambda k: unmatched_added[k].line):
        added_assertion = unmatched_added[added_key]
        verdicts.append(
            TestVerdict(
                test_id,
                "strengthened_assertion",
                detail="assertion added",
                after_subject=added_assertion.subject,
                after_line=added_assertion.line,
            )
        )

    if not verdicts:
        return TestVerdict(test_id, "structural_only")
    for candidate in ("strengthened_assertion", "narrowed_expectation"):
        for v in verdicts:
            if v.verdict == candidate:
                return v
    return verdicts[0]


def classify_amendment(before: str, after: str, path: str) -> Amendment:
    """Diffs two versions of a proof file's assertion inventory. Per test
    present in both, `_classify_test` decides the verdict; a test id
    present only in `after` is `added_scenario`; a test id present only in
    `before` (removed entirely) is `weakened`, per the design's own rule
    ("removed test ids -> weakened").

    `overall`: `weakened` if ANY test weakened (a single weakened test
    poisons the whole amendment — `risk.py verify` never needs to know
    WHICH combination of other tests also improved); otherwise the first
    non-`structural_only` verdict found (`strengthened_assertion` and
    `narrowed_expectation` are treated identically by `verify_risk` — both
    are accepted declarations of `direction: strengthened` — so which one
    "wins" as the overall label does not change verify's decision, only
    the message); `structural_only` only when NOTHING changed
    structurally either.
    """
    is_ts = _is_ts(path)
    before_inv = inventory(before, path)
    after_inv = inventory(after, path)

    all_ids = sorted(set(before_inv) | set(after_inv))
    per_test: dict[str, TestVerdict] = {}
    first_weakening: TestVerdict | None = None

    for test_id in all_ids:
        before_set = before_inv.get(test_id)
        after_set = after_inv.get(test_id)

        if before_set is None:
            v = TestVerdict(test_id, "added_scenario", detail=f"new test/block '{test_id}'")
        elif after_set is None:
            v = TestVerdict(test_id, "weakened", detail=f"test/block '{test_id}' was removed entirely")
        else:
            v = _classify_test(test_id, before_set, after_set, is_ts)

        per_test[test_id] = v
        if v.verdict == "weakened" and first_weakening is None:
            first_weakening = v

    if first_weakening is not None:
        overall = "weakened"
    else:
        overall = "structural_only"
        for candidate in ("strengthened_assertion", "narrowed_expectation", "added_scenario"):
            if any(v.verdict == candidate for v in per_test.values()):
                overall = candidate
                break

    return Amendment(overall=overall, per_test=per_test, first_weakening=first_weakening)
