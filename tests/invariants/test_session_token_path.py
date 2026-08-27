"""I7 (INV-SEC-0001, universal restatement): every code path that touches
the session token goes through `api/auth.py`'s verified helpers — never
around them. `api/auth.py`'s module docstring is the contract: the cookie
is `<base64url(payload_json)>.<base64url(HMAC-SHA256(payload, secret))>`,
and `verify_session`/`issue_session` are the only functions in the
codebase that are allowed to know that shape.

INV-SEC-0001's only proof used to be one file's existence
(tests/api/test_session_signing.py, since deleted) — a PER-INSTANCE proof
of a UNIVERSAL claim, and it silently stopped being enforced when that
file went away while everything else stayed green. `proof_kind: static`:
this is an AST scan over every module in `src/enterprise_support_agent/`
(save `api/auth.py` itself), not a route table — the property is about
which code paths touch the token, not about the HTTP surface. It is
`quantification: universal` from the start: it ranges over every module
discovered on disk, so a new module that decodes the cookie by hand is
caught the moment it exists, with no edit here.

Three sub-properties, each independently AST-checked:
  (a) no module outside api/auth.py imports `hmac` or `base64` at all —
      those are ONLY used for session signing in this codebase (verified:
      `grep -rn "^import hmac\\|^import base64" src/` returns exactly
      api/auth.py at HEAD); a second import site is either a duplicate
      signing implementation or a bypass, and either way it's a review
      question, not something to bury.
  (b) every read of the session cookie (`<x>.cookies.get(SESSION_COOKIE)`
      or `<x>.cookies[SESSION_COOKIE]`) outside api/auth.py is passed,
      directly or via a same-scope local variable, into a call ending in
      `verify_session` — never inspected, decoded, or split by hand.
  (c) every `.set_cookie(SESSION_COOKIE, ...)` call outside api/auth.py
      uses a value that came from a call ending in `issue_session` —
      never a hand-assembled string.
"""
from __future__ import annotations

import ast
import textwrap
from dataclasses import dataclass
from pathlib import Path

SRC_ROOT = Path(__file__).resolve().parents[2] / "src" / "enterprise_support_agent"
AUTH_MODULE = SRC_ROOT / "api" / "auth.py"
FORBIDDEN_RAW_CRYPTO_MODULES = frozenset({"hmac", "base64"})


@dataclass(frozen=True)
class Violation:
    path: str
    reason: str


def iter_source_modules(root: Path = SRC_ROOT, exclude: frozenset[Path] = frozenset({AUTH_MODULE})) -> list[Path]:
    return sorted(p for p in root.rglob("*.py") if "__pycache__" not in p.parts and p not in exclude)


def _parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(), filename=str(path))


# --- (a) raw crypto/encoding imports ---------------------------------


def modules_importing_raw_crypto(paths: list[Path]) -> list[Violation]:
    violations = []
    for path in paths:
        for node in ast.walk(_parse(path)):
            if isinstance(node, ast.Import):
                hit = next((a.name for a in node.names if a.name in FORBIDDEN_RAW_CRYPTO_MODULES), None)
            elif isinstance(node, ast.ImportFrom):
                hit = node.module if node.module in FORBIDDEN_RAW_CRYPTO_MODULES else None
            else:
                continue
            if hit:
                violations.append(
                    Violation(
                        str(path),
                        f"imports {hit!r} directly — only api/auth.py may touch raw session-token crypto/encoding",
                    )
                )
    return violations


# --- (b) cookie reads must flow into verify_session --------------------


def _call_ends_with(node: ast.AST, name: str) -> bool:
    return isinstance(node, ast.Call) and (
        (isinstance(node.func, ast.Attribute) and node.func.attr == name)
        or (isinstance(node.func, ast.Name) and node.func.id == name)
    )


def _is_session_cookie_read(node: ast.AST) -> bool:
    """Matches `<expr>.cookies.get(SESSION_COOKIE-ish)` or
    `<expr>.cookies[SESSION_COOKIE-ish]` — the argument/subscript must be
    either the literal cookie name or an attribute access ending in
    `SESSION_COOKIE` (covers both `auth.SESSION_COOKIE` and a
    directly-imported `SESSION_COOKIE`)."""
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get":
        obj = node.func.value
        key = node.args[0] if node.args else None
    elif isinstance(node, ast.Subscript):
        obj = node.value
        key = node.slice
    else:
        return False

    if not (isinstance(obj, ast.Attribute) and obj.attr == "cookies"):
        return False

    if isinstance(key, ast.Constant) and key.value == "ecsa_session":
        return True
    if isinstance(key, ast.Attribute) and key.attr == "SESSION_COOKIE":
        return True
    if isinstance(key, ast.Name) and key.id == "SESSION_COOKIE":
        return True
    return False


