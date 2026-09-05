"""fix16 §3 `tier: cosmetic` — the mechanical "no behaviour change" oracle.

A `cosmetic` task (typos, comments, docstrings, wording in markdown / JSX
text) declares that its diff changes no behaviour, and in exchange gets no
analysis file and a localized gate run. A declared-but-unchecked tier is
exactly the class fix16 exists to close, so the declaration needs an
oracle that decides from the bytes, not from the author's word. This
module is that oracle and nothing else: pure functions over (path, before,
after); no ledger reads, no findings. check.py wires `classify_diff` into
`analysis.tier_understated` (fix16 U9 wiring, unit S9); gate.py's
localized developer_loop is U10.

Rules, in the order they are applied by `classify`:

1. Never-cosmetic PATHS, checked before content, so even a byte-identical
   or comment-only edit to one of these fails: `.harness/**/SCHEMA*.yaml`,
   `.harness/attestation-paths.yaml`, `.harness/sanctioned-exceptions.yaml`,
   `docker-compose*.yml|yaml`, `pyproject.toml`, `package.json`,
   `*.config.*`, anything with a `migrations/`, `e2e/` or `tests/` path
   segment, and `src/contracts/` anywhere. These files define what
   "pass" means, what runs, or what the schema is — a "cosmetic" edit to
   them is a category error.
2. Added / deleted files are never cosmetic. A rename shows up through
   `classify_diff` (`--no-renames`) as a deletion plus an addition.
3. By extension:
   - `.py`: `ast.dump` of both sides with docstrings stripped (the first
     statement of a module/class/function when it is a plain `str`
     constant — a leading `b"..."` is not a docstring) must be identical.
     Comments and formatting are not in the AST; any identifier, literal
     or structure change breaks equality and the first differing node is
     named with its line. A `SyntaxError` or undecodable bytes on EITHER
     side is not cosmetic (before-broken / after-fixed is behaviour).
   - `.ts` / `.tsx`: both sides are tokenized (`tokenize`, below) and the
     streams compared after dropping comments and collapsing every JSX
     text run to a positional placeholder. Owner decision R-H (2026-09-04,
     fail-closed): a change INSIDE a string or template literal is NOT
     cosmetic — literal tokens are compared verbatim (raw source text, so
     a quote-style change `'x'` → `"x"` is not cosmetic either; there is
     no unescaper). Only comments, whitespace and JSX text nodes are
     cosmetic. A JSX attribute value (`title="…"`) and `{'…'}` inside a
     container are literals, not text nodes. `${…}` holes inside template
     literals and `{…}` containers inside JSX are lexed as code; adding or
     removing a literal, or turning code into text (or text into code),
     is behaviour too — `foo()` → `foo("x")` adds an argument.
   - `.md` / `.yaml` / `.yml` under `docs/` or `ADR/`, and `.md` under
     `frontend/`: always cosmetic-eligible (any content change).
   - Anything else — `.js`, `.json`, `.css`, root `README.md`, shell,
     workflows — is NOT cosmetic. Fail-closed: an unclassifiable file type
     never earns the tier by default.
4. Byte-identical content (after 1–2) is trivially cosmetic.

The TS tokenizer is a small hand-rolled lexer, not a parser (no
dependency added, per the U9 brief). Honest limits, all in the fail-CLOSED
direction where they bite: regex literals are recognised by the usual
heuristic ("`/` not preceded by an operand starts a regex") so `//`
inside one is not a comment. `)` and `}` count as operands, so a `/`
after them would read as division — but after `if (x)` or a block close
it may open a regex, and a regex body misread as code can contain `//`,
a quote or a backtick, which would turn the rest of the line into a
comment or a string (the ignorable kinds) and HIDE a change. That is
undecidable without a parser, so the lexer refuses it: a `/` after `)`
or `}` with another unescaped `/` later on the same line raises
`LexError` ("ambiguous regex/division") and the file does not earn the
tier on that side. The accepted cost is that `(a + b) / 2; // note` is
refused too; no tracked `.ts`/`.tsx` currently hits it (the
every-tracked-file test measures this). The other side of the same
heuristic: `++`, `--` and a regex literal's end ARE operands (no valid
program has a regex after them), so a `/` after them divides; treating
them as non-operands opened a "regex" that ran to the next `/` (inside
a string) and resumed mid-string, hiding code in a string placeholder.
Two tokens end an operand only by CONTEXT: `!` is the postfix non-null
assertion when the significant token before it is an operand (`x! / 2`
divides; `!/re/` is a prefix not before a regex), and an identifier right
after `.` or `?.` is a property name even when the word is a keyword
elsewhere (`cfg.default / 2` divides). The operand-ending audit
(identifiers incl. `this`, `true`, `null`; numbers; `)` `]` `}`; string /
template end; `++` `--`; regex end; postfix `!`; dotted property names —
`super` cannot precede `/` in valid JS, so it is n/a) is best-effort;
the DIFFERENTIAL GUARD is the guarantee. Four review rounds each found
one more member of the class "a heuristic that turns code into an
ignorable token kind", so the class is closed structurally rather than
by auditing: every `/` whose regex-vs-division reading the GRAMMAR alone
does not settle is re-lexed with the opposite reading. Since round 5 the
grammar is an explicit ALLOWLIST of "can only open a regex" tokens
(`_REGEX_AFTER_PUNCTUATORS`, `_REGEX_AFTER_KEYWORDS`, start of file) and
never says "can only divide": EVERY division — after an identifier, a
number, a string / template / regex end, `]` `)` `}` `!` `++` `--`, and
after `>` — is heuristic and guarded. `>` is the round-4 lesson: it
closes type arguments (`x as Foo<Bar> / 2` divides; nested `Foo<Bar<Baz>>
/ 2` lexes as `>>`), and TypeScript's own scanner leaves `/` and `>` to
the parser (`reScanSlashToken`, `reScanGreaterToken`), so no `>`-initial
punctuator is allowlisted. Likewise `of`, `await`, `yield` are valid
identifiers in some goal and a keyword after `.`/`?.` is a property name,
so they are heuristic too. The guard: if the alternative reading lexes
and partitions the source into ignorable spans (comment / JSX text)
differently, the file is refused: `ambiguous regex/division changes what
is ignorable at line N` (fail-closed, never a traceback). An alternative
that cannot lex at all is impossible for a valid program and does not
count, so `(a) / 2` on its own line still divides; an alternative that
hits the `)`/`}` refusal counts. The accepted cost: a valid division
followed by a `//` line comment on the SAME line (`a / b; // note`) is
refused — the `//` itself supplies the closing slash for the misread
regex (`/ b; /`, then `/ note` divides), so the two readings disagree on
what is ignorable. A comment on its own line is unaffected (the regex
reading is unterminated, hence impossible). Measured on the 162 tracked
files: 25 heuristic positions, 22 whose regex reading cannot lex, 3 whose
regex reading lexes to the same partition, 0 refused. At most
`_HEURISTIC_CAP` (32) such positions per file — beyond that the file is
refused with the cap named (tracked files today: max 15,
whiteboard/src/App.tsx). The guard flips ONE
position at a time, so a hiding that needs two heuristic errors in
sequence is not proven refused (residual, no shape found). Line terminators are normalized once before
lexing (`\\r\\n`, bare `\\r`, U+2028, U+2029 → `\\n`) so a `//` comment
ends where JS ends it, not one bare-CR line later; the accepted cost is a
raw U+2028 inside a `'…'` string literal, which becomes an unterminated
string (fail-closed; no tracked file has one). A leading UTF-8 BOM is dropped
before lexing, as `ast.parse` does. JSX mode is entered only in `.tsx` files, only on
a `<` that is not preceded by an operand, and only if what follows lexes
as a tag (name / attributes / `{…}` / strings / `/>`); a `,` `(` `:` `;`
or `=` outside an attribute inside the would-be tag (generic arrows like
`<T,>(x: T) => x`) bails back to operator lexing so the arrow body is
never mistaken for ignorable JSX text.
"""
from __future__ import annotations

