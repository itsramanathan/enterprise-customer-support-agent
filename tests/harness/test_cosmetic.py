"""tools/harness/_cosmetic.py — the mechanical oracle behind fix16 §3's
`tier: cosmetic` ("no behaviour change"; docs/harness-fixes/16-analysis-
before-change.md, unit U9). Pure module: no ledger reads, no check.py
wiring (that is S9).

Table-driven per rule, with the adversarial pairs the spec names: a
Python change hidden in a docstring vs in a string literal; a TS change
inside a template literal vs inside a comment vs inside a `${}` hole
(owner decision R-H: only the comment is cosmetic); JSX text vs attribute
change; CRLF-only changes; a renamed file. The
tokenizer's quote tracking, `${}` holes, regex heuristic, positional
placeholders and JSX bail-out each have a row that fails if that piece is
removed (mutation-proved at GREEN; see the unit report).
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from tools.harness import _cosmetic
from tools.harness._cosmetic import CosmeticVerdict, classify, classify_diff


def _b(text: str) -> bytes:
    return text.encode("utf-8")


# --- never-cosmetic paths ---------------------------------------------------

NEVER_COSMETIC_PATHS = [
    ".harness/tasks/SCHEMA.yaml",
    ".harness/tasks/ANALYSIS-SCHEMA.yaml",
    ".harness/learned/SCHEMA-experiences.yaml",
    ".harness/attestation-paths.yaml",
    ".harness/sanctioned-exceptions.yaml",
    "docker-compose.yml",
    "docker-compose.override.yml",
    "docker-compose.ci.yaml",
    "pyproject.toml",
    "package.json",
    "frontend/package.json",
    "frontend/next.config.ts",
    "e2e/playwright.config.ts",
    "vitest.config.mts",
    "migrations/versions/0009_x.py",
    "src/enterprise_support_agent/migrations/env.py",
    "src/contracts/agent.ts",
    "e2e/tests/agents.spec.ts",
    "tests/api/test_x.py",
    "frontend/tests/unit/x.test.ts",
    "docs/tests/notes.md",
]


@pytest.mark.parametrize("path", NEVER_COSMETIC_PATHS)
def test_never_cosmetic_paths_fail_even_for_a_comment_only_change(path: str) -> None:
    """The path rule is checked BEFORE content: a comment-only or byte-
    identical edit to a never-cosmetic file is still not cosmetic."""
    v = classify(path, _b("a: 1\n"), _b("a: 1  # note\n"))
    assert isinstance(v, CosmeticVerdict)
    assert v.ok is False, f"{path} must never be cosmetic, got {v}"
    assert v.path == path
    assert "never" in v.reason, v


@pytest.mark.parametrize("path", NEVER_COSMETIC_PATHS)
def test_never_cosmetic_paths_fail_even_when_bytes_are_identical(path: str) -> None:
    v = classify(path, _b("x\n"), _b("x\n"))
    assert v.ok is False, f"{path}: identical bytes must still not be cosmetic (path rule first)"


# --- added / deleted / renamed ------------------------------------------------


@pytest.mark.parametrize(
    "path,before,after,expect_reason",
    [
        ("docs/notes.md", None, _b("new\n"), "added"),
        ("docs/notes.md", _b("old\n"), None, "deleted"),
        ("src/enterprise_support_agent/x.py", None, _b("x = 1\n"), "added"),
        ("src/enterprise_support_agent/x.py", _b("x = 1\n"), None, "deleted"),
        ("frontend/app/x.tsx", None, _b("export const a = 1;\n"), "added"),
    ],
)
def test_added_or_deleted_file_is_never_cosmetic(
    path: str, before: bytes | None, after: bytes | None, expect_reason: str
) -> None:
    v = classify(path, before, after)
    assert v.ok is False, v
    assert expect_reason in v.reason, v


def test_both_sides_missing_is_not_cosmetic() -> None:
    assert classify("docs/notes.md", None, None).ok is False


# --- allowlist + unknown extension ---------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "docs/harness-fix-plan.md",
        "docs/specs/knowledge.md",
        "docs/releases/notes.yaml",
        "docs/x/y.yml",
        "ADR/ADR-001-something.md",
        "ADR/index.yaml",
        "frontend/README.md",
        "frontend/app/agents/README.md",
    ],
)
def test_allowlisted_docs_are_cosmetic_eligible_for_any_content_change(path: str) -> None:
    v = classify(path, _b("# Title\n\nold wording\n"), _b("# Title\n\nentirely new wording, new section\n"))
    assert v.ok is True, v
    assert v.first_difference is None


@pytest.mark.parametrize(
    "path",
    [
        "README.md",  # root markdown is not in the allowlist — fail-closed
        "BLUEPRINT.md",
        "frontend/app/config.yaml",  # yaml under frontend is not allowlisted
        "src/enterprise_support_agent/api/x.js",
        "frontend/app/x.jsx",
        "frontend/app/globals.css",
        "src/enterprise_support_agent/data.json",
        "Makefile",
        ".github/workflows/ci.yml",
        "whiteboard/src/App.tsx.bak",
        "scripts/run.sh",
    ],
)
def test_unknown_or_unlisted_paths_are_not_cosmetic_fail_closed(path: str) -> None:
    v = classify(path, _b("old\n"), _b("new\n"))
    assert v.ok is False, v
    assert "fail-closed" in v.reason or "unknown" in v.reason, v


# --- Python: AST minus docstrings ----------------------------------------------

PY_BASE = (
    '"""Module doc."""\n'
    "import os\n"
    "\n"
    "\n"
    "class A:\n"
    '    """Class doc."""\n'
    "\n"
    "    def f(self, x):\n"
    '        """Fn doc."""\n'
    "        # a comment\n"
    "        msg = 'hello'\n"
    "        return os.path.join(msg, x)\n"
)

PY_COSMETIC = [
    ("docstring wording", PY_BASE.replace("Fn doc.", "Function docstring, reworded.")),
    ("module docstring", PY_BASE.replace("Module doc.", "Module docstring reworded")),
    ("class docstring", PY_BASE.replace("Class doc.", "Reworded class doc")),
    ("comment", PY_BASE.replace("# a comment", "# a different comment")),
    ("comment removed", PY_BASE.replace("        # a comment\n", "")),
    ("blank lines", PY_BASE.replace("\n\n\nclass A", "\nclass A")),
    ("crlf", PY_BASE.replace("\n", "\r\n")),
    ("trailing whitespace", PY_BASE.replace("import os\n", "import os   \n")),
    ("docstring removed entirely", PY_BASE.replace('        """Fn doc."""\n', "")),
    ("type: ignore comment", PY_BASE.replace("import os\n", "import os  # type: ignore\n")),
]


@pytest.mark.parametrize("label,after", PY_COSMETIC, ids=[r[0] for r in PY_COSMETIC])
def test_python_docstring_comment_and_whitespace_changes_are_cosmetic(label: str, after: str) -> None:
    v = classify("src/enterprise_support_agent/api/x.py", _b(PY_BASE), _b(after))
    assert v.ok is True, (label, v)
    assert v.first_difference is None


PY_NOT_COSMETIC = [
    ("string literal", PY_BASE.replace("'hello'", "'hellO'"), "Constant"),
    ("identifier", PY_BASE.replace("msg = 'hello'", "message = 'hello'"), "Name"),
    ("call target", PY_BASE.replace("os.path.join", "os.path.split"), "Attribute"),
    ("structure: added statement", PY_BASE.replace("        msg = 'hello'\n", "        msg = 'hello'\n        x = x\n"), "Assign"),
    ("structure: removed return", PY_BASE.replace("        return os.path.join(msg, x)\n", "        os.path.join(msg, x)\n"), "Expr"),
    ("import", PY_BASE.replace("import os", "import sys"), "alias"),
    ("default arg", PY_BASE.replace("def f(self, x):", "def f(self, x=1):"), "Constant"),
    # A string that is NOT the first statement is a string literal, not a docstring —
    # moving the docstring after a statement changes behaviour (A.__doc__ becomes None).
    ("docstring demoted to literal", PY_BASE.replace('    """Class doc."""\n\n    def f', '    z = 1\n    """Class doc."""\n\n    def f'), "Assign"),
    ("syntax error after", PY_BASE + "def (\n", "SyntaxError"),
    ("non-utf8 after", None, "decode"),
]


@pytest.mark.parametrize("label,after,expect", PY_NOT_COSMETIC, ids=[r[0] for r in PY_NOT_COSMETIC])
def test_python_identifier_literal_or_structure_change_is_not_cosmetic(
    label: str, after: str | None, expect: str
) -> None:
    after_bytes = _b(after) if after is not None else b"x = '\xff\xfe'\n"
    v = classify("src/enterprise_support_agent/api/x.py", _b(PY_BASE), after_bytes)
    assert v.ok is False, (label, v)
    assert v.first_difference is not None, (label, v)
    assert expect in v.first_difference or expect in v.reason, (label, v)


def test_python_docstring_change_vs_string_literal_change_adversarial_pair() -> None:
    """The spec's headline pair: same edit text, hidden in a docstring
    (cosmetic) vs in a string literal (not)."""
    src = 'def f():\n    """say hi"""\n    return "say hi"\n'
    in_doc = 'def f():\n    """say hello"""\n    return "say hi"\n'
    in_lit = 'def f():\n    """say hi"""\n    return "say hello"\n'
    assert classify("src/x.py", _b(src), _b(in_doc)).ok is True
    v = classify("src/x.py", _b(src), _b(in_lit))
    assert v.ok is False
    assert v.first_difference is not None and "Constant" in v.first_difference and "line 3" in v.first_difference


def test_python_first_difference_names_the_node_and_line() -> None:
    src = "a = 1\nb = 2\nc = 3\n"
    v = classify("src/x.py", _b(src), _b("a = 1\nb = 22\nc = 3\n"))
    assert v.ok is False
    assert v.first_difference is not None
    assert "Constant" in v.first_difference and "line 2" in v.first_difference, v.first_difference


def test_python_syntax_error_on_before_side_is_not_cosmetic() -> None:
    """before-broken / after-fixed is a behaviour change."""
    v = classify("src/x.py", _b("def (\n"), _b("def f():\n    pass\n"))
    assert v.ok is False
    assert "SyntaxError" in v.reason or (v.first_difference and "SyntaxError" in v.first_difference)


def test_python_bytes_string_first_statement_is_not_a_docstring() -> None:
    src = 'def f():\n    b"payload"\n    return 1\n'
    v = classify("src/x.py", _b(src), _b('def f():\n    b"other"\n    return 1\n'))
    assert v.ok is False


# --- TypeScript / TSX token stream --------------------------------------------

TS_BASE = (
    "// leading comment\n"
    "import { x } from './x';\n"
    "/* block\n   comment */\n"
    "const url = process.env.BASE ?? 'http://localhost:8000'; // trailing\n"
    "const msg = `hello ${x.name} world`;\n"
    "const re = /https?:\\/\\/[^/]+/g;\n"
    "export function f(a: number, b: number): number {\n"
    "  return a >= b ? a : b;\n"
    "}\n"
)

TS_COSMETIC = [
    ("line comment", TS_BASE.replace("// leading comment", "// reworded comment")),
    ("block comment", TS_BASE.replace("block\n   comment", "different\n   block")),
    ("trailing comment removed", TS_BASE.replace(" // trailing", "")),
    ("comment added", TS_BASE.replace("  return a", "  // new comment\n  return a")),
    ("whitespace / indentation", TS_BASE.replace("  return", "\treturn").replace("a >= b", "a>=b")),
    ("crlf", TS_BASE.replace("\n", "\r\n")),
    ("blank line added", TS_BASE.replace("}\n", "\n}\n")),
]


@pytest.mark.parametrize("label,after", TS_COSMETIC, ids=[r[0] for r in TS_COSMETIC])
def test_ts_comment_and_whitespace_changes_are_cosmetic(label: str, after: str) -> None:
    v = classify("frontend/lib/x.ts", _b(TS_BASE), _b(after))
    assert v.ok is True, (label, v)


TS_NOT_COSMETIC = [
    # Owner decision R-H (INTEGRATION.md, 2026-09-04, fail-closed): in .ts/.tsx a
    # change INSIDE a string or template literal is NOT cosmetic — a URL, a key,
    # a message users see, a `${}`-free SQL fragment are all behaviour. Only
    # comments, whitespace and JSX text nodes are. Raw literal text is compared,
    # so a quote-style change is not cosmetic either (no unescaper; fail-closed).
    ("string literal text (R-H)", TS_BASE.replace("localhost:8000", "localhost:9000")),
    ("string with // inside changed (R-H)", TS_BASE.replace("http://localhost", "https://localhost")),
    ("template literal text (R-H)", TS_BASE.replace("hello ${x.name} world", "hi ${x.name} there")),
    ("whitespace inside a string literal (R-H)", TS_BASE.replace("localhost:8000", "localhost: 8000")),
    ("whitespace inside a template literal (R-H)", TS_BASE.replace("hello ${x.name}", "hello  ${x.name}")),
    ("quote style (R-H fail-closed consequence, not a lexer bug)", TS_BASE.replace("'./x'", '"./x"')),
    ("identifier", TS_BASE.replace("const msg", "const message")),
    ("operator", TS_BASE.replace("a >= b", "a > b")),
    ("operator split", TS_BASE.replace("a >= b", "a > = b")),
    ("template hole expression", TS_BASE.replace("${x.name}", "${x.id}")),
    ("regex body (// inside regex is not a comment)", TS_BASE.replace("[^/]+/g", "[^/]*/g")),
    ("regex flags", TS_BASE.replace("[^/]+/g", "[^/]+/gi")),
    ("string literal added as argument", TS_BASE.replace("return a >= b ? a : b;", "return g('x') >= b ? a : b;")),
    ("string literal removed", TS_BASE.replace("?? 'http://localhost:8000'", "")),
    ("code turned into comment", TS_BASE.replace("  return a >= b ? a : b;", "  // return a >= b ? a : b;\n  return a;")),
    ("string turned into identifier", TS_BASE.replace("'http://localhost:8000'", "DEFAULT_URL")),
    ("number literal", TS_BASE.replace("b: number): number {", "b: number = 0): number {")),
    ("statement added", TS_BASE.replace("  return a >= b", "  a = a + 1;\n  return a >= b")),
    # Positional placeholders, not dropping: adding/removing a literal is behaviour.
    ("statement with only a literal added", TS_BASE.replace("return a >= b ? a : b;", "return a >= b ? a : b;\n  x.init('cfg');")),
    # One stream a strict prefix of the other: the zip loop sees no difference,
    # only the length check does (review r1 coverage gap — mutation anchor).
    ("pure append at end of file", TS_BASE + "export const extra = 1;\n"),
    ("truncation at end of file", TS_BASE[: TS_BASE.index("export function f")]),
]


@pytest.mark.parametrize("label,after", TS_NOT_COSMETIC, ids=[r[0] for r in TS_NOT_COSMETIC])
def test_ts_code_changes_are_not_cosmetic_and_name_the_first_token(label: str, after: str) -> None:
    v = classify("frontend/lib/x.ts", _b(TS_BASE), _b(after))
    assert v.ok is False, (label, v)
    assert v.first_difference, (label, v)


def test_ts_adding_removing_or_editing_a_literal_is_not_cosmetic_even_when_no_code_token_changes() -> None:
    """`foo()` → `foo('x')` adds an argument and changes nothing else in the
    code stream; under R-H the literal's own text is behaviour too, so
    emptying `` `x` `` is not cosmetic either. Only a comment on the same
    line stays cosmetic."""
    src = "foo();\nbar('a');\nconst t = `x`;\n"
    assert classify("frontend/lib/t.ts", _b(src), _b(src.replace("foo()", "foo('x')"))).ok is False
    assert classify("frontend/lib/t.ts", _b(src), _b(src.replace("bar('a')", "bar()"))).ok is False
    assert classify("frontend/lib/t.ts", _b(src), _b(src.replace("const t = `x`;", "const t = ``;"))).ok is False
    assert classify("frontend/lib/t.ts", _b(src), _b(src.replace("const t = `x`;", "const t = `x` + `y`;"))).ok is False
    assert classify("frontend/lib/t.ts", _b(src), _b(src.replace("const t = `x`;", "const t = `x`; // t"))).ok is True


def test_ts_regex_containing_a_double_slash_is_not_a_comment() -> None:
    """`/\\//g` contains `//`; read as division, the rest of the line (flags,
    later statements) becomes a comment and a change in it would be hidden.
    Since round 6 every `/` is heuristic, so the guard re-lexes this regex
    as division, sees the `//` inside the body turn into a comment, and
    REFUSES the file (accepted, disclosed cost #2 in the module docstring:
    a regex whose body contains two adjacent slashes is never cosmetic-
    eligible — 0 tracked files). Behaviour changes are ok=False either way;
    the comment-only edit is ok=False too, with the guard's reason, and so
    is a regex with the `//` inside a character class."""
    src = "const a = s.replace(/\\//g, '-'); const b = 1;\n"
    assert classify("frontend/lib/t.ts", _b(src), _b(src.replace("const b = 1", "const b = 2"))).ok is False
    assert classify("frontend/lib/t.ts", _b(src), _b(src.replace("/\\//g", "/\\//gi"))).ok is False
    assert classify("frontend/lib/t.ts", _b(src), _b(src.replace("'-'", "'_'"))).ok is False
    v = classify("frontend/lib/t.ts", _b(src), _b(src.replace("const b = 1;", "const b = 1; // b")))
    assert v.ok is False, v
    assert v.reason == "typescript: ambiguous regex/division changes what is ignorable at line 1", v
    cls = "const a = s.replace(/[//]/g, '-');\n// c\n"
    v2 = classify("frontend/lib/t.ts", _b(cls), _b(cls.replace("// c", "// d")))
    assert v2.ok is False and "ambiguous regex/division changes what is ignorable" in v2.reason, v2
    # A regex whose body has no two adjacent slashes is unaffected: its division reading
    # (`/ a \\ /b/g`) lexes to the same partition — no comment appears.
    one = "const a = s.replace(/a\\/b/g, '-');\n// c\n"
    assert classify("frontend/lib/t.ts", _b(one), _b(one.replace("// c", "// d"))).ok is True


def test_ts_template_literal_vs_comment_vs_hole_adversarial_triple() -> None:
    """R-H: only the comment change is cosmetic; template text and the
    `${}` hole are both behaviour, and each names its own token."""
    src = "const s = `count: ${n} items`; // count\n"
    in_template = "const s = `total: ${n} items`; // count\n"
    in_comment = "const s = `count: ${n} items`; // total\n"
    in_hole = "const s = `count: ${m} items`; // count\n"
    vt = classify("frontend/lib/t.ts", _b(src), _b(in_template))
    assert vt.ok is False, vt
    assert vt.first_difference and "total" in vt.first_difference, vt
    assert classify("frontend/lib/t.ts", _b(src), _b(in_comment)).ok is True
    v = classify("frontend/lib/t.ts", _b(src), _b(in_hole))
    assert v.ok is False
    assert v.first_difference and "m" in v.first_difference, v


def test_ts_nested_template_in_hole_is_tokenized_as_code() -> None:
    src = "const s = `a ${cond ? `x${y}` : 'z'} b`;\n"
    assert classify("frontend/lib/t.ts", _b(src), _b(src.replace("a ${", "A ${"))).ok is False
    assert classify("frontend/lib/t.ts", _b(src), _b(src.replace("x${y}", "x${z}"))).ok is False
    assert classify("frontend/lib/t.ts", _b(src), _b(src.replace("cond ?", "!cond ?"))).ok is False
    assert classify("frontend/lib/t.ts", _b(src), _b(src.replace(" b`;", " b`; // s"))).ok is True


def test_ts_division_after_operand_is_not_a_regex() -> None:
    """The heuristic reads `total / count` as division (the `/` is a code
    token). Since round 5 that division is HEURISTIC (since round 6 EVERY
    non-comment `/` is), so the guard re-lexes it as a regex — and a `//`
    comment later on the SAME line supplies the closing slash (`/ count; /`,
    then `/ ratio` divides): the two readings disagree on what is ignorable
    and the file is refused. That is accepted, disclosed cost #1 of the guard:
    a division with a line comment on the same line is never cosmetic-
    eligible. With the comment on its own line the regex reading is
    unterminated (impossible), so the division stands and a comment rewording
    IS cosmetic."""
    src = "const r = total / count; // ratio\nconst q = (a) / b;\n"
    values = [t.value for t in _cosmetic._Lexer(src, jsx=False).run() if t.kind == "code"]
    assert values[:6] == ["const", "r", "=", "total", "/", "count"], values
    same_line = classify("frontend/lib/t.ts", _b(src), _b(src.replace("// ratio", "// mean")))
    assert same_line.ok is False, same_line
    assert same_line.reason == "typescript: ambiguous regex/division changes what is ignorable at line 1", same_line
    assert classify("frontend/lib/t.ts", _b(src), _b(src.replace("total / count", "total / size"))).ok is False
    own_line = "const r = total / count;\n// ratio\nconst q = (a) / b;\n"
    assert classify("frontend/lib/t.ts", _b(own_line), _b(own_line.replace("// ratio", "// mean"))).ok is True
    v = classify("frontend/lib/t.ts", _b(own_line), _b(own_line.replace("total / count", "total / size")))
    assert v.ok is False and v.first_difference and "'size'" in v.first_difference, v


def test_ts_syntax_pathologies_fail_closed() -> None:
    """Unterminated string/template/comment on either side: never cosmetic."""
    ok_src = "const a = 'x';\n"
    for bad in ["const a = 'x;\n", "const a = `x;\n", "/* open\nconst a = 'x';\n"]:
        assert classify("frontend/lib/t.ts", _b(ok_src), _b(bad)).ok is False, bad
        assert classify("frontend/lib/t.ts", _b(bad), _b(ok_src)).ok is False, bad


def test_ts_non_utf8_fails_closed() -> None:
    assert classify("frontend/lib/t.ts", _b("const a = 1;\n"), b"const a = '\xff';\n").ok is False


# Review round 1, blocking: a `/` after `)` or `}` was lexed as division. When it
# is really a regex, a body containing `//`, a quote or a backtick re-lexes the
# rest of the line as a COMMENT (dropped) or a STRING (placeholder) — the
# ignorable kinds — so a behaviour change there classified ok=True. Division vs
# regex after `)`/`}` needs a parser; the lexer fails closed instead.
TS_REGEX_AFTER_OPERAND_PAIRS = [
    (
        "regex body with // after ) hides the rest of the line as a comment",
        "if (x) /[//]/.test(u) && go();\n",
        "if (x) /[//]/.test(u) && stop();\n",
    ),
    (
        "regex body with a quote after ) reads as a string placeholder",
        "if (x) /'a'/.test(s);\n",
        "if (x) /'b'/.test(s);\n",
    ),
    (
        "regex body with a quote after } (block close) reads as a string placeholder",
        "function f() {}\n/'a'/.test(s);\n",
        "function f() {}\n/'b'/.test(s);\n",
    ),
    (
        "regex body with a backtick after ) reads as template text",
        "if (x) /`a`/.test(s);\n",
        "if (x) /`b`/.test(s);\n",
    ),
]


@pytest.mark.parametrize(
    "label,before,after", TS_REGEX_AFTER_OPERAND_PAIRS, ids=[r[0] for r in TS_REGEX_AFTER_OPERAND_PAIRS]
)
def test_ts_regex_after_paren_or_brace_never_hides_a_change(label: str, before: str, after: str) -> None:
    v = classify("frontend/src/x.ts", _b(before), _b(after))
    assert v.ok is False, (label, v)
    assert v.first_difference, (label, v)


def test_ts_ambiguous_slash_after_paren_fails_closed_even_when_it_is_division() -> None:
    """The accepted cost of the rule: `(a + b) / 2; // average` has a second
    `/` on the line, so it is refused on both sides (LexError → not
    cosmetic) rather than guessed. Visible here so S9 knows the shape; a
    parser-free refinement (remember whether the `(` followed if/while/for)
    is deferred because no tracked file currently hits it."""
    src = "const r = (a + b) / 2; // average\n"
    v = classify("frontend/lib/t.ts", _b(src), _b(src.replace("// average", "// mean")))
    assert v.ok is False, v
    assert v.first_difference and "ambiguous" in v.first_difference, v
    with pytest.raises(_cosmetic.LexError):
        _cosmetic.tokenize(src, jsx=False)
    # No second `/` on the line: still plain division, still cosmetic-eligible.
    plain = "const r = (a + b) / 2;\n// average\n"
    assert classify("frontend/lib/t.ts", _b(plain), _b(plain.replace("// average", "// mean"))).ok is True


# Review round 2, blocking: two more members of the round-1 class ("a lexer
# decision that turns code into an ignorable token kind").
#  (M1) the lexer treated only '\n' as a line terminator; JS also ends a line at
#       a bare CR, U+2028 and U+2029, so `// note<CR>go();` swallowed `go();`
#       into the COMMENT token and a change there classified ok=True.
#  (M2) `_prev_is_operand` said False after `++`, `--` and after a regex literal,
#       so the following division `/` opened a "regex" that ran to the next `/`
#       (inside a string) and the lexer resumed MID-STRING: real code landed in a
#       STRING placeholder. `++ /re/`, `-- /re/` and `/a/ /b/` are never valid
#       JS, so treating these as operands is correct, not heuristic.
_HIDE = "; s = '/'; go(); // it's\n"  # a later `/` inside a string, then a quote, then real code
TS_TERMINATOR_AND_OPERAND_PAIRS = [
    ("bare CR after // comment ends the comment", "// note\rgo();\n", "// note\rstop();\n"),
    ("U+2028 after // comment ends the comment", "// note\u2028go();\n", "// note\u2028stop();\n"),
    ("U+2029 after // comment ends the comment", "// note\u2029go();\n", "// note\u2029stop();\n"),
    ("division after postfix ++", "n = i++ / 2" + _HIDE, ("n = i++ / 2" + _HIDE).replace("go()", "stop()")),
    ("division after postfix --", "n = i-- / 2" + _HIDE, ("n = i-- / 2" + _HIDE).replace("go()", "stop()")),
    ("division after a regex literal", "n = /a/ / 2" + _HIDE, ("n = /a/ / 2" + _HIDE).replace("go()", "stop()")),
    ("division after a regex literal with flags", "n = /a/g / 2" + _HIDE, ("n = /a/g / 2" + _HIDE).replace("go()", "stop()")),
]


@pytest.mark.parametrize(
    "label,before,after", TS_TERMINATOR_AND_OPERAND_PAIRS, ids=[r[0] for r in TS_TERMINATOR_AND_OPERAND_PAIRS]
)
def test_ts_line_terminators_and_operand_ends_never_hide_a_change(label: str, before: str, after: str) -> None:
    v = classify("frontend/src/x.ts", _b(before), _b(after))
    assert v.ok is False, (label, v)
    assert v.first_difference, (label, v)


# Sibling-sweep anchors (review r2): every OTHER token kind that can end an
# operand was audited and already answered "operand" — pinned here so a future
# _prev_is_operand edit cannot regress one silently. Same hiding shape as above.
TS_OPERAND_END_ANCHORS = [
    ("identifier", "n = total / 2"),
    ("keyword this", "n = this / 2"),
    # `super` itself can never precede `/` (it must be followed by `.` or `(`), so
    # the audit entry for it is "n/a"; this row exercises the identifier after `super.`.
    ("identifier after super.", "n = super.n / 2"),
    ("literal true", "n = true / 2"),
    ("literal null", "n = null / 2"),
    ("decimal number", "n = 10 / 2"),
    ("float number", "n = 1.5 / 2"),
    ("exponent number", "n = 1e3 / 2"),
    ("bigint number", "n = 10n / 2n"),
    ("hex number", "n = 0x10 / 2"),
    ("closing bracket", "n = a[0] / 2"),
    ("string end", "n = 'a' / 2"),
    ("template end", "n = `a` / 2"),
    ("closing paren, only slash on its line", "n = (a) / 2\n s = '/'; go(); // it's\n"),
]


@pytest.mark.parametrize("label,expr", TS_OPERAND_END_ANCHORS, ids=[r[0] for r in TS_OPERAND_END_ANCHORS])
def test_ts_every_audited_operand_end_lexes_the_next_slash_as_division(label: str, expr: str) -> None:
    """Two claims, pinned separately since round 5. (a) The operand HEURISTIC
    (primary lex, guard not consulted) reads the `/` after each audited
    token as division — a code token `/` followed by the divisor. (b)
    `classify` never says ok=True on the hide shape: either the streams
    differ (the division reading is trusted) or the differential guard
    refuses the file (the token is heuristic and the regex reading would
    hide code). Round 6 made every non-comment `/` heuristic (no grammar
    classification remains), so (b) is satisfied by the guard for every
    row."""
    before = expr + _HIDE if not expr.endswith("\n") else expr
    after = before.replace("go()", "stop()")
    primary = _cosmetic._Lexer(before, jsx=False).run()
    values = [t.value for t in primary if t.kind == "code"]
    assert "/" in values and "go" in values, (label, values)
    v = classify("frontend/src/x.ts", _b(before), _b(after))
    assert v.ok is False, (label, v)
    assert v.first_difference and ("stop" in v.first_difference or "ambiguous regex/division" in v.reason), (label, v)


# Review round 3, blocking: two operand-ending tokens that end an operand only
# by CONTEXT, so `_prev_is_operand` (which looked at the token's own text) said
# "not an operand" and the following division `/` opened a regex that ran to
# the first `/` of a later `///` sequence — leaving `//…` as a COMMENT with the
# real code inside it.
#  (M3) `!` is TS's postfix non-null assertion when the token before it is an
#       operand (`x! / 2`); `x! /re/` is never valid, so that `/` divides.
#  (M4) an identifier right after `.` or `?.` is a property name even when the
#       word is in _NON_OPERAND_KEYWORDS (`cfg.default`, `cfg.in`, `a?.default`).
_HIDE3 = '; u = "///h"; go();\n'  # `///` later on the line: a misread regex ends at the first `/`
TS_CONTEXT_OPERAND_PAIRS = [
    ("division after postfix non-null !", "n = x! / 2" + _HIDE3),
    ("division after a doubled non-null !!", "n = x!! / 2" + _HIDE3),
    ("division after keyword property name .default", "n = cfg.default / 2" + _HIDE3),
    ("division after keyword property name .in", "n = cfg.in / 2" + _HIDE3),
    ("division after optional-chained keyword property ?.default", "n = a?.default / 2" + _HIDE3),
]


@pytest.mark.parametrize("label,before", TS_CONTEXT_OPERAND_PAIRS, ids=[r[0] for r in TS_CONTEXT_OPERAND_PAIRS])
def test_ts_context_dependent_operand_ends_never_hide_a_change(label: str, before: str) -> None:
    after = before.replace("go()", "stop()")
    v = classify("frontend/src/x.ts", _b(before), _b(after))
    assert v.ok is False, (label, v)
    assert v.first_difference, (label, v)


def test_ts_prefix_not_before_a_real_regex_still_lexes_the_regex() -> None:
    """The reviewer's CONSTRAINT: frontend/src/lib/knowledge-bulk.ts:110 has a
    prefix `!` before a real regex with two slashes on the line. `!` must be
    an operand only when what precedes IT is an operand — a blanket rule or
    a `)`/`}`-style refusal would break this file."""
    before = "if (!/^(0|[1-9]\\d*)$/.test(t)) go();\n"
    after = before.replace("go()", "stop()")
    v = classify("frontend/src/x.ts", _b(before), _b(after))
    assert v.ok is False, v
    assert v.first_difference and "stop" in v.first_difference, v
    kinds = [(t.kind, t.value) for t in _cosmetic.tokenize(before, jsx=False)]
    assert ("code", "/^(0|[1-9]\\d*)$/") in kinds, kinds
    # No hiding either way: a comment-only edit on that line stays cosmetic.
    commented = before.replace("go();", "go(); // ok")
    assert classify("frontend/src/x.ts", _b(commented), _b(commented.replace("// ok", "// fine"))).ok is True


def test_tokenizer_postfix_non_null_and_keyword_property_names_are_operands() -> None:
    """Pins the lexer decision itself: the `/` after `x!` and after
    `cfg.default` is a division token, not the start of a regex."""
    for src in ("n = x! / 2;\n", "n = cfg.default / 2;\n", "n = a?.in / 2;\n"):
        values = [t.value for t in _cosmetic.tokenize(src, jsx=False)]
        assert "/" in values and "2" in values, (src, values)
    # And prefix `!` after a non-operand still opens a regex.
    values = [t.value for t in _cosmetic.tokenize("x = !/a/.test(s);\n", jsx=False)]
    assert "/a/" in values, values


# Review round 4: close the class structurally. Three rounds each found one more
# operand-ending token the heuristic mis-answered, so the audit cannot be the
# guarantee. The differential guard is: every `/` whose regex-vs-division
# reading was not settled by grammar (since round 6: every `/` that is not
# `//` or `/*`) is re-lexed with the opposite reading; if
# the two readings disagree on which source spans are IGNORABLE (comment / JSX
# text), the file is refused (`ambiguous regex/division changes what is
# ignorable at line N`). The mutation-style test below proves the guard alone
# catches the historical `/` shapes: `_prev_is_operand` is monkeypatched back
# to its round-2 body (verbatim from 2428304, before ++/--/regex-end/!/dotted
# fixes) and the shapes must still be refused. The bare-CR shape is NOT a `/`
# decision (it was a line-terminator fact, fixed by normalization, which the
# monkeypatch leaves in place) — it is listed for completeness and is refused
# by normalization, not by the guard.


def _round2_prev_is_operand(self: "_cosmetic._Lexer") -> bool:
    """`_prev_is_operand` exactly as committed at 2428304 (round-2 GREEN)."""
    t = self._last_significant()
    if t is None:
        return False
    if t.kind in ("string", "template", "jsx_text"):
        return t.kind != "jsx_text"
    v = t.value
    if v in (")", "]", "}"):
        return True
    if _cosmetic._IDENT_RE.fullmatch(v):
        return v not in _cosmetic._NON_OPERAND_KEYWORDS
    return bool(_cosmetic._NUMBER_RE.fullmatch(v))


TS_HISTORICAL_HIDING_SHAPES = [
    ("bare CR comment swallow (round 2, M1 — normalization, not the guard)", "// note\rgo();\n", False),
    ("i++ / 2 (round 2, M2)", "n = i++ / 2" + _HIDE, True),
    ("regex end / 2 (round 2 sweep)", "n = /a/ / 2" + _HIDE, True),
    ("x! / 2 (round 3, M3)", "n = x! / 2" + _HIDE3, True),
    ("cfg.default / 2 (round 3, M4)", "n = cfg.default / 2" + _HIDE3, True),
    ("a?.in / 2 (round 3, M4)", "n = a?.in / 2" + _HIDE3, True),
]


@pytest.mark.parametrize(
    "label,before,by_guard", TS_HISTORICAL_HIDING_SHAPES, ids=[r[0] for r in TS_HISTORICAL_HIDING_SHAPES]
)
def test_ts_differential_guard_alone_refuses_every_historical_hiding_shape(
    monkeypatch: pytest.MonkeyPatch, label: str, before: str, by_guard: bool
) -> None:
    monkeypatch.setattr(_cosmetic._Lexer, "_prev_is_operand", _round2_prev_is_operand)
    after = before.replace("go()", "stop()")
    v = classify("frontend/src/x.ts", _b(before), _b(after))
    assert v.ok is False, (label, v)
    if by_guard:
        assert "ambiguous regex/division changes what is ignorable at line 1" in v.reason, (label, v)


def test_ts_differential_guard_refuses_a_heuristic_slash_whose_other_reading_hides_code() -> None:
    """With the CURRENT heuristic: `(x)! / 2` — the `/` is heuristic like
    every other, the heuristic says division, the opposite reading (regex
    to the first `/` of `///`) turns `//h"; go();` into a comment. The two
    readings disagree on what is ignorable, so the file is refused with the
    guard's reason — never a traceback, never ok=True."""
    before = "n = (x)! / 2" + _HIDE3
    v = classify("frontend/src/x.ts", _b(before), _b(before.replace("go()", "stop()")))
    assert v.ok is False, v
    assert v.reason == "typescript: ambiguous regex/division changes what is ignorable at line 1", v
    # Same shape, comment-only edit: still refused (the guard is per side, not per diff).
    v2 = classify("frontend/src/x.ts", _b(before + "// a\n"), _b(before + "// b\n"))
    assert v2.ok is False and "ambiguous regex/division changes what is ignorable" in v2.reason, v2


