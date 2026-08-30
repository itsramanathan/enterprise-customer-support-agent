"""TASK-0015.6 (DEC-04, docs/specs/phase2-contracts.md §15.10/§15.11):
the `KNOWLEDGE_EMBEDDING_PROVIDER` selection surface and its two
fail-closed refusals at `Settings` construction.

DEC-04's whole point: a production deployment that silently embeds with
a hash function returns plausible-looking nonsense and nothing catches
it. So `deterministic` — which stays the DEFAULT, because every
`Settings()` call site in this suite depends on it — is refused the
moment `ENVIRONMENT` is not development|test. The environment gate is
what makes a mandatory-in-production field safe here: the suite runs as
`test`, so it is unaffected, while production is not. That asymmetry is
the same one `test_knowledge_config_fields.py`'s docstring records for
`knowledge_crawl_contact`.

`test_no_model_id_or_base_url_literal_appears_under_src` is a STRUCTURAL
test (it proves its guarantee by reading stored source). Its behavioural
sibling in this same module — required by
`tests/harness/test_structural_tests_are_paired.py` — is
`test_openai_compatible_without_base_url_model_or_key_refuses_at_settings_load`,
which exercises the same rule at runtime: the three values have nowhere
to come from EXCEPT env, because `Settings` refuses to construct without
them.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from enterprise_support_agent.adapters.knowledge.embedding_deterministic import (
    DeterministicEmbeddingProvider,
    UnknownEmbeddingProviderError,
    select_embedding_provider,
)
from enterprise_support_agent.adapters.knowledge.embedding_openai_compatible import (
    OpenAiCompatibleEmbeddingProvider,
)
from enterprise_support_agent.api.config import Environment, Settings

REPO_ROOT = Path(__file__).resolve().parents[2]
EMBEDDING_MODULES_DIR = REPO_ROOT / "src" / "enterprise_support_agent" / "adapters" / "knowledge"

SECRET = "a" * 32
# Test-only fixtures; the scan below proves no equivalent lives under `src/`.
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


# ---------------------------------------------------------------------------
# Selection
# ---------------------------------------------------------------------------


def test_deterministic_is_still_the_default_and_still_selectable() -> None:
    settings = Settings(session_secret=SECRET)
    assert settings.knowledge_embedding_provider == "deterministic"
    provider = select_embedding_provider(settings)
    assert isinstance(provider, DeterministicEmbeddingProvider)
    assert provider.dimensions == settings.embedding_dimensions


def test_openai_compatible_selects_the_http_adapter() -> None:
    settings = _openai_settings()
    provider = select_embedding_provider(settings)
    assert isinstance(provider, OpenAiCompatibleEmbeddingProvider)
    assert provider.dimensions == settings.embedding_dimensions


def test_an_unrecognized_provider_is_still_refused() -> None:
    with pytest.raises(UnknownEmbeddingProviderError, match="KNOWLEDGE_EMBEDDING_PROVIDER"):
        select_embedding_provider(Settings(session_secret=SECRET, knowledge_embedding_provider="bogus"))


def test_select_embedding_provider_never_echoes_the_api_key() -> None:
    settings = _openai_settings()
    provider = select_embedding_provider(settings)
    assert FIXTURE_KEY not in repr(provider)


# ---------------------------------------------------------------------------
# DEC-04 refusal 1: openai_compatible with an incomplete triple
# ---------------------------------------------------------------------------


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


def test_openai_compatible_refusal_names_every_missing_field() -> None:
    with pytest.raises(ValueError) as excinfo:
        Settings(session_secret=SECRET, knowledge_embedding_provider="openai_compatible")
    message = str(excinfo.value)
    for expected in (
        "KNOWLEDGE_EMBEDDING_BASE_URL",
        "KNOWLEDGE_EMBEDDING_MODEL",
        "KNOWLEDGE_EMBEDDING_API_KEY",
    ):
        assert expected in message


def test_no_settings_validation_error_ever_echoes_the_api_key_or_session_secret() -> None:
    """Root-cause guard for the leak this file's own key assertions
    found: pydantic appends `input_value={...the entire raw input
    dict...}` to every ValidationError, so ANY misconfiguration used to
    print SESSION_SECRET and KNOWLEDGE_EMBEDDING_API_KEY to stderr —
    including failures that have nothing to do with either. Closed at the
    class with `hide_input_in_errors=True` (api/config.py), which is why
    an unrelated refusal is the right trigger here."""
    with pytest.raises(ValueError) as excinfo:
        _openai_settings(knowledge_crawl_concurrency=500)
    message = str(excinfo.value)
    assert "knowledge_crawl_concurrency" in message
    assert FIXTURE_KEY not in message
    assert SECRET not in message


@pytest.mark.parametrize("blank", ["", "   "])
def test_a_blank_base_url_counts_as_missing(blank: str) -> None:
    with pytest.raises(ValueError, match="KNOWLEDGE_EMBEDDING_BASE_URL"):
        _openai_settings(knowledge_embedding_base_url=blank)


# ---------------------------------------------------------------------------
# DEC-04 refusal 2: deterministic outside development|test
# ---------------------------------------------------------------------------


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


@pytest.mark.parametrize("environment", [Environment.development, Environment.test])
def test_deterministic_is_accepted_in_development_and_test(environment: Environment) -> None:
    settings = Settings(session_secret=SECRET, environment=environment)
    assert settings.knowledge_embedding_provider == "deterministic"


@pytest.mark.parametrize(
    "environment",
    [Environment.development, Environment.test, Environment.staging, Environment.production],
)
def test_openai_compatible_is_accepted_in_every_environment(environment: Environment) -> None:
    settings = _openai_settings(
        environment=environment,
        knowledge_job_execution="worker",
        knowledge_malware_scanner="clamd",
    )
    assert settings.knowledge_embedding_provider == "openai_compatible"


# ---------------------------------------------------------------------------
# Structural: no base-URL or model-id literal under `src/`
# ---------------------------------------------------------------------------

# Home CLAUDE.md: "No hardcoded model IDs — any LLM allowed. Model
# identifiers must resolve through environment variables or a config
# layer that reads env — never a string literal in source." DEC-04 adds
# the base URL and API key to that rule.
#
# Scope: the `adapters/knowledge/embedding_*.py` modules. Scoping to all
# of `src/` would collide with legitimate, unrelated URL literals that
# are NOT model routing — `Settings.cors_allowed_origins_raw`'s
# localhost default and `render_compose_database_url`'s compose DSN —
# which the brief says to exclude by PATH rather than by regex
# hand-waving. Excluding them by path leaves exactly the embedding
# modules, which is where a provider literal would actually be written.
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


# Review advisory (2): the scan covers ALL of `src/`, not just the
# embedding adapters. The rule is "never a string literal in source", so a
# base URL hardcoded into a route handler, a worker or a settings default
# breaks it exactly as much as one in the adapter — and only the adapter
# was ever being looked at.
#
# Widening it means meeting the three legitimate URL literals this
# codebase already has. They are allowlisted BY PATH AND BY HOST, not by a
# regex that waves at "localhost-ish" strings: a per-file host allowlist
# means a NEW url in one of these same files still fails, which a blanket
# file exclusion would not catch.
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


def _scanned_modules() -> dict[str, str]:
    """Every module under `src/`, keyed by its path relative to `src/`."""
    src_root = REPO_ROOT / "src"
    return {
        str(path.relative_to(src_root)): path.read_text(encoding="utf-8")
        for path in sorted(src_root.rglob("*.py"))
    }


def test_the_embedding_modules_are_discovered_and_non_empty() -> None:
    """EXP-0006: a guard must fail on the ABSENCE of coverage, not only
    on a detected violation. A rename that moved the adapter out of the
    scan would otherwise make the check below vacuously green."""
    modules = _scanned_modules()
    assert "enterprise_support_agent/adapters/knowledge/embedding_openai_compatible.py" in modules
    assert "enterprise_support_agent/adapters/knowledge/embedding_deterministic.py" in modules
    assert all(source.strip() for source in modules.values() if source)


def test_every_allowlisted_path_still_exists() -> None:
    """An allowlist entry for a file that has been renamed or deleted
    silently stops meaning anything, and the next file to take that path
    inherits the exemption (EXP-0006 applied to the exemption rather than
    to the scan)."""
    modules = _scanned_modules()
    for module in _ALLOWED_URL_HOSTS:
        assert module in modules, f"{module} is allowlisted but no longer exists under src/"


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


def test_a_base_url_or_model_id_literal_would_be_detected_red() -> None:
    """Negative fixture: the scanner must actually catch the thing it
    claims to catch, or the green above means nothing."""
    rogue = (
        '"""An adapter whose docstring shows https://api.example.invalid/v1."""\n'
        'DEFAULT_MODEL = "text-embedding-3-small"\n'
        'DEFAULT_BASE_URL = "https://api.example.invalid/v1"\n'
    )
    violations = _literal_violations(rogue)
    assert len(violations) == 3, violations
    assert any("text-embedding" in v for v in violations)
    assert any("api.example.invalid" in v for v in violations)