import ast
import re
import subprocess
from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import Path, PurePosixPath

# --- verdict ------------------------------------------------------------------


@dataclass(frozen=True)
class CosmeticVerdict:
    """One file's verdict. `ok` is True only when every rule above passed;
    `reason` is a short machine-stable tag plus prose; `first_difference`
    names the first behavioural difference (node/token + line) when
    `ok` is False for a content reason, and is None otherwise."""

    path: str
    ok: bool
    reason: str
    first_difference: str | None = None


# --- 1. never-cosmetic paths ------------------------------------------------------

_NEVER_COSMETIC_BASENAME_GLOBS: tuple[str, ...] = (
    "docker-compose*.yml",
    "docker-compose*.yaml",
    "pyproject.toml",
    "package.json",
    "*.config.*",
)
_NEVER_COSMETIC_SEGMENTS: frozenset[str] = frozenset({"migrations", "e2e", "tests"})
_NEVER_COSMETIC_EXACT: frozenset[str] = frozenset(
    {".harness/attestation-paths.yaml", ".harness/sanctioned-exceptions.yaml"}
)


def never_cosmetic_reason(path: str) -> str | None:
    """Returns the matching rule's description, or None if the path is not
    on the never-cosmetic list. Public so S9/U10 can explain a verdict
    without re-deriving the list."""
    p = PurePosixPath(path)
    parts = p.parts
    if path in _NEVER_COSMETIC_EXACT:
        return f"never cosmetic: {path} is a harness policy file"
    if parts and parts[0] == ".harness" and fnmatch(p.name, "*SCHEMA*.yaml"):
        # Superset of the brief's `SCHEMA*.yaml`: `.harness/tasks/ANALYSIS-SCHEMA.yaml`
        # (fix16 U1) is a ledger schema too, and the rule's point is "a file that
        # defines the rules can never be a cosmetic edit".
        return f"never cosmetic: {path} is a ledger schema (.harness/**/*SCHEMA*.yaml)"
    for glob in _NEVER_COSMETIC_BASENAME_GLOBS:
        if fnmatch(p.name, glob):
            return f"never cosmetic: basename matches {glob}"
    for seg in parts[:-1]:
        if seg in _NEVER_COSMETIC_SEGMENTS:
            return f"never cosmetic: path segment {seg}/"
    for i in range(len(parts) - 2):
        if parts[i] == "src" and parts[i + 1] == "contracts":
            return "never cosmetic: under src/contracts/"
    return None


