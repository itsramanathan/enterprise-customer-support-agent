"""TASK-0015 endgame — three claims re-proposed on a CLEAN proof file.

WHY THIS FILE EXISTS. `tests/api/test_embedding_provider_selection.py` is a
mutation surface within this task: five of the task's own commits touched
it. `tools.harness._assertions.classify_amendment` compares the file's
first and last in-task contents and classifies the pair as `weakened`,
because `test_no_model_id_or_base_url_literal_appears_under_src` widened
its scan from `adapters/knowledge/embedding_*.py` to every module under
`src/` at 80287ef and, in the same commit, replaced a bare
`_URL_SCHEME_RE.search(literal)` with host extraction against a
three-entry per-path allowlist. Coverage went from a handful of files to
the whole tree; the predicate became more precise so that the widening was
possible at all. The classifier sees one predicate removed and reads a
removal event.

That is a STRENGTHENING, and the independent reviewer (`opus audit-0015`)
read the site and agreed. But `risk.py verify` refuses a `weakened`
classification UNCONDITIONALLY, declared or not, and it is right to: a
declaration cannot make a weakening admissible, it can only make one
visible. A `proof_amended` declaration here would be laundering.

The remedy `risk.py`'s own error message prescribes — and the one TASK-0011
group (g), TASK-0012's `test_parser_policy.py` and TASK-0013's
`test_knowledge_source_preview_proofs.py` set the precedent for — is to
re-propose the claims on a NEW file whose in-task history carries no
removal event. The three tests below are VERBATIM copies of the originals.
The originals stay where they are and keep running; the parked rows stay
in the risk record unlaundered as the record of why this file was needed.

SELF-CONTAINED ON PURPOSE. The helpers below are copied, not imported from
the original module. Importing them would tie this file's RED to the
helper's existence rather than to the production defect — measured, not
assumed: with `_scanned_modules` imported, this file failed at acdc9d2
with `ImportError: cannot import name '_scanned_modules'`, which proves
nothing about `src/`. Copied, the scan runs at that same parent and fails
on the real literals, which is the RED that matters.

THIS FILE LANDS IN EXACTLY ONE COMMIT, which is what keeps it clean:
`risk.py` only classifies an amendment when a proof is touched by more
than one of the task's commits. A RED-then-GREEN pair here would itself be
a removal event and would reproduce the defect it escapes.

RED IS PROVEN AT THE PARENT, NOT ON THE BRANCH, and it is PARTIAL — stated
plainly rather than rounded up. Run in a scratchpad worktree at the task's
fork point 921e69c, this file gives 7 failed, 1 passed:

  * `test_openai_compatible_without_base_url_model_or_key_refuses_at_settings_load`
    (3 params) and `test_deterministic_outside_development_or_test_refuses`
    (4 params) all fail with `DID NOT RAISE ValueError` — the fail-closed
    validators these two claims describe did not exist before this task.
    That is real RED: the assertions run and the behaviour is absent.
  * `test_no_model_id_or_base_url_literal_appears_under_src` PASSES at
    921e69c, and has no RED parent anywhere on this branch. `src/` never
    contained an offending literal; 80287ef's `src/` change was the
    `repr=False` redaction, not a literal removal. Widening the scan from
    `embedding_*.py` to all of `src/` bought COVERAGE — it closed the gap
    through which a future literal could be written — it did not fix a
    present defect. A green-from-birth guard is a weaker kind of evidence
    than a failing-then-fixed one, and this comment exists so nobody later
    reads its presence here as proof that a literal was ever removed.
    Its RED is the deliberate negative fixture
    `test_a_base_url_or_model_id_literal_would_be_detected_red`, which stays
    in the original file and proves the scanner is not vacuous.

Runs fully offline — no database, no network, no provider.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from enterprise_support_agent.api.config import Environment, Settings


REPO_ROOT = Path(__file__).resolve().parents[2]

SECRET = "a" * 32

FIXTURE_BASE_URL = "https://embeddings.invalid/v1"

FIXTURE_MODEL = "fixture-embed-model"

FIXTURE_KEY = "sk-fixture-key"

def _openai_settings(**overrides: object) -> Settings:
    kwargs: dict[str, object] = {
        "session_secret": SECRET,
        "knowledge_embedding_provider": "openai_compatible",
        "knowledge_embedding_base_url": FIXTURE_BASE_URL,
        "knowledge_embedding_model": FIXTURE_MODEL,
        "knowledge_embedding_api_key": FIXTURE_KEY,
    }
    kwargs.update(overrides)
    return Settings(**kwargs)  # type: ignore[arg-type]

_MODEL_ID_TOKENS = (
    "text-embedding",
    "ada-002",
    "bge-",
    "gte-",
    "e5-large",
    "e5-base",
    "all-minilm",
    "nomic-embed",
    "voyage-",
    "embed-english",
    "embed-multilingual",
)

def _string_literals(tree: ast.AST) -> list[str]:
    """Every `str` constant in the module — which includes docstrings, so
    a copy-pasteable "example" base URL in a docstring is caught too
    (DEC-04 names that case explicitly)."""
    return [node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)]

_ALLOWED_URL_HOSTS: dict[str, set[str]] = {
    # Settings.cors_allowed_origins_raw's dev default, and the module
    # docstring entry documenting that same default. Frontend dev-server
    # origins for CORS — not model routing, and not a destination this
    # process ever dials.
    "enterprise_support_agent/api/config.py": {"localhost"},
    # §14.5's canonicalisation docstring. The one URL here is the link-
    # local metadata address, present as the example of what the URL
    # kernel BLOCKS — the opposite of a hardcoded endpoint.
    "enterprise_support_agent/knowledge/url/canonical.py": {"169.254.169.254"},
}

_URL_LITERAL_RE = re.compile(r"https?://([^\s,'\"/)`]+)", re.IGNORECASE)

def _literal_violations(source: str, module: str = "") -> list[str]:
    """`module` is the path relative to `src/`; "" (the default, used by
    the negative fixture) allowlists nothing, so the fixture cannot
    accidentally inherit a real module's exemption."""
    allowed_hosts = _ALLOWED_URL_HOSTS.get(module, set())
    violations: list[str] = []
    for literal in _string_literals(ast.parse(source)):
        hosts = {h.split(":")[0].lower() for h in _URL_LITERAL_RE.findall(literal)}
        if hosts - allowed_hosts:
            violations.append(literal)
            continue
        lowered = literal.lower()
        if any(token in lowered for token in _MODEL_ID_TOKENS):
            violations.append(literal)
    return violations

