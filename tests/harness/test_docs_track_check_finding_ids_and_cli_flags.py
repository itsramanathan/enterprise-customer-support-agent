"""Harness batch [S10] (fix16 U8 docs) — the prose that names check.py's
finding ids and the harness CLIs' flags is compared to the code, not trusted.

Fix 01's `doc.pointer` closed this class for PATHS (a doc CLAUDE.md names must
exist on disk). Nothing did the same for the two other mechanical vocabularies
the docs quote: the `check_id` of every `Finding(...)` check.py emits, and the
`--flags` of every `tools/harness/*.py` CLI. Wave 1 of the 2026-09-04 batch
landed nineteen new ids and three new flags; not one appeared in
`docs/harness-fix-plan.md`, `IMPLEMENTATION_LOOP.md`, or the two docs that
enumerate `proof.*` (integration report R-J). A reader following the loop
document would have run flags that do not exist and never learned the ones
that do.

Two oracles, both derived from the code at test time:
  * the id set — every `Finding(...)` call in check.py (positional or keyword
    `check_id`, a `Name` resolved through its enclosing function's
    assignments; `Attribute` arguments are re-wraps of an existing finding,
    not emitters) with its blocking flag;
  * the flag set — argparse's own `--help` output for every harness CLI
    (`main(["--help"])`, analysis's three subcommands, retrieve's two
    parser builders).

`docs/harness-fix-plan.md` §8 is the one table that lists every id with its
severity and emitter; every other doc that quotes an id must quote one that
exists. The structural test (T1) is paired with behavioural siblings that run
`check.run_all`/`check.main` against tmp_path fixtures and hold the emitted
ids and flags to the same documents (fix 12 pairing rule).
"""

from __future__ import annotations

import ast
import contextlib
import io
import re
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from tests.harness.test_check import _ALL_CATEGORIES_ABSENT_DECLARATION, _active_invariant, _gate, _make_harness, _write_yaml
from tests.harness.test_check_delegate_proof_kinds import _clean_fixture, _infra_inv, _install, _run_main
from tools.harness import analysis, check, gate, retrieve, review, risk

REPO_ROOT = Path(__file__).resolve().parents[2]
CHECK_PY = REPO_ROOT / "tools" / "harness" / "check.py"
FIX_PLAN = REPO_ROOT / "docs" / "harness-fix-plan.md"
LOOP_DOC = REPO_ROOT / "IMPLEMENTATION_LOOP.md"

# Docs that enumerate the `proof.*` outcomes of check_proof_liveness by name.
# Each must name the delegation outcome too (S1 review NB5): a reader who
# learns the proof vocabulary from one of these must learn ALL of it.
PROOF_VOCAB_DOCS = (
    REPO_ROOT / "docs" / "controlplane" / "architecture-map.md",
    REPO_ROOT / "docs" / "learning" / "how-this-project-was-built.md",
)

# Flags the loop document MUST teach: the writers fix 16 and S1 added. A doc
# that names only real flags but omits these describes the loop as it was
# before the batch.
REQUIRED_LOOP_FLAGS = frozenset({"--attest-analysis", "--delegate-proof-kinds", "--reviewer", "--tier"})

_ID_RE = re.compile(r"^[a-z_]+\.[a-z_]+$")
_TABLE_ROW_RE = re.compile(r"^\|\s*`([a-z_]+\.[a-z_]+)`\s*\|\s*(FAIL|WARN)\s*\|\s*(.*?)\s*\|\s*$")
_FLAG_RE = re.compile(r"(?<![\w-])(--[a-z][a-z0-9-]*)")
_GIT_SPAN_RE = re.compile(r"`git [^`]*`|^\s*git .*$", re.MULTILINE)
_HARNESS_CLI_RE = re.compile(r"tools[./]harness|\b(check|review|analysis|gate|risk|retrieve)\.py\b")


# --- oracle 1: the ids check.py emits ---------------------------------------------


def _constant_str(node: ast.AST) -> set[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return {node.value}
    if isinstance(node, ast.IfExp):
        return _constant_str(node.body) | _constant_str(node.orelse)
    return set()


def _resolve_name(name: str, scope: ast.FunctionDef) -> set[str]:
    values: set[str] = set()
    for node in ast.walk(scope):
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            values |= _constant_str(node.value)
    return values


def _constant_bool(node: ast.AST) -> bool | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, bool):
        return node.value
    return None


@dataclass
class _Emitted:
    blocking: set[bool] = field(default_factory=set)
    emitters: set[str] = field(default_factory=set)