# --- 3c. allowlisted documentation ---------------------------------------------------

_DOC_SUFFIXES: frozenset[str] = frozenset({".md", ".yaml", ".yml"})


def _is_allowlisted_doc(path: str) -> bool:
    p = PurePosixPath(path)
    parts = p.parts
    if len(parts) < 2:
        return False
    if parts[0] in ("docs", "ADR") and p.suffix in _DOC_SUFFIXES:
        return True
    return parts[0] == "frontend" and p.suffix == ".md"


# --- 3a. Python: AST minus docstrings -----------------------------------------------


def _strip_docstrings(tree: ast.Module) -> ast.Module:
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        body = node.body
        if (
            body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)
        ):
            del body[0]
    return tree


def _node_label(node: ast.AST) -> str:
    line = getattr(node, "lineno", None)
    where = f" at line {line}" if line is not None else ""
    return f"{type(node).__name__}{where}"


def _first_ast_difference(a: ast.AST, b: ast.AST, *, parent: ast.AST | None) -> str:
    """Walks both trees in lockstep and names the first differing node.
    Called only when `ast.dump(a) != ast.dump(b)` is already known."""
    if type(a) is not type(b):
        return f"{_node_label(a)} became {_node_label(b)}"
    for name, va in ast.iter_fields(a):
        vb = getattr(b, name, None)
        if isinstance(va, ast.AST) and isinstance(vb, ast.AST):
            if ast.dump(va) != ast.dump(vb):
                return _first_ast_difference(va, vb, parent=a)
        elif isinstance(va, list) and isinstance(vb, list):
            for ia, ib in zip(va, vb):
                if isinstance(ia, ast.AST) and isinstance(ib, ast.AST):
                    if ast.dump(ia) != ast.dump(ib):
                        return _first_ast_difference(ia, ib, parent=a)
                elif ia != ib:
                    return f"{_node_label(a)}.{name}: {ia!r} != {ib!r}"
            if len(va) != len(vb):
                extra = va[len(vb) :] if len(va) > len(vb) else vb[len(va) :]
                verb = "removed" if len(va) > len(vb) else "added"
                first = extra[0]
                label = _node_label(first) if isinstance(first, ast.AST) else repr(first)
                return f"{_node_label(a)}.{name}: {label} {verb}"
        elif va != vb:
            return f"{_node_label(a)}.{name}: {va!r} != {vb!r}"
    return f"{_node_label(a)} differs"


def _classify_python(path: str, before: bytes, after: bytes) -> CosmeticVerdict:
    trees: list[ast.Module] = []
    for side, blob in (("before", before), ("after", after)):
        try:
            blob.decode("utf-8")
        except UnicodeDecodeError as exc:
            return CosmeticVerdict(path, False, f"python: cannot decode {side} side", f"decode {side}: {exc}")
        try:
            # bytes, not the decoded str: ast.parse honours a coding cookie / BOM itself.
            trees.append(ast.parse(blob, filename=f"{path}@{side}"))
        except SyntaxError as exc:
            return CosmeticVerdict(
                path, False, f"python: SyntaxError on {side} side", f"SyntaxError {side}: {exc.msg} (line {exc.lineno})"
            )
        except ValueError as exc:  # null bytes / undecodable source
            return CosmeticVerdict(path, False, f"python: cannot decode {side} side", f"decode {side}: {exc}")
    a, b = (_strip_docstrings(t) for t in trees)
    if ast.dump(a) == ast.dump(b):
        return CosmeticVerdict(path, True, "python: AST identical after stripping docstrings")
    return CosmeticVerdict(path, False, "python: AST differs", _first_ast_difference(a, b, parent=None))


# --- 3b. TypeScript / TSX tokenizer --------------------------------------------------


@dataclass(frozen=True)
class Token:
    kind: str  # code | string | template | jsx_text | comment
    value: str
    line: int = 0


class _LexError(Exception):
    pass


class _AmbiguousSlash(_LexError):
    """Round-1 refusal: a `/` after `)` or `}` with another `/` on the line."""


class _AmbiguityError(_LexError):
    """Differential guard: flipping one heuristic regex/division decision
    changed which source spans are ignorable (comment / JSX text)."""


class _HeuristicCapError(_LexError):
    """Differential guard: more heuristic `/` positions than the cap."""


# Round 5 (allowlist inverted, every division heuristic): the largest tracked file,
# whiteboard/src/App.tsx, has 15 heuristic positions; 32 leaves headroom.
_HEURISTIC_CAP = 32