def test_ts_differential_guard_keeps_a_heuristic_slash_whose_other_reading_cannot_lex() -> None:
    """`(a) / 2` with no later `/` on the line: the opposite reading is an
    unterminated regex — impossible for a valid program — so the heuristic's
    division stands and the file is still classified normally."""
    src = "n = (a) / 2;\n// note\n"
    assert classify("frontend/src/x.ts", _b(src), _b(src.replace("note", "remark"))).ok is True
    v = classify("frontend/src/x.ts", _b(src), _b(src.replace("n =", "m =")))
    assert v.ok is False and v.first_difference and "'m'" in v.first_difference, v


def test_ts_differential_guard_caps_heuristic_positions_per_file() -> None:
    """More than 64 heuristic `/` positions in one file: refused with a
    reason naming the cap and the first position beyond it. Round 6 raised
    the cap from 32: with no grammar classification at all EVERY `/` that
    is not `//` or `/*` is heuristic (regex literals included), and the
    largest tracked count is 20 (frontend/src/lib/knowledge-chunk-text-
    rendering.test.ts); 64 leaves headroom and stays far below anything
    that would make the re-lex loop expensive."""
    assert _cosmetic._HEURISTIC_CAP == 64
    line = "n = (a) / b;\n"
    ok_src = line * 64
    assert classify("frontend/src/x.ts", _b(ok_src), _b(ok_src + "// c\n")).ok is True
    too_many = line * 65
    v = classify("frontend/src/x.ts", _b(too_many), _b(too_many + "// c\n"))
    assert v.ok is False, v
    assert "more than 64 heuristic regex/division positions" in v.reason and "line 65" in v.reason, v
    with pytest.raises(_cosmetic.LexError):
        _cosmetic.tokenize(too_many, jsx=False)


