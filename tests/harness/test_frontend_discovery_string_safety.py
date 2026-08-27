"""RED, then GREEN, for a real bug found while building fix 10's assertion
inventory (docs/harness-fixes/10-amendment-classifier.md): `_frontend_
discovery.py`'s `_strip_comments` is a plain, string-unaware regex pair
(`_BLOCK_COMMENT_RE`, `_LINE_COMMENT_RE`), and its own docstring claims
that's safe here because "no e2e spec's string/template literals contain
`//`... no `http://`/`https://` literal anywhere in `e2e/tests/**`."

That claim is false at HEAD: both `e2e/tests/agents-pagination.spec.ts` and
`e2e/tests/fixture-disposal.spec.ts` contain
`process.env.E2E_API_BASE_URL ?? "http://localhost:8000"`. The naive
`_LINE_COMMENT_RE` (`//[^\n]*`) matches the `//localhost:8000"` inside that
string as if it were a line comment and strips it — leaving an
UNTERMINATED string literal for the rest of the file. Every consumer that
tracks quote state from that point on (fix 10's `tools.harness._assertions`
TS tokenizer, via `_blank_strings_and_templates`) then treats the entire
remainder of the file as "inside a string" and blanks it, which is how this
was found: both real spec files produced an empty assertion inventory
(0 tests) even though each plainly contains `test(...)` blocks with real
`expect(...)` assertions.

This is a defect in the shared helper itself, not in fix 10's own new code
— `_strip_comments` needs to be string/template-literal aware so a `//` or
`/* `/`*/` sequence sitting inside a string is left alone.
"""
from __future__ import annotations

from tests.invariants._frontend_discovery import _strip_comments


def test_a_line_comment_marker_inside_a_double_quoted_string_is_not_treated_as_a_comment() -> None:
    source = 'const API_BASE_URL = process.env.E2E_API_BASE_URL ?? "http://localhost:8000";\nconst kept = "still here";\n'

    cleaned = _strip_comments(source)

    assert '"http://localhost:8000"' in cleaned
    assert "still here" in cleaned


def test_a_real_spec_files_assertions_survive_comment_stripping() -> None:
    """The actual regression this bug caused: `agents-pagination.spec.ts`'s
    `http://localhost:8000` line sits BEFORE its `test(...)` blocks, so a
    corrupted comment-strip silently truncates the string and everything
    after it reads as "inside a string" for the remainder of the file —
    losing every real assertion in both of its tests."""
    import pathlib

    path = pathlib.Path(__file__).resolve().parents[2] / "e2e" / "tests" / "agents-pagination.spec.ts"
    source = path.read_text()

    cleaned = _strip_comments(source)

    assert '"http://localhost:8000"' in cleaned
    # a genuine, later assertion from the second test in this file — must
    # still be present and not swallowed as "inside a string"
    assert "expect(" in cleaned