_IDENT_START = re.compile(r"[A-Za-z_$\u0080-\uffff]")
_IDENT_RE = re.compile(r"[A-Za-z_$\u0080-\uffff][\w$\u0080-\uffff]*")
_NUMBER_RE = re.compile(r"(?:0[xXbBoO][0-9a-fA-F_]+|\d[\d_]*\.?[\d_]*(?:[eE][+-]?\d+)?|\.\d[\d_]*(?:[eE][+-]?\d+)?)n?")
_JSX_NAME_RE = re.compile(r"[A-Za-z_$][\w$.:-]*")
_PUNCTUATORS: tuple[str, ...] = tuple(
    sorted(
        (
            ">>>=", "...", "===", "!==", "**=", "<<=", ">>=", ">>>", "&&=", "||=", "??=",
            "=>", "==", "!=", "<=", ">=", "&&", "||", "??", "?.", "++", "--", "+=", "-=", "*=",
            "/=", "%=", "&=", "|=", "^=", "**", "<<", ">>",
        ),
        key=len,
        reverse=True,
    )
)
# Keywords after which a `/` or `<` is a regex / JSX start, not an operator.
_NON_OPERAND_KEYWORDS: frozenset[str] = frozenset(
    {
        "return", "yield", "typeof", "case", "do", "else", "in", "instanceof", "new", "throw",
        "void", "delete", "await", "of", "extends", "export", "default", "import", "as",
    }
)
# --- the grammar ALLOWLIST (review round 5) -----------------------------------------
# The differential guard only re-lexes `/` positions the lexer marks HEURISTIC, so a
# token wrongly declared "unambiguous regex" is a hole the guard cannot see (round 4:
# `>`). The burden of proof is therefore inverted: `_slash_grammar` answers
# "unambiguous regex" ONLY for the tokens below — each one can never end an operand
# in ANY TypeScript construct (expressions, types, JSX, decorators, enum members,
# labels) — and NEVER answers "unambiguous division". Everything else — `>` and every
# `>`-initial punctuator, `)` `]` `}` `!` `++` `--`, all identifiers and keywords not
# listed, numbers, string / template / regex ends, jsx_text — is heuristic and guarded.
#
# Why `>` (and `>>`, `>>>`, `>=`, `>>=`, `>>>=`) is NOT here: TypeScript's scanner does
# not decide `/` or `>` at scan time — the parser calls `reScanSlashToken` /
# `reScanGreaterToken` once it knows the syntactic position. `>` closes type arguments
# (`x as Foo<Bar> / 2`, `x satisfies Foo<Bar> / 2`, `<Foo<T>>x / 2`), so it CAN end an
# operand, and the parser only rescans `>>` into a shift operator in operator position:
# `x as Foo<Bar<Baz>> / 2` is two type-argument closers then a division, while this
# lexer lexes `>>` greedily. Verified with typescript 5.9.3 `createSourceFile`: 0
# diagnostics, BinaryExpression, no RegularExpressionLiteral.
_REGEX_AFTER_PUNCTUATORS: frozenset[str] = frozenset(
    {
        "(", ",", ";", "{", "[", "=", ":", "?", "=>", "...",
        "+", "-", "*", "%", "**", "&", "|", "^", "~", "<<", "&&", "||", "??",
        "+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=", "<<=", "**=", "&&=", "||=", "??=",
        "==", "!=", "===", "!==", "<", "<=",
    }
)
# Reserved words after which a `/` can only open a regex — an expression (or, for
# `case`/`do`/`else`, a statement) must follow, and none of them is a valid identifier
# in any TypeScript goal. A keyword right after `.` / `?.` is a PROPERTY NAME
# (`obj.return / 2` divides) and is heuristic, not allowlisted (`_grammar_operand_at`).
# Deliberately absent: `of` (`const of = 4; of / 2` is valid), `await` and `yield`
# (identifiers outside async / generator bodies in non-module code), `as`,
# `satisfies`, `default`, `export`, `import` (contextual or position-dependent).
_REGEX_AFTER_KEYWORDS: frozenset[str] = frozenset(
    {"return", "typeof", "void", "delete", "new", "in", "instanceof", "throw", "case", "do", "else", "extends"}
)


def _normalize_line_terminators(src: str) -> str:
    """JS ends a line at LF, CR, CRLF, U+2028 or U+2029. The lexer looks for
    '\\n' in four places (line comment, string, regex, ambiguous-slash scan);
    normalizing ONCE here makes all four correct by construction instead of
    each carrying its own list. Side effect, fail-closed: a raw U+2028 inside
    a '…' string literal (legal in ES2019) becomes an unterminated string and
    the file does not earn the tier; a raw CR there was already a JS
    SyntaxError."""
    return src.replace("\r\n", "\n").replace("\r", "\n").replace("\u2028", "\n").replace("\u2029", "\n")