# Review round 5: the differential guard only re-lexes positions the lexer
# marks HEURISTIC, so a token wrongly declared "unambiguous regex" is a hole the
# guard cannot see. Round 4 found `>`: it closes TS type arguments (`x as
# Foo<Bar> / 2`), so it CAN end an operand — TypeScript's own scanner never
# decides this at scan time (`reScanSlashToken` / `reScanGreaterToken`: the
# parser rescans `/` and `>` once it knows the syntactic position). The fix
# inverts the burden of proof: the grammar-unambiguous set is an explicit
# ALLOWLIST of tokens that can never end an operand in ANY TypeScript
# construct; every other token is heuristic and therefore guarded. (History:
# round 6 deleted the allowlist too — no grammar classification remains, every
# non-comment `/` is guarded. The rows stay as regression shapes.)
#
# Allowlist deviations from the round-5 brief, each with a valid program (all
# verified with typescript 5.9.3 createSourceFile: 0 diagnostics, BinaryExpression,
# no RegularExpressionLiteral):
#   `>>` `>>>` (and the whole `>`-initial family) — `x as Foo<Bar<Baz>> / 2`:
#       the TS scanner emits `>` alone and the PARSER rescans `>>` only in
#       operator position, but this lexer lexes `>>` greedily.
#   `of`     — `const of = 4; n = of / 2` (contextual keyword, valid identifier).
#   `await`  — `let await = 1; n = await / 2` (identifier outside async / non-module).
#   `yield`  — identifier in sloppy-mode scripts; same class as `await`.
#   keyword after `.` / `?.` — `obj.return / 2`, `x?.new / 2` (property names).
_HIDE5 = _HIDE3

