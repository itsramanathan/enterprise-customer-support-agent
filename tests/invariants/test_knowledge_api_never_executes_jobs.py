"""Static invariant for TASK-0010 group (d) (`docs/specs/phase2-contracts.md`
§11.2-§11.4, ADR 0038): "enqueue-only edges" — the API process and the
scheduler process can enqueue an ingestion job, but neither one can ever
EXECUTE one. Three properties, all structural (AST / YAML parse, never a
runtime call):

1. `api/routes/knowledge.py` constructs `InlineIngestionRunner` — the one
   thing in the API process capable of running a pipeline stage — only on
   a path dominated by an early-return guard on
   `settings.knowledge_job_execution` (the route returns before
   construction when the mode is `"worker"`). Expressed as "every
   construction site is dominated by such a guard", proven false by a
   fixture-shaped negative case (a construction site with no guard at
   all), the same "proof it can fail" discipline every other invariant
   here uses.

2. `knowledge/sync_due.py` and `knowledge/sync_scheduler.py` import none
   of `ingestion_pipeline`, `ingestion_runner`, `ingestion_worker`, or any
   `embedding_*`/`chunking_*` module — moved and strengthened here from
   `tests/api/test_sync_due.py` (TASK-0010 group (c)'s own version of
   this check) so there is exactly ONE home for "these two processes
   never import stage code", rather than two copies drifting apart.

3. The compose `app`/`worker`/`scheduler`/`reconciler` services each set
   `KNOWLEDGE_JOB_EXECUTION` with a `worker` default — parsed from
   `docker-compose.yml` with PyYAML, not text search, since the value is
   a YAML mapping entry, not a line pattern. `reconciler` joins the
   gated-services list here (TASK-0011 group (d), contracts §12.4): it
   is a worker process whose `KNOWLEDGE_JOB_QUEUE` happens to equal
   `KNOWLEDGE_BLOB_RECONCILE_QUEUE`, and must default the same way as
   every other worker-shaped service.

4. `knowledge/blob_reconcile.py` (TASK-0011 group (d)) joins the
   enqueue-only module list alongside `sync_due.py`/`sync_scheduler.py`.
   It is deliberately NOT discovered by `_discovery.py`'s
   `*_scheduler.py`-suffix `scheduled_work` rule (its own docstring:
   "Imports NO stage code ... same discipline `knowledge/sync_due.py`
   already follows") — noted here explicitly so that absence from
   `scheduled_work` discovery is never mistaken for an oversight.
"""
from __future__ import annotations

import ast
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src" / "enterprise_support_agent"
ROUTES_PATH = SRC_ROOT / "api" / "routes" / "knowledge.py"
SYNC_DUE_PATH = SRC_ROOT / "knowledge" / "sync_due.py"
SYNC_SCHEDULER_PATH = SRC_ROOT / "knowledge" / "sync_scheduler.py"
BLOB_RECONCILE_PATH = SRC_ROOT / "knowledge" / "blob_reconcile.py"
COMPOSE_PATH = REPO_ROOT / "docker-compose.yml"


# --- (1) InlineIngestionRunner construction is dominated by the guard -------


def _find_construction_calls(tree: ast.AST, class_name: str) -> list[ast.Call]:
    calls = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and (
            (isinstance(node.func, ast.Name) and node.func.id == class_name)
            or (isinstance(node.func, ast.Attribute) and node.func.attr == class_name)
        ):
            calls.append(node)
    return calls


def _if_guards_with_return(stmt: ast.If, guard_attr: str) -> bool:
    """True iff `stmt.test` references `guard_attr` as an attribute name
    (e.g. `settings.knowledge_job_execution == "worker"`) AND `stmt.body`
    contains a `return` — i.e. taking this branch exits the function
    before falling through to whatever comes after."""
    tests_attr = any(isinstance(n, ast.Attribute) and n.attr == guard_attr for n in ast.walk(stmt.test))
    has_return = any(isinstance(n, ast.Return) for s in stmt.body for n in ast.walk(s))
    return tests_attr and has_return


def _enclosing_function_verdict(tree: ast.AST, target_call: ast.Call, guard_attr: str) -> bool | None:
    """Walks every function in `tree`; for whichever one's TOP-LEVEL body
    statements contain `target_call`, returns whether every earlier
    top-level `If` in that same body that tests `guard_attr` also returns
    on its true branch (so any path reaching `target_call` already took
    the branch where the guard condition was false). Returns `None` if no
    function's top-level body contains the call at all."""
    for func in ast.walk(tree):
        if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        guarded = False
        for stmt in func.body:
            if isinstance(stmt, ast.If) and _if_guards_with_return(stmt, guard_attr):
                guarded = True
                continue
            if any(node is target_call for node in ast.walk(stmt)):
                return guarded
    return None