class _Lexer:
    def __init__(self, src: str, *, jsx: bool, flip: int | None = None) -> None:
        src = _normalize_line_terminators(src)
        self.s = src
        self.n = len(src)
        self.i = 0
        self.jsx = jsx
        self.out: list[Token] = []
        # Differential guard bookkeeping: source offsets of every `/` whose
        # regex-vs-division reading was NOT settled by grammar (see
        # `_slash_grammar`), and the (kind, start, end) of every ignorable
        # token emitted. `flip` is the offset of one `/` whose decision this
        # lex must invert (the alternative reading).
        self.heuristic_slashes: list[int] = []
        self.ignorable_spans: list[tuple[str, int, int]] = []
        self.flip = flip

    # -- helpers --
    def _line(self, pos: int) -> int:
        return self.s.count("\n", 0, pos) + 1

    def _emit(self, kind: str, start: int, end: int) -> None:
        self.out.append(Token(kind, self.s[start:end], self._line(start)))
        if kind in _IGNORABLE_KINDS:
            self.ignorable_spans.append((kind, start, end))

    def _last_significant(self) -> Token | None:
        return self._significant(0)

    def _significant(self, back: int) -> Token | None:
        """The `back`-th most recent non-comment token (0 = the last one)."""
        for t in reversed(self.out):
            if t.kind != "comment":
                if back == 0:
                    return t
                back -= 1
        return None

    def _prev_is_operand(self) -> bool:
        return self._is_operand_at(0)

    def _is_operand_at(self, back: int) -> bool:
        t = self._significant(back)
        if t is None:
            return False
        if t.kind in ("string", "template", "jsx_text"):
            return t.kind != "jsx_text"
        v = t.value
        if v in (")", "]", "}", "++", "--"):
            # `++ /re/` and `-- /re/` are never valid JS (the operator needs an
            # operand), so a `/` after them can only divide.
            return True
        if v == "!":
            # TS postfix non-null assertion (`x! / 2`) when what precedes the
            # `!` is an operand; prefix `not` (`!/re/.test(s)`) otherwise.
            # `x! /re/` is never valid, so after `operand !` a `/` divides.
            return self._is_operand_at(back + 1)
        if v[0] == "/" and len(v) >= 3:
            # A regex literal token (`/re/`, `/re/g`, `/=/`) ends an operand; `/`
            # (division, len 1) and `/=` / `/>` (len 2) do not. `/a/ /b/` is
            # never valid JS, so the `/` after a regex can only divide.
            return True
        if _IDENT_RE.fullmatch(v):
            prev = self._significant(back + 1)
            if prev is not None and prev.kind == "code" and prev.value in (".", "?."):
                # A property name (`cfg.default`, `a?.in`) is an operand even
                # when the word is a keyword elsewhere.
                return True
            return v not in _NON_OPERAND_KEYWORDS
        return bool(_NUMBER_RE.fullmatch(v))

    def _slash_grammar(self) -> bool | None:
        """What the GRAMMAR says about a `/` here, independently of the
        operand heuristic: False = can only open a regex (the allowlist),
        None = heuristic. Since round 5 this never answers True ("can only
        divide") — every division is re-lexed. Deliberately conservative —
        anything not allowlisted is None, and this never consults
        `_prev_is_operand`, so a wrong heuristic answer is caught by the
        differential re-lex rather than trusted."""
        return self._grammar_operand_at(0)

    def _grammar_operand_at(self, back: int) -> bool | None:
        """Grammar-only view of the `back`-th last significant token: False =
        it can never end an operand (the ALLOWLIST: `_REGEX_AFTER_PUNCTUATORS`,
        `_REGEX_AFTER_KEYWORDS` not used as a property name, start of file),
        None = heuristic. This never returns True: since round 5 no token is
        "unambiguous division" — a wrong heuristic there is exactly what the
        guard exists to catch, so every division is re-lexed."""
        t = self._significant(back)
        if t is None:
            return False
        if t.kind != "code":
            return None
        v = t.value
        if v in _REGEX_AFTER_PUNCTUATORS:
            return False
        if v in _REGEX_AFTER_KEYWORDS:
            prev = self._significant(back + 1)
            if prev is not None and prev.kind == "code" and prev.value in (".", "?."):
                return None  # property name (`obj.return`), an operand
            return False
        return None

    # -- lexemes --
    def _line_comment(self) -> None:
        start = self.i
        end = self.s.find("\n", start)
        end = self.n if end == -1 else end
        self._emit("comment", start, end)
        self.i = end

    def _block_comment(self) -> None:
        start = self.i
        end = self.s.find("*/", start + 2)
        if end == -1:
            raise _LexError(f"unterminated block comment at line {self._line(start)}")
        self._emit("comment", start, end + 2)
        self.i = end + 2

    def _string(self, quote: str) -> None:
        start = self.i
        j = start + 1
        while j < self.n:
            c = self.s[j]
            if c == "\\":
                j += 2
                continue
            if c == quote:
                self._emit("string", start, j + 1)
                self.i = j + 1
                return
            if c == "\n":
                break
            j += 1
        raise _LexError(f"unterminated string literal at line {self._line(start)}")

    def _template(self) -> None:
        """Emits text chunks as `template` tokens and lexes each `${…}` hole
        as code (recursively — a hole may contain another template)."""
        start = self.i
        self.i += 1  # opening backtick
        chunk_start = self.i
        while self.i < self.n:
            c = self.s[self.i]
            if c == "\\":
                self.i += 2
                continue
            if c == "`":
                self._emit("template", chunk_start, self.i)
                self.i += 1
                return
            if c == "$" and self.i + 1 < self.n and self.s[self.i + 1] == "{":
                self._emit("template", chunk_start, self.i)
                self._emit("code", self.i, self.i + 2)  # "${"
                self.i += 2
                self._code_until_closing_brace()
                chunk_start = self.i
                continue
            self.i += 1
        raise _LexError(f"unterminated template literal at line {self._line(start)}")

    def _code_until_closing_brace(self) -> None:
        """Lexes code up to and including the `}` matching an already-
        consumed `{` / `${`; the closing brace is emitted as code."""
        depth = 1
        while self.i < self.n:
            c = self.s[self.i]
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    self._emit("code", self.i, self.i + 1)
                    self.i += 1
                    return
            self._step_code()
        raise _LexError("unterminated `{` expression")

    def _regex(self) -> None:
        start = self.i
        j = start + 1
        in_class = False
        while j < self.n:
            c = self.s[j]
            if c == "\\":
                j += 2
                continue
            if c == "\n":
                break
            if in_class:
                if c == "]":
                    in_class = False
            elif c == "[":
                in_class = True
            elif c == "/":
                j += 1
                while j < self.n and self.s[j].isalpha():
                    j += 1
                self._emit("code", start, j)
                self.i = j
                return
            j += 1
        raise _LexError(f"unterminated regex literal at line {self._line(start)}")

    def _refuse_ambiguous_slash(self) -> None:
        """Called on a `/` that the operand heuristic is about to lex as
        division because it follows `)` or `}`. Whether such a `/` divides
        (`(a + b) / 2`) or opens a regex (`if (x) /re/.test(u)`, `{}\\n/re/`)
        needs a parser. Misreading a regex as division re-lexes its body as
        code — and a body containing `//`, a quote or a backtick then turns
        the rest of the line into a COMMENT (dropped) or a STRING
        (placeholder), hiding a change. So when another unescaped `/`
        appears later on the same line, refuse the file instead of guessing;
        a `/` that is the only one on its line can only be division."""
        t = self._last_significant()
        if t is None or t.kind != "code" or t.value not in (")", "}"):
            return
        j = self.i + 1
        while j < self.n and self.s[j] != "\n":
            if self.s[j] == "\\":
                j += 2
                continue
            if self.s[j] == "/":
                raise _AmbiguousSlash(f"ambiguous regex/division after ) or }} at line {self._line(self.i)}")
            j += 1

    def _slash_divides(self) -> bool:
        """Decides a `/` that is not `//` or `/*`. The decision is the operand
        heuristic's; the grammar classification only says whether that
        decision needed a heuristic at all. A position is recorded for the
        differential guard when the grammar is undecided OR disagrees with
        the heuristic — so the guard does not trust the heuristic's audit."""
        divides = self._prev_is_operand()
        grammar = self._slash_grammar()
        if grammar is None or grammar != divides:
            self.heuristic_slashes.append(self.i)
            if self.flip == self.i:
                divides = not divides
        return divides

    def _try_jsx_element(self) -> bool:
        """At a `<` in a .tsx file that is not preceded by an operand: lex a
        whole JSX element (tag, children, closing tag) if what follows
        looks like one. Returns False (having emitted nothing and moved
        nothing) if it does not, so the caller lexes `<` as an operator."""
        saved_i, saved_len = self.i, len(self.out)
        try:
            self._jsx_element()
            return True
        except _LexError:
            self.i = saved_i
            del self.out[saved_len:]
            return False

    def _jsx_tag(self) -> tuple[str, bool]:
        """Consumes `<name attrs… >` or `<name attrs… />` or `<>`; returns
        (name, self_closing). Raises _LexError on anything that cannot be a
        JSX tag."""
        self._emit("code", self.i, self.i + 1)  # "<"
        self.i += 1
        self._skip_ws()
        m = _JSX_NAME_RE.match(self.s, self.i)
        name = ""
        if m:
            name = m.group(0)
            self._emit("code", self.i, m.end())
            self.i = m.end()
        while True:
            self._skip_ws()
            if self.i >= self.n:
                raise _LexError("unterminated JSX tag")
            c = self.s[self.i]
            if c == ">":
                self._emit("code", self.i, self.i + 1)
                self.i += 1
                return name, False
            if c == "/" and self.i + 1 < self.n and self.s[self.i + 1] == ">":
                self._emit("code", self.i, self.i + 2)
                self.i += 2
                return name, True
            if c == "{":
                self._emit("code", self.i, self.i + 1)
                self.i += 1
                self._code_until_closing_brace()
                continue
            if c in ("'", '"'):
                self._string(c)
                continue
            if c == "=":
                self._emit("code", self.i, self.i + 1)
                self.i += 1
                continue
            if c == "/" and self.s.startswith("//", self.i):
                self._line_comment()
                continue
            if c == "/" and self.s.startswith("/*", self.i):
                self._block_comment()
                continue
            m = _JSX_NAME_RE.match(self.s, self.i)
            if m and not name:
                raise _LexError("attributes on a fragment")
            if m:
                self._emit("code", self.i, m.end())
                self.i = m.end()
                continue
            raise _LexError(f"not a JSX tag: {c!r}")

    def _jsx_element(self) -> None:
        name, self_closing = self._jsx_tag()
        if self_closing:
            return
        text_start = self.i
        while self.i < self.n:
            c = self.s[self.i]
            if c == "{":
                self._emit_jsx_text(text_start, self.i)
                self._emit("code", self.i, self.i + 1)
                self.i += 1
                self._code_until_closing_brace()
                text_start = self.i
                continue
            if c == "<":
                self._emit_jsx_text(text_start, self.i)
                if self.s.startswith("</", self.i):
                    self._emit("code", self.i, self.i + 2)
                    self.i += 2
                    self._skip_ws()
                    m = _JSX_NAME_RE.match(self.s, self.i)
                    close_name = ""
                    if m:
                        close_name = m.group(0)
                        self._emit("code", self.i, m.end())
                        self.i = m.end()
                    self._skip_ws()
                    if self.i >= self.n or self.s[self.i] != ">":
                        raise _LexError("malformed JSX closing tag")
                    if close_name != name:
                        raise _LexError(f"JSX closing tag </{close_name}> does not match <{name}>")
                    self._emit("code", self.i, self.i + 1)
                    self.i += 1
                    return
                self._jsx_element()
                text_start = self.i
                continue
            self.i += 1
        raise _LexError(f"unterminated JSX element <{name}>")

    def _emit_jsx_text(self, start: int, end: int) -> None:
        if end > start and self.s[start:end].strip():
            self._emit("jsx_text", start, end)

    def _skip_ws(self) -> None:
        while self.i < self.n and self.s[self.i].isspace():
            self.i += 1

    def _step_code(self) -> None:
        """Lexes exactly one code-mode lexeme (or skips whitespace)."""
        c = self.s[self.i]
        if c.isspace():
            self.i += 1
            return
        if c == "/":
            if self.s.startswith("//", self.i):
                self._line_comment()
                return
            if self.s.startswith("/*", self.i):
                self._block_comment()
                return
            if not self._slash_divides():
                self._regex()
                return
            if self.flip != self.i:
                self._refuse_ambiguous_slash()
        if c in ("'", '"'):
            self._string(c)
            return
        if c == "`":
            self._template()
            return
        if c == "<" and self.jsx and not self._prev_is_operand() and self._try_jsx_element():
            return
        if _IDENT_START.match(c):
            m = _IDENT_RE.match(self.s, self.i)
            assert m is not None
            self._emit("code", self.i, m.end())
            self.i = m.end()
            return
        if c.isdigit() or (c == "." and self.i + 1 < self.n and self.s[self.i + 1].isdigit()):
            m = _NUMBER_RE.match(self.s, self.i)
            if m and m.end() > self.i:
                self._emit("code", self.i, m.end())
                self.i = m.end()
                return
        for p in _PUNCTUATORS:
            if self.s.startswith(p, self.i):
                self._emit("code", self.i, self.i + len(p))
                self.i += len(p)
                return
        self._emit("code", self.i, self.i + 1)
        self.i += 1

    def run(self) -> list[Token]:
        while self.i < self.n:
            self._step_code()
        return self.out