TS_ROUND5_TYPE_ARGUMENT_AND_ALLOWLIST_ROWS = [
    ("as Foo<Bar> / 2 (round-4 blocking)", "n = x as Foo<Bar> / 2" + _HIDE5),
    ("satisfies Foo<Bar> / 2 (round-4 blocking)", "n = x satisfies Foo<Bar> / 2" + _HIDE5),
    ("as Foo<Bar<Baz>> / 2 (nested type args lex as >>)", "n = x as Foo<Bar<Baz>> / 2" + _HIDE5),
    ("<Foo<T>>x / 2 (angle-bracket cast)", "n = <Foo<T>>x / 2" + _HIDE5),
    ("generic call f<T>(x) / 2", "n = f<T>(x) / 2" + _HIDE5),
    ("arrow with type params <T,>(x: T) => x then g(1) / 2", "const g = <T,>(x: T) => x; n = g(1) / 2" + _HIDE5),
    ("contextual keyword `of` as identifier", "const of = 4; n = of / 2" + _HIDE5),
    ("`await` as identifier", "let await = 1; n = await / 2" + _HIDE5),
    ("`yield` as identifier", "let yield = 1; n = yield / 2" + _HIDE5),
    ("keyword property name obj.return", "n = obj.return / 2" + _HIDE5),
    ("keyword property name x?.new", "n = x?.new / 2" + _HIDE5),
    ("keyword property name x.in", "n = x.in / 2" + _HIDE5),
    ("keyword property name x.typeof", "n = x.typeof / 2" + _HIDE5),
]