def test_inline_runner_construction_site_is_discovered() -> None:
    """structural-only, non-vacuity guard: the route must still construct
    InlineIngestionRunner at HEAD, or the dominance check below would be
    vacuously true."""
    tree = ast.parse(ROUTES_PATH.read_text(), filename=str(ROUTES_PATH))
    calls = _find_construction_calls(tree, "InlineIngestionRunner")
    assert calls, "no InlineIngestionRunner(...) construction site found in routes/knowledge.py"


def test_inline_runner_construction_is_dominated_by_the_execution_mode_guard() -> None:
    """structural-only: an AST walk over routes/knowledge.py, same class
    as test_knowledge_activation_atomicity.py's single-writer scan. No
    runtime path exercises "the API process never executes a job" any
    other way — this is the mechanism, not a convention."""
    tree = ast.parse(ROUTES_PATH.read_text(), filename=str(ROUTES_PATH))
    calls = _find_construction_calls(tree, "InlineIngestionRunner")
    violations = [
        call.lineno
        for call in calls
        if _enclosing_function_verdict(tree, call, "knowledge_job_execution") is not True
    ]
    assert not violations, (
        f"InlineIngestionRunner(...) constructed at line(s) {violations} without being dominated "
        "by an early-return guard on settings.knowledge_job_execution — the API process must "
        "never be able to reach pipeline execution outside inline mode"
    )


def test_construction_without_the_guard_is_detected_red() -> None:
    """RED-case fixture — a synthetic route handler, never the real
    module — proving the dominance check can actually fail."""
    source = (
        "def create_ingestion_job(settings):\n"
        "    runner = InlineIngestionRunner(workspace_id=1)\n"
        "    return runner\n"
    )
    tree = ast.parse(source)
    calls = _find_construction_calls(tree, "InlineIngestionRunner")
    assert calls, "fixture must actually construct InlineIngestionRunner for this test to mean anything"
    assert _enclosing_function_verdict(tree, calls[0], "knowledge_job_execution") is not True


def test_a_guard_that_falls_through_instead_of_returning_is_detected_red() -> None:
    """RED-case fixture: an `if` that tests the right attribute but does
    NOT return on its true branch still leaves every path reaching the
    construction call unguarded (the condition being true doesn't stop
    execution from continuing to the construction site either way)."""
    source = (
        "def create_ingestion_job(settings):\n"
        "    if settings.knowledge_job_execution == 'worker':\n"
        "        log.info('worker mode')\n"
        "    runner = InlineIngestionRunner(workspace_id=1)\n"
        "    return runner\n"
    )
    tree = ast.parse(source)
    calls = _find_construction_calls(tree, "InlineIngestionRunner")
    assert calls
    assert _enclosing_function_verdict(tree, calls[0], "knowledge_job_execution") is not True


# --- (2) sync_due.py / sync_scheduler.py import no stage code ---------------
#
# Moved and strengthened here from tests/api/test_sync_due.py (TASK-0010
# group (c)) — one home for this claim, not two.

_FORBIDDEN_MODULE_PREFIXES = (
    "ingestion_pipeline",
    "ingestion_runner",
    "ingestion_worker",
    "embedding_",
    "chunking_",
)

# TASK-0011 group (d): blob_reconcile.py joins sync_due.py/sync_scheduler.py
# as an enqueue-only module, with one extra forbidden name of its own —
# blob_reconciler.py IS the stage code it must never import (contracts
# §12.4: "Neither imports stage code").
_ENQUEUE_ONLY_MODULE_PATHS = (SYNC_DUE_PATH, SYNC_SCHEDULER_PATH, BLOB_RECONCILE_PATH)
_FORBIDDEN_MODULE_PREFIXES_INCLUDING_RECONCILER = _FORBIDDEN_MODULE_PREFIXES + ("blob_reconciler",)


def _imported_module_names(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.name.split(".")[-1])
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split(".")[-1])
            for alias in node.names:
                names.add(alias.name)
    return names