def modules_with_unrouted_cookie_reads(paths: list[Path]) -> list[Violation]:
    violations = []
    for path in paths:
        tree = _parse(path)
        cookie_read_vars: set[str] = set()
        cookie_reads: list[ast.AST] = []
        verify_session_arg_names: set[str] = set()
        verify_session_direct_reads: set[int] = set()  # id() of read nodes passed inline

        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and _is_session_cookie_read(node.value):
                cookie_reads.append(node.value)
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        cookie_read_vars.add(target.id)
            elif _is_session_cookie_read(node):
                cookie_reads.append(node)

            if _call_ends_with(node, "verify_session"):
                assert isinstance(node, ast.Call)
                for arg in list(node.args) + [kw.value for kw in node.keywords]:
                    if isinstance(arg, ast.Name):
                        verify_session_arg_names.add(arg.id)
                    elif _is_session_cookie_read(arg):
                        verify_session_direct_reads.add(id(arg))

        for read in cookie_reads:
            if id(read) in verify_session_direct_reads:
                continue
            # An Assign's value node and a later reference to that same
            # variable are different AST nodes, so a read that was
            # assigned to a variable is "routed" if that variable name
            # was ever passed into verify_session anywhere in the module.
            if cookie_read_vars & verify_session_arg_names:
                continue
            violations.append(
                Violation(
                    str(path),
                    f"line {getattr(read, 'lineno', '?')}: reads the session cookie without passing it to verify_session",
                )
            )
    return violations


# --- (c) set_cookie must be issued via issue_session --------------------


def _is_session_set_cookie(node: ast.AST) -> bool:
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "set_cookie"):
        return False
    if not node.args:
        return False
    key = node.args[0]
    if isinstance(key, ast.Constant) and key.value == "ecsa_session":
        return True
    if isinstance(key, ast.Attribute) and key.attr == "SESSION_COOKIE":
        return True
    if isinstance(key, ast.Name) and key.id == "SESSION_COOKIE":
        return True
    return False


def modules_with_unissued_set_cookie(paths: list[Path]) -> list[Violation]:
    violations = []
    for path in paths:
        tree = _parse(path)
        issue_session_result_vars: set[str] = set()

        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and _call_ends_with(node.value, "issue_session"):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        issue_session_result_vars.add(target.id)

        for node in ast.walk(tree):
            if not _is_session_set_cookie(node):
                continue
            assert isinstance(node, ast.Call)
            value_arg = node.args[1] if len(node.args) > 1 else next(
                (kw.value for kw in node.keywords if kw.arg == "value"), None
            )
            ok = value_arg is not None and (
                (isinstance(value_arg, ast.Name) and value_arg.id in issue_session_result_vars)
                or _call_ends_with(value_arg, "issue_session")
            )
            if not ok:
                violations.append(
                    Violation(
                        str(path),
                        f"line {node.lineno}: sets the session cookie with a value that didn't come from issue_session",
                    )
                )
    return violations


def session_token_bypass_violations(paths: list[Path]) -> list[Violation]:
    """The check itself, factored out so the RED fixture and the real
    tree run identical logic."""
    return (
        modules_importing_raw_crypto(paths)
        + modules_with_unrouted_cookie_reads(paths)
        + modules_with_unissued_set_cookie(paths)
    )


def test_no_module_bypasses_the_session_helpers_at_head() -> None:
    """structural-only: universal-invariant AST discovery over product code
    (`iter_source_modules`/`session_token_bypass_violations`) — fix 12's
    own non-goal explicitly scopes this class out ("`_discovery.py` is AST
    over PRODUCT code, which is the correct tool for a universal
    invariant — not in scope"). (fix 12b)"""
    paths = iter_source_modules()
    assert len(paths) >= 80, f"expected ~81 source modules under src/enterprise_support_agent, found {len(paths)}"

    # Non-vacuity: at least one real module actually touches the session
    # cookie outside auth.py, or this check would trivially pass over
    # nothing (the exact failure mode that let INV-SEC-0001 go silent).
    relevant = [p for p in paths if "cookies" in p.read_text() or "set_cookie" in p.read_text()]
    assert relevant, "expected at least one non-auth.py module to touch the session cookie at HEAD (tenancy.py, routes/auth.py)"

    violations = session_token_bypass_violations(paths)

    assert not violations, (
        "Module(s) that touch the session token outside api/auth.py's verified "
        f"helpers (INV-SEC-0001): {violations}"
    )


def test_a_hand_decoded_cookie_is_detected_red(tmp_path: Path) -> None:
    """RED case, in a throwaway module tree written to a temp directory —
    never `src/`. A module that reads the session cookie and decodes it by
    hand (skipping verify_session entirely) is exactly the INV-SEC-0001
    violation this check exists to catch.

    structural-only: a genuine unit test of
    `session_token_bypass_violations`'s own detection algorithm against a
    controlled synthetic fixture — same reasoning as
    test_no_module_bypasses_the_session_helpers_at_head above."""
    fixture_root = tmp_path / "fixture_pkg"
    fixture_root.mkdir()
    (fixture_root / "raw_decode.py").write_text(
        textwrap.dedent(
            """
            import base64
            import json

            def sniff_identity(request):
                raw = request.cookies.get("ecsa_session")
                payload, _, _sig = raw.partition(".")
                return json.loads(base64.urlsafe_b64decode(payload + "=="))
            """
        )
    )
    (fixture_root / "routed_correctly.py").write_text(
        textwrap.dedent(
            """
            from enterprise_support_agent.api import auth

            def get_session(request, settings):
                raw_cookie = request.cookies.get(auth.SESSION_COOKIE)
                return auth.verify_session(raw_cookie, settings=settings) if raw_cookie else None
            """
        )
    )

    paths = iter_source_modules(root=fixture_root, exclude=frozenset())
    assert len(paths) == 2  # fixture sanity: both files discovered

    violations = session_token_bypass_violations(paths)

    violating_files = {Path(v.path).name for v in violations}
    assert "raw_decode.py" in violating_files
    assert "routed_correctly.py" not in violating_files
