"""The single strict YAML entry point for every tool under `tools/harness/`
(fix 03, docs/harness-fixes/03-strict-yaml-loading.md).

`yaml.safe_load` (PyYAML) silently keeps the LAST of two duplicate keys, at
ANY depth — a record can display one block to a human and hand a different
one to every tool that reads it, with no error anywhere. Built on
`ruamel.yaml`'s round-trip loader (`YAML(typ="rt")`,
`allow_duplicate_keys=False`), which raises `ruamel.yaml.constructor.
DuplicateKeyError` with an exact line for the offending (repeated) key at
any nesting depth — not just top-level, which is all a hand-rolled
column-zero text scanner (the retired `duplicate_top_level_keys`) could
ever see.

No other module under `tools/harness/` may call `yaml.safe_load`/
`yaml.load` directly — see `tests/harness/test_no_direct_safe_load.py`'s
AST rule. Every reader routes through `load_strict`/`load_strict_file`
here; fix 07's round-trip (comment-preserving) writer will use
`load_roundtrip`.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap
from ruamel.yaml.constructor import DuplicateKeyError as _RuamelDuplicateKeyError

# Matches a mapping key at the START of a (possibly indented, possibly
# list-item-prefixed) line: double-quoted (with `\"` escapes), single-quoted
# (with `''` escapes), or bare. Used only to recover the human-readable key
# name and a best-effort parent path from raw source text — ruamel's own
# DuplicateKeyError message embeds the key unescaped and ambiguously (see
# `_extract_key_from_line`'s docstring), so the source line is re-read
# directly rather than parsed out of the exception message.
_KEY_LINE_RE = re.compile(r'^\s*(?:-\s+)?(?:"((?:[^"\\]|\\.)*)"|\'((?:[^\']|\'\')*)\'|([^\s:#][^:#]*?))\s*:')


class DuplicateKeyError(Exception):
    """Normalised wrapper over ruamel's `DuplicateKeyError`: a stable
    `(path, key, line, column, parent)` shape every caller relies on,
    independent of ruamel's own exception message format (which is
    intended for human display, not machine parsing).

    `path`, `line`, `key` are load-bearing and populated whenever
    derivable. `parent` (dotted path to the enclosing mapping) is
    best-effort per fix 03 §7 — inferred from indentation of the source
    text, never a full duplicate-aware parse; it may be `""` when the key
    is at the top level or the parent couldn't be cheaply determined.
    """

    def __init__(self, *, path: Path | None, key: str, line: int, column: int, parent: str) -> None:
        self.path = path
        self.key = key
        self.line = line
        self.column = column
        self.parent = parent
        location = f"{path}:{line}" if path is not None else f"line {line}"
        super().__init__(f"{location}: key {key!r} repeated under {parent!r}")


def _extract_key_from_line(line: str) -> str:
    """The mapping key a source line declares, or `"?"` if the line isn't
    recognisably a `key:` line. Handles the same shapes the retired
    `duplicate_top_level_keys` regex did (bare, double-quoted, single-
    quoted, hyphenated) plus escaped quotes inside a double-quoted key
    (`"foo\\"bar"`) — reading straight from source text sidesteps ruamel's
    own message, which renders that exact case as the ambiguous, unescaped
    `found duplicate key "foo"bar" with value ...`."""
    match = _KEY_LINE_RE.match(line)
    if match is None:
        return "?"
    if match.group(1) is not None:
        return match.group(1).replace('\\"', '"')
    if match.group(2) is not None:
        return match.group(2).replace("''", "'")
    return match.group(3).strip()


def _find_parent_path(text: str, line_index0: int) -> str:
    """Best-effort dotted path to the mapping enclosing the duplicate key
    at `line_index0` (0-indexed), inferred purely from indentation of
    preceding non-blank lines — never a full parse (fix 03 §7: no
    hand-rolled mapping stack). Returns `""` for a top-level key or when
    not cheaply determined."""
    lines = text.splitlines()
    if not (0 <= line_index0 < len(lines)):
        return ""
    target_line = lines[line_index0]
    stripped = target_line.lstrip(" ")
    indent = len(target_line) - len(stripped)
    if stripped.startswith("- "):
        indent += 2
    if indent == 0:
        return ""

    parts: list[str] = []
    current_indent = indent
    for i in range(line_index0 - 1, -1, -1):
        raw = lines[i]
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        body = raw.lstrip(" ")
        line_indent = len(raw) - len(body)
        is_list_item = body.startswith("- ")
        if is_list_item:
            body = body[2:]
            line_indent += 2
        if line_indent < current_indent and ":" in body:
            key = _extract_key_from_line(body)
            if key != "?":
                parts.append(key)
                current_indent = line_indent
                if current_indent == 0:
                    break
    return ".".join(reversed(parts))


def _to_plain(value: Any) -> Any:
    """Recursively converts ruamel's `CommentedMap`/`CommentedSeq` (dict/
    list SUBCLASSES carrying extra comment/anchor state) to plain `dict`/
    `list`. Necessary, not cosmetic: `yaml.safe_dump` (still used by every
    writer under `tools/harness/` — fix 07 owns the round-trip writer)
    cannot represent ruamel's round-trip types and raises on them.
    Scalars (including `datetime.date`, which ruamel parses identically to
    PyYAML for an unquoted ISO date) pass through unchanged."""
    if isinstance(value, dict):
        return {_to_plain(k): _to_plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_to_plain(v) for v in value]
    return value


# ruamel's built-in float resolver (both YAML 1.1 and 1.2) accepts a bare
# `<digits>e<digits>` scalar as a float with NO decimal point required —
# unlike PyYAML's SafeLoader, whose float regex requires a literal `.` in
# every alternative. That divergence is not cosmetic: a git sha like
# `86e3462` or `10e2974` (both real TASK-0001.yaml commit entries, found
# live) is silently misparsed as `float('inf')` (86 * 10**3462 overflows),
# not the string `"86e3462"` — corrupting every reader of that field
# (`commits:` entries feed check.py's fix 04 anchor validation, risk.py's
# ancestry rule, and review.py/gate.py's writers) with no error anywhere.
# PyYAML gets this right (verified: `yaml.safe_load` keeps both as `str`),
# so the fix is to make ruamel match PyYAML's stricter regex, not to widen
# anything — this is a type-preservation bug fix, not a behavior choice.
_STRICT_FLOAT_RE = re.compile(
    r"""^(?:
     [-+]?(?:[0-9][0-9_]*)\.[0-9_]*(?:[eE][-+]?[0-9]+)?
    |\.[0-9_]+(?:[eE][-+][0-9]+)?
    |[-+]?\.(?:inf|Inf|INF)
    |\.(?:nan|NaN|NAN))$""",
    re.X,
)


def _make_yaml() -> YAML:
    y = YAML(typ="rt")
    y.allow_duplicate_keys = False
    # Force the (version, first-char) implicit-resolver table to populate
    # now (it's normally built lazily, on first parse), then replace every
    # float entry's regex with the stricter one above. Only the float
    # entries change — bool/int/timestamp/merge/null resolvers for this
    # version are left exactly as ruamel defines them.
    resolver = y.resolver
    resolvers_by_first_char = resolver.versioned_resolver
    for first_char, entries in resolvers_by_first_char.items():
        resolvers_by_first_char[first_char] = [
            (tag, _STRICT_FLOAT_RE if tag == "tag:yaml.org,2002:float" else regex) for tag, regex in entries
        ]
    return y


def _make_rt_yaml() -> YAML:
    """Fix 07: `_make_yaml()` plus the two settings that matter ONLY for a
    round-trip WRITE path (`load_roundtrip`/`dump_roundtrip`) — never for
    `load_strict`'s plain-dict readers, which every other tool in the
    harness still depends on returning exactly the types they do today.
    `preserve_quotes=True` is a LOAD-time setting: turning it on globally
    would make `load_strict` start returning ruamel's
    `SingleQuotedScalarString`/`DoubleQuotedScalarString` (str SUBCLASSES)
    through `_to_plain` instead of plain `str` for every quoted scalar in
    every record any reader loads — a type change with no test coverage
    and no reason to make it. Kept in a separate constructor instead of a
    flag on `_make_yaml` so that boundary can never blur by one caller
    forgetting to pass `roundtrip=False`. `width=88` matches every writer's
    former `yaml.safe_dump(..., width=88)` call."""
    y = _make_yaml()
    y.preserve_quotes = True
    y.width = 88
    return y


def _load_with_duplicate_check(y: YAML, text: str, path: Path | None) -> Any:
    """Shared by `load_strict` and `load_roundtrip`: parse with `y`,
    normalising ruamel's own `DuplicateKeyError` into this module's stable
    `(path, key, line, column, parent)` shape either way — a writer that
    switches from `load_strict`/`load_yaml` to `load_roundtrip` (fix 07 §2)
    must keep the exact same `except DuplicateKeyError` refuse-path it had
    before; this is what makes that true."""
    try:
        return y.load(text)
    except _RuamelDuplicateKeyError as exc:
        mark = exc.problem_mark
        line0 = mark.line if mark is not None else 0
        column = (mark.column + 1) if mark is not None else 0
        lines = text.splitlines()
        key = _extract_key_from_line(lines[line0]) if 0 <= line0 < len(lines) else "?"
        parent = _find_parent_path(text, line0)
        raise DuplicateKeyError(path=path, key=key, line=line0 + 1, column=column, parent=parent) from exc


def load_strict(text: str, *, path: Path | None = None) -> Any:
    """Parses `text` with ruamel's round-trip loader
    (`allow_duplicate_keys=False`) and returns plain `dict`/`list`
    (`_to_plain`). Raises `DuplicateKeyError` (normalised, with
    best-effort `parent`) on a duplicate key at ANY depth. Any other YAML
    parse failure propagates as ruamel's own exception — callers
    distinguish via `except DuplicateKeyError` vs. a broader
    `except Exception`."""
    y = _make_yaml()
    raw = _load_with_duplicate_check(y, text, path)
    return _to_plain(raw)


def load_strict_file(path: Path) -> Any:
    """`load_strict` over a file's contents, with `path` threaded through
    for error messages and `DuplicateKeyError.path`."""
    return load_strict(path.read_text(encoding="utf-8"), path=path)


def load_roundtrip(path: Path) -> CommentedMap:
    """Fix 07's entry point for writers: returns ruamel's own
    `CommentedMap`, preserving comments/anchors/key-ordering/quote-style
    for a later round-trip write via `dump_roundtrip`. Raises
    `DuplicateKeyError` exactly like `load_strict`/`load_yaml` — a writer
    switched over to this function keeps its existing
    `except DuplicateKeyError: refuse` path unchanged (fix 03 §5). Not
    used by fix 03's plain readers — those go through `load_strict`/
    `load_strict_file`, which convert to plain types via `_to_plain`."""
    y = _make_rt_yaml()
    text = path.read_text(encoding="utf-8")
    return _load_with_duplicate_check(y, text, path)


def dump_roundtrip(path: Path, data: Any) -> None:
    """Fix 07's entry point for writers: dumps `data` — a `CommentedMap`
    loaded via `load_roundtrip` and mutated in place (comments/order/quote
    style preserved for every key the caller didn't touch), or an ordinary
    `dict` for a record with nothing to preserve (a fresh record, or one
    that's fully regenerated each run, e.g. `evals/README.yaml`) —
    atomically, via `tools.harness._store._atomic_write`. Imported
    locally rather than at module level: `_store.py` already imports FROM
    this module at its own module level (`load_strict_file`, and now this
    function), so an unconditional `_store` import here would be a
    circular import; deferring it to call time means by the time this
    function is actually invoked, `_store` is already fully loaded either
    way."""
    from tools.harness._store import _atomic_write

    y = _make_rt_yaml()
    _atomic_write(path, lambda fh: y.dump(data, fh))