def _scanned_modules() -> dict[str, str]:
    """Every module under `src/`, keyed by its path relative to `src/`."""
    src_root = REPO_ROOT / "src"
    return {
        str(path.relative_to(src_root)): path.read_text(encoding="utf-8")
        for path in sorted(src_root.rglob("*.py"))
    }


@pytest.mark.parametrize(
    ("missing", "expected"),
    [
        ("knowledge_embedding_base_url", "KNOWLEDGE_EMBEDDING_BASE_URL"),
        ("knowledge_embedding_model", "KNOWLEDGE_EMBEDDING_MODEL"),
        ("knowledge_embedding_api_key", "KNOWLEDGE_EMBEDDING_API_KEY"),
    ],
)
def test_openai_compatible_without_base_url_model_or_key_refuses_at_settings_load(
    missing: str, expected: str
) -> None:
    """Behavioural sibling of the structural literal scan below: the
    three values have nowhere to come from except env, because `Settings`
    will not construct without them. The message names WHICH of the three
    is missing and never echoes the key."""
    with pytest.raises(ValueError) as excinfo:
        _openai_settings(**{missing: None})
    message = str(excinfo.value)
    assert expected in message
    assert FIXTURE_KEY not in message

@pytest.mark.parametrize("environment", [Environment.staging, Environment.production])
@pytest.mark.parametrize("provider", ["deterministic", None])
def test_deterministic_outside_development_or_test_refuses(
    environment: Environment, provider: str | None
) -> None:
    with pytest.raises(ValueError, match="KNOWLEDGE_EMBEDDING_PROVIDER"):
        Settings(
            session_secret=SECRET,
            environment=environment,
            knowledge_embedding_provider=provider,
            knowledge_job_execution="worker",
            knowledge_malware_scanner="clamd",
        )

def test_no_model_id_or_base_url_literal_appears_under_src() -> None:
    offenders = {
        name: violations
        for name, source in _scanned_modules().items()
        if (violations := _literal_violations(source, name))
    }
    assert not offenders, (
        "base URL / model-id literals found in embedding adapter source — DEC-04 requires all "
        f"three of base URL, model id and API key to resolve through Settings: {offenders}"
    )