# ---------------------------------------------------------------------------
# Structural: the §14.12 exemption's load-bearing claim
# ---------------------------------------------------------------------------


def test_the_adapter_is_constructed_only_from_settings() -> None:
    """Reviewer adversarial case 1, mechanically. The §14.12 egress
    exemption is granted on one claim: the URL this adapter dials comes
    from `Settings` alone, so no crawled page, `crawl_config`, uploaded
    file or request body can steer it. That claim is only as good as the
    number of places the adapter can be constructed — so this counts
    them. Every `OpenAiCompatibleEmbeddingProvider(...)` call site under
    `src/` must live inside `select_embedding_provider`, whose only
    parameter is a `Settings`.

    Its behavioural sibling in this module is
    `test_openai_compatible_selects_the_http_adapter`, which drives that
    single construction path for real.

    If this ever fails, the exemption is a hole and TASK-0014's whole
    guarantee is bypassed through the embeddings path — do not add the
    new call site to an allowlist; route it through Settings instead."""
    src_root = REPO_ROOT / "src"
    construction_sites: list[str] = []
    for path in sorted(src_root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        # Map every call node to the enclosing function, so a construction
        # outside any function (a module-level default) is caught too.
        enclosing: dict[ast.AST, str] = {}
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for child in ast.walk(node):
                    enclosing.setdefault(child, node.name)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "OpenAiCompatibleEmbeddingProvider"
            ):
                construction_sites.append(
                    f"{path.relative_to(REPO_ROOT)}::{enclosing.get(node, '<module level>')}"
                )

    # EXP-0006: fail on the ABSENCE of coverage too. A rename that made
    # this scan find nothing would otherwise pass silently.
    assert construction_sites, "no OpenAiCompatibleEmbeddingProvider construction found under src/ at all"
    assert all(site.endswith("::select_embedding_provider") for site in construction_sites), (
        "the openai_compatible adapter is constructed outside select_embedding_provider, so its "
        "destination may no longer come from Settings alone — the §14.12 egress exemption rests "
        f"entirely on that: {construction_sites}"
    )