def emitted_finding_ids(source: str) -> dict[str, _Emitted]:
    """`{check_id: (blocking values seen, emitting functions)}` for every
    `Finding(...)` construction in `source`. Public so the GREEN table can be
    regenerated from it rather than retyped."""
    tree = ast.parse(source)
    result: dict[str, _Emitted] = {}
    for func in ast.walk(tree):
        if not isinstance(func, ast.FunctionDef):
            continue
        for call in ast.walk(func):
            if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == "Finding"):
                continue
            id_node = call.args[1] if len(call.args) > 1 else None
            blocking_node = call.args[0] if call.args else None
            for kw in call.keywords:
                if kw.arg == "check_id":
                    id_node = kw.value
                elif kw.arg == "blocking":
                    blocking_node = kw.value
            if id_node is None or isinstance(id_node, ast.Attribute):
                continue  # re-wrapping an existing Finding (apply_sanctioned_exceptions)
            ids = _constant_str(id_node) if not isinstance(id_node, ast.Name) else _resolve_name(id_node.id, func)
            assert ids, f"could not resolve the check_id of the Finding at check.py:{call.lineno}"
            blocking = _constant_bool(blocking_node) if blocking_node is not None else None
            for check_id in ids:
                assert _ID_RE.match(check_id), f"unexpected id shape {check_id!r} at check.py:{call.lineno}"
                entry = result.setdefault(check_id, _Emitted())
                if blocking is not None:
                    entry.blocking.add(blocking)
                entry.emitters.add(func.name)
    return result


def fix_plan_table() -> dict[str, tuple[str, str]]:
    """`{check_id: (FAIL|WARN, emitters-cell)}` from docs/harness-fix-plan.md's
    finding-id table. Returns {} (never raises) when the table is absent, so
    the comparison below fails on the assertion, not on parsing."""
    rows: dict[str, tuple[str, str]] = {}
    for line in FIX_PLAN.read_text(encoding="utf-8").splitlines():
        m = _TABLE_ROW_RE.match(line)
        if m:
            rows[m.group(1)] = (m.group(2), m.group(3))
    return rows


# --- oracle 2: the flags the harness CLIs accept ---------------------------------


def _help_text(run: object, argv: list[str]) -> str:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        try:
            run(argv)  # type: ignore[operator]
        except SystemExit:
            pass
    return buf.getvalue()


def harness_cli_flags() -> set[str]:
    """Every `--flag` argparse prints for the harness CLIs — derived by running
    them, so a renamed or removed option changes this set the same commit."""
    texts = [
        _help_text(check.main, ["--help"]),
        _help_text(review.main, ["--help"]),
        _help_text(gate.main, ["--help"]),
        _help_text(risk.main, ["--help"]),
        _help_text(risk.main, ["lint", "--help"]),
        _help_text(risk.main, ["verify", "--help"]),
        _help_text(analysis.main, ["--help"]),
        _help_text(analysis.main, ["new", "--help"]),
        _help_text(analysis.main, ["lint", "--help"]),
        _help_text(analysis.main, ["sync", "--help"]),
        retrieve.build_retrieve_parser().format_help(),
        retrieve.build_reconcile_parser().format_help(),
    ]
    flags: set[str] = set()
    for text in texts:
        flags.update(_FLAG_RE.findall(text))
    assert len(flags) > 10, f"help-text enumeration looks broken: {sorted(flags)}"
    return flags


def loop_doc_flags() -> set[str]:
    """`--flag` tokens in IMPLEMENTATION_LOOP.md blocks (a list item, a
    paragraph, a code line) that talk about a harness CLI (a
    `tools.harness.<x>` module or `<x>.py`). Blocks about other tools
    (`tsc --noEmit`, `npm run ...`) are not this test's business. Blocks, not
    lines: the document hard-wraps at ~72 columns, so a command's flags
    routinely land on the line after the tool's name."""
    # `git diff --name-only` and friends are quoted alongside the harness
    # tools they feed; git's flags are not the harness CLIs' to validate.
    text = _GIT_SPAN_RE.sub("", LOOP_DOC.read_text(encoding="utf-8"))
    blocks = re.split(r"\n\s*\n|\n(?=\s*(?:\d+\.|[-*])\s)|\n(?=\S)", text)
    flags: set[str] = set()
    for block in blocks:
        if _HARNESS_CLI_RE.search(block):
            flags.update(_FLAG_RE.findall(block))
    return flags


# --- T1 (structural): the fix-plan table IS check.py's id vocabulary -----------------


