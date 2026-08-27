"""Fix 08 — gate.py has no second database-endpoint resolver, and no secret
from that endpoint ever lands in evidence, conditions, or a SKIPPED-BLOCKING
message.

Three things pinned here:

1. `_compose_database_url`/`_env_file_value` no longer exist in gate.py (AST,
   same style as tests/harness/test_no_direct_safe_load.py) — the resolver
   lives exactly once, in `enterprise_support_agent.api.config.Settings`
   (see tests/api/test_config_resolution.py).
2. `observe_conditions()` records a `database_fingerprint` (never the DSN)
   in the conditions it returns, for both the reachable and unreachable
   paths.
3. Redaction is universal: no string produced by `observe_conditions()`, nor
   the SKIPPED-BLOCKING message `tests/api/conftest.py` prints when the
   compose Postgres is unreachable, ever contains the DSN's password.

`tests/invariants/test_database_resolver_parity.py` covers the e2e side
agreeing with the same compose defaults.
"""
from __future__ import annotations

import ast
import importlib.util
from pathlib import Path

import pytest

from enterprise_support_agent.api.config import Settings
from tools.harness import gate as gate_module

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_HARNESS = REPO_ROOT / "tools" / "harness"


def _defines_function(path: Path, name: str) -> bool:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    return any(isinstance(node, ast.FunctionDef) and node.name == name for node in ast.walk(tree))


def test_gate_py_defines_no_compose_database_url() -> None:
    """structural-only: an AST absence check — proving a dead function was
    actually deleted has no runtime counterpart, only a source check. The
    real behavioural proof that DSN resolution now goes through `Settings`
    lives in tests/api/test_config_resolution.py (precedence tests) and
    tests/invariants/test_database_resolver_parity.py (cross-language
    parity) — different modules, since this file's own guarantee is
    narrowly "the old resolver is gone," not "the new one works." (fix 12b)
    """
    assert not _defines_function(TOOLS_HARNESS / "gate.py", "_compose_database_url"), (
        "gate.py still defines _compose_database_url — the database-endpoint resolver must live "
        "exactly once, in enterprise_support_agent.api.config.Settings (fix 08)"
    )


def test_gate_py_defines_no_env_file_value() -> None:
    """structural-only: same reason as
    test_gate_py_defines_no_compose_database_url above."""
    assert not _defines_function(TOOLS_HARNESS / "gate.py", "_env_file_value"), (
        "gate.py still defines _env_file_value — .env resolution belongs to Settings' env_file "
        "config, not a second hand-rolled reader (fix 08)"
    )


def test_gate_py_imports_settings_rather_than_resolving_its_own_dsn() -> None:
    """structural-only: an AST import-presence check, the positive
    counterpart to the two absence checks above — same reasoning."""
    tree = ast.parse((TOOLS_HARNESS / "gate.py").read_text(encoding="utf-8"))
    imported_names = {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    assert "Settings" in imported_names, (
        "gate.py does not import Settings from enterprise_support_agent.api.config — "
        "observe_conditions must resolve its DSN through the one shared resolver"
    )


_FINGERPRINT_KEY = "fingerprint"


def test_observe_conditions_records_a_fingerprint_when_reachable() -> None:
    conditions = gate_module.observe_conditions()
    assert _FINGERPRINT_KEY in conditions, (
        f"observe_conditions() conditions carry no {_FINGERPRINT_KEY!r} key — "
        "Settings().database_fingerprint must be recorded (fix 08)"
    )
    fingerprint = conditions[_FINGERPRINT_KEY]
    assert isinstance(fingerprint, str) and "#" in fingerprint, (
        f"fingerprint {fingerprint!r} does not look like host:port/db#hexdigest"
    )


def test_observe_conditions_records_a_fingerprint_when_unreachable() -> None:
    conditions = gate_module.observe_conditions(database_url="postgresql://nobody@127.0.0.1:1/nonexistent")
    assert conditions.get("available") is False
    assert _FINGERPRINT_KEY in conditions, (
        "an unreachable database must still report a fingerprint — a developer debugging "
        "SKIPPED-BLOCKING needs to know WHICH endpoint was tried without seeing a password"
    )


# --- redaction (§5) --------------------------------------------------------

_PASSWORD = "sekrit-fix08-marker-9f3a"
_PASSWORD_DSN = f"postgresql://someone:{_PASSWORD}@127.0.0.1:1/nonexistent"


def _assert_no_leak(value: object, secret: str, *, path: str = "$") -> None:
    if isinstance(value, str):
        assert secret not in value, f"password leaked into {path}: {value!r}"
    elif isinstance(value, dict):
        for key, sub in value.items():
            _assert_no_leak(sub, secret, path=f"{path}.{key}")
    elif isinstance(value, (list, tuple)):
        for i, sub in enumerate(value):
            _assert_no_leak(sub, secret, path=f"{path}[{i}]")


def test_observe_conditions_never_leaks_the_password_when_unreachable() -> None:
    conditions = gate_module.observe_conditions(database_url=_PASSWORD_DSN)
    assert conditions.get("available") is False
    _assert_no_leak(conditions, _PASSWORD)


def test_observe_conditions_never_leaks_the_password_when_reachable() -> None:
    """Uses the real resolved DSN (compose defaults or whatever this
    machine's .env/env points at) rather than a fake password, since a fake
    one cannot authenticate — the point is that whatever password DID
    authenticate never appears in the returned conditions."""
    settings = Settings()
    assert settings.database_url is not None  # Settings() always resolves one; narrows str | None
    real_password = settings.database_url.split("://", 1)[1].split(":", 1)[1].split("@", 1)[0]
    conditions = gate_module.observe_conditions()
    if not real_password:
        pytest.skip("resolved DSN carries no password segment to check redaction against")
    _assert_no_leak(conditions, real_password)


def _load_conftest_module():
    """tests/api/ has no __init__.py (see tests/api/test_seed.py's own
    docstring on prepend import mode), so conftest.py cannot be imported as
    tests.api.conftest — load it directly from its file path instead."""
    conftest_path = REPO_ROOT / "tests" / "api" / "conftest.py"
    spec = importlib.util.spec_from_file_location("_fix08_conftest_under_test", conftest_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _FakeNode:
    nodeid = "fix08::fake_test"


class _FakeRequest:
    node = _FakeNode()


def test_skipped_blocking_message_prints_the_fingerprint_not_the_dsn() -> None:
    conftest = _load_conftest_module()
    settings = Settings(database_url=_PASSWORD_DSN, session_secret="a" * 32)

    with pytest.raises(pytest.skip.Exception):
        conftest._skip_blocking(_FakeRequest(), settings, RuntimeError("boom"))

    assert conftest._SKIPPED_BLOCKING, "no message was recorded"
    message = conftest._SKIPPED_BLOCKING[-1]
    assert _PASSWORD not in message, f"SKIPPED-BLOCKING message leaked the password: {message!r}"
    assert settings.database_fingerprint in message, (
        f"SKIPPED-BLOCKING message does not carry the fingerprint: {message!r}"
    )