@pytest.mark.parametrize("ext", ["ts", "tsx"])
@pytest.mark.parametrize(
    "label,before", TS_ROUND5_TYPE_ARGUMENT_AND_ALLOWLIST_ROWS, ids=[r[0] for r in TS_ROUND5_TYPE_ARGUMENT_AND_ALLOWLIST_ROWS]
)
def test_ts_type_argument_close_and_allowlist_shapes_never_hide_a_change(label: str, before: str, ext: str) -> None:
    """Each row is a valid program in which the `/` DIVIDES after a token the
    round-4 grammar declared 'unambiguous regex' (or a token whose status
    depends on context). A behaviour change hidden behind `///` on the same
    line must be classified correctly (streams differ) or REFUSED (the guard's
    ambiguity reason, or the round-1 `)` refusal) — never ok=True."""
    after = before.replace("go()", "stop()")
    v = classify(f"frontend/src/x.{ext}", _b(before), _b(after))
    assert v.ok is False, (label, ext, v)


@pytest.mark.parametrize("ext", ["ts", "tsx"])
def test_ts_comparison_then_regex_still_tokenizes_and_classifies(ext: str) -> None:
    """`a > /re/.test(x)`: comparison then a real regex. `>` is heuristic now
    (it may close type arguments), but the opposite reading (division) lexes
    to the same ignorable partition — or cannot lex — so the file still
    tokenizes; a behaviour change is ok=False and a comment-only edit ok=True."""
    before = "if (a > /re/.test(x)) go(); // c\n"
    v = classify(f"frontend/src/x.{ext}", _b(before), _b(before.replace("go()", "stop()")))
    assert v.ok is False and v.first_difference and "stop" in v.first_difference, v
    assert classify(f"frontend/src/x.{ext}", _b(before), _b(before.replace("// c", "// d"))).ok is True
    kinds = [(t.kind, t.value) for t in _cosmetic.tokenize(before, jsx=(ext == "tsx"))]
    assert ("code", "/re/") in kinds, kinds


# Review round 6 (owner decision, 2026-09-05): NO grammar classification at all.
# Round 5 found the sixth member of the class "a token declared unambiguous that
# is not": a PrivateIdentifier spelled with a reserved word (`this.#return`,
# `this.#new` — ECMAScript allows any IdentifierName after `#`). The lexer
# emitted `#` and `return` separately, the allowlist said `return` "can only
# open a regex", the heuristic agreed, the position was never recorded, and
# `/ 2; u = "/` was read as a regex with `//h"; go();` a comment: ok=True on a
# behaviour change (typescript 5.9.3: 0 diagnostics, BinaryExpression). The
# class is the EXISTENCE of a grammar classification, so it is removed: the only
# unambiguous slashes are `//` and `/*` (an empty regex is not valid JS); every
# other `/` is heuristic and re-lexed with the opposite reading. `#`+IdentifierName
# is lexed as ONE token (as TypeScript's scanner emits PrivateIdentifier) and is
# an operand, so the primary lex is right and real files are not refused.
_HIDE6 = _HIDE3