def _differential_guard(source: str, *, jsx: bool, primary: _Lexer) -> None:
    """For every `/` the primary lex decided heuristically, re-lex the whole
    source with that one decision inverted. If the alternative reading
    lexes and partitions the source into ignorable (comment / JSX text)
    spans differently, the heuristic could be hiding code in an ignorable
    kind — refuse the file (`_AmbiguityError`). An alternative reading
    that cannot be lexed at all (unterminated regex/string/…) is
    impossible for a valid program, so it does not count; an alternative
    that hits the round-1 `)`/`}` refusal is itself undecidable and DOES
    count (fail closed). Capped at `_HEURISTIC_CAP` positions per file."""
    positions = primary.heuristic_slashes
    if len(positions) > _HEURISTIC_CAP:
        raise _HeuristicCapError(
            f"more than {_HEURISTIC_CAP} heuristic regex/division positions "
            f"(position {_HEURISTIC_CAP + 1} at line {primary._line(positions[_HEURISTIC_CAP])})"
        )
    for pos in positions:
        alt = _Lexer(source, jsx=jsx, flip=pos)
        try:
            alt.run()
        except _AmbiguousSlash:
            raise _AmbiguityError(
                f"ambiguous regex/division changes what is ignorable at line {primary._line(pos)}"
            ) from None
        except _LexError:
            continue
        if alt.ignorable_spans != primary.ignorable_spans:
            raise _AmbiguityError(
                f"ambiguous regex/division changes what is ignorable at line {primary._line(pos)}"
            )