def test_sync_modules_are_discovered() -> None:
    """structural-only: non-vacuity guard for
    test_enqueue_only_modules_import_no_stage_code below — same
    reasoning as every other discovery non-vacuity test in this file."""
    for path in _ENQUEUE_ONLY_MODULE_PATHS:
        assert _imported_module_names(path), f"{path.name} has no imports at all — discovery would be vacuous"


def test_enqueue_only_modules_import_no_stage_code() -> None:
    """structural-only: an AST import scan over the three enqueue-only
    modules (sync_due.py, sync_scheduler.py, and — TASK-0011 group (d) —
    blob_reconcile.py), same class as the other invariants in this file.
    A bug anywhere in the pipeline's actual execution can never affect
    whether a due source or a reconcile gets enqueued precisely because
    these modules never import the code that would run it. blob_reconcile.py
    additionally must never import blob_reconciler.py (the module that
    actually runs the reconciler stages)."""
    violations: list[str] = []
    for path in _ENQUEUE_ONLY_MODULE_PATHS:
        for name in _imported_module_names(path):
            if name.startswith(_FORBIDDEN_MODULE_PREFIXES_INCLUDING_RECONCILER):
                violations.append(f"{path.name} imports {name!r}")
    assert not violations, (
        f"sync_due/sync_scheduler/blob_reconcile must never import stage code: {violations}"
    )


def test_an_import_of_stage_code_is_detected_red(tmp_path: Path) -> None:
    """RED-case fixture — a synthetic module, never the real sync_due.py."""
    fixture = tmp_path / "sync_due_fixture.py"
    fixture.write_text(
        "from enterprise_support_agent.adapters.knowledge.ingestion_pipeline import run_claimed_job\n"
    )
    names = _imported_module_names(fixture)
    assert any(name.startswith(_FORBIDDEN_MODULE_PREFIXES) for name in names)


# --- (3) compose services default KNOWLEDGE_JOB_EXECUTION to worker ---------

_EXPECTED_DEFAULT = "${KNOWLEDGE_JOB_EXECUTION:-worker}"
# TASK-0011 group (d): `reconciler` joins the gated-services list — it is
# a worker-shaped compose service (its command runs
# knowledge.ingestion_worker, same as `worker`) whose KNOWLEDGE_JOB_QUEUE
# happens to equal KNOWLEDGE_BLOB_RECONCILE_QUEUE (contracts §12.8's
# in-task revision: "the two legitimately coincide in that process").
_GATED_SERVICES = ("app", "worker", "scheduler", "reconciler")


def _compose_service_environments() -> dict[str, dict[str, object]]:
    data = yaml.safe_load(COMPOSE_PATH.read_text(encoding="utf-8"))
    return {name: svc.get("environment") or {} for name, svc in (data.get("services") or {}).items()}


def test_compose_services_are_discovered() -> None:
    """structural-only: non-vacuity guard for
    test_compose_app_worker_scheduler_default_knowledge_job_execution_to_worker
    below — same reasoning as every other discovery non-vacuity test in
    this file."""
    environments = _compose_service_environments()
    for name in _GATED_SERVICES:
        assert name in environments, f"docker-compose.yml has no {name!r} service at HEAD"


def test_compose_app_worker_scheduler_default_knowledge_job_execution_to_worker() -> None:
    """structural-only: a YAML parse of docker-compose.yml, not a text
    search — the value is a mapping entry, not a line pattern. Every
    service that could reach `InlineIngestionRunner` transitively (`app`)
    or that actually executes jobs (`worker`) or enqueues them
    (`scheduler`) must default the same way, so a deployment that forgets
    to set the env var still gets the durable-worker posture rather than
    silently falling back to in-request execution."""
    environments = _compose_service_environments()
    violations = {
        name: environments[name].get("KNOWLEDGE_JOB_EXECUTION")
        for name in _GATED_SERVICES
        if environments[name].get("KNOWLEDGE_JOB_EXECUTION") != _EXPECTED_DEFAULT
    }
    assert not violations, (
        f"docker-compose.yml service(s) missing the worker-default KNOWLEDGE_JOB_EXECUTION: "
        f"{violations}"
    )


def test_a_service_missing_the_default_is_detected_red() -> None:
    """RED-case fixture — a synthetic compose document, never the real
    docker-compose.yml."""
    fixture_yaml = "services:\n  app:\n    environment:\n      FOO: bar\n"
    data = yaml.safe_load(fixture_yaml)
    env = data["services"]["app"].get("environment") or {}
    assert env.get("KNOWLEDGE_JOB_EXECUTION") != _EXPECTED_DEFAULT