TS_ROUND6_PRIVATE_NAME_ROWS = [
    ("this.#return / 2 (round-5 blocking)", "class A { #return = 1; f() { return this.#return / 2" + _HIDE6 + "} }\n"),
    ("this.#new / 2 (round-5 blocking)", "class A { #new = 1; f() { return this.#new / 2" + _HIDE6 + "} }\n"),
    ("this.#in / 2", "class A { #in = 1; f() { return this.#in / 2" + _HIDE6 + "} }\n"),
    ("this?.#typeof / 2", "class A { #typeof = 1; f() { return this?.#typeof / 2" + _HIDE6 + "} }\n"),
    ("static A.#delete / 2", "class A { static #delete = 1; static f() { return A.#delete / 2" + _HIDE6 + "} }\n"),
]


@pytest.mark.parametrize("ext", ["ts", "tsx"])
@pytest.mark.parametrize("label,before", TS_ROUND6_PRIVATE_NAME_ROWS, ids=[r[0] for r in TS_ROUND6_PRIVATE_NAME_ROWS])
def test_ts_reserved_word_private_names_never_hide_a_change(label: str, before: str, ext: str) -> None:
    """Each row is a valid program in which `/` DIVIDES after a private name
    spelled with a reserved word. A behaviour change hidden behind `///` on
    the same line is classified correctly (streams differ) or REFUSED —
    never ok=True."""
    after = before.replace("go()", "stop()")
    v = classify(f"frontend/src/x.{ext}", _b(before), _b(after))
    assert v.ok is False, (label, ext, v)


@pytest.mark.parametrize("name", ["#return", "#new", "#v"])
def test_tokenizer_private_name_is_one_operand_token(name: str) -> None:
    """`#`+IdentifierName is one code token and ends an operand, whatever the
    word after `#`: the `/` after it divides in the PRIMARY lex (so a real
    file is not refused), and with the comment on its own line the regex
    reading is unterminated, so the division stands: a comment reword is
    cosmetic and a code edit is not."""
    src = f"n = this.{name} / 2;\n// c\n"
    toks = _cosmetic.tokenize(src, jsx=False)
    code = [t.value for t in toks if t.kind == "code"]
    assert code == ["n", "=", "this", ".", name, "/", "2", ";"], code
    assert classify("frontend/src/x.ts", _b(src), _b(src.replace("// c", "// d"))).ok is True
    v = classify("frontend/src/x.ts", _b(src), _b(src.replace("n =", "m =")))
    assert v.ok is False and v.first_difference and "'m'" in v.first_difference, v


def test_ts_no_grammar_classification_every_non_comment_slash_is_heuristic() -> None:
    """Structural anchor for the rows above (behavioural sibling: the two-
    sided property test below). Since round 6 the lexer has no grammar
    classification of `/` at all — no lexer method or module constant is
    named for one — and EVERY `/` outside a comment (division, `/=`, and the
    opening of a regex literal, after ANY token or at start of file) is
    recorded as a heuristic position for the differential guard."""
    assert not [n for n in dir(_cosmetic._Lexer) if "grammar" in n.lower()], dir(_cosmetic._Lexer)
    assert not [n for n in dir(_cosmetic) if "REGEX_AFTER" in n or "grammar" in n.lower()], dir(_cosmetic)
    sources = [
        "/a/.test(s); n = (/b/); m = x, /c/; return /d/; k = x.return / 2; a /= 3;\n",
        "n = 5 / 2;\nm = (a) / b;\n/re/.test(u);\n",
        "const r = s.replace(/\\//g, '-');\n",
        "// comment / not counted\n/* block / neither */\nn = a / b;\n",
    ]
    for src in sources:
        lx = _cosmetic._Lexer(src, jsx=False)
        lx.run()
        slash_tokens = [t for t in lx.out if t.kind == "code" and t.value.startswith("/")]
        assert len(lx.heuristic_slashes) == len(slash_tokens), (src, lx.heuristic_slashes, slash_tokens)


def test_lexer_line_lookup_is_constant_time() -> None:
    """Round-5 NB: `_line()` counted newlines from offset 0 on every emitted
    token, so lexing was quadratic (6000 x ~100-char lines: 5.1 s). It must be
    O(1) per lookup (precomputed newline offsets + bisect) with the exact
    `count('\\n', 0, pos) + 1` semantics kept — a position ON a newline is
    still on the line that newline ends. Budget: 6000 generated lines in
    under 0.5 s for one primary lex."""
    lx = _cosmetic._Lexer("a\nb\n\nc", jsx=False)
    assert [lx._line(p) for p in range(7)] == [1, 1, 2, 2, 3, 4, 4]
    line = "export const value{0} = compute(alpha{0}, beta{0}) + gamma[{0}] * delta.epsilon({0}, 'zeta{0}');\n"
    src = "".join(line.format(i) for i in range(6000))
    started = time.perf_counter()
    toks = _cosmetic._Lexer(src, jsx=False).run()
    elapsed = time.perf_counter() - started
    assert toks[-1].line == 6000, toks[-1]
    assert elapsed < 0.5, f"lexing 6000 lines took {elapsed:.2f}s"


_SCALING_LINE = "export const value{0} = compute(alpha{0}, beta{0}) + gamma[{0}] * delta.epsilon({0}, 'zeta{0}');\n"


def _lex_seconds(n_lines: int, repeats: int = 3) -> float:
    """Best-of-`repeats` wall time to lex `n_lines` identical-template lines.
    The minimum discards scheduler/GC jitter; the template is shared by every
    caller so the token mix per line is identical and only N varies."""
    src = "".join(_SCALING_LINE.format(i) for i in range(n_lines))
    best = float("inf")
    for _ in range(repeats):
        started = time.perf_counter()
        toks = _cosmetic._Lexer(src, jsx=False).run()
        best = min(best, time.perf_counter() - started)
        assert toks[-1].line == n_lines, toks[-1]
    return best


def _lex_scaling_ratio(n_lines: int, repeats: int = 3) -> float:
    """time(2N) / time(N). Linear lexing gives ~2; a `_line()` that recounts
    newlines from offset 0 on every emitted token gives ~4."""
    return _lex_seconds(2 * n_lines, repeats) / _lex_seconds(n_lines, repeats)


def _quadratic_line(self: "_cosmetic._Lexer", pos: int) -> int:
    """The Round-5 form of `_line()` before the fix: count newlines from
    offset 0 on every call — O(pos) per lookup, O(n^2) per lex."""
    return self.s.count("\n", 0, pos) + 1


def test_lexer_scales_linearly_in_input_size() -> None:
    """CI-E: the property the Round-5 fix bought is algorithmic — `_line()` is
    O(1) (bisect over precomputed newline offsets), so a lex is linear in its
    input. An absolute wall-clock budget measures the runner's CPU, not that
    property (a GitHub runner took 0.85 s against a 0.5 s budget on correct
    code). Assert scaling instead: doubling the input must not much more than
    double the time. Linear measures ~2.0; the quadratic form ~4.0; 3 is the
    midpoint. 3000/6000 lines, best of three, so the timings are tens of
    milliseconds — well above timer granularity — on any host."""
    ratio = _lex_scaling_ratio(3000)
    assert ratio < 3, f"lexing 6000 lines took {ratio:.2f}x as long as 3000 — `_line()` is not O(1)"


def test_lexer_scaling_check_catches_the_quadratic_line_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    """Behavioural teeth for the scaling assertion: with `_line()` put back to
    its pre-fix `count()` form the SAME measurement must report a ratio at or
    above the threshold, or the check above guards nothing. 1000/2000 lines
    keeps the deliberately quadratic lex to a few seconds (measured 3.9x)."""
    monkeypatch.setattr(_cosmetic._Lexer, "_line", _quadratic_line)
    ratio = _lex_scaling_ratio(1000)
    assert ratio >= 3, f"quadratic `_line()` only scaled {ratio:.2f}x — the scaling check has no teeth"


def _always_operand(self: "_cosmetic._Lexer") -> bool:
    """One worst heuristic: everything is an operand, so every `/` divides."""
    return True


def _never_operand(self: "_cosmetic._Lexer") -> bool:
    """The other worst heuristic: nothing is an operand, so every `/` opens
    a regex."""
    return False


TS_ALL_ROUNDS_HIDING_SHAPES = [r[1] for r in TS_HISTORICAL_HIDING_SHAPES] + [
    "n = (x)! / 2" + _HIDE3,
    "n = (a + b) / 2" + _HIDE3,
    "if (x) /re/.test(u); // a/b\ngo();\n",
    "n = 5 / 2" + _HIDE3,
    "n = 'a' / 2" + _HIDE3,
    "n = `a` / 2" + _HIDE3,
    "n = a[0] / 2" + _HIDE3,
    "n = total / 2" + _HIDE3,
    "n = this / 2" + _HIDE3,
    "if (a > /re/.test(x)) go(); // c\n",
    *[r[1] for r in TS_ROUND5_TYPE_ARGUMENT_AND_ALLOWLIST_ROWS],
    *[r[1] for r in TS_ROUND6_PRIVATE_NAME_ROWS],
]