def tokenize(source: str, *, jsx: bool) -> list[Token]:
    """Public for tests and for S9's message rendering. Raises `_LexError`
    (a subclass of Exception; callers catch it as `LexError`) on
    unterminated strings/templates/comments/regexes/JSX, on an
    ambiguous `/` after `)` or `}` (see `_refuse_ambiguous_slash`), and
    when the differential guard finds a heuristic `/` whose opposite
    reading changes what is ignorable, or more heuristic `/` positions
    than `_HEURISTIC_CAP` (see `_differential_guard`)."""
    primary = _Lexer(source, jsx=jsx)
    tokens = primary.run()
    _differential_guard(source, jsx=jsx, primary=primary)
    return tokens


LexError = _LexError

# Owner decision R-H (2026-09-04): only JSX text nodes collapse to a positional
# placeholder. String and template-literal tokens are compared VERBATIM (raw
# source text, quotes included) — a URL, a key, a user-visible message are
# behaviour. Comments are dropped.
_PLACEHOLDER: dict[str, str] = {"jsx_text": "<jsx-text>"}
# The kinds a change can hide in: dropped (comment) or collapsed (jsx_text).
# Referenced by the lexer's differential guard; defined once, here, so the
# guard and the comparison can never disagree about what "ignorable" means.
_IGNORABLE_KINDS: frozenset[str] = frozenset({"comment", *_PLACEHOLDER})