def test_fix_plan_finding_table_matches_every_id_check_py_emits() -> None:
    """Both directions, plus severity and emitter: an id check.py emits but
    the table lacks is undocumented; an id the table lists but check.py does
    not emit is fiction; FAIL/WARN must agree with the `blocking` argument
    (an id emitted with both values is listed as FAIL — the reader must
    assume the worse case); every emitting function must be named in the
    row's emitter cell."""
    emitted = emitted_finding_ids(CHECK_PY.read_text(encoding="utf-8"))
    table = fix_plan_table()

    assert set(table) == set(emitted), (
        f"undocumented: {sorted(set(emitted) - set(table))}; fictional: {sorted(set(table) - set(emitted))}"
    )
    disagreements: list[str] = []
    for check_id, info in sorted(emitted.items()):
        expected = "FAIL" if True in info.blocking else "WARN"
        severity, emitters_cell = table[check_id]
        if severity != expected:
            disagreements.append(f"{check_id}: table says {severity}, check.py says {expected}")
        missing = [fn for fn in sorted(info.emitters) if fn not in emitters_cell]
        if missing:
            disagreements.append(f"{check_id}: emitter(s) {missing} not named in the table row")
    assert not disagreements, "\n".join(disagreements)


# --- T2 (behavioural sibling): what run_all actually emits is in that table ---------


def _broken_fixture(tmp_path: Path) -> Path:
    """A ledger that trips several unrelated rules at once — schema, proof
    liveness, evals, kickoff — so the emitted id set is broad, not one id."""
    harness_dir = _make_harness(
        tmp_path,
        tasks=[
            {"id": "TASK-0001", "phase": 0, "status": "done", "tier": "exempt", "gates": {"developer_loop": _gate()}},
            {
                "id": "TASK-0002",
                "phase": 0,
                "status": "verified",
                "tier": "exempt",
                "gates": {"developer_loop": _gate("pass")},
                "commits": [],
            },
        ],
    )
    inv = _active_invariant("INV-TEST-0201", "does/not/exist.py", "python3 -m pytest -q does/not/exist.py")
    _write_yaml(harness_dir / "learned" / "invariants" / f"{inv['id']}.yaml", inv)
    _write_yaml(harness_dir / "learned" / "repo-model" / "index.yaml", _ALL_CATEGORIES_ABSENT_DECLARATION)
    return harness_dir


def test_run_all_emits_only_ids_the_fix_plan_finding_table_names(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch, infra_consultable=True)
    harness_dir = _broken_fixture(tmp_path)

    findings = check.run_all(harness_dir, write=False, repo_root=tmp_path, doc_pointers=())
    emitted = {f.check_id for f in findings}
    table = fix_plan_table()

    assert len(emitted) >= 4, f"fixture tripped too few rules to be a meaningful probe: {sorted(emitted)}"
    assert emitted <= set(table), f"emitted but not in the fix-plan table: {sorted(emitted - set(table))}"
    # An id emitted with both severities is tabled FAIL (see T1); a WARN row
    # must therefore never be seen blocking at runtime.
    tabled_warn_but_blocking = sorted(
        {f.check_id for f in findings if f.blocking and table[f.check_id][0] == "WARN"}
    )
    assert not tabled_warn_but_blocking, tabled_warn_but_blocking


# --- T3 (behavioural): IMPLEMENTATION_LOOP.md names real flags, and the new ones ----


def test_implementation_loop_names_only_flags_the_harness_clis_accept() -> None:
    real = harness_cli_flags()
    documented = loop_doc_flags()

    assert documented, "IMPLEMENTATION_LOOP.md names no harness CLI flag at all"
    assert documented <= real, f"IMPLEMENTATION_LOOP.md names flags no harness CLI accepts: {sorted(documented - real)}"
    assert REQUIRED_LOOP_FLAGS <= real, f"oracle drift — required flags no longer real: {sorted(REQUIRED_LOOP_FLAGS - real)}"
    assert REQUIRED_LOOP_FLAGS <= documented, (
        f"IMPLEMENTATION_LOOP.md does not teach: {sorted(REQUIRED_LOOP_FLAGS - documented)}"
    )


# --- T4 (behavioural): the docs that list proof.* outcomes list proof.delegated -----


def test_docs_listing_proof_outcomes_also_list_the_proof_delegated_the_cli_emits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    harness_dir = _clean_fixture(tmp_path, [_infra_inv()])
    _install(monkeypatch, infra_consultable=False)

    rc, out, err = _run_main(tmp_path, harness_dir, "--delegate-proof-kinds", "infra", capsys=capsys)
    assert rc == 0, (out, err)
    emitted_ids = set(re.findall(r"\[(?:FAIL|WARN)\] ([a-z_]+\.[a-z_]+) ", out))
    assert emitted_ids == {"proof.delegated"}, out

    missing: list[str] = []
    for doc in PROOF_VOCAB_DOCS:
        text = doc.read_text(encoding="utf-8")
        assert "proof.skipped_blocking" in text, f"{doc.relative_to(REPO_ROOT)} no longer lists proof outcomes — update PROOF_VOCAB_DOCS"
        missing.extend(f"{doc.relative_to(REPO_ROOT)} lacks {i}" for i in sorted(emitted_ids) if i not in text)
    assert not missing, "\n".join(missing)
