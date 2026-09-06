"""Every third-party module imported under `src/` must be declared in
pyproject's BASE `[project] dependencies` — not in the `dev` extra, and
not left to arrive transitively.

The defect this closes, concretely (TASK-0015.6, found by .8's browser
proof): `adapters/knowledge/embedding_openai_compatible.py` imports
`httpx` at module scope, `embedding_deterministic.py` imports that module
for `select_embedding_provider`, and `api/main.py` imports THAT. So
`httpx` sits on the import path of the application's entry point — while
being declared only in the `dev` extra. Every test passed, `mypy` passed,
the local dev environment was fine, and a clean production image could
not import `api/main.py` at all. Nothing in the test suite could have
caught it, because the suite runs in an environment where the dev extra
is installed.

Transitive arrival is the same defect wearing a disguise, which is why
this test does not accept it. `pydantic` and `starlette` were imported
directly by `api/` and declared nowhere — they worked only because
`fastapi` happened to pull them, and they would break on the fastapi
release that stops doing so. A package you `import` is a package you
depend on; the lockfile should say so.

Deliberately NOT a check that "the imports resolve" — they always do
here. It compares the imports found in source against the DECLARATION
text, so it fails in the environment where everything is installed, which
is the only environment this suite ever runs in.

Module-name -> distribution-name mapping comes from
`importlib.metadata.packages_distributions()` rather than a hand-written
table: `bs4` -> beautifulsoup4, `docx` -> python-docx,
`python_multipart` -> python-multipart are exactly the pairs a hand table
gets wrong, and the installed metadata is authoritative.
"""
from __future__ import annotations

import ast
import sys
import tomllib
from importlib.metadata import packages_distributions
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src"
PYPROJECT = REPO_ROOT / "pyproject.toml"
FIRST_PARTY = "enterprise_support_agent"


def _canonical(name: str) -> str:
    """PEP 503-ish normalisation: `python-docx`, `python_docx` and
    `Python-Docx` are one distribution."""
    return name.lower().replace("_", "-")


def _declared_base_dependencies() -> set[str]:
    """The distribution names in `[project] dependencies`, stripped of
    extras and version specifiers: `psycopg[binary]>=3.1` -> `psycopg`."""
    data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    declared: set[str] = set()
    for requirement in data["project"]["dependencies"]:
        name = requirement.split(";")[0].strip()
        for delimiter in ("[", ">", "<", "=", "!", "~", " "):
            name = name.split(delimiter)[0]
        if name:
            declared.add(_canonical(name))
    return declared


def _top_level_imports_under_src() -> dict[str, set[str]]:
    """top-level module name -> the src files importing it. Relative
    imports (`from . import x`) are skipped: they are first-party by
    construction and carry no distribution."""
    imports: dict[str, set[str]] = {}
    for path in sorted(SRC_ROOT.rglob("*.py")):
        relative = str(path.relative_to(REPO_ROOT))
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imports.setdefault(alias.name.split(".")[0], set()).add(relative)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                imports.setdefault(node.module.split(".")[0], set()).add(relative)
    return imports


def _third_party_imports() -> dict[str, set[str]]:
    return {
        module: files
        for module, files in _top_level_imports_under_src().items()
        if module not in sys.stdlib_module_names and module != FIRST_PARTY
    }


def _undeclared(third_party: dict[str, set[str]], declared: set[str]) -> dict[str, set[str]]:
    """module -> importing files, for every third-party import whose
    distribution is not in the base dependency list. A module mapping to
    several distributions (namespace packages) counts as declared if ANY
    of them is."""
    module_to_distributions = packages_distributions()
    offenders: dict[str, set[str]] = {}
    for module, files in third_party.items():
        distributions = {_canonical(d) for d in module_to_distributions.get(module, [])}
        # An unmapped module is not silently forgiven: fall back to the
        # module's own name, so a package that is imported but not
        # installed at all still has to appear in the declaration.
        candidates = distributions or {_canonical(module)}
        if not (candidates & declared):
            offenders[module] = files
    return offenders


def test_third_party_imports_are_discovered_and_non_empty() -> None:
    """EXP-0006: a guard must fail on the ABSENCE of coverage, not only on
    a detected violation. If the walk found nothing, the assertion below
    would pass on an empty set and this file would be decoration."""
    third_party = _third_party_imports()
    assert third_party, "no third-party import found under src/ — discovery is broken"
    assert "fastapi" in third_party, "fastapi is imported under src/; discovery missed it"
    assert _declared_base_dependencies(), "pyproject declares no base dependencies — parsing is broken"


def test_every_third_party_import_under_src_is_a_declared_base_dependency() -> None:
    offenders = _undeclared(_third_party_imports(), _declared_base_dependencies())
    assert not offenders, (
        "module(s) imported under src/ are not declared in pyproject's base [project] "
        "dependencies, so a production image installing base dependencies only cannot import "
        "them — being in the `dev` extra, or arriving transitively through another package, "
        "does NOT count: "
        + "; ".join(f"{module} (imported by {sorted(files)})" for module, files in sorted(offenders.items()))
    )


def test_a_dev_only_import_under_src_would_be_detected_red() -> None:
    """Negative fixture: the detector must catch the thing it claims to
    catch, or the green above means nothing. `pytest` is installed here
    and is deliberately a dev-only dependency — exactly the shape of the
    httpx defect that prompted this test."""
    declared = _declared_base_dependencies()
    assert "pytest" not in declared, "pytest is a dev-only dependency; this fixture assumes that"
    offenders = _undeclared({"pytest": {"src/synthetic_module.py"}}, declared)
    assert "pytest" in offenders


def test_a_declared_dependency_under_an_aliased_module_name_is_accepted() -> None:
    """The other half: the detector must not produce false positives on
    the module-vs-distribution renames, or it would be silenced with
    exemptions that hide real defects. `bs4` is beautifulsoup4, which IS
    declared."""
    offenders = _undeclared({"bs4": {"src/synthetic_module.py"}}, _declared_base_dependencies())
    assert not offenders, "beautifulsoup4 is declared; its `bs4` module must not be flagged"


def test_every_third_party_import_under_src_is_reachable_from_the_application_entry_point() -> None:
    """Behavioural sibling for the structural checks above
    (tests/harness/test_structural_tests_are_paired.py). It BUILDS the
    app — the exact operation the production image could not perform —
    so the whole module graph rooted at `create_app`, including
    `select_embedding_provider` and therefore
    `embedding_openai_compatible`, is imported and executed for real.

    What it deliberately does NOT prove: that the declaration is
    correct. Everything is installed in this environment, so this test
    passed happily throughout the entire window in which the production
    image was unbootable. That is exactly why the structural comparison
    above exists, and why this one is a companion to it rather than a
    substitute for it."""
    from enterprise_support_agent.api.config import Settings
    from enterprise_support_agent.api.main import create_app

    app = create_app(Settings(session_secret="a" * 32))
    assert app.state.settings.knowledge_embedding_provider == "deterministic"