def _comparable(tokens: list[Token]) -> list[Token]:
    out: list[Token] = []
    for t in tokens:
        if t.kind == "comment":
            continue
        if t.kind in _PLACEHOLDER:
            out.append(Token(t.kind, _PLACEHOLDER[t.kind], t.line))
        else:
            out.append(t)
    return out


def _describe(t: Token) -> str:
    shown = t.value if len(t.value) <= 40 else t.value[:37] + "..."
    return f"{t.kind} {shown!r} (line {t.line})"


def _classify_typescript(path: str, before: bytes, after: bytes, *, jsx: bool) -> CosmeticVerdict:
    streams: list[list[Token]] = []
    for side, blob in (("before", before), ("after", after)):
        try:
            # utf-8-sig: a leading BOM is dropped, as ast.parse does on the Python side.
            text = blob.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            return CosmeticVerdict(path, False, f"typescript: cannot decode {side} side", f"decode {side}: {exc}")
        try:
            streams.append(_comparable(tokenize(text, jsx=jsx)))
        except (_AmbiguityError, _HeuristicCapError) as exc:
            return CosmeticVerdict(path, False, f"typescript: {exc}", f"lex {side}: {exc}")
        except _LexError as exc:
            return CosmeticVerdict(path, False, f"typescript: cannot tokenize {side} side", f"lex {side}: {exc}")
    a, b = streams
    for ta, tb in zip(a, b):
        if ta.kind != tb.kind or ta.value != tb.value:
            return CosmeticVerdict(
                path, False, "typescript: token stream differs", f"{_describe(ta)} became {_describe(tb)}"
            )
    if len(a) != len(b):
        longer, verb = (a, "removed") if len(a) > len(b) else (b, "added")
        extra = longer[min(len(a), len(b))]
        return CosmeticVerdict(path, False, "typescript: token stream differs", f"{_describe(extra)} {verb}")
    return CosmeticVerdict(path, True, "typescript: token stream identical outside comments and JSX text")


# --- classify -----------------------------------------------------------------------


def classify(path: str, before: bytes | None, after: bytes | None) -> CosmeticVerdict:
    """Decides whether the change from `before` to `after` at `path` is
    behaviour-preserving per the rules in the module docstring. `None` on a
    side means the file does not exist on that side."""
    never = never_cosmetic_reason(path)
    if never is not None:
        return CosmeticVerdict(path, False, never)
    if before is None and after is None:
        return CosmeticVerdict(path, False, "no content on either side")
    if before is None:
        return CosmeticVerdict(path, False, "added file is never cosmetic")
    if after is None:
        return CosmeticVerdict(path, False, "deleted file is never cosmetic")

    suffix = PurePosixPath(path).suffix
    if suffix == ".py":
        return _classify_python(path, before, after)
    if suffix in (".ts", ".tsx"):
        return _classify_typescript(path, before, after, jsx=(suffix == ".tsx"))
    if _is_allowlisted_doc(path):
        return CosmeticVerdict(path, True, "documentation path: always cosmetic-eligible")
    return CosmeticVerdict(path, False, f"unknown file type {suffix or '(none)'}: not cosmetic (fail-closed)")


# --- classify_diff ---------------------------------------------------------------------


def _git_bytes(repo_root: Path, *args: str) -> bytes:
    proc = subprocess.run(["git", "-C", str(repo_root), *args], capture_output=True, timeout=120)
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed ({proc.returncode}): {proc.stderr.decode('utf-8', 'replace').strip()}")
    return proc.stdout


def classify_diff(repo_root: Path, base_sha: str, head_sha: str) -> list[CosmeticVerdict]:
    """One verdict per path in `git diff base_sha head_sha`, sorted by path.
    `--no-renames` so a rename is a deletion plus an addition (both non-
    cosmetic) rather than a 'modification' of the new name. Any git failure
    raises — it must never read as 'nothing non-cosmetic'."""
    out = _git_bytes(repo_root, "diff", "--name-status", "--no-renames", "-z", base_sha, head_sha)
    fields = [f for f in out.decode("utf-8", "surrogateescape").split("\0") if f != ""]
    verdicts: list[CosmeticVerdict] = []
    i = 0
    while i < len(fields):
        status, path = fields[i], fields[i + 1]
        i += 2
        code = status[0]
        before: bytes | None = None
        after: bytes | None = None
        if code in ("M", "T", "D"):
            before = _git_bytes(repo_root, "show", f"{base_sha}:{path}")
        if code in ("M", "T", "A"):
            after = _git_bytes(repo_root, "show", f"{head_sha}:{path}")
        if code not in ("M", "T", "A", "D"):
            verdicts.append(CosmeticVerdict(path, False, f"git status {status!r}: not cosmetic (fail-closed)"))
            continue
        verdicts.append(classify(path, before, after))
    return sorted(verdicts, key=lambda v: v.path)