@pytest.mark.parametrize("ext", ["ts", "tsx"])
@pytest.mark.parametrize("heuristic", [_always_operand, _never_operand], ids=["always-division", "always-regex"])
@pytest.mark.parametrize("before", TS_ALL_ROUNDS_HIDING_SHAPES, ids=[repr(s[:28]) for s in TS_ALL_ROUNDS_HIDING_SHAPES])
def test_ts_differential_guard_refuses_every_shape_under_both_worst_case_heuristics(
    monkeypatch: pytest.MonkeyPatch, before: str, heuristic: object, ext: str
) -> None:
    """The two-sided property (round 6): with `_prev_is_operand` replaced by
    EITHER constant answer — always division, always regex — every hiding
    shape from rounds 1-6 is still REFUSED (ok=False): by the guard's
    ambiguity reason, by a cannot-tokenize refusal, or by the streams
    differing — never ok=True. There is no grammar answer left to be wrong,
    so the guard alone carries the property. Mutation: `return` at the top
    of `_differential_guard` must fail this test."""
    monkeypatch.setattr(_cosmetic._Lexer, "_prev_is_operand", heuristic)
    after = before.replace("go()", "stop()")
    v = classify(f"frontend/src/x.{ext}", _b(before), _b(after))
    assert v.ok is False, (before, ext, v)


def test_ts_raw_u2028_inside_a_string_literal_is_the_accepted_cost_of_normalization() -> None:
    """A raw U+2028 inside a `'…'` literal is legal ES2019, but after line-
    terminator normalization it is an unterminated string → LexError → not
    cosmetic on either side (fail-closed). Visible here so S9 knows the
    shape; the every-tracked-file test measures that no tracked file hits
    it. A raw CR inside a string is a JS SyntaxError anyway."""
    for ch in ("\u2028", "\u2029", "\r"):
        src = f"const s = 'a{ch}b';\n"
        v = classify("frontend/lib/t.ts", _b(src), _b(src + "// c\n"))
        assert v.ok is False, (repr(ch), v)
        assert v.first_difference and "unterminated string" in v.first_difference, (repr(ch), v)
        assert classify("frontend/lib/t.ts", _b(src + "// c\n"), _b(src)).ok is False
    # Inside a template literal a line terminator is legal and normalized text is compared.
    src = "const s = `a\u2028b`;\n"
    assert classify("frontend/lib/t.ts", _b(src), _b(src + "// c\n")).ok is True
    assert classify("frontend/lib/t.ts", _b(src), _b(src.replace("\u2028", "\r\n"))).ok is True


def test_tokenizer_regex_end_is_an_operand_but_slash_punctuators_are_not() -> None:
    """`/=/` (a regex matching `=`) ends an operand; `/=` (compound assign)
    and `/` (division) do not. Pinned at tokenizer level so a punctuator-
    table change cannot silently regress the regex-end rule."""
    toks = _cosmetic.tokenize("a = /=/ / 2;\nb /= /x/.source.length;\n", jsx=False)
    code = [t.value for t in toks if t.kind == "code"]
    assert code == ["a", "=", "/=/", "/", "2", ";", "b", "/=", "/x/", ".", "source", ".", "length", ";"], code


def test_ts_leading_bom_is_cosmetic_like_the_python_side() -> None:
    """`ast.parse` honours a UTF-8 BOM, so adding one to a .py is cosmetic;
    the TS side must not glue U+FEFF onto the first identifier."""
    src = "const a = 1;\n"
    assert classify("frontend/lib/t.ts", _b(src), b"\xef\xbb\xbf" + _b(src)).ok is True
    assert classify("frontend/lib/t.ts", b"\xef\xbb\xbf" + _b(src), _b(src)).ok is True
    assert classify("src/pkg/m.py", _b(src.replace("const ", "")), b"\xef\xbb\xbf" + _b(src.replace("const ", ""))).ok is True


TSX_BASE = (
    "import React from 'react';\n"
    "export function Card({ title, n }: { title: string; n: number }) {\n"
    "  return (\n"
    "    <div className=\"card\" data-n={n}>\n"
    "      <h1 title=\"heading\">Welcome to the dashboard</h1>\n"
    "      {n > 0 ? <span>{n} items</span> : <em>none</em>}\n"
    "      <p>\n"
    "        Some copy here.\n"
    "      </p>\n"
    "    </div>\n"
    "  );\n"
    "}\n"
)

TSX_COSMETIC = [
    ("jsx text", TSX_BASE.replace("Welcome to the dashboard", "Welcome to your dashboard")),
    ("jsx text multiline", TSX_BASE.replace("Some copy here.", "Different copy, still text.")),
    ("jsx text around hole", TSX_BASE.replace("{n} items", "{n} things")),
    ("jsx text whitespace", TSX_BASE.replace("      <p>\n        Some copy here.\n      </p>\n", "      <p>Some copy here.</p>\n")),
    ("comment in jsx expression container", TSX_BASE.replace("{n > 0 ?", "{/* count */ n > 0 ?")),
]


@pytest.mark.parametrize("label,after", TSX_COSMETIC, ids=[r[0] for r in TSX_COSMETIC])
def test_tsx_text_changes_are_cosmetic(label: str, after: str) -> None:
    v = classify("frontend/app/card.tsx", _b(TSX_BASE), _b(after))
    assert v.ok is True, (label, v)


TSX_NOT_COSMETIC = [
    # R-H: a JSX attribute value is a StringLiteral and `{'a'}` is a string in a
    # container — both are literals, not JSX text nodes → behaviour.
    ("attribute string value (R-H)", TSX_BASE.replace('title="heading"', 'title="header"')),
    ("attribute renamed", TSX_BASE.replace('title="heading"', 'aria-label="heading"')),
    ("attribute added", TSX_BASE.replace('title="heading"', 'title="heading" hidden')),
    ("attribute removed", TSX_BASE.replace(' title="heading"', "")),
    ("attribute expression", TSX_BASE.replace("data-n={n}", "data-n={n + 1}")),
    ("tag renamed", TSX_BASE.replace("<h1 title", "<h2 title").replace("</h1>", "</h2>")),
    ("element added", TSX_BASE.replace("      <p>\n", "      <hr />\n      <p>\n")),
    ("element removed", TSX_BASE.replace("      <p>\n        Some copy here.\n      </p>\n", "")),
    ("hole expression", TSX_BASE.replace("{n} items", "{n * 2} items")),
    ("condition", TSX_BASE.replace("n > 0", "n >= 0")),
    ("text replaced by expression", TSX_BASE.replace("Welcome to the dashboard", "{greeting}")),
    ("expression replaced by text", TSX_BASE.replace("{n} items", "n items")),
    ("text where there was none", TSX_BASE.replace("<span>{n} items</span>", "<span>{n} items</span>extra")),
    # Placeholders are positional for JSX text too: adding copy to an empty element
    # or emptying one is a change in what renders, not a rewording.
    ("jsx text added where there was only whitespace", TSX_BASE.replace('data-n={n}>\n', 'data-n={n}>Header\n')),
    ("jsx text removed", TSX_BASE.replace("<em>none</em>", "<em></em>")),
]


@pytest.mark.parametrize("label,after", TSX_NOT_COSMETIC, ids=[r[0] for r in TSX_NOT_COSMETIC])
def test_tsx_structural_and_expression_changes_are_not_cosmetic(label: str, after: str) -> None:
    v = classify("frontend/app/card.tsx", _b(TSX_BASE), _b(after))
    assert v.ok is False, (label, v)
    assert v.first_difference, (label, v)


def test_tsx_string_inside_a_container_is_a_literal_not_jsx_text() -> None:
    """R-H boundary inside JSX: `<em>none</em>` → `<em>nothing</em>` is a
    text node (cosmetic); `<em>{'none'}</em>` → `<em>{'nothing'}</em>` and
    `` {`none`} `` → `` {`nothing`} `` are string / template literals inside
    an expression container (behaviour). Same rendered output, different
    rule — the tokenizer, not the author, decides."""
    text = "const e = <em>none</em>;\n"
    assert classify("frontend/app/u.tsx", _b(text), _b(text.replace("none", "nothing"))).ok is True
    quoted = "const e = <em>{'none'}</em>;\n"
    v = classify("frontend/app/u.tsx", _b(quoted), _b(quoted.replace("none", "nothing")))
    assert v.ok is False, v
    assert v.first_difference and "nothing" in v.first_difference, v
    templ = "const e = <em>{`none`}</em>;\n"
    assert classify("frontend/app/u.tsx", _b(templ), _b(templ.replace("none", "nothing"))).ok is False


def test_tsx_generic_arrow_is_not_mistaken_for_a_jsx_tag() -> None:
    """`<T,>(x: T) => x` in a .tsx file: a `,` inside what looked like a tag
    bails back to operator lexing, so a change in the arrow body is code,
    not ignorable JSX text. (Two lines of defence: the illegal-character
    bail-out, and the unterminated/mismatched-element bail-out at EOF —
    removing only the first still passes this test because the second
    catches it; the first exists to fail fast and keep the diagnosis local.)"""
    src = "const id = <T,>(x: T): T => x;\nconst g = <T extends object>(v: T) => v;\n"
    assert classify("frontend/app/u.tsx", _b(src), _b(src.replace("=> x;", "=> x; // id"))).ok is True
    v = classify("frontend/app/u.tsx", _b(src), _b(src.replace("=> x;", "=> null;")))
    assert v.ok is False, v
    v2 = classify("frontend/app/u.tsx", _b(src), _b(src.replace("=> v;", "=> ({ ...v });")))
    assert v2.ok is False, v2