def test_no_secret_appears_in_the_settings_repr() -> None:
    """Review advisory (1). `hide_input_in_errors=True` closed the
    ValidationError envelope, but that is only one of the two ways a
    `Settings` instance spills its secrets — the other is anybody who
    logs, prints, or interpolates the object itself, which pydantic
    renders field by field with every value in the clear.

    Nothing in this codebase logs a `Settings` today (checked:
    `api/logging_config.py`, `api/main.py`). That is the reason to fix it
    now rather than a reason not to: the day someone adds a startup
    `logger.info(f"settings={settings}")` for debugging, the session
    signing secret and the embedding API key go to stdout and into
    whatever ships logs onward, and nothing fails.

    Covers `session_secret` as well as the new key — same class of leak,
    and `session_secret` predates TASK-0015."""
    sentinel_key = "sk-repr-sentinel-must-not-appear"
    sentinel_secret = "session-secret-sentinel-must-not-appear"
    settings = _openai_settings(
        session_secret=sentinel_secret,
        knowledge_embedding_api_key=sentinel_key,
    )
    # Sanity: the values really are set, so absence below means redaction
    # rather than the fields never having been populated (EXP-0006).
    assert settings.knowledge_embedding_api_key == sentinel_key
    assert settings.session_secret == sentinel_secret

    for rendering in (repr(settings), str(settings), f"{settings}"):
        assert sentinel_key not in rendering
        assert sentinel_secret not in rendering


def test_the_literal_scan_covers_every_module_under_src() -> None:
    """Review advisory (2). Scoping the literal scan to
    `adapters/knowledge/embedding_*.py` guarded the place a provider
    literal was most likely to be written, not the place it is forbidden.
    The rule (home CLAUDE.md: "never a string literal in source") is about
    all of `src/` — a base URL hardcoded into a route handler, a worker,
    or a settings default is exactly as wrong and was entirely invisible
    to the narrower scan.

    Non-empty and EXHAUSTIVE: the scanned set must equal every module
    under `src/`, so a new package cannot quietly fall outside the guard."""
    scanned = set(_scanned_modules())
    every_module = {
        str(path.relative_to(REPO_ROOT / "src"))
        for path in (REPO_ROOT / "src").rglob("*.py")
    }
    assert every_module, "no modules found under src/ — discovery is broken"
    assert scanned == every_module, (
        "the literal scan does not cover every module under src/; unscanned: "
        f"{sorted(every_module - scanned)}"
    )