def test_tsx_comparison_operators_are_not_jsx() -> None:
    src = "const ok = a < b && c > d;\nconst arr: Array<string> = [];\n"
    assert classify("frontend/app/u.tsx", _b(src), _b(src + "// c\n")).ok is True
    assert classify("frontend/app/u.tsx", _b(src), _b(src.replace("c > d", "c > e"))).ok is False
    assert classify("frontend/app/u.tsx", _b(src), _b(src.replace("Array<string>", "Array<number>"))).ok is False


def test_ts_file_does_not_enter_jsx_mode() -> None:
    """In .ts, `<T>expr` is a type assertion — the `>` must not start a JSX
    text run that would hide the following code. The sample is chosen so
    that JSX mode lexes it SUCCESSFULLY (the comment supplies a closing
    tag) and calls the change cosmetic; the same bytes through `classify`
    on a .ts path must say not cosmetic. Mutating `jsx=(suffix == ".tsx")`
    to `jsx=True` flips the second assertion (review r1: the old sample
    LexError'd at EOF under jsx=True, so it could not tell)."""
    src = "const v = <number>raw;\n// </number>\n"
    after = src.replace("raw", "cooked")
    masked = _cosmetic._classify_typescript("frontend/lib/u.ts", _b(src), _b(after), jsx=True)
    assert masked.ok is True, masked  # what JSX mode would wrongly say
    v = classify("frontend/lib/u.ts", _b(src), _b(after))
    assert v.ok is False, v
    assert v.first_difference and "cooked" in v.first_difference, v
    assert classify("frontend/lib/u.ts", _b(src), _b(src.replace("<number>", "<string>"))).ok is False


# --- tokenizer-level mutation anchors ------------------------------------------


def test_tokenizer_keeps_double_slash_inside_string_as_string() -> None:
    toks = _cosmetic.tokenize("const u = 'http://x' + y; // c\n", jsx=False)
    kinds = [t.kind for t in toks]
    assert "string" in kinds and "comment" in kinds
    assert [t.value for t in toks if t.kind == "code"] == ["const", "u", "=", "+", "y", ";"]


def test_tokenizer_lexes_template_holes_as_code() -> None:
    toks = _cosmetic.tokenize("`a ${x + 1} b ${`n${y}`}`", jsx=False)
    code = [t.value for t in toks if t.kind == "code"]
    # `${` / `}` are structure (a hole boundary) and stay in the compared stream.
    assert code == ["${", "x", "+", "1", "}", "${", "${", "y", "}", "}"], code
    assert sum(1 for t in toks if t.kind == "template") >= 3


def test_tokenizer_jsx_text_and_attributes() -> None:
    toks = _cosmetic.tokenize('<p className="a">Hi {n}</p>', jsx=True)
    kinds_values = [(t.kind, t.value) for t in toks]
    assert ("jsx_text", "Hi ") in kinds_values, kinds_values
    assert ("string", '"a"') in kinds_values
    code = [v for k, v in kinds_values if k == "code"]
    assert code == ["<", "p", "className", "=", ">", "{", "n", "}", "</", "p", ">"], code


def test_every_tracked_ts_and_tsx_file_in_this_repo_tokenizes() -> None:
    """The lexer's heuristics (regex, template holes, JSX) against every
    real .ts/.tsx the repo tracks: no LexError, and a CRLF-only rewrite of
    each file classifies as cosmetic. Reads source files only — never the
    ledger."""
    out = subprocess.run(["git", "ls-files", "--", "*.ts", "*.tsx"], cwd=REPO_ROOT, capture_output=True, text=True, check=True)
    files = [f for f in out.stdout.split("\n") if f and "node_modules" not in f]
    assert len(files) > 50, files
    counts: list[tuple[int, str]] = []
    for rel in files:
        blob = (REPO_ROOT / rel).read_bytes()
        jsx = rel.endswith(".tsx")
        _cosmetic.tokenize(blob.decode("utf-8"), jsx=jsx)  # must not raise
        v = _cosmetic._classify_typescript(rel, blob, blob.replace(b"\n", b"\r\n"), jsx=jsx)
        assert v.ok is True, (rel, v)
        primary = _cosmetic._Lexer(blob.decode("utf-8"), jsx=jsx)
        primary.run()
        counts.append((len(primary.heuristic_slashes), rel))
    # Round 6 cap measurement: with every non-comment `/` heuristic, the
    # largest tracked file has 20 positions; the cap (64) must keep headroom.
    counts.sort(reverse=True)
    assert counts[0][0] <= _cosmetic._HEURISTIC_CAP // 2, counts[:5]
    assert not [c for c in counts if c[0] > _cosmetic._HEURISTIC_CAP], counts[:5]


# --- classify_diff over a throwaway git repo ----------------------------------


def _git(args: list[str], cwd: Path) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_DATE": "2026-06-15T00:00:00",
        "GIT_COMMITTER_DATE": "2026-06-15T00:00:00",
    }
    proc = subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, env=env)
    return proc.stdout.strip()


def _init_repo(path: Path) -> None:
    _git(["init", "-q"], path)
    _git(["config", "user.email", "t@example.com"], path)
    _git(["config", "user.name", "Test"], path)


def _commit_all(path: Path, message: str) -> str:
    _git(["add", "-A"], path)
    _git(["commit", "-q", "-m", message], path)
    return _git(["rev-parse", "HEAD"], path)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_classify_diff_reports_one_verdict_per_changed_path(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    _write(repo / "src/pkg/a.py", 'def f():\n    """doc"""\n    return 1\n')
    _write(repo / "src/pkg/b.py", "x = 1\n")
    _write(repo / "docs/guide.md", "# Guide\n")
    _write(repo / "frontend/app/c.tsx", "export const C = () => <p>Hi</p>;\n")
    _write(repo / "untouched.py", "y = 2\n")
    base = _commit_all(repo, "base")
    _write(repo / "src/pkg/a.py", 'def f():\n    """reworded doc"""\n    return 1\n')
    _write(repo / "src/pkg/b.py", "x = 2\n")
    _write(repo / "docs/guide.md", "# Guide\n\nMore words.\n")
    _write(repo / "frontend/app/c.tsx", "export const C = () => <p>Hello</p>;\n")
    head = _commit_all(repo, "head")

    verdicts = classify_diff(repo, base, head)
    by_path = {v.path: v for v in verdicts}
    assert sorted(by_path) == ["docs/guide.md", "frontend/app/c.tsx", "src/pkg/a.py", "src/pkg/b.py"]
    assert [v.path for v in verdicts] == sorted(by_path), "verdicts are sorted by path"
    assert by_path["src/pkg/a.py"].ok is True
    assert by_path["docs/guide.md"].ok is True
    assert by_path["frontend/app/c.tsx"].ok is True
    assert by_path["src/pkg/b.py"].ok is False
    assert by_path["src/pkg/b.py"].first_difference and "Constant" in by_path["src/pkg/b.py"].first_difference


def test_classify_diff_renamed_file_is_never_cosmetic(tmp_path: Path) -> None:
    """A rename (even with byte-identical content) surfaces as a deletion
    plus an addition — both non-cosmetic — never as a silent 'modified'."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    _write(repo / "docs/old-name.md", "# Same content\n")
    base = _commit_all(repo, "base")
    _git(["mv", "docs/old-name.md", "docs/new-name.md"], repo)
    head = _commit_all(repo, "rename")

    verdicts = classify_diff(repo, base, head)
    by_path = {v.path: v for v in verdicts}
    assert sorted(by_path) == ["docs/new-name.md", "docs/old-name.md"], by_path
    assert by_path["docs/old-name.md"].ok is False and "deleted" in by_path["docs/old-name.md"].reason
    assert by_path["docs/new-name.md"].ok is False and "added" in by_path["docs/new-name.md"].reason


def test_classify_diff_added_and_deleted_files(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    _write(repo / "docs/a.md", "a\n")
    _write(repo / "docs/b.md", "b\n")
    base = _commit_all(repo, "base")
    (repo / "docs/b.md").unlink()
    _write(repo / "docs/c.md", "c\n")
    head = _commit_all(repo, "head")

    by_path = {v.path: v for v in classify_diff(repo, base, head)}
    assert set(by_path) == {"docs/b.md", "docs/c.md"}
    assert by_path["docs/b.md"].ok is False and "deleted" in by_path["docs/b.md"].reason
    assert by_path["docs/c.md"].ok is False and "added" in by_path["docs/c.md"].reason


def test_classify_diff_empty_range_yields_no_verdicts(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    _write(repo / "docs/a.md", "a\n")
    base = _commit_all(repo, "base")
    assert classify_diff(repo, base, base) == []


def test_classify_diff_raises_on_unresolvable_sha(tmp_path: Path) -> None:
    """A git failure must never read as 'nothing non-cosmetic'."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    _write(repo / "docs/a.md", "a\n")
    base = _commit_all(repo, "base")
    with pytest.raises(RuntimeError):
        classify_diff(repo, base, "0000000000000000000000000000000000000000")
