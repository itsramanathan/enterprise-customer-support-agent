"""Ledger self-check: validate the harness's own records against reality.

    python3 -m tools.harness.check [--harness-dir PATH] [--write]
                                   [--delegate-proof-kinds infra,browser]

This is M1 from docs/harness-fix-plan.md — the mechanism that closes RC1,
"the ledger believes what it is told." Every check below re-derives a fact
from something check.py can independently observe (git, the filesystem, a
real test run) and refuses when a hand-written record disagrees with it.

Read-only by DEFAULT: it reports every finding and exits nonzero if any
finding is `blocking`, but never mutates a `.harness/` record. Pass --write
to also persist the mechanical outcomes this mechanism owns: a
`last_verified_sha` stamp on an invariant that re-verified clean, and
`proof_status: broken` on one whose proof no longer holds. Default is
read-only on purpose — a plain verification run (CI, or one agent
double-checking another's ledger) must never collide with a concurrent
agent that owns and is actively editing the same `.harness/` record.

What this refuses (see docs/harness-fix-plan.md M1 for the defect each
check closes):
  1. schema conformance     - `status` / `gates.*.status` outside
                               SCHEMA.yaml's `vocabularies` (TASK-0002's
                               `done` is the worked counter-example).
  2. status-gate entailment - `verified` hand-set over a gate that is not
                               a provenance-complete `pass` at current HEAD.
  3. proof liveness         - an ACTIVE invariant whose proof.path is gone,
                               whose proof.command collects zero tests, or
                               whose proof.command fails when actually run
                               at HEAD. `proof_kind: infra` additionally
                               requires the compose Postgres service; if
                               it's unreachable this reports
                               SKIPPED-BLOCKING rather than silently
                               passing. `--delegate-proof-kinds infra,browser`
                               (CI's harness-check job, which has neither a
                               compose Postgres nor Playwright) skips
                               executing those kinds and emits a non-blocking
                               `proof.delegated` naming the CI job that
                               proves each (DELEGATABLE_PROOF_KINDS); only
                               those two kinds are legal, and the flag is
                               refused together with --write.
  4. quantification mismatch - `quantification: per-instance` recorded next
                               to a universally-phrased `statement` — the
                               proof is weaker than the claim, and that gap
                               is exactly how INV-SEC-0001 went silently
                               disarmed.
  5. evals/README.yaml drift - the generated view of invariant -> proof
                               location/status disagrees with the
                               hand-maintained file.
  6. stale memory            - an invariant's `last_verified_sha` predates
                               a later change to its own proof file. Not
                               deleted, only flagged `stale` for retrieval
                               to withhold later.
  7. doc pointers            - a file a harness record or CLAUDE.md names
                               as currently authoritative does not exist.
  8. kickoff/ledger contradiction - kickoff.yaml marks a phase `next` (not
                               started) while a task in that phase already
                               has a passing gate.
  9. analysis completeness   - (fix 16 U2) a task owing a
                               `TASK-NNNN.analysis.yaml` (tier light/full,
                               no `predates` disposition) has none, or has
                               one that `analysis.py lint` finds incomplete,
                               or one with a skeleton PLACEHOLDER left in
                               any field.
"""

from __future__ import annotations

import argparse
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from tools.harness._gate_provenance import (
    ATTESTATION_PATHS_REL,
    LEDGER_TASK_RECORD_RE,
    REQUIRED_GATES,
    gate_is_valid_pass,
    load_attestation_allowlist,
)
from tools.harness._cli_ids import normalize_identity, same_identity
from tools.harness._cosmetic import classify_diff
from tools.harness._hermetic_exec import (
    HERMETIC_PYTHON_TOOLS,
    bind_to_interpreter,
    interpreter_provenance,
)
from tools.harness._placeholder import PLACEHOLDER_MARK, placeholder_paths
from tools.harness._proof_runner import Outcome, _proof_file, _proof_nodeid, run_proof
from tools.harness._store import (
    DEFAULT_HARNESS_DIR,
    REPO_ROOT,
    load_invariants,
    load_tasks,
    load_yaml,
    write_yaml_atomic,
)
from tools.harness._yaml import DuplicateKeyError, dump_roundtrip, load_roundtrip, load_strict, load_strict_file
from tools.harness.analysis import NO_FILE_TIERS, AnalysisShape, in_scope_paths, lint_analysis

# A statement using one of these words reads as a system-wide property, not
# a scoped one — see docs check_quantification_mismatch's docstring.
UNIVERSAL_MARKERS = re.compile(r"\b(must|always|every|any|all)\b", re.IGNORECASE)

# Explicit, small registry rather than a full CLAUDE.md prose scan: this
# repo's CLAUDE.md predates the Phase 2 pivot (FastAPI + Next.js) and still
# names roughly a dozen other paths from the earlier TypeScript
# architecture-blueprint era (src/contracts/*.ts, src/types/domain.ts,
# LeftOver.md, NEXT_SESSION_HANDOFF.md, ...) that CLAUDE.md's own "Known
# documentation drift" section already documents as stale — scanning every
# backtick-quoted path there would flood this check with already-
# acknowledged drift that isn't this unit's job to repair (see
# tmp/typescript-era/ for where those went). This registry holds only
# pointers a harness record or CLAUDE.md names as CURRENTLY operative.
# Add an entry here at the point a new authoritative pointer is authored.
AUTHORITATIVE_DOC_POINTERS: tuple[tuple[str, str], ...] = (
    ("CLAUDE.md", "IMPLEMENTATION_LOOP.md"),
)


@dataclass
class Finding:
    blocking: bool  # True -> counts toward exit 1. False -> printed, informational only.
    check_id: str
    record: str
    message: str

    def __str__(self) -> str:
        tag = "FAIL" if self.blocking else "WARN"
        return f"[{tag}] {self.check_id} {self.record}: {self.message}"


# --- shell / git helpers ----------------------------------------------------


SANCTIONED_EXCEPTIONS_PATH = Path(".harness/sanctioned-exceptions.yaml")

# Fix 09: sanctioned-exceptions.yaml became a version-2 disposition ledger —
# `exceptions` (bound to a raised finding, unchanged semantics, now also
# requiring `disposition`) and `limitations` (known limits not bound to any
# finding). A `version: 1` file, or one with no version at all, is refused
# outright (`sanctioned.version`, blocking) so the migration is explicit.
SANCTIONED_EXCEPTIONS_VERSION = 2

_DISPOSITION_KINDS = ("blocking_now", "before_phase", "deferred_until", "accepted", "fixed_by")


def _parse_date(value: Any) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _validate_disposition(disposition: Any) -> str | None:
    """`None` if `disposition` is well-formed for one of the five kinds
    (docs/harness-fixes/09-limits-ledger.md's vocabulary table), else a
    human-readable reason it is not. Shared by exceptions-entry validation
    and limitations validation — one shape, two lists it can appear in."""
    if not isinstance(disposition, dict):
        return "disposition is missing or not a mapping"
    kind = disposition.get("kind")
    if kind not in _DISPOSITION_KINDS:
        return f"disposition.kind {kind!r} is not one of {_DISPOSITION_KINDS}"
    if kind == "before_phase":
        if not isinstance(disposition.get("phase"), int) or isinstance(disposition.get("phase"), bool):
            return "before_phase disposition needs an integer phase"
    elif kind == "deferred_until":
        if _parse_date(disposition.get("date")) is None:
            return "deferred_until disposition needs a YYYY-MM-DD date"
    elif kind == "accepted":
        if not disposition.get("reason"):
            return "accepted disposition needs a reason"
        if _parse_date(disposition.get("review_by")) is None:
            return "accepted disposition needs a YYYY-MM-DD review_by date"
    elif kind == "fixed_by":
        if not disposition.get("fix"):
            return "fixed_by disposition needs a fix (doc path)"
    return None


def _describe_disposition(disposition: dict[str, Any]) -> str:
    kind = disposition.get("kind")
    if kind == "before_phase":
        return f"before_phase: phase {disposition.get('phase')}"
    if kind == "deferred_until":
        return f"deferred_until: {disposition.get('date')}"
    if kind == "accepted":
        return f"accepted: review_by {disposition.get('review_by')}"
    if kind == "fixed_by":
        return f"fixed_by: {disposition.get('fix')}"
    return str(kind)


def _current_commit_date(repo_root: Path) -> date | None:
    """`git log -1 --format=%cs HEAD` — the HEAD commit's own committer
    date, not wall-clock "today". A `deferred_until`/`accepted.review_by`
    bound compares against history, so re-running check.py against the
    same commit always gives the same answer, and a bound cannot pass
    merely because a clock somewhere ticked forward with nothing else
    changing."""
    rc, out = _run_shell("git log -1 --format=%cs HEAD", repo_root)
    if rc != 0:
        return None
    return _parse_date(out.strip())


def _current_phase(kickoff: dict[str, Any]) -> int | None:
    """The highest phase id whose status is not `not-started` — the
    frontier phase this repo is actually working in. `None` if kickoff.yaml
    declares no started phase at all (an empty/fixture ledger), which
    `before_phase` treats as "cannot tell, do not block"."""
    phases = kickoff.get("phases") or []
    started: list[int] = [
        p["id"]
        for p in phases
        if isinstance(p, dict) and p.get("status") != "not-started" and isinstance(p.get("id"), int)
    ]
    return max(started) if started else None


def _load_disposition_ledger(repo_root: Path) -> tuple[dict[str, Any], list[Finding]]:
    """Loads + version-validates `.harness/sanctioned-exceptions.yaml` (fix
    09 v2). Returns `({}, [])` on any absence/parse failure — `check_strict_
    yaml` already reports a parse failure elsewhere (fix 03 §6's fail-closed
    choice, unchanged). Returns `({}, [sanctioned.version finding])` when
    `version` is not exactly 2: NOTHING in the file is honored (neither
    `exceptions` nor `limitations`) when the version is wrong, fail-closed,
    rather than guessing at the shape of an unversioned or v1 file."""
    path = repo_root / SANCTIONED_EXCEPTIONS_PATH
    if not path.exists():
        return {}, []
    try:
        raw = load_strict_file(path) or {}
    except Exception:
        return {}, []
    if not isinstance(raw, dict):
        return {}, []
    version = raw.get("version")
    if version != SANCTIONED_EXCEPTIONS_VERSION:
        return {}, [
            Finding(
                True,
                "sanctioned.version",
                str(SANCTIONED_EXCEPTIONS_PATH),
                f"version: {version!r} — must be {SANCTIONED_EXCEPTIONS_VERSION}. Fix 09 migrated "
                "this file to a disposition ledger (exceptions now require `disposition`; "
                "`limitations` is new); a version: 1 file, or one with no version at all, is "
                "refused outright so the migration is explicit, not inferred, and nothing in it "
                "is honored until it is.",
            )
        ]
    return raw, []


def load_sanctioned_exceptions(repo_root: Path) -> dict[tuple[str, str], str]:
    """The allowlist, read from `.harness/sanctioned-exceptions.yaml`.

    In a file rather than in source because check.py now OWNS this property.
    It used to live in `tests/harness/test_check.py` as a Python dict, which
    put a ledger-reading global assertion inside the pytest suite that the
    developer_loop gate executes — so a gate's verdict depended on ledger
    state, and one task's finding deadlocked every task's gate.

    Shape: a list of `{check_id, record, owner, disposition}`. `owner` is
    required and must be a real sentence: an exception with no owner is how
    an allowlist becomes a place findings go to be forgotten. Fix 09: also
    requires a well-formed `disposition` (see `_validate_disposition`) — an
    entry missing one, or a version != 2 file, is simply not honored here
    (fail-closed); `check_sanctioned_exceptions_shape` is what makes THAT
    visible as its own blocking finding, since this function's job is only
    "what is currently sanctioned," not "what is wrong with the file."
    """
    raw, _version_findings = _load_disposition_ledger(repo_root)
    entries = raw.get("exceptions") or []
    sanctioned: dict[tuple[str, str], str] = {}
    for entry in entries:
        entry = entry or {}
        check_id = entry.get("check_id")
        record = entry.get("record")
        owner = entry.get("owner")
        if check_id and record and owner and _validate_disposition(entry.get("disposition")) is None:
            sanctioned[(str(check_id), str(record))] = str(owner)
    return sanctioned


def check_sanctioned_exceptions_shape(repo_root: Path = REPO_ROOT) -> list[Finding]:
    """Fix 09: the version check (delegated to `_load_disposition_ledger`)
    plus a blocking `sanctioned.malformed` for any `exceptions` entry whose
    `disposition` is missing or invalid — the counterpart, on the
    `exceptions` side, of `check_limitations`'s `limitation.malformed`."""
    raw, findings = _load_disposition_ledger(repo_root)
    findings = list(findings)
    for i, entry in enumerate(raw.get("exceptions") or []):
        entry = entry or {}
        error = _validate_disposition(entry.get("disposition"))
        if error:
            findings.append(
                Finding(
                    True,
                    "sanctioned.malformed",
                    f"exceptions[{i}] {entry.get('check_id')}/{entry.get('record')}",
                    error,
                )
            )
    return findings


def check_limitations(kickoff: dict[str, Any], repo_root: Path = REPO_ROOT) -> list[Finding]:
    """Fix 09: `limitations:` — known limits not bound to any raised
    finding. Every well-formed entry prints a `limitation.open` WARN every
    run, unconditionally (docs/harness-fixes/09-limits-ledger.md: "they
    cannot disappear because unrelated gates pass"); a disposition whose
    bound has passed additionally raises a blocking finding, so a known
    limit cannot silently outlive its own deadline. A `version` other than
    2 (via `_load_disposition_ledger`) means NOTHING here is evaluated —
    only the version finding is returned."""
    raw, findings = _load_disposition_ledger(repo_root)
    findings = list(findings)
    if raw.get("version") != SANCTIONED_EXCEPTIONS_VERSION:
        return findings

    current_phase = _current_phase(kickoff)
    commit_date = _current_commit_date(repo_root)

    for i, item in enumerate(raw.get("limitations") or []):
        item = item or {}
        lim_id = item.get("id") or f"limitations[{i}]"
        title = item.get("title")
        owner = item.get("owner")
        recorded_at = item.get("recorded_at")
        disposition = item.get("disposition")

        error: str | None
        if not title:
            error = "missing title"
        elif not owner:
            error = "missing owner"
        elif _parse_date(recorded_at) is None:
            error = "missing/invalid recorded_at (YYYY-MM-DD)"
        else:
            error = _validate_disposition(disposition)
        if error:
            findings.append(Finding(True, "limitation.malformed", str(lim_id), error))
            continue

        assert isinstance(disposition, dict)  # _validate_disposition already confirmed this
        kind = disposition["kind"]
        findings.append(
            Finding(False, "limitation.open", str(lim_id), f"{title} ({_describe_disposition(disposition)})")
        )

        if kind == "blocking_now":
            findings.append(
                Finding(True, "limitation.blocking", str(lim_id), f"{title} — owner: {owner}")
            )

        elif kind == "before_phase":
            phase = disposition["phase"]
            if current_phase is not None and current_phase >= phase:
                findings.append(
                    Finding(
                        True,
                        "limitation.overdue",
                        str(lim_id),
                        f"{title} — before_phase {phase} reached (current phase {current_phase}); "
                        f"owner: {owner}",
                    )
                )

        elif kind == "deferred_until":
            bound = _parse_date(disposition["date"])
            if commit_date is not None and bound is not None and commit_date >= bound:
                findings.append(
                    Finding(
                        True,
                        "limitation.overdue",
                        str(lim_id),
                        f"{title} — deferred_until {bound.isoformat()} has passed (HEAD commit "
                        f"date {commit_date.isoformat()}); owner: {owner}",
                    )
                )

        elif kind == "accepted":
            bound = _parse_date(disposition["review_by"])
            if commit_date is not None and bound is not None and commit_date >= bound:
                findings.append(
                    Finding(
                        True,
                        "limitation.overdue",
                        str(lim_id),
                        f"{title} — review_by {bound.isoformat()} has passed (HEAD commit date "
                        f"{commit_date.isoformat()}); owner: {owner}, reason: {disposition.get('reason')}",
                    )
                )

        elif kind == "fixed_by":
            regression_check = item.get("regression_check")
            if regression_check:
                proof_run = run_proof(str(regression_check), repo_root, require_narrow=True)
                if proof_run.outcome == Outcome.PASS:
                    findings.append(
                        Finding(
                            True,
                            "limitation.stale_fixed",
                            str(lim_id),
                            f"{title} — regression_check {regression_check!r} passes "
                            f"({disposition.get('fix')}); the fix has landed, remove this entry. "
                            f"owner: {owner}",
                        )
                    )

    return findings


def check_record_id_mismatch(harness_dir: Path) -> list[Finding]:
    """Fix 09, bundled small check: a ledger record's `id:` must equal its
    filename stem — tasks, invariants, experiences. Confirmed missing
    during fix 06b, which made the FILENAME (not the `id:` field) the
    source of truth for task lookup (`retrieve.py reconcile`, `gate.py`,
    `review.py` all resolve `tasks_dir / f"{task_id}.yaml"`, never `id:`
    read back and compared) — an `id:` that silently disagrees with its own
    filename is invisible drift: every tool that loads the record by path
    treats it as the filename says, while its own `id:` field says
    something else.

    Same glob patterns `load_ledger` uses (`TASK-[0-9][0-9][0-9][0-9].yaml`
    deliberately excludes SCHEMA.yaml/RISK-SCHEMA.yaml/`*.risk.yaml`), so
    this check and the ledger loader agree on what counts as a record.
    Files that fail to load are skipped — `check_strict_yaml` already
    reports that failure; this check has nothing more useful to say about
    a record it cannot even parse.
    """
    findings: list[Finding] = []
    globs = (
        (harness_dir / "tasks", "TASK-[0-9][0-9][0-9][0-9].yaml"),
        (harness_dir / "learned" / "invariants", "INV-*.yaml"),
        (harness_dir / "learned" / "experiences", "EXP-*.yaml"),
    )
    for directory, pattern in globs:
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob(pattern)):
            try:
                data = load_strict_file(path)
            except Exception:
                continue
            if not isinstance(data, dict):
                continue
            record_id = data.get("id")
            if record_id is not None and str(record_id) != path.stem:
                findings.append(
                    Finding(
                        True,
                        "record.id_mismatch",
                        path.stem,
                        f"id: {record_id!r} does not match filename stem {path.stem!r} — the "
                        "filename is the source of truth every tool loads this record by (fix "
                        "06b); a disagreeing id: field is invisible drift.",
                    )
                )
    return findings


# --- [S7] frozen proof-id cross-check ---------------------------------------

CONTRACTS_DOC_REL = Path("docs/specs/phase2-contracts.md")

# A proof id as the ledger and the contracts write them: a path under
# tests/, e2e/ or frontend/, optionally followed by `::<nodeid or title>`.
# Anything else on a fenced line (prose, a shell command, a docs path) is
# not an id and is ignored.
_PROOF_ID_RE = re.compile(r"^(?:tests|e2e|frontend)/\S+")
# Only FILE-level lines carry a strippable trailing annotation (§16.8:
# `frontend/.../x.test.ts   (extended, not rewritten)`). A Playwright or
# vitest title may legitimately end in a parenthetical (`... (end to end)`
# in TASK-0013's risk) and is kept whole; a `.py` node id is cut at its
# first whitespace instead (see _parse_proof_id).
_FILE_LEVEL_ANNOTATION_RE = re.compile(r"\s+\([^()]*\)\s*$")
_FENCED_BLOCK_RE = re.compile(r"^```[^\n]*\n(.*?)^```", re.S | re.M)
_PROOFS_HEADING_RE = re.compile(r"^### \d+\.\d+ Proofs this amendment binds", re.M)


def _parse_proof_id(value: Any) -> str | None:
    """`value` as a proof id, or None if it is not one."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    match = _PROOF_ID_RE.match(text)
    if match is None:
        return None
    if "::" not in text:
        return _FILE_LEVEL_ANNOTATION_RE.sub("", text)
    # A pytest node id never contains whitespace, so on a `.py` path the id
    # is the first token and anything after it is evidence prose (a sidecar
    # line `tests/x.py::test_a -> 3 passed` means test_a). Playwright and
    # vitest titles DO carry spaces and are kept whole; so is a parametrised
    # pytest id (`[...]`), whose bracketed part may legitimately hold spaces.
    head = match.group(0)
    if head.split("::", 1)[0].endswith(".py") and "[" not in head:
        return head
    return text


def _frozen_proof_ids(contracts_text: str, task_id: str) -> set[str] | None:
    """The ids the contracts doc froze for `task_id`, or None when there is
    nothing parseable to compare against.

    Located structurally, not by a citation: every amendment is headed `## N.
    Amendment (YYYY-MM-DD, TASK-NNNN): ...`, so the amendment is the heading
    whose parenthetical is exactly one prefix (the date) followed by `, TASK-
    NNNN` — nothing else in it. That shape is what stops an earlier heading
    of another task that merely mentions this one (`(2026-08-29, TASK-0013,
    after TASK-0016)`) from being taken as its amendment; a heading naming
    two tasks matches neither, which is the prose-only silence and not a
    misattribution. The body ends at the next `## `, and the
    frozen list is that body's `### N.M Proofs this amendment binds`
    subsection, ending at the next heading of depth 2 or more. Only
    fenced-block lines inside that subsection count — §16.9's addendum and
    other tasks' sections may carry fences of their own.

    Known silences, by design (A1: the rule may not fire on §11.5–§15.12,
    which are prose): an `#### ` h4 inside the Proofs subsection ends it
    early, and an unterminated fence contributes no lines. Both look exactly
    like a prose-only section and yield None."""
    heading = re.search(
        r"^## \d+\. Amendment \([^,()]*, " + re.escape(task_id) + r"\):.*$", contracts_text, re.M
    )
    if heading is None:
        return None
    body_end = re.search(r"^## ", contracts_text[heading.end() :], re.M)
    body = contracts_text[heading.end() : heading.end() + body_end.start() if body_end else len(contracts_text)]
    sub = _PROOFS_HEADING_RE.search(body)
    if sub is None:
        return None
    sub_end = re.search(r"^##+ ", body[sub.end() :], re.M)
    section = body[sub.end() : sub.end() + sub_end.start() if sub_end else len(body)]
    ids: set[str] = set()
    for block in _FENCED_BLOCK_RE.findall(section):
        for line in block.splitlines():
            parsed = _parse_proof_id(line)
            if parsed is not None:
                ids.add(parsed)
    return ids or None


def _risk_proof_ids(risk: Any) -> set[str]:
    ids: set[str] = set()
    if not isinstance(risk, dict):
        return ids
    for surface in risk.get("surfaces") or []:
        if not isinstance(surface, dict):
            continue
        for row in surface.get("evidence") or []:
            if not isinstance(row, dict):
                continue
            proof = row.get("proof")
            for value in proof if isinstance(proof, list) else [proof]:
                parsed = _parse_proof_id(value)
                if parsed is not None:
                    ids.add(parsed)
    return ids


def _sidecar_proof_ids(sidecar: Any) -> set[str]:
    ids: set[str] = set()
    if not isinstance(sidecar, dict):
        return ids
    for subtask in sidecar.get("subtasks") or []:
        if not isinstance(subtask, dict):
            continue
        proof = subtask.get("proof")
        for value in proof if isinstance(proof, list) else [proof]:
            parsed = _parse_proof_id(value)
            if parsed is not None:
                ids.add(parsed)
    return ids


def check_proof_ids_mismatch(harness_dir: Path, repo_root: Path = REPO_ROOT) -> list[Finding]:
    """[S7] M1: the frozen proof ids a task restates must agree across the
    restatements that are machine-readable.

    Origin: `.harness/briefs/TASK-0016.endgame-carryforwards.md` item 8.
    TASK-0016's frozen proof ids were restated in four places and subtask
    .1 found a real duplicate BY HAND — one claim written as two risk rows
    under two different Playwright titles, only one of them in contracts
    §16.8. `risk.py verify` compares risk ↔ CODE (the cited test collects
    and passes), so a test that exists under an unfrozen title passes
    verify; nothing compared the restatements to each other. Same class as
    evals/README drift and record.id_mismatch: duplicated authority with no
    reconciliation.

    What is compared, derived from the records as they exist (not from a
    field none of them carry):

    * Scope: tasks with BOTH `TASK-NNNN.risk.yaml` and
      `TASK-NNNN.subtasks.yaml` sidecars (the unit's scope; the sidecar is
      what makes a task multi-writer and so most exposed to drift).
    * The frozen list is the task's amendment in
      `docs/specs/phase2-contracts.md` — found by the `## N. Amendment
      (..., TASK-NNNN)` heading, since risk files cite no section — and its
      `### N.M Proofs this amendment binds` subsection's fenced lines.
      Only §16.8 is written that way today; §11.5–§15.12 are prose, and a
      prose-only section means there is NOTHING to compare against, so the
      rule emits nothing for that task rather than inventing a comparison
      (a sidecar ↔ risk fallback was rejected: on TASK-0013/0014/0015 the
      sidecar carries prose, bare files, or extra tests a subtask wrote —
      none of which is a drifted restatement).
    * Risk leg, `surfaces[].evidence[].proof` (null on deferred rows is
      skipped): the test-level (`::`) ids must EQUAL the frozen test-level
      ids — `risk-only` and `frozen-only` buckets. A frozen FILE-level entry
      (§16.8 freezes vitest proofs as files, "reported by the developer_loop
      gate rather than as pytest node ids") binds any `file::title` cited in
      risk and is itself owed no risk row.
    * Sidecar leg, `subtasks[].proof`: a mixed evidence log (nodeids, bare
      files, prose), never a full restatement — it does not list e2e titles
      (the browser_qa gate record is that evidence) and a subtask may prove
      more than was frozen (TASK-0016.4's api-client.test.ts). So only its
      test-level ids are held to the frozen list, as a SUBSET —
      `sidecar-unfrozen` bucket; bare-file and prose entries are not
      compared.
    * The overview brief (§5) is prose and is not compared.

    One blocking finding per task, record = TASK-NNNN, message listing the
    three buckets sorted. Unreadable sidecars/risk files are skipped here —
    load_ledger already reported them (fix 03 §6).

    The contracts doc is this rule's own failure surface. Nothing else in
    check.py points at it (AUTHORITATIVE_DOC_POINTERS names CLAUDE.md and
    IMPLEMENTATION_LOOP.md only), so with at least one sidecar+risk task in
    scope its absence is blocking `proof_ids.contracts_missing` and a file
    that cannot be decoded is blocking `proof_ids.contracts_unreadable` —
    record = the doc's path — rather than an exception out of run_all or a
    silently disabled rule. With no task in scope the doc is not consulted."""
    findings: list[Finding] = []
    tasks_dir = harness_dir / "tasks"
    if not tasks_dir.is_dir():
        return findings

    scoped: list[tuple[str, Any, Any]] = []
    for sidecar_path in sorted(tasks_dir.glob("TASK-[0-9][0-9][0-9][0-9].subtasks.yaml")):
        task_id = sidecar_path.name[: -len(".subtasks.yaml")]
        risk_path = tasks_dir / f"{task_id}.risk.yaml"
        if not risk_path.is_file():
            continue
        try:
            risk = load_strict_file(risk_path)
            sidecar = load_strict_file(sidecar_path)
        except Exception:
            continue  # reported by load_ledger as record.duplicate_key / record.unparseable
        scoped.append((task_id, risk, sidecar))
    if not scoped:
        return findings

    contracts_path = repo_root / CONTRACTS_DOC_REL
    scoped_ids = ", ".join(t for t, _, _ in scoped)
    if not contracts_path.is_file():
        findings.append(
            Finding(
                True,
                "proof_ids.contracts_missing",
                str(CONTRACTS_DOC_REL),
                f"{scoped_ids} carry risk and subtasks sidecars whose frozen proof ids are reconciled "
                f"against this doc, but it does not exist — the proof_ids.mismatch rule cannot run",
            )
        )
        return findings
    try:
        contracts_text = contracts_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        findings.append(
            Finding(
                True,
                "proof_ids.contracts_unreadable",
                str(CONTRACTS_DOC_REL),
                f"{scoped_ids} carry risk and subtasks sidecars whose frozen proof ids are reconciled "
                f"against this doc, but it cannot be read as UTF-8 text ({exc}) — the "
                f"proof_ids.mismatch rule cannot run",
            )
        )
        return findings

    for task_id, risk, sidecar in scoped:
        frozen = _frozen_proof_ids(contracts_text, task_id)
        if frozen is None:
            continue
        frozen_files = {f for f in frozen if "::" not in f}
        frozen_tests = frozen - frozen_files

        def bound(proof_id: str) -> bool:
            return proof_id in frozen or proof_id.split("::", 1)[0] in frozen_files

        risk_tests = {p for p in _risk_proof_ids(risk) if "::" in p}
        sidecar_tests = {p for p in _sidecar_proof_ids(sidecar) if "::" in p}
        risk_only = sorted(p for p in risk_tests if not bound(p))
        frozen_only = sorted(frozen_tests - risk_tests)
        sidecar_unfrozen = sorted(p for p in sidecar_tests if not bound(p))
        if not (risk_only or frozen_only or sidecar_unfrozen):
            continue
        findings.append(
            Finding(
                True,
                "proof_ids.mismatch",
                task_id,
                f"frozen proof ids disagree across {task_id}.risk.yaml, {task_id}.subtasks.yaml and "
                f"{CONTRACTS_DOC_REL} 'Proofs this amendment binds' — "
                f"risk-only={risk_only} frozen-only={frozen_only} sidecar-unfrozen={sidecar_unfrozen}",
            )
        )
    return findings


def apply_sanctioned_exceptions(
    findings: list[Finding], sanctioned: dict[tuple[str, str], str]
) -> list[Finding]:
    """Downgrade sanctioned findings; report dead entries as blocking.

    What an allowlist is FOR: letting a known, owned, temporarily-acceptable
    finding stop failing the build without making it invisible. So a sanctioned
    finding is not removed — it is downgraded to non-blocking and its owner is
    named in the message, where it stays legible.

    There is no "unsanctioned finding" report, deliberately. check.py already
    exits non-zero on any blocking finding, so a second finding saying "that
    finding was not sanctioned" would be pure duplication. The old pytest copy
    needed that phrasing only because it was asserting from OUTSIDE check.py's
    exit code; inside, the exit code is the assertion.

    The dead-entry half is the one that carries real weight: an entry whose
    finding is no longer raised is stale and FAILS. A warning there is exactly
    how an allowlist starts accumulating — a repaired entry sitting forever,
    looking like due diligence, quietly pre-forgiving that finding's next
    recurrence.

    Takes findings as an argument rather than computing them, which is what
    lets it be tested against synthetic input instead of the real ledger — the
    property that keeps the dependency acyclic.
    """
    seen = {(f.check_id, f.record) for f in findings if f.blocking}
    result: list[Finding] = []

    for finding in findings:
        key = (finding.check_id, finding.record)
        if finding.blocking and key in sanctioned:
            result.append(
                Finding(
                    False,
                    finding.check_id,
                    finding.record,
                    f"{finding.message} [SANCTIONED — owner: {sanctioned[key]}]",
                )
            )
        else:
            result.append(finding)

    for key in sorted(set(sanctioned) - seen):
        result.append(
            Finding(
                True,
                "sanctioned.dead_entry",
                f"{key[0]} {key[1]}",
                f"{SANCTIONED_EXCEPTIONS_PATH} sanctions a finding that is no longer raised "
                f"(owner: {sanctioned[key]}). A repaired exception left in place pre-forgives "
                "that finding's next recurrence — remove it.",
            )
        )

    return result


def _rel(path: Path, harness_dir: Path) -> str:
    try:
        return str(path.relative_to(harness_dir.parent))
    except ValueError:
        return str(path)


def load_ledger(harness_dir: Path) -> tuple[dict[str, Any], list[Finding]]:
    """Fix 03 §3/§6: loads every `.harness/**/*.yaml` file individually via
    the strict loader — a `DuplicateKeyError` becomes a blocking
    `record.duplicate_key` finding, any other YAML parse failure becomes a
    blocking `record.unparseable` finding, and NEITHER aborts the whole
    load: one corrupt file does not hide a stale gate (or anything else)
    recorded in a different, loadable file.

    Returns `(records, findings)`. `records` holds only the SUCCESSFULLY
    loaded subset, keyed by kind: `schema` (dict, `{}` if SCHEMA.yaml is
    missing/unloadable — `check_schema_conformance`'s own `discovery.
    vacuous` guard handles that gracefully), `tasks`/`invariants`/
    `experiences` (list[dict], sorted by filename, unloadable files simply
    absent from the list), `kickoff` (dict, `{}` if absent/unloadable).

    `check_strict_yaml` (below) is this function's finding output — not a
    second pass over the same files."""
    findings: list[Finding] = []
    loaded: dict[Path, Any] = {}

    if harness_dir.is_dir():
        for path in sorted(harness_dir.rglob("*.yaml")):
            rel = _rel(path, harness_dir)
            try:
                loaded[path] = load_strict_file(path)
            except DuplicateKeyError as exc:
                findings.append(
                    Finding(
                        True,
                        "record.duplicate_key",
                        rel,
                        f"{rel}:{exc.line}: key {exc.key!r} repeated under {exc.parent!r}",
                    )
                )
            except Exception as exc:  # any other YAML parse failure
                findings.append(Finding(True, "record.unparseable", rel, f"{rel}: {exc}"))

    def _dict_or_default(path: Path, default: dict[str, Any]) -> dict[str, Any]:
        value = loaded.get(path, default)
        return value if isinstance(value, dict) else default

    def _records(directory: Path, pattern: str) -> list[dict[str, Any]]:
        if not directory.is_dir():
            return []
        out: list[dict[str, Any]] = []
        for path in sorted(directory.glob(pattern)):
            value = loaded.get(path)
            if isinstance(value, dict):
                out.append(value)
        return out

    records: dict[str, Any] = {
        "schema": _dict_or_default(harness_dir / "tasks" / "SCHEMA.yaml", {}),
        "tasks": _records(harness_dir / "tasks", "TASK-[0-9][0-9][0-9][0-9].yaml"),
        "invariants": _records(harness_dir / "learned" / "invariants", "INV-*.yaml"),
        "experiences": _records(harness_dir / "learned" / "experiences", "EXP-*.yaml"),
        "kickoff": _dict_or_default(harness_dir / "kickoff.yaml", {}),
        # Fix 16 U2: `TASK-NNNN.analysis.yaml` keyed by task id (the filename
        # before its first '.', the same key tools/controlplane/ledger.py
        # uses). Only files loading as a mapping are present — an
        # unparseable one is already a `record.*` finding above.
        "analyses": {
            path.name.split(".", 1)[0]: loaded[path]
            for path in sorted((harness_dir / "tasks").glob("TASK-[0-9][0-9][0-9][0-9].analysis.yaml"))
            if isinstance(loaded.get(path), dict)
        }
        if (harness_dir / "tasks").is_dir()
        else {},
    }
    return records, findings


def check_strict_yaml(harness_dir: Path) -> list[Finding]:
    """`load_ledger`'s finding output, exposed as its own check for direct
    testing (tests/harness/test_check_strict_yaml.py) — `run_all` calls
    `load_ledger` once and uses this same finding list rather than calling
    this function separately (no second pass over the same files)."""
    return load_ledger(harness_dir)[1]


def _resolve_commit(entry: Any, repo_root: Path) -> str | None:
    """Resolves `entry` (a full or short sha, optionally with a trailing
    `# comment` some task records carry — see retrieve.py's
    `_diff_files`/compile_experience.py's `_has_correction` for the same
    convention) to a full sha, verified via `git cat-file -e <sha>^{commit}`
    per fix 04's design. `None` if it doesn't resolve to a real commit."""
    token = str(entry).split()[0]
    rc, _ = _run_shell(f"git cat-file -e {token}^{{commit}}", repo_root)
    if rc != 0:
        return None
    rc, out = _run_shell(f"git rev-parse {token}", repo_root)
    if rc != 0:
        return None
    return out.strip()


def _is_ancestor(older: str, newer: str, repo_root: Path) -> bool:
    rc, _ = _run_shell(f"git merge-base --is-ancestor {older} {newer}", repo_root)
    return rc == 0


def _commit_touches_only_attestation_paths(sha: str, repo_root: Path, allowlist_patterns: tuple) -> bool:
    """True iff EVERY file this single commit touches matches the fix 01
    floor (`LEDGER_TASK_RECORD_RE`) or the attestation allowlist — the
    per-commit form of fix 01's range check, applied to one `commits:`
    entry rather than a span. An empty diff (no files at all — e.g. an
    empty commit) is not treated as attestation-only; there's nothing to
    classify as evidence, so it's not evidence."""
    rc, out = _run_shell(f"git diff-tree --no-commit-id --name-only -r {sha}", repo_root)
    if rc != 0:
        return False
    files = [line for line in out.splitlines() if line]
    if not files:
        return False
    return all(_is_attestation_path(path, allowlist_patterns) for path in files)


def _is_attestation_path(path: str, allowlist_patterns: tuple) -> bool:
    """The ONE reading of "this path is a ledger write, not evidence": the
    fix 01 floor (`LEDGER_TASK_RECORD_RE`) or a pattern of the loaded
    attestation allowlist. Shared by fix 04's per-commit rule above and the
    cosmetic-tier verdict (`_cosmetic_understatement_reasons`, S9), so the
    two can never disagree about which ride-along files a task commit may
    carry. An unloadable allowlist has no patterns — the floor alone."""
    if LEDGER_TASK_RECORD_RE.match(path):
        return True
    return any(pattern.match(path) for pattern in allowlist_patterns)


def _validate_commits_disposition(disposition: Any) -> tuple[bool, str]:
    if not isinstance(disposition, dict):
        return False, "commits_disposition is not a mapping"
    if disposition.get("kind") != "migrated":
        return False, f"commits_disposition.kind={disposition.get('kind')!r} — only 'migrated' is defined"
    for field in ("reason", "owner", "recorded_at"):
        value = disposition.get(field)
        if not value or not isinstance(value, str):
            return False, f"commits_disposition.{field} is missing or empty"
    return True, ""


def _declared_file_set(task: dict[str, Any]) -> set[str]:
    """`reconciliation.actual_files` if present and non-empty, else
    `predicted_files` if present and non-empty, else empty — per fix 04's
    `(or, if absent, predicted_files)` rule."""
    actual = ((task.get("reconciliation") or {}).get("actual_files")) or []
    if actual:
        return set(actual)
    return set(task.get("predicted_files") or [])


def check_commit_anchors(
    tasks: list[dict[str, Any]], current_head: str | None, repo_root: Path = REPO_ROOT
) -> list[Finding]:
    """Fix 04 (docs/harness-fixes/04-commit-anchors.md): `commits:` on a
    `verified`/`complete` task is load-bearing — `risk.py`'s ancestry rule
    and fix 01's `review.py --range` bound-to-`commits[-1]` rule both
    depend on it being real — but nothing validated it. Every condition
    below is blocking UNLESS noted otherwise; `gated`/`proposed`/
    `in-progress`/`abandoned` tasks are not checked at all."""
    findings: list[Finding] = []
    allowlist = load_attestation_allowlist(repo_root)

    for task in tasks:
        status = task.get("status")
        if status not in ("verified", "complete"):
            continue
        tid = task.get("id", "?")
        commits = task.get("commits") or []
        disposition = task.get("commits_disposition")

        if disposition is not None:
            if commits:
                findings.append(
                    Finding(
                        True,
                        "commits.disposition_invalid",
                        tid,
                        "commits_disposition is present but the task also has a non-empty "
                        "commits list — disposition exempts commits.empty only, on a task "
                        "that genuinely has none",
                    )
                )
                continue
            ok, reason = _validate_commits_disposition(disposition)
            if not ok:
                findings.append(Finding(True, "commits.disposition_invalid", tid, reason))
            else:
                findings.append(
                    Finding(
                        False,
                        "commits.migrated",
                        tid,
                        f"commits recorded via commits_disposition (kind={disposition.get('kind')!r}, "
                        f"owner={disposition.get('owner')!r}): {disposition.get('reason')}",
                    )
                )
            continue

        if not commits:
            # NOTE: `retro_normalized` does NOT exempt commits.empty — only
            # `commits_disposition` does (the table's own wording: "commits
            # empty and no valid commits_disposition"). retro_normalized
            # exempts the DECLARED-FILE-SET-empty condition instead (see
            # below) — a retro_normalized task can still have a genuinely
            # missing commits history and that is a real defect.
            findings.append(
                Finding(
                    True,
                    "commits.empty",
                    tid,
                    f"status={status!r} but commits is empty and no commits_disposition is recorded",
                )
            )
            continue

        resolved: list[str] = []
        clean = True
        for entry in commits:
            full = _resolve_commit(entry, repo_root)
            if full is None:
                findings.append(
                    Finding(True, "commits.unresolvable", tid, f"{entry!r} does not resolve to a real commit")
                )
                clean = False
                continue
            resolved.append(full)
            if current_head is None or not _is_ancestor(full, current_head, repo_root):
                findings.append(
                    Finding(True, "commits.unreachable", tid, f"{full} is not an ancestor of current HEAD")
                )
                clean = False
            if _commit_touches_only_attestation_paths(full, repo_root, allowlist.patterns):
                findings.append(
                    Finding(
                        True,
                        "commits.metadata_only",
                        tid,
                        f"{full} touches no non-attestation file (fix 01's rule) — not a real "
                        "implementation commit",
                    )
                )
                clean = False

        for i in range(len(resolved) - 1):
            earlier, later = resolved[i], resolved[i + 1]
            if earlier == later or not _is_ancestor(earlier, later, repo_root):
                findings.append(
                    Finding(
                        True,
                        "commits.unordered",
                        tid,
                        f"commits[{i}]={earlier} is not an ancestor of commits[{i + 1}]={later} "
                        "— entries must be in topological order",
                    )
                )
                clean = False

        if not clean or not resolved:
            continue

        declared = _declared_file_set(task)
        if declared:
            diff_files = _task_range_files(resolved[0], resolved[-1], repo_root)
            if not (diff_files & declared):
                findings.append(
                    Finding(
                        True,
                        "commits.range_disjoint",
                        tid,
                        f"git diff {resolved[0][:12]}^..{resolved[-1][:12]} shares zero paths with "
                        "the task's declared file set",
                    )
                )
        elif task.get("retro_normalized"):
            findings.append(
                Finding(
                    False,
                    "commits.retro_unanchored",
                    tid,
                    "retro_normalized with commits present but no declared file set "
                    "(reconciliation.actual_files / predicted_files) to compare the range against",
                )
            )
        else:
            findings.append(
                Finding(
                    True,
                    "commits.files_undeclared",
                    tid,
                    "no reconciliation.actual_files and no predicted_files declared, and the "
                    "task is not retro_normalized",
                )
            )

    return findings


# --- fix 16: analysis-before-change (U3 entailment, U4 sites, U5 drift) -------

TIER_VOCAB_DEFAULT = "full"
NO_ANALYSIS_TIERS = ("exempt", "cosmetic")
ANALYSIS_DISPOSITION_KINDS = ("predates",)


def _validate_analysis_disposition(disposition: Any, kinds: set[str]) -> tuple[bool, str]:
    """Mirror of `_validate_commits_disposition` (fix 04) for fix 16's
    `analysis_disposition: {kind: predates, reason}`."""
    if not isinstance(disposition, dict):
        return False, "analysis_disposition is not a mapping"
    kind = disposition.get("kind")
    if kind not in kinds:
        return False, f"analysis_disposition.kind={kind!r} is not in SCHEMA.yaml vocabularies.analysis_disposition_kind {sorted(kinds)}"
    reason = disposition.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        return False, "analysis_disposition.reason is missing or empty"
    return True, ""


def _analysis_predates(task: dict[str, Any]) -> bool:
    disposition = task.get("analysis_disposition")
    return isinstance(disposition, dict) and disposition.get("kind") == "predates"


def _declared_tier(value: Any) -> Any:
    """The ONE reading of a `tier` value shared by `check_schema_conformance`
    and `_effective_tier`: a stripped non-empty string; None when the key
    is null/blank (SCHEMA.yaml's bare `tier:` template line writes null) —
    "absent", which the rules read as `full`; any OTHER value (`3`,
    `[light]`, `true`, `{a: 1}`) passed through unchanged so the schema
    check can refuse it (spec: unknown values are flagged) while
    `_effective_tier` reads it as `full` — fail closed, never raise. Both
    readers must agree, or a record can be refused by the schema for a
    value the rules happily consume (review round 2/3, 2026-09-04)."""
    if isinstance(value, str):
        return value.strip() or None
    return value


def _effective_tier(task: dict[str, Any], analysis: dict[str, Any] | None = None) -> str:
    """Task-record `tier` (SCHEMA.yaml, the vocabulary owner) wins; an
    analysis file's own `tier` (written by `analysis.py new`) is the
    fallback for a task record that never declared one; `full` otherwise
    (SCHEMA.yaml: default full when absent — `_declared_tier`)."""
    for value in (task.get("tier"), (analysis or {}).get("tier")):
        tier = _declared_tier(value)
        if tier is None:
            continue
        # A non-string declaration is not a tier at all: schema conformance
        # refuses it; the rules read it as the default, never as a bypass.
        # Case-folded (S6): `Light` is still light — the schema check refuses
        # the spelling, the rules still enforce the tier it names.
        return tier.lower() if isinstance(tier, str) else TIER_VOCAB_DEFAULT
    return TIER_VOCAB_DEFAULT


def _analysis_rel_path(harness_dir: Path, repo_root: Path, task_id: str) -> str | None:
    """Repo-relative POSIX path of the task's analysis file, for `git show
    <sha>:<path>` / `git log -- <path>`. None when harness_dir is not
    under repo_root (a fixture layout git cannot address)."""
    try:
        rel = harness_dir.resolve().relative_to(repo_root.resolve())
    except ValueError:
        return None
    return (rel / "tasks" / f"{task_id}.analysis.yaml").as_posix()


def _load_analysis_docs(harness_dir: Path) -> dict[str, Any]:
    """{task_id: analysis doc} for every loadable `TASK-NNNN.analysis.yaml`.
    Unloadable files are skipped here — `load_ledger` already reports them
    as `record.duplicate_key` / `record.unparseable`. A loadable document
    of the WRONG shape (a list, a scalar) is kept, not dropped: the rules
    report it as `analysis.malformed` via `_analysis_shape` (review round
    3) — silently forgetting it would exempt the task."""
    tasks_dir = harness_dir / "tasks"
    docs: dict[str, Any] = {}
    if not tasks_dir.is_dir():
        return docs
    for path in sorted(tasks_dir.glob("TASK-[0-9][0-9][0-9][0-9].analysis.yaml")):
        try:
            docs[path.name[: -len(".analysis.yaml")]] = load_strict_file(path)
        except Exception:
            continue
    return docs


def _analysis_shape(tid: str, analysis: Any) -> tuple[list[Finding], dict[str, Any]]:
    """(findings, doc): blocking `analysis.malformed <TASK>` for every
    container in the analysis that is not the type its readers expect
    (`analysis.AnalysisShape` — the ONE walker every reader goes through),
    plus the coerced document to keep reading. A malformed file is a
    finding on ITS task; the rules go on to the next task instead of the
    check dying with a traceback and hiding every other finding (review
    round 3, fix 03's failure mode). `check_predicted_files_drift` is the
    one caller that REPORTS the findings; `check_analysis_sites_touched`
    takes only the document."""
    shape = AnalysisShape(analysis)
    findings = [
        Finding(True, "analysis.malformed", tid, f"{f.code}: {f.message} — .harness/tasks/{tid}.analysis.yaml")
        for f in shape.findings
    ]
    return findings, shape.doc


def _resolve_task_commits(task: dict[str, Any], repo_root: Path) -> list[str] | None:
    """The task's `commits:` as full shas in recorded order, or None when any
    entry fails to resolve or the list is out of topological order — those
    are fix 04's findings (`check_commit_anchors`), reported there once, so
    the fix 16 rules skip such a task rather than double-report it."""
    resolved: list[str] = []
    for entry in task.get("commits") or []:
        full = _resolve_commit(entry, repo_root)
        if full is None:
            return None
        resolved.append(full)
    for i in range(len(resolved) - 1):
        if resolved[i] == resolved[i + 1] or not _is_ancestor(resolved[i], resolved[i + 1], repo_root):
            return None
    return resolved


def _task_range_files(first: str, last: str, repo_root: Path) -> set[str]:
    """Fix 04's task-diff enumeration — `git diff first^..last --name-only`
    — in one place, shared by `check_commit_anchors` and the fix 16 rules.
    `core.quotepath=off` (here and in `_commit_files`): git otherwise
    octal-escapes and quotes any non-ASCII path, so a touched
    `src/ünïcode.py` site would never match its declared name."""
    rc, out = _run_shell(f"git -c core.quotepath=off diff {first}^..{last} --name-only", repo_root)
    return {line for line in out.splitlines() if line} if rc == 0 else set()


def _commit_files(sha: str, repo_root: Path) -> list[str] | None:
    """Files one commit changes against its FIRST parent (`--diff-merges=
    first-parent`, git >= 2.31) — the same side of history fix 04's
    `first^..last` range reads, so a merge commit's diff is what the merge
    brought onto the mainline, not nothing. `--root` makes a root commit
    list its whole tree instead of nothing. None when git cannot enumerate
    (rc != 0): the caller must fail closed — an absent diff is not evidence
    of an empty one (fix 04's `_commit_touches_only_attestation_paths`
    rule, review round 2 finding 1)."""
    rc, out = _run_shell(
        f"git -c core.quotepath=off diff-tree --no-commit-id --name-only -r --root --diff-merges=first-parent {sha}",
        repo_root,
    )
    if rc != 0:
        return None
    return [line for line in out.splitlines() if line]


class _UnenumerableCommit(Exception):
    """`git diff-tree` failed for a resolved commit — see `_commit_files`."""

    def __init__(self, sha: str) -> None:
        super().__init__(sha)
        self.sha = sha


def _first_impl_commit(task_id: str, resolved: list[str], repo_root: Path) -> str | None:
    """Batch-plan A3: the first `commits:` entry touching anything OUTSIDE
    `.harness/tasks/TASK-NNNN.*` (the task's own record and sidecars —
    including its analysis file, which is NOT an attestation path). Merge
    and root commits are enumerated against the first parent / the empty
    tree (`_commit_files`), so a task that records only its merge commit
    anchors on that merge. Raises `_UnenumerableCommit` when git cannot
    list a commit's files — the rule reports that, never skips."""
    own = re.compile(rf"^\.harness/tasks/{re.escape(task_id)}\.")
    for sha in resolved:
        files = _commit_files(sha, repo_root)
        if files is None:
            raise _UnenumerableCommit(sha)
        if any(not own.match(path) for path in files):
            return sha
    return None


def _attested_analysis_at(
    sha: str, rel_path: str, repo_root: Path, agent: str | None
) -> tuple[bool, str]:
    """(qualifies, reason): does the analysis AS COMMITTED at `sha` lint
    clean and carry an independent `agreed: true` attestation? Reads via
    `git show`, never the working tree."""
    rc, text = _run_shell(f"git show {sha}:{rel_path}", repo_root)
    if rc != 0:
        return False, f"analysis not present at {sha[:12]}"
    try:
        doc = load_strict(text)
    except Exception as exc:
        return False, f"analysis at {sha[:12]} does not parse: {exc}"
    if not isinstance(doc, dict):
        return False, f"analysis at {sha[:12]} is not a mapping"
    lint = lint_analysis(doc)
    if lint:
        # Shape defects (`field_not_mapping reviewer_attestation ...`) and a
        # hand-typed block (`attestation.hand_written`, R-A's shape
        # predicate) are lint findings too, so both land here.
        return False, f"analysis at {sha[:12]} lints dirty: " + "; ".join(str(f) for f in lint)
    attestation = AnalysisShape(doc).attestation
    agreed = attestation.get("agreed")
    if agreed is not True:
        return False, f"analysis at {sha[:12]} has reviewer_attestation.agreed={agreed!r}, not true"
    # Fix 14's identity rule, through the SAME helpers review.py uses
    # (`_cli_ids.normalize_identity` / `same_identity`: strip + casefold —
    # batch integration R-F), so the writer and this reader agree.
    reviewer = normalize_identity(attestation.get("reviewer"))
    if not reviewer:
        return False, f"analysis at {sha[:12]} has a blank reviewer_attestation.reviewer"
    if not normalize_identity(agent):
        return False, f"analysis at {sha[:12]} is attested but task.agent is unset — independence cannot be established"
    if same_identity(reviewer, agent):
        return False, f"analysis at {sha[:12]} is self-attested: reviewer {reviewer!r} is the task's agent"
    return True, ""


def check_analysis_attested_before_impl(
    tasks: list[dict[str, Any]], harness_dir: Path, repo_root: Path = REPO_ROOT
) -> list[Finding]:
    """Fix 16 §2 rule 1 (U3): a task's first implementation commit (A3,
    `_first_impl_commit`) must be preceded by an ANCESTOR commit at which
    `TASK-NNNN.analysis.yaml` exists, lints clean (`analysis.lint_analysis`
    over the authored content), and carries `reviewer_attestation.agreed:
    true` from a reviewer who is not the task's `agent` (fix 14's
    stripped-string identity rule). The analysis is judged AS IT STANDS at
    `first^` (the parent of the first implementation commit) — the latest
    state the implementer could have worked from; an attestation an
    earlier ancestor once carried does not survive a later rewrite or
    deletion. Blocking `analysis.unattested_before_impl` otherwise; blocking
    `analysis.no_impl_anchor` when git cannot enumerate a recorded
    commit's files (the anchor is then unknowable — fail closed).

    Exempt: `analysis_disposition.kind: predates` (non-blocking
    `analysis.predates` printed every run, mirroring `commits.migrated` —
    a disposition never goes quiet); task `tier` exempt/cosmetic (no
    analysis file by design); tasks with no commits yet. A task whose
    `commits:` fail fix 04's resolution/ordering is left to
    `check_commit_anchors` — not double-reported here."""
    findings: list[Finding] = []
    for task in tasks:
        tid = task.get("id", "?")
        if _analysis_predates(task):
            findings.append(
                Finding(
                    False,
                    "analysis.predates",
                    tid,
                    "analysis-before-change entailment waived via analysis_disposition "
                    f"(kind='predates'): {(task.get('analysis_disposition') or {}).get('reason')}",
                )
            )
            continue
        if _effective_tier(task) in NO_ANALYSIS_TIERS:
            continue
        if not (task.get("commits") or []):
            continue
        resolved = _resolve_task_commits(task, repo_root)
        if not resolved:
            continue
        rel_path = _analysis_rel_path(harness_dir, repo_root, tid)
        if rel_path is None:
            findings.append(
                Finding(False, "analysis.unaddressable", tid, "harness dir is not under the repo root; cannot read the analysis at an ancestor sha")
            )
            continue
        try:
            first = _first_impl_commit(tid, resolved, repo_root)
        except _UnenumerableCommit as exc:
            findings.append(
                Finding(
                    True,
                    "analysis.no_impl_anchor",
                    tid,
                    f"git cannot enumerate the files of recorded commit {exc.sha[:12]} — the first "
                    "implementation commit cannot be established, so the analysis entailment cannot be proven",
                )
            )
            continue
        if first is None:
            continue

        # The analysis AS IT STANDS at first^ — the latest state the
        # implementer could have worked from. Not "any ancestor": attest
        # at A, rewrite or delete at B, implement at C must fail (review
        # round 2, 2026-09-04).
        parent = _resolve_commit(f"{first}^", repo_root)
        present = parent is not None and _run_shell(f"git cat-file -e {parent}:{rel_path}", repo_root)[0] == 0
        if not present:
            if rel_path in (_commit_files(first, repo_root) or []):
                detail = (
                    f"the analysis first appears IN the first implementation commit {first[:12]} itself "
                    "(A3: committing the analysis is itself a non-attestation change) — it must be "
                    "committed and reviewer-attested in an earlier commit"
                )
            else:
                detail = (
                    f"{rel_path} is not present at {first[:12]}^, the parent of the first implementation "
                    "commit — the analysis must be committed and reviewer-attested in an earlier commit "
                    "and still be there when implementation starts"
                )
            findings.append(Finding(True, "analysis.unattested_before_impl", tid, detail))
            continue
        assert parent is not None
        ok, reason = _attested_analysis_at(parent, rel_path, repo_root, task.get("agent"))
        if ok:
            continue
        findings.append(
            Finding(
                True,
                "analysis.unattested_before_impl",
                tid,
                f"the analysis as committed at {first[:12]}^ (the parent of the first implementation "
                f"commit) is not a clean, independently agreed analysis: {reason}",
            )
        )
    return findings


# Fix 16 §3: a `light` task may touch at most this many files and none of
# these paths — a contract, a migration, an ADR, or the task schema is
# never a light change, whatever its line count.
LIGHT_TIER_MAX_FILES = 2
LIGHT_TIER_HEAVY_PREFIXES: tuple[str, ...] = ("docs/specs/", "migrations/", "ADR/")
LIGHT_TIER_HEAVY_EXACT: tuple[str, ...] = (".harness/tasks/SCHEMA.yaml",)


def _tier_understatement_reasons(
    tier: str,
    analysis: dict[str, Any],
    diff_files: set[str] | None,
    cosmetic_reasons: list[str] | None = None,
) -> list[str]:
    """Every reason `tier` understates this analysis/diff (empty = it holds).
    A defect is full-tier unconditionally (fix 16 §3/§5), so ANY lower tier
    — light, cosmetic, exempt — is understated; the size/path bounds apply
    to `light` only and need the task diff (None when the task has no
    resolvable commits yet); `cosmetic_reasons` (S9,
    `_cosmetic_understatement_reasons`) are the non-cosmetic verdicts of the
    task diff and apply to `cosmetic` only."""
    reasons: list[str] = []
    if analysis.get("kind") == "defect" and tier != TIER_VOCAB_DEFAULT:
        reasons.append(
            f"analysis kind is defect — every defect is full-tier (fix 16 §3/§5), not {tier} "
            "(the same cause as analysis.incomplete: defect_tier_not_full on the analysis file)"
        )
    if tier == "light" and diff_files is not None:
        heavy = sorted(
            p
            for p in diff_files
            if p in LIGHT_TIER_HEAVY_EXACT or any(p.startswith(prefix) for prefix in LIGHT_TIER_HEAVY_PREFIXES)
        )
        if heavy:
            reasons.append("task diff touches contract/migration/ADR/schema path(s): " + ", ".join(heavy))
        if len(diff_files) > LIGHT_TIER_MAX_FILES:
            reasons.append(f"task diff touches {len(diff_files)} files (light allows at most {LIGHT_TIER_MAX_FILES})")
    if tier == "cosmetic" and cosmetic_reasons:
        reasons.extend(cosmetic_reasons)
    return reasons


def _cosmetic_understatement_reasons(resolved: list[str], repo_root: Path, allowlist_patterns: tuple) -> list[str]:
    """Fix 16 §3 (U9, wired by S9): `cosmetic` promises NO behaviour change,
    checked mechanically — every path fix 04's task range
    (`commits[0]^..commits[-1]`, the same span `_task_range_files` reads)
    touches must be behaviour-preserving per `_cosmetic.classify_diff` (AST
    minus docstrings for .py, comment/whitespace/JSX-text-only token streams
    for .ts/.tsx, doc paths always, migrations/tests/contracts/config never,
    unknown types never). One reason per non-cosmetic path:
    `<path>: <first differing token, else the rule that refused it>`.

    Exempt: paths `_is_attestation_path` accepts — the task's own record
    (`LEDGER_TASK_RECORD_RE`) and the attestation allowlist — because
    `classify` fails closed on `.harness/**` and every task commit carries
    its gate stamp; fix 04 already calls exactly that set "not evidence".
    Fail closed: a range git cannot enumerate (`classify_diff` raises — a
    root commit has no `^`, a sha may be unreachable) is a reason, never
    silence — an absent diff is not evidence of an empty one."""
    try:
        verdicts = classify_diff(repo_root, f"{resolved[0]}^", resolved[-1])
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        return [f"task diff {resolved[0][:12]}^..{resolved[-1][:12]} could not be enumerated for the cosmetic verdict: {exc}"]
    reasons: list[str] = []
    for verdict in verdicts:
        if verdict.ok or _is_attestation_path(verdict.path, allowlist_patterns):
            continue
        detail = verdict.reason if verdict.first_difference is None else f"{verdict.reason} — {verdict.first_difference}"
        reasons.append(f"{verdict.path}: {detail}")
    return reasons


def check_analysis_tier_understated(
    tasks: list[dict[str, Any]], harness_dir: Path, repo_root: Path = REPO_ROOT
) -> list[Finding]:
    """Fix 16 §3/§5 — the ONE emitter of blocking `analysis.tier_understated
    <TASK>` (batch integration R-B; S4 and S6 each used to emit it, so a
    light defect was reported twice and a cosmetic/exempt defect never).
    One finding per task, its message listing every reason
    (`_tier_understatement_reasons`):

    - the analysis is `kind: defect` and the effective tier
      (`_effective_tier`: task record, else the analysis's own `tier`,
      else full) is anything but `full` — any task status, commits or not;
    - the effective tier is `light` and, for a `verified`/`complete` task
      with resolvable commits, the task diff (fix 04's range enumeration,
      `_task_range_files`) touches more than LIGHT_TIER_MAX_FILES files or
      any path under docs/specs/, migrations/, ADR/, or
      `.harness/tasks/SCHEMA.yaml`;
    - the effective tier is `cosmetic` and, at ANY status with resolvable
      commits, the same range has a path `_cosmetic.classify_diff` refuses
      (`_cosmetic_understatement_reasons`, S9) — a non-cosmetic verdict is
      monotone (it never becomes cosmetic as the diff grows), so unlike the
      light bounds it need not wait for `verified`.

    Every task is visited, with or without an analysis file — `cosmetic` and
    `exempt` owe none (NO_ANALYSIS_TIERS), and the cosmetic verdict is
    exactly the check that replaces the file. `analysis_disposition:
    predates` skips the task (S3 prints the waiver). A task whose
    `commits:` fix 04 refuses gets only the defect reason."""
    findings: list[Finding] = []
    analyses = _load_analysis_docs(harness_dir)
    allowlist = load_attestation_allowlist(repo_root)
    for task in tasks:
        tid = task.get("id", "?")
        if _analysis_predates(task):
            continue
        analysis: dict[str, Any] = {}
        if tid in analyses:
            _, analysis = _analysis_shape(tid, analyses[tid])
        tier = _effective_tier(task, analysis)
        resolved = _resolve_task_commits(task, repo_root) or []
        diff_files: set[str] | None = None
        if resolved and task.get("status") in ("verified", "complete"):
            diff_files = _task_range_files(resolved[0], resolved[-1], repo_root)
        cosmetic_reasons: list[str] | None = None
        if resolved and tier == "cosmetic":
            cosmetic_reasons = _cosmetic_understatement_reasons(resolved, repo_root, allowlist.patterns)
        reasons = _tier_understatement_reasons(tier, analysis, diff_files, cosmetic_reasons)
        if reasons:
            findings.append(
                Finding(True, "analysis.tier_understated", tid, f"declared tier: {tier}, but " + "; ".join(reasons))
            )
    return findings


def check_analysis_sites_touched(
    tasks: list[dict[str, Any]], harness_dir: Path, repo_root: Path = REPO_ROOT
) -> list[Finding]:
    """Fix 16 §2 rule 2 + §3 (U4). For a `verified`/`complete` task that has
    a `TASK-NNNN.analysis.yaml`:

    - blocking `analysis.site_untouched <TASK>: <path> ...` for every
      `impact.sites[].in_scope: true` path NOT in the union of files the
      task's commits touched — fix 04's own range enumeration
      (`_task_range_files`, `git diff commits[0]^..commits[-1]`), so this
      rule and `commits.range_disjoint` judge the same set. Exact-string
      path match: a directory- or fragment-shaped site is not a file the
      diff can name. `in_scope: false` sites are ignored (they carry a
      `reason`, which analysis.lint_analysis enforces).

    (`analysis.tier_understated` — the light-tier size/path bounds this rule
    once emitted too — is `check_analysis_tier_understated`'s alone since
    batch integration R-B; it reads the same diff.)

    `analysis_disposition: predates` skips the task (S3 already prints the
    waiver). A task whose `commits:` fix 04 refuses is left to
    `check_commit_anchors`."""
    findings: list[Finding] = []
    analyses = _load_analysis_docs(harness_dir)
    for task in tasks:
        if task.get("status") not in ("verified", "complete"):
            continue
        tid = task.get("id", "?")
        if tid not in analyses or _analysis_predates(task):
            continue
        # The coerced document only: `check_predicted_files_drift` (every
        # task with an analysis file, not just verified/complete) is the
        # ONE reporter of `analysis.malformed` — one finding, one owner.
        _, analysis = _analysis_shape(tid, analyses[tid])
        resolved = _resolve_task_commits(task, repo_root)
        if not resolved:
            continue
        diff_files = _task_range_files(resolved[0], resolved[-1], repo_root)

        for path in in_scope_paths(analysis):
            if path not in diff_files:
                findings.append(
                    Finding(
                        True,
                        "analysis.site_untouched",
                        tid,
                        f"{path} is declared impact.sites in_scope: true but no commit of this task "
                        f"touches it (git diff {resolved[0][:12]}^..{resolved[-1][:12]})",
                    )
                )
    return findings


def check_predicted_files_drift(tasks: list[dict[str, Any]], harness_dir: Path) -> list[Finding]:
    """Fix 16 §4 (U5): `impact.sites` is authoritative and `predicted_files`
    is DERIVED from it (`analysis.py sync`). For any task that has a
    `TASK-NNNN.analysis.yaml`, blocking `analysis.predicted_files_drift`
    when `sorted(predicted_files) != sorted(in_scope_paths(analysis))` —
    the message lists what the task predicts that no in-scope site
    declares, and which in-scope sites it fails to predict. Order does
    not matter; duplicates do. `analysis_disposition: predates` skips
    (the historical lists were hand-written before sites existed)."""
    findings: list[Finding] = []
    analyses = _load_analysis_docs(harness_dir)
    for task in tasks:
        tid = task.get("id", "?")
        if tid not in analyses or _analysis_predates(task):
            continue
        shape_findings, analysis = _analysis_shape(tid, analyses[tid])
        findings += shape_findings
        raw_predicted = task.get("predicted_files")
        if raw_predicted is not None and not isinstance(raw_predicted, list):
            findings.append(
                Finding(
                    True,
                    "analysis.predicted_files_drift",
                    tid,
                    f"predicted_files is {type(raw_predicted).__name__}, not a list — it must be the list "
                    "derived from impact.sites[in_scope: true] (run `analysis.py sync`)",
                )
            )
            continue
        predicted = sorted(str(p) for p in (raw_predicted or []))
        derived = sorted(in_scope_paths(analysis))
        if predicted == derived:
            continue
        extra = sorted(set(predicted) - set(derived))
        missing = sorted(set(derived) - set(predicted))
        parts: list[str] = []
        if extra:
            parts.append("predicted but no in-scope site: " + ", ".join(extra))
        if missing:
            parts.append("in-scope site not predicted: " + ", ".join(missing))
        if not parts:
            parts.append("same set, different multiplicity (duplicate entries)")
        findings.append(
            Finding(
                True,
                "analysis.predicted_files_drift",
                tid,
                "predicted_files != impact.sites[in_scope: true] — " + "; ".join(parts) + " (run `analysis.py sync`)",
            )
        )
    return findings


def _first_parent_files(sha: str, repo_root: Path) -> set[str]:
    """Paths a commit changes against its FIRST parent (a merge commit
    therefore reports what the merge brought in; a root commit reports
    everything it created)."""
    rc, out = _run_shell(f"git diff --name-only {sha}^ {sha}", repo_root)
    if rc != 0:
        rc, out = _run_shell(f"git diff-tree --no-commit-id --name-only -r --root {sha}", repo_root)
    return {line for line in out.splitlines() if line} if rc == 0 else set()


def check_commit_chain(tasks: list[dict[str, Any]], repo_root: Path = REPO_ROOT) -> list[Finding]:
    """S8 / M3 — `commits:` is hand-maintained; report, never enforce, the
    commits a task's own span holds that its list omits.

    WHY THIS IS A WARN, NOT A FAIL (the derivation, 2026-09-04 at 64ef3d8,
    over the 15 live task records; repeated here because the finding's
    message cannot carry it): the unit's precondition for a blocking
    `commits.chain_mismatch` was ONE mechanical rule reproducing every
    historical list. None does —
      * `rev-list [--first-parent] agentic_loop.base_sha..head_sha` never
        matches: head_sha is the 2026-08-31 re-gate HEAD for every task and
        base_sha is commits[0]^ for only 6 of 13, so the gate range is the
        re-gate span, not the task's;
      * the task's own span `rev-list commits[0]^..commits[-1]` reproduces
        exactly the six contiguous lists (0001, 0005-0009) and none of the
        other seven;
      * no filter over that span works either: 0004 and 0010-0015 OMIT
        ledger-only commits while 0005/0014 INCLUDE a ledger-only proposal
        commit and 0016 INCLUDES nine merge commits and seven further
        sidecar/ledger-only commits;
        0013-0015 record side-branch RED/GREEN commits directly where 0016
        records the merges instead; "subject names TASK-NNNN" holds for
        0013 only (0001/0004/0005 have zero such subjects); "touches the
        declared file set" over-includes on every non-contiguous task.
    A rule that cannot reproduce history would either fail eight closed
    tasks or, as a writer, invent it. So: no blocking finding, no
    `--sync-commits`. What CAN be said mechanically is which commits sit
    inside the task's own span and are not recorded — that is this WARN,
    with the non-ledger omissions (the actionable ones) named first.

    Scope mirrors fix 04: `verified`/`complete` tasks with a non-empty
    list and no `commits_disposition`. Entries that do not resolve or are
    out of order are left to `check_commit_anchors`' blocking findings —
    no span can be derived from them and a second finding would be noise.
    A list equal to its own span produces nothing."""
    findings: list[Finding] = []
    for task in tasks:
        if task.get("status") not in ("verified", "complete"):
            continue
        commits = task.get("commits") or []
        if not commits or task.get("commits_disposition") is not None:
            continue
        tid = task.get("id", "?")

        resolved: list[str] = []
        for entry in commits:
            full = _resolve_commit(entry, repo_root)
            if full is None:
                break
            resolved.append(full)
        if len(resolved) != len(commits):
            continue
        first, last = resolved[0], resolved[-1]
        if first != last and not _is_ancestor(first, last, repo_root):
            continue

        rc, out = _run_shell(f"git rev-list --reverse {first}^..{last}", repo_root)
        if rc != 0:  # commits[0] is a root commit: its span is everything up to commits[-1]
            rc, out = _run_shell(f"git rev-list --reverse {last}", repo_root)
        if rc != 0:
            continue
        span = [line for line in out.splitlines() if line]
        recorded = set(resolved)
        omitted = [sha for sha in span if sha not in recorded]
        if not omitted:
            continue

        ledger_only: list[str] = []
        non_ledger: list[str] = []
        for sha in omitted:
            files = _first_parent_files(sha, repo_root)
            (ledger_only if files and all(f.startswith(".harness/") for f in files) else non_ledger).append(sha)

        def _name(shas: list[str], cap: int = 5) -> str:
            shown = ", ".join(s[:12] for s in shas[:cap])
            return shown + (f", …and {len(shas) - cap} more" if len(shas) > cap else "")

        parts = []
        if non_ledger:
            parts.append(f"{len(non_ledger)} non-ledger: {_name(non_ledger)}")
        if ledger_only:
            parts.append(f"{len(ledger_only)} ledger-only: {_name(ledger_only)}")
        findings.append(
            Finding(
                False,
                "commits.chain_unverified",
                tid,
                f"{len(omitted)} of {len(span)} commits in the list's own span "
                f"{first[:12]}^..{last[:12]} are not recorded ({'; '.join(parts)}) — "
                "commits: is hand-maintained and no mechanical rule reproduces the ledger's "
                "historical lists (see check_commit_chain), so the chain is reported, not enforced",
            )
        )
    return findings


def check_proof_command_hermetic(invariants: list[dict[str, Any]]) -> list[Finding]:
    """An ACTIVE invariant's recorded proof.command must name its interpreter.

    Deliberately a finding rather than a silent rewrite: execution is bound
    hermetically regardless (see _collect_and_run_pytest/_run_generic,
    which call bind_to_interpreter), but silently normalising the STORED
    value would hide exactly the drift this exists to surface. The record
    should say what it means — a proof.command that reads `pytest -q ...`
    still describes something PATH-dependent even when the harness happens
    to execute it correctly.

    Uses tools/harness/_hermetic_exec.HERMETIC_PYTHON_TOOLS as the single
    list of tools this applies to, so this finding and the execution-time
    binding never drift apart on which tools are covered."""
    findings: list[Finding] = []
    for inv in invariants:
        if (inv.get("state") or "").upper() != "ACTIVE":
            continue
        command = ((inv.get("proof") or {}).get("command") or "").lstrip()
        if not command:
            continue
        for tool in HERMETIC_PYTHON_TOOLS:
            if re.match(rf"{tool}\b", command):
                findings.append(
                    Finding(
                        check_id="proof.non_hermetic_command",
                        record=str(inv.get("id")),
                        message=(
                            f"proof.command starts with a bare `{tool}`, which resolves "
                            f"through PATH to whichever interpreter the caller's shell "
                            f"picks first — so this proof's result depends on the shell, "
                            f"not the code (HAR-005). Record it as "
                            f"`python3 -m {tool} ...`; execution binds sys.executable."
                        ),
                        blocking=True,
                    )
                )
                break
    return findings


def _run_shell(command: str, cwd: Path, timeout: int = 600) -> tuple[int, str]:
    """Run a command exactly as declared (it may contain `&&`/`cd`, which
    requires a real shell, not list-form subprocess). This is the general
    shell helper used for git commands, docker checks, etc. as well as
    proof/gate commands — it does NOT bind Python tools to sys.executable
    itself; the two callers that run recorded proof.command values
    (_collect_and_run_pytest, _run_generic) do that explicitly via
    bind_to_interpreter before calling this, since binding here
    unconditionally would be surprising for the git/docker commands this
    function also runs (harmless in practice — none of those start with a
    bare "pytest"/"mypy" — but explicit at the call site is clearer than
    implicit here)."""
    try:
        proc = subprocess.run(
            command,
            shell=True,
            cwd=cwd,
            capture_output=True,
            text=True,
            errors="replace",  # `git show <sha>:<path>` may pipe non-UTF-8 file bytes
            timeout=timeout,
        )
        return proc.returncode, proc.stdout + proc.stderr
    except subprocess.TimeoutExpired as exc:
        return 124, f"timed out after {timeout}s running: {command}\n{exc}"


def _current_head_sha(cwd: Path) -> str | None:
    rc, out = _run_shell("git rev-parse HEAD", cwd)
    return out.strip() if rc == 0 else None


def _dump_yaml(path: Path, data: Any) -> None:
    # Fix 06 §2: routed through the shared atomic writer — a crash mid-dump
    # must never truncate a ledger record in place.
    write_yaml_atomic(path, data)


# --- 1. schema conformance ---------------------------------------------------


def check_schema_conformance(schema: dict[str, Any], tasks: list[dict[str, Any]]) -> list[Finding]:
    findings: list[Finding] = []
    vocab = schema.get("vocabularies") or {}
    status_vocab = set(vocab.get("status") or [])
    gate_status_vocab = set(vocab.get("gate_status") or [])

    # Non-vacuity: an empty vocabulary must not read as "nothing to
    # validate" — the old `if status_vocab and status not in status_vocab`
    # guard silently no-ops the instant SCHEMA.yaml's vocabularies key goes
    # missing or empty, which is exactly the shape of defect this unit
    # exists to close (a coverage-emptying bug reading as "all clean").
    if not status_vocab or not gate_status_vocab:
        findings.append(
            Finding(
                True,
                "discovery.vacuous",
                "SCHEMA.yaml",
                "vocabularies.status/gate_status is empty or missing — schema conformance "
                "cannot be trusted against an empty vocabulary",
            )
        )
        return findings

    # Fix 16 (U3/U8 schema): three more vocabularies — task `tier`, gate
    # provenance `scope`, `analysis_disposition.kind`. All three fields are
    # OPTIONAL on a record (absent tier = full, absent scope = full, no
    # disposition = rule applies), so an absent vocabulary is only vacuous
    # once some record actually uses the field — then it is flagged the
    # same way as an empty status vocabulary above, rather than the field
    # silently passing against nothing.
    tier_vocab = set(vocab.get("tier") or [])
    gate_scope_vocab = set(vocab.get("gate_scope") or [])
    disposition_kinds = set(vocab.get("analysis_disposition_kind") or [])

    def _vacuous(name: str) -> Finding:
        return Finding(
            True,
            "discovery.vacuous",
            "SCHEMA.yaml",
            f"vocabularies.{name} is empty or missing while a task record uses the field it governs",
        )

    vacuous_reported: set[str] = set()

    for task in tasks:
        tid = task.get("id", "?")
        status = task.get("status")
        if status not in status_vocab:
            findings.append(
                Finding(
                    True,
                    "schema.status",
                    tid,
                    f"status={status!r} is not in SCHEMA.yaml vocabularies.status {sorted(status_vocab)}",
                )
            )
        # `_declared_tier`: null/blank is "absent" (-> full), exactly as
        # `_effective_tier` reads it; a padded value is compared stripped.
        declared_tier = _declared_tier(task.get("tier"))
        if declared_tier is not None:
            if not tier_vocab:
                if "tier" not in vacuous_reported:
                    vacuous_reported.add("tier")
                    findings.append(_vacuous("tier"))
            elif not isinstance(declared_tier, str) or declared_tier not in tier_vocab:
                findings.append(
                    Finding(
                        True,
                        "schema.tier",
                        tid,
                        f"tier={task.get('tier')!r} is not in SCHEMA.yaml vocabularies.tier {sorted(tier_vocab)}",
                    )
                )
        if "analysis_disposition" in task:
            if not disposition_kinds:
                if "analysis_disposition_kind" not in vacuous_reported:
                    vacuous_reported.add("analysis_disposition_kind")
                    findings.append(_vacuous("analysis_disposition_kind"))
            else:
                ok, reason = _validate_analysis_disposition(task.get("analysis_disposition"), disposition_kinds)
                if not ok:
                    findings.append(Finding(True, "schema.analysis_disposition", tid, reason))
        for gate_name, gate in (task.get("gates") or {}).items():
            gstatus = (gate or {}).get("status")
            if gstatus not in gate_status_vocab:
                findings.append(
                    Finding(
                        True,
                        "schema.gate_status",
                        f"{tid}.{gate_name}",
                        f"status={gstatus!r} is not in SCHEMA.yaml vocabularies.gate_status "
                        f"{sorted(gate_status_vocab)}",
                    )
                )
            if isinstance(gate, dict) and "scope" in gate:
                if not gate_scope_vocab:
                    if "gate_scope" not in vacuous_reported:
                        vacuous_reported.add("gate_scope")
                        findings.append(_vacuous("gate_scope"))
                elif gate.get("scope") not in gate_scope_vocab:
                    findings.append(
                        Finding(
                            True,
                            "schema.gate_scope",
                            f"{tid}.{gate_name}",
                            f"scope={gate.get('scope')!r} is not in SCHEMA.yaml vocabularies.gate_scope "
                            f"{sorted(gate_scope_vocab)}",
                        )
                    )
        # Fix 18-B: SCHEMA.yaml declares contracts_touched as a list of
        # strings. An unquoted "- key: value" list item parses as a
        # one-key YAML mapping, not a string — exactly the shape that
        # crashed retrieve.py reconcile with `TypeError: cannot use
        # 'ruamel.yaml.comments.CommentedMap' as a set element`
        # (TASK-0006, this session). Catching it here means a lint failure
        # here, before reconcile ever runs on the record.
        contracts_touched = task.get("contracts_touched")
        if contracts_touched is not None and (
            not isinstance(contracts_touched, list)
            or any(not isinstance(element, str) for element in contracts_touched)
        ):
            findings.append(
                Finding(
                    True,
                    "schema.contracts_touched_shape",
                    tid,
                    f"contracts_touched must be a list of strings, got {contracts_touched!r} — an "
                    "unquoted '- key: value' list item parses as a one-key mapping, not a string",
                )
            )
    return findings


# --- 2. status-gate entailment ----------------------------------------------


# A task record whose status says work has not started (or never landed)
# and whose `commits:` is empty has changed nothing — it owes no analysis
# file YET (batch integration R-E; S3's first-impl-commit rule exempts the
# same no-commit tasks). Any other status claims work happened, and is held
# to the rule commits or not.
NO_COMMITS_OWES_NOTHING_STATUSES = ("proposed", "abandoned")


def check_analysis_completeness(
    tasks: list[dict[str, Any]], analyses: dict[str, dict[str, Any]], harness_dir: Path | None = None
) -> list[Finding]:
    """Fix 16 U2 (docs/harness-fixes/16-analysis-before-change.md §2
    "complete"): every task that must carry a `TASK-NNNN.analysis.yaml`
    carries a COMPLETE one. Until this check, `analysis.py lint` was the
    only reader of that record and nothing ran it — a skeleton left
    untouched, or a task with no analysis at all, was invisible to the
    ledger self-check.

    The rules are `analysis.lint_analysis`'s, not re-implemented here:
    each lint finding is wrapped as blocking `analysis.incomplete
    <TASK>: <code>: <message>`. On top of lint (which reads only the
    prose fields it knows), every string leaf anywhere in the document
    still holding the skeleton mark (`_placeholder.placeholder_paths`) is
    blocking `analysis.placeholder <TASK>: <dotted.path> ...` — a
    site's `reason`, an evidence entry, a note.

    A task with NO analysis file is `analysis.incomplete <TASK>: no
    analysis file` unless its record says one is not owed (yet):
      - `commits: []` with status `proposed` or `abandoned`
        (NO_COMMITS_OWES_NOTHING_STATUSES): nothing has changed under this
        task — a proposal not yet started, or a tombstone that never
        landed anything (TASK-0003's shape). One commit, or any status
        that claims work happened, and the file is owed (batch
        integration R-E; S3's entailment exempts the same no-commit
        tasks, so the two rules agree on "changed nothing, owes nothing").
      - the file EXISTS but is not in `analyses` (`harness_dir` given
        and the path is on disk): either it did not parse — `load_ledger`
        has already reported `record.unparseable` / `record.duplicate_key`
        — or it parsed to a non-mapping (a list root, an empty file),
        which `load_ledger` drops silently and `_analysis_shape` reports
        as blocking `analysis.malformed`. Either way a file is right
        there, and claiming "no analysis file" would be a second, false
        line.
      - `tier: exempt` or `tier: cosmetic` (no file by design —
        ANALYSIS-SCHEMA.yaml "Applicability"; `analysis new` refuses to
        write one). `tier` absent means `full` (SCHEMA default), so every
        pre-fix-16 record is held to the rule, not silently excused.
        The tier is read through `_effective_tier` (record level only),
        which casefolds and strips, so ` Cosmetic ` is cosmetic; a value
        outside the vocabulary is `schema.tier`'s finding (spelling is
        owned there) and is read here as `full` — still owing a file.
      - `analysis_disposition: {kind: predates, ...}` — the grandfather
        disposition for tasks that landed before fix 16 U3 (the field is
        optional and its shape is SCHEMA.yaml's business; only that exact
        kind exempts, any other kind does not).
    Both exemptions skip the task entirely, file or no file.
    """
    findings: list[Finding] = []
    for task in tasks:
        task_id = str(task.get("id") or "")
        disposition = task.get("analysis_disposition")
        if isinstance(disposition, dict) and disposition.get("kind") == "predates":
            continue
        # X1 (batch integration 2026-09-05): the ONE tier reader. Record-level
        # only — an analysis file's own `tier: cosmetic` cannot exempt the
        # record from owing the file (the file is what is being exempted);
        # `Cosmetic`/` exempt ` read as the tier they name (schema.tier owns
        # the spelling), a non-string reads as full.
        tier = _effective_tier(task)
        if tier in NO_FILE_TIERS:
            continue

        doc = analyses.get(task_id)
        if doc is None:
            if harness_dir is not None and (harness_dir / "tasks" / f"{task_id}.analysis.yaml").exists():
                continue  # exists but unloadable — load_ledger's record.* finding owns it
            if not (task.get("commits") or []) and task.get("status") in NO_COMMITS_OWES_NOTHING_STATUSES:
                continue  # changed nothing yet — owes nothing yet
            findings.append(
                Finding(
                    True,
                    "analysis.incomplete",
                    task_id,
                    f"no analysis file (.harness/tasks/{task_id}.analysis.yaml) — tier {tier!r} "
                    "requires one; write it with `python3 -m tools.harness.analysis new "
                    f"{task_id} --tier {tier}` (or set tier: exempt|cosmetic if no analysis is owed)",
                )
            )
            continue

        for lint_finding in lint_analysis(doc):
            findings.append(
                Finding(True, "analysis.incomplete", task_id, f"{lint_finding.code}: {lint_finding.message}")
            )
        for path in placeholder_paths(doc):
            findings.append(
                Finding(
                    True,
                    "analysis.placeholder",
                    task_id,
                    f"{path} still holds the skeleton {PLACEHOLDER_MARK} text — fill it in or remove it",
                )
            )
    return findings


def check_status_gate_entailment(
    tasks: list[dict[str, Any]], current_head: str | None, repo_root: Path = REPO_ROOT
) -> list[Finding]:
    """Status is derived from gate reality — see SCHEMA.yaml's entailment
    rule. `verified` and `complete` are both checked here: SCHEMA.yaml says
    `complete` requires everything `verified` requires PLUS a
    `reconciliation` block, so `complete` is a strict superset of
    `verified`'s obligations, not a separately-deferred concern. (An
    earlier version of this docstring deferred `complete`'s reconciliation
    requirement to "M6" — M6, retrieve.py --reconcile, landed long ago, so
    that deferral had gone stale and left every `complete` task's gates and
    reconciliation block unchecked. `gated` is still the honest
    intermediate state SCHEMA.yaml defines for "ran but not all pass", so
    it is still skipped here.)

    Delegates the actual pass/freshness judgment to
    tools/harness/_gate_provenance.gate_is_valid_pass (U2's shared module,
    also used by gate.py) rather than reimplementing it here. The two
    tools used to have independent notions of "valid" — gate.py accepted a
    minimally-forged pass, check.py demanded byte-exact head_sha equality
    — and that mismatch was itself a real hole: a `verified` promotion
    could never survive its own commit, so every task settled at `gated`
    forever, which is exactly the state gate.py's fail-closed check didn't
    scrutinize as hard. One implementation, imported twice, closes that."""
    findings: list[Finding] = []
    for task in tasks:
        status = task.get("status")
        if status not in ("verified", "complete"):
            continue
        tid = task.get("id", "?")
        gates = task.get("gates") or {}
        check_id = "entailment.verified" if status == "verified" else "entailment.complete"
        for gate_name in REQUIRED_GATES:
            ok, reason = gate_is_valid_pass(gate_name, gates.get(gate_name) or {}, current_head, repo_root)
            if not ok:
                findings.append(
                    Finding(
                        True,
                        check_id,
                        f"{tid}.{gate_name}",
                        f"status={status} requires a provenance-complete pass, but: {reason}",
                    )
                )
        if status == "complete" and not task.get("reconciliation"):
            findings.append(
                Finding(
                    True,
                    "entailment.complete_reconciliation",
                    tid,
                    "status=complete requires a reconciliation block (SCHEMA.yaml: "
                    "'check.py exits 1 on a complete task with no reconciliation block'), "
                    "but none is present",
                )
            )
    return findings


def check_gate_unprovenanced_pass(
    tasks: list[dict[str, Any]], current_head: str | None, repo_root: Path = REPO_ROOT
) -> list[Finding]:
    """The complementary half of entailment, and where the real hole was:
    check_status_gate_entailment above only validates gate provenance for
    tasks at `verified` — deliberately, since that's what SCHEMA.yaml's
    entailment rule is actually about. But a gate claiming `status: pass`
    is the SAME CLAIM regardless of what the task's overall status is, and
    nothing was checking it for `gated` tasks at all. That is not a
    hypothetical: TASK-0001 and TASK-0002 both carry six such gates in the
    live ledger right now — every gate on both tasks claims `status: pass`
    with zero of base_sha/head_sha/tree_clean/command/evidence_digest/
    reviewer/implementer set — and check.py reported 0 findings for them,
    because both tasks are `gated`, not `verified`. These are the
    historical records the whole rebuild exists to make trustworthy, not
    a constructed adversarial case.

    Runs over EVERY task regardless of status and flags any gate whose
    `status` is `pass` but which gate_is_valid_pass rejects. Distinct
    finding id from entailment.verified on purpose: this isn't "this
    task's declared status overclaims what its gates support" (that's
    entailment's job, and still fires separately for a `verified` task
    with a bad gate) — it's "this individual gate record asserts a pass
    that nothing backs," true independent of whatever status word sits
    next to it."""
    findings: list[Finding] = []
    for task in tasks:
        tid = task.get("id", "?")
        gates = task.get("gates") or {}
        for gate_name, gate in gates.items():
            if (gate or {}).get("status") != "pass":
                continue
            ok, reason = gate_is_valid_pass(gate_name, gate or {}, current_head, repo_root)
            if not ok:
                findings.append(
                    Finding(
                        True,
                        "gate.unprovenanced_pass",
                        f"{tid}.{gate_name}",
                        f"gate claims status: pass but is not a genuine pass: {reason}",
                    )
                )
    return findings


def check_attestation_allowlist(repo_root: Path = REPO_ROOT) -> list[Finding]:
    """Fix 01 (docs/harness-fixes/01-attestation-freshness.md): the
    allowlist that widens gate freshness beyond LEDGER_TASK_RECORD_RE is
    itself a trust surface — a pattern that could match code, tests, or
    the harness's own defining records would let an implementation commit
    look like attestation and quietly keep a stale gate looking fresh. So
    the allowlist gets checked mechanically, the same way everything else
    in this file does:

    - Missing, unreadable, malformed, or `version != 1` ->
      `attestation.allowlist_unloadable`, blocking. Freshness itself
      degrades to the floor-only behavior in that case (see
      _gate_provenance.load_attestation_allowlist) — this finding is what
      makes that degradation VISIBLE rather than a silent narrowing nobody
      notices.
    - Any declared pattern that matches one of
      _gate_provenance.FORBIDDEN_PROBE_PATHS ->
      `attestation.forbidden_pattern`, blocking, one finding per pattern.
      `load_attestation_allowlist` already excludes such a pattern from
      the effective allowlist (freshness never widens because of it); this
      finding is what makes the exclusion loud instead of a pattern that
      silently never does anything.
    """
    allowlist = load_attestation_allowlist(repo_root)
    findings: list[Finding] = []

    if not allowlist.loadable:
        findings.append(
            Finding(
                True,
                "attestation.allowlist_unloadable",
                str(ATTESTATION_PATHS_REL),
                f"{allowlist.error} — freshness falls back to the task-ledger floor only "
                "until this is fixed",
            )
        )

    for pattern, probe in allowlist.forbidden:
        findings.append(
            Finding(
                True,
                "attestation.forbidden_pattern",
                pattern,
                f"{ATTESTATION_PATHS_REL} declares {pattern!r}, which matches forbidden probe path "
                f"{probe!r} — a pattern that could match src/, tests/, tools/, frontend/src/, e2e/, "
                "migrations/, or the harness's own schema/risk/sanctioned-exceptions/attestation-paths "
                "files must never be treated as attestation-only. Excluded from the effective "
                "allowlist; remove or narrow it.",
            )
        )

    return findings


# --- 3. proof liveness -------------------------------------------------------


def _infer_proof_kind(command: str) -> str:
    """Best-effort fallback when `proof_kind` isn't recorded on the
    invariant yet (the field is new — see .harness/learned/README.md,
    backfill is U7's job). An explicit `proof_kind` always wins."""
    if "playwright" in command:
        return "browser"
    return "unit"


def _effective_proof_kind(inv: dict[str, Any]) -> str:
    """The ONE resolution of an invariant's proof kind: an explicit
    `proof_kind` wins, else it is inferred from proof.command. Every
    consumer in check.py (proof liveness, delegation, stale-memory's
    restamp caution) goes through here so the inference is never forked."""
    return str(inv.get("proof_kind") or _infer_proof_kind((inv.get("proof") or {}).get("command") or ""))


# Harness batch S1 (batch-plan D2): the proof kinds a caller may DELEGATE to
# another CI job, mapped to the job that actually proves them. The
# harness-check job has neither a compose Postgres nor Playwright, so
# re-running an infra/browser proof there can only be red; python-ci /
# test-and-typecheck runs the infra suite against the compose stack (the
# same environment gate.py's developer_loop runs against — CI wave [CI-A])
# and asserts no SKIPPED-BLOCKING, and harness-gate / browser-qa runs the
# Playwright suite. Fail-closed: this mapping IS the legal set — nothing
# else can be delegated, and delegation never stamps proof_status (see
# run_all / main).
DELEGATABLE_PROOF_KINDS: dict[str, str] = {
    "infra": "python-ci / test-and-typecheck",
    "browser": "harness-gate / browser-qa",
}

# The `proof.delegated` message, `.format(proof_kind=..., job=...)`. One
# definition so the CI parity test (P-CI) and any other consumer import the
# shape rather than retype it.
PROOF_DELEGATED_MESSAGE = "proof_kind={proof_kind} not run here — delegated to {job}"


class _AccumulateProofKinds(argparse.Action):
    """`--delegate-proof-kinds` may be repeated; every occurrence is UNIONED
    (argparse's `store` would keep only the last one, so
    `--delegate-proof-kinds infra --delegate-proof-kinds browser` silently
    un-delegated infra — batch integration R-D, S1 review NB-3). The
    `type=` function has already validated each token."""

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: Any,
        option_string: str | None = None,
    ) -> None:
        current = getattr(namespace, self.dest, None) or frozenset()
        setattr(namespace, self.dest, frozenset(current) | frozenset(values))


def parse_delegate_proof_kinds(raw: str) -> frozenset[str]:
    """argparse `type=` for --delegate-proof-kinds: a comma list whose every
    token must be a key of DELEGATABLE_PROOF_KINDS. Raises
    argparse.ArgumentTypeError (→ exit 2) on anything else, empty tokens
    included — a typo must never silently delegate nothing."""
    tokens = [t.strip() for t in raw.split(",")]
    legal = ", ".join(DELEGATABLE_PROOF_KINDS)
    for token in tokens:
        if token not in DELEGATABLE_PROOF_KINDS:
            raise argparse.ArgumentTypeError(
                f"illegal proof kind {token!r}: only {legal} may be delegated (each has a CI job that proves it)"
            )
    return frozenset(tokens)


def _infra_available(repo_root: Path) -> bool:
    """True if the compose Postgres service looks reachable. Best-effort: a
    missing docker binary or a stack that isn't up both count as
    unavailable, never as a silent pass."""
    rc, out = _run_shell("docker compose ps --status running postgres", repo_root)
    return rc == 0 and "postgres" in out


# The three per-runner collect+run dispatchers that used to live here
# (_collect_and_run_pytest, _collect_and_run_playwright, _run_generic) are
# gone as of fix 05 (docs/harness-fixes/05-proof-runner-outcomes.md §5):
# check_proof_liveness now calls tools.harness._proof_runner.run_proof
# directly, the same runner-agnostic entry point risk.py verify uses. The
# old proof_kind-based NOT-REPRODUCIBLE heuristic (browser/infra run_failed
# → proof.not_reproducible, everything else → proof.broken) is replaced by
# an outcome-based one: run_proof's ReasonCode already distinguishes "the
# environment this proof depends on is unavailable" (BLOCKED —
# infrastructure_unavailable / unrelated_suite_import_failed) from "this
# proof ran and genuinely failed" (FAIL) or "this proof could not even be
# collected/run" (ERROR) — see run_proof's docstring and OUTCOME_FOR_REASON
# for the authoritative mapping. See check_proof_liveness below.


def _invariant_path(harness_dir: Path, invariant_id: str) -> Path:
    return harness_dir / "learned" / "invariants" / f"{invariant_id}.yaml"


def _stamp_invariant(harness_dir: Path, invariant_id: str, **fields: Any) -> None:
    # Fix 07 §2: load_roundtrip/dump_roundtrip (not load_yaml/_dump_yaml) —
    # check.py --write owns only proof_status, last_verified*, stale*,
    # interpreter, python_version on an invariant record; `record.update`
    # mutates only those keys on the loaded CommentedMap, preserving every
    # comment/blank-line/quote-style on everything else (statement,
    # derived_from, severity, ...) — this is the fix for the comment-loss
    # gap flagged during fix05b's INV-QA-0002 repoint.
    path = _invariant_path(harness_dir, invariant_id)
    if not path.exists():
        return
    record = load_roundtrip(path)
    record.update(fields)
    dump_roundtrip(path, record)


def check_proof_liveness(
    harness_dir: Path,
    invariants: list[dict[str, Any]],
    current_head: str | None,
    *,
    write: bool,
    repo_root: Path = REPO_ROOT,
    delegate_proof_kinds: frozenset[str] = frozenset(),
) -> list[Finding]:
    findings: list[Finding] = []
    active_count = 0
    executed_count = 0
    for inv in invariants:
        if inv.get("state") != "ACTIVE":
            continue
        active_count += 1
        iid = inv.get("id", "?")
        proof = inv.get("proof") or {}
        path = proof.get("path")
        command = proof.get("command") or ""

        if not path or not (repo_root / path).exists():
            findings.append(Finding(True, "proof.dead_path", iid, f"proof.path {path!r} does not exist"))
            if write:
                _stamp_invariant(harness_dir, iid, proof_status="broken")
            continue

        proof_kind = _effective_proof_kind(inv)

        if proof_kind in delegate_proof_kinds:
            # S1 / D2: this caller has declared it cannot host this proof
            # kind and that another CI job proves it. Hand off EXECUTION
            # only — dead_path above still fires (a missing proof file is
            # a ledger defect observable from anywhere), and nothing is
            # stamped (run_all refuses write+delegation). Placed before the
            # infra-availability probe so a delegated infra proof does not
            # even shell out to docker. Non-blocking by design: the finding
            # is the audit trail that says WHICH job carries the proof.
            findings.append(
                Finding(
                    False,
                    "proof.delegated",
                    iid,
                    PROOF_DELEGATED_MESSAGE.format(proof_kind=proof_kind, job=DELEGATABLE_PROOF_KINDS[proof_kind]),
                )
            )
            continue

        if proof_kind == "infra" and not _infra_available(repo_root):
            findings.append(
                Finding(
                    True,
                    "proof.skipped_blocking",
                    iid,
                    "proof_kind=infra requires the compose Postgres service, which is "
                    "unavailable — SKIPPED-BLOCKING, not a silent pass",
                )
            )
            continue

        # `proof_kind` used to branch here for "static" and skip collect+run
        # entirely — "no runtime to collect/run, the path-exists check above
        # is the whole proof." That premise was wrong: every proof in this
        # repo, "static" or not, is a pytest test, which always has a
        # runtime. "static" describes what the proof ANALYSES (source, not
        # a running system) — it does not mean the proof needs no
        # execution. The bug made proof-liveness inert the moment all three
        # ACTIVE invariants were backfilled to proof_kind: static: check.py
        # ran in 0.12s and reported 0 findings regardless of whether the
        # underlying test passed, failed, or had every assertion replaced
        # with `pass` (the adversarial-review experiment that caught this).
        # `proof_kind` now affects ONLY environment gating (infra
        # availability, above) and the passing-restamp caution policy
        # below; which runner executes is decided by run_proof purely from
        # the proof's PATH (fix 05), and every branch that reaches this
        # point WILL execute something — see the executed_count assertion
        # after this loop, which exists specifically so a future branch
        # that reintroduces a silent skip fails loudly instead of quietly.
        # require_narrow=False: an invariant's proof is a whole universal
        # file by design (fix 05 §4), unlike risk.py verify's per-claim
        # narrowness requirement.
        run = run_proof(path, repo_root, require_narrow=False)
        executed_count += 1
        # HAR-005: run_proof always binds a pytest run to sys.executable
        # internally (see _proof_runner._run_pytest) — vitest/browser
        # proofs involve no Python interpreter at all, so interpreter
        # provenance is only meaningful, and only stamped, for pytest.
        interpreter = interpreter_provenance() if run.runner == "pytest" else None

        if run.outcome == Outcome.BLOCKED:
            # BLOCKED is the fix 05 replacement for the old proof_kind-based
            # NOT-REPRODUCIBLE heuristic: run_proof's ReasonCode already
            # says the environment this proof depends on is unavailable
            # (infrastructure_unavailable) or that a NEIGHBOUR file failed
            # to import (unrelated_suite_import_failed) — not that the
            # proof itself is broken. Distinct, blocking finding so it
            # can't be silently conflated with proof.broken (see
            # INV-QA-0001: the exact defect the migration-immutability
            # invariant was written for, recurring one level up — evidence
            # that describes a fixture/environment, not a commit).
            findings.append(
                Finding(True, "proof.blocked", iid, f"[{run.reason.value}] {run.detail}")
            )
            if write:
                _stamp_invariant(
                    harness_dir,
                    iid,
                    proof_status="blocked",
                    proof_reason=run.reason.value,
                    **(interpreter or {}),
                )
        elif run.outcome != Outcome.PASS:
            # FAIL (genuine assertion failure, an all-skipped run, or too
            # broad to trust) and ERROR (couldn't even be collected/run) are
            # both proof.broken — a skip is the test declining to verify
            # anything at all; it must never read as a pass just because
            # the runner exits 0 on an all-skipped run.
            findings.append(
                Finding(True, "proof.broken", iid, f"[{run.reason.value}] {run.detail}")
            )
            if write:
                # `interpreter`/`python_version` are stamped alongside
                # proof_status regardless of pass/fail here (HAR-005 item
                # 2): evidence that a proof failed under a specific
                # interpreter is as much execution-environment provenance
                # as evidence that it passed under one.
                _stamp_invariant(harness_dir, iid, proof_status="broken", **(interpreter or {}))
        elif write:
            # proof_status must not be a one-way latch. The mirror image of
            # "a record cannot falsely claim passing" is "a record cannot
            # truthfully return to passing" — both are the ledger
            # diverging from reality, and a permanently-stuck `broken`
            # trains people to ignore the field, the same way an
            # always-red gate gets deleted. So a proof that exists,
            # collects, selects >=1 test, and passes at HEAD is restamped
            # passing here.
            #
            # EXCEPTION: proof_kind browser/infra is not auto-cleared on a
            # single green run. INV-QA-0001 passed on one run and failed on
            # the next with no code change — that is exactly the
            # shared-state flakiness U8 is fixing, and a lucky green is not
            # evidence of reproducibility. Restamping to passing for these
            # kinds requires the proof to be reproducible in the first
            # place (U8's fixture-ownership fix), not a single successful
            # run here — so last_verified_sha still advances (this run did
            # pass, as of this commit), but proof_status is left for a
            # human, or a later run once the underlying flakiness is
            # actually fixed, to clear.
            # `interpreter`/`python_version` (HAR-005 item 2) record what
            # actually ran this proof, alongside last_verified_sha — the
            # execution-environment analogue of base_sha/tree_clean. Only
            # present when a pytest run was actually bound (run.runner ==
            # "pytest"); a vitest/browser-only proof has no interpreter to
            # report and stamps nothing extra.
            if proof_kind in ("browser", "infra"):
                _stamp_invariant(harness_dir, iid, last_verified_sha=current_head, **(interpreter or {}))
            else:
                _stamp_invariant(
                    harness_dir, iid, proof_status="passing", last_verified_sha=current_head, **(interpreter or {})
                )

    vacuous = _execution_non_vacuous_finding(active_count, executed_count, other_findings_present=bool(findings))
    if vacuous is not None:
        findings.append(vacuous)
    return findings


def _execution_non_vacuous_finding(
    active_count: int, executed_count: int, *, other_findings_present: bool
) -> Finding | None:
    """Non-vacuity of EXECUTION, not just of discovery (team-lead directive
    after the adversarial review found proof-liveness inert — the exact
    incident: all 3 ACTIVE invariants declared `proof_kind: static`, the
    now-deleted `static` branch skipped collect+run entirely and restamped
    `passing`, and check.py returned exit 0 with 0 findings in 0.12s
    regardless of whether the underlying test passed, failed, or had every
    assertion replaced with `pass`).

    Extracted as its own pure function specifically so this aggregate
    safety net is unit-testable on its own terms, without needing to
    reproduce (or re-break) the whole collect+run loop to exercise it.

    Defense in depth against a FUTURE version of the same bug: some new
    branch silently short-circuiting past execution while
    check_proof_liveness still returns as if it had checked something,
    with NOTHING to say why. Gated on `other_findings_present=False` on
    purpose: a dead_path or skipped_blocking record already produces its
    own loud, specific finding explaining exactly why nothing ran for THAT
    invariant — this check exists for the genuinely silent case, not to
    duplicate an explanation that already exists."""
    if active_count > 0 and executed_count == 0 and not other_findings_present:
        return Finding(
            True,
            "discovery.vacuous",
            "proof_liveness.execution",
            f"processed {active_count} ACTIVE invariant(s) but executed ZERO proof "
            "commands — a clean report with nothing actually run is not evidence "
            "anything is verified",
        )
    return None


# --- 4. quantification mismatch ---------------------------------------------


def check_quantification_mismatch(invariants: list[dict[str, Any]]) -> list[Finding]:
    """`quantification: per-instance` next to a universally-phrased
    `statement` is a direct signal the proof is weaker than the claim — see
    .harness/learned/README.md's `quantification` section. Heuristic: a
    statement using must/always/every/any/all reads as a system-wide
    property regardless of how narrow the actual proof is.

    Remediation wording matters, not just detection: the first version of
    this message listed narrowing the statement before strengthening the
    proof, and U7 took that first-listed advice literally — narrowing
    INV-SEC-0001 from "session tokens MUST be signed and verified
    server-side" into a description of what one module happens to do,
    explicitly noting it was "not proven as a system-wide property." That
    is the third time in this project a piece of tooling or memory
    generated the exact defect it existed to prevent (after
    add-api-route.md's per-call-connection rule producing the publish
    read/write-on-different-connections bug). Guidance is not neutral —
    the remedy it lists first is the remedy people take. So: strengthening
    the proof is always listed first and by itself for `severity: critical`
    invariants (narrowing a critical security/safety requirement to match
    current evidence is never offered as an option), and strengthening is
    still listed first for everything else, with narrowing framed as
    conditional on a genuine overclaim, not a routine alternative."""
    findings: list[Finding] = []
    for inv in invariants:
        if inv.get("quantification") != "per-instance":
            continue
        statement = (inv.get("statement") or "").strip()
        if not UNIVERSAL_MARKERS.search(statement):
            continue
        iid = inv.get("id", "?")
        if inv.get("severity") == "critical":
            remedy = (
                "write a universal proof that ranges over every instance. Do NOT narrow "
                "the statement: this is a critical requirement, and lowering the claim to "
                "fit the evidence removes the requirement from the ledger."
            )
        else:
            remedy = (
                "strengthen the proof to a universal check first. Only if the statement "
                "genuinely overclaims what the invariant was ever meant to require, correct "
                "the wording instead — and say so explicitly in the commit that does it."
            )
        findings.append(
            Finding(
                True,
                "quantification.mismatch",
                iid,
                f"quantification: per-instance but statement reads as a universal property — {remedy}",
            )
        )
    return findings


# --- 5. evals/README.yaml drift ----------------------------------------------


def compute_expected_evals(
    invariants: list[dict[str, Any]], existing_by_id: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    """The generated view: `location`/`status` always come from the
    invariant record (that's the load-bearing part this check enforces);
    `proves` is free-form authored prose, carried over unchanged from
    whatever's already on disk (or the statement itself, for a brand-new
    invariant with no existing entry)."""
    expected = []
    for inv in sorted(invariants, key=lambda i: i.get("id", "")):
        iid = inv.get("id", "")
        existing = existing_by_id.get(iid, {})
        expected.append(
            {
                "invariant": iid,
                "proves": existing.get("proves") or (inv.get("statement") or "").strip(),
                "location": (inv.get("proof") or {}).get("path"),
                "status": inv.get("proof_status"),
            }
        )
    return expected


def check_evals_drift(harness_dir: Path, invariants: list[dict[str, Any]]) -> list[Finding]:
    findings: list[Finding] = []
    evals_path = harness_dir / "learned" / "evals" / "README.yaml"
    if not evals_path.exists():
        return [Finding(True, "evals.missing", "evals/README.yaml", "does not exist")]

    disk = load_yaml(evals_path)
    disk_evals = disk.get("evals") or []
    existing_by_id = {e.get("invariant"): e for e in disk_evals}
    expected_by_id = {
        e["invariant"]: e for e in compute_expected_evals(invariants, existing_by_id)
    }

    disk_ids = set(existing_by_id)
    expected_ids = set(expected_by_id)

    for missing in sorted(expected_ids - disk_ids):
        findings.append(
            Finding(True, "evals.drift", missing, "invariant has no evals/README.yaml entry")
        )
    for extra in sorted(disk_ids - expected_ids):
        findings.append(
            Finding(True, "evals.drift", extra, "evals/README.yaml entry has no matching invariant record")
        )
    for iid in sorted(disk_ids & expected_ids):
        disk_entry, exp_entry = existing_by_id[iid], expected_by_id[iid]
        diffs = []
        if disk_entry.get("location") != exp_entry["location"]:
            diffs.append(
                f"location: README.yaml={disk_entry.get('location')!r} vs "
                f"invariant.proof.path={exp_entry['location']!r}"
            )
        if disk_entry.get("status") != exp_entry["status"]:
            diffs.append(
                f"status: README.yaml={disk_entry.get('status')!r} vs "
                f"invariant.proof_status={exp_entry['status']!r}"
            )
        if diffs:
            findings.append(Finding(True, "evals.drift", iid, "; ".join(diffs)))
    return findings


def emit_evals_readme(harness_dir: Path, invariants: list[dict[str, Any]]) -> None:
    """Regenerate evals/README.yaml from the invariant records. Only called
    under --write."""
    evals_path = harness_dir / "learned" / "evals" / "README.yaml"
    existing = load_yaml(evals_path) if evals_path.exists() else {}
    existing_by_id = {e.get("invariant"): e for e in (existing.get("evals") or [])}
    today = datetime.now(timezone.utc).date().isoformat()
    data = {
        "evals": compute_expected_evals(invariants, existing_by_id),
        "created_at": existing.get("created_at", today),
        "last_verified": today,
    }
    evals_path.parent.mkdir(parents=True, exist_ok=True)
    _dump_yaml(evals_path, data)


# --- 6. stale memory ----------------------------------------------------------


def check_stale_memory(
    invariants: list[dict[str, Any]],
    repo_root: Path = REPO_ROOT,
    *,
    harness_dir: Path | None = None,
    write: bool = False,
) -> list[Finding]:
    """Informational, not blocking: `last_verified_sha` on an invariant
    whose proof file has changed since that sha is flagged `stale` so
    retrieval (a later unit) can withhold it — the record itself is never
    deleted or rewritten here (other than the `stale`/`stale_reason` flag
    itself under --write). retrieve.py (U4) withholds a record on ANY of
    `stale: true`, `proof_status: broken`, or `state: STALE` — this check
    writes the first.

    `stale` must not be a one-way latch, the same class of bug as
    `proof_status` getting stuck on `broken` (see check_proof_liveness):
    U7 hit it concretely repointing INV-SEC-0001's proof — a genuinely
    current record stayed `stale: true` until it was hand-cleared, because
    nothing ever wrote `stale: false` back. So under --write, a record
    found NOT stale here has its `stale`/`stale_reason` cleared if they
    were previously set.

    Caution mirrored from proof_status: for proof_kind browser/infra,
    "the proof file hasn't changed" is not by itself evidence the proof is
    trustworthy — these kinds can flap pass/fail with no code change (see
    INV-QA-0001). Only auto-clear `stale` for these kinds when the
    invariant's OWN proof_status also currently reads `passing` (i.e. this
    same run — or the ordering fix in run_all() that reloads invariants
    after check_proof_liveness's restamp — has already established the
    proof is not just unchanged but actually verified).

    A `last_verified_sha` that doesn't resolve in this repo (forged,
    hand-typed, or garbage — a MEDIUM finding from the adversarial review)
    is a THIRD outcome, distinct from both "confirmed unchanged" and
    "confirmed changed": `git diff <bad-sha> HEAD` exits nonzero, and the
    original code silently treated any non-("changed") outcome as "not
    stale," which (after the auto-clear fix above) would have actively
    CLEARED `stale` on unverifiable input — the exact opposite of caution.
    An unresolvable sha can never confirm currency, so it's reported as its
    own blocking finding and never used to clear or set `stale`."""
    findings: list[Finding] = []
    for inv in invariants:
        sha = inv.get("last_verified_sha")
        path = (inv.get("proof") or {}).get("path")
        if not sha or not path:
            continue
        iid = inv.get("id", "?")
        rc, out = _run_shell(f"git diff --name-only {sha} HEAD -- {path}", repo_root)
        if rc != 0:
            findings.append(
                Finding(
                    True,
                    "memory.unverifiable_sha",
                    iid,
                    f"last_verified_sha={sha!r} does not resolve in this repo (git diff "
                    f"exit {rc}) — cannot confirm currency, not treating unresolvable input "
                    "as either stale or current",
                )
            )
            continue
        if out.strip():
            reason = f"{path} changed since last_verified_sha={sha}; stale, withheld from retrieval until re-verified"
            findings.append(Finding(False, "memory.stale", iid, reason))
            if write and harness_dir is not None:
                _stamp_invariant(harness_dir, iid, stale=True, stale_reason=reason)
        elif write and harness_dir is not None and inv.get("stale") is True:
            proof_kind = _effective_proof_kind(inv)
            if proof_kind in ("browser", "infra") and inv.get("proof_status") != "passing":
                continue
            _stamp_invariant(harness_dir, iid, stale=False, stale_reason=None)
    return findings


# --- discovery categories (fix 02, docs/harness-fixes/02-discovery-categories.md) -----


def _canonical_categories() -> dict[str, Any]:
    """CANONICAL_CATEGORIES lives in tests/invariants/_discovery.py (fix 02
    §1) — the discovery registry check.py validates the declaration and
    coverage of, never reimplements. Imported lazily (function-local, not
    module-level) so a syntax error or missing dependency in the test tree
    surfaces as a clear finding from the caller, not an import crash at
    `tools.harness.check` module load."""
    from tests.invariants._discovery import CANONICAL_CATEGORIES

    return CANONICAL_CATEGORIES


def check_discovery_declaration(harness_dir: Path, repo_root: Path = REPO_ROOT) -> list[Finding]:
    """Fix 02 §2: every key in CANONICAL_CATEGORIES must appear, exactly
    once, in `.harness/learned/repo-model/index.yaml`'s `discovery_categories`
    block. A category with no declaration is invisible to
    check_discovery_coverage below — `discovery.category_undeclared` closes
    that hole. A declared key outside CANONICAL_CATEGORIES is either a typo
    or a category nobody implemented discovery for — `discovery.category_
    unknown` catches both, the same failure mode as an invariant's `covers`
    naming something that doesn't exist (see check_discovery_coverage)."""
    categories = _canonical_categories()
    index_path = harness_dir / "learned" / "repo-model" / "index.yaml"
    if not index_path.exists():
        return [
            Finding(
                True,
                "discovery.category_undeclared",
                "discovery_categories",
                f"{index_path} does not exist — no discovery_categories declaration at all",
            )
        ]

    data = load_yaml(index_path)
    declared = data.get("discovery_categories") or {}
    findings: list[Finding] = []

    for category in categories:
        if category not in declared:
            findings.append(
                Finding(
                    True,
                    "discovery.category_undeclared",
                    category,
                    "missing from discovery_categories in .harness/learned/repo-model/index.yaml",
                )
            )
    for category in declared:
        if category not in categories:
            findings.append(
                Finding(
                    True,
                    "discovery.category_unknown",
                    category,
                    "declared in discovery_categories but is not a key in "
                    "tests.invariants._discovery.CANONICAL_CATEGORIES",
                )
            )
    return findings


def check_discovery_coverage(
    invariants: list[dict[str, Any]], harness_dir: Path, repo_root: Path = REPO_ROOT
) -> list[Finding]:
    """Fix 02 §3: every `present: true` category needs an ACTIVE invariant
    naming it in `covers`, or the category's universal claim is unenforced
    — `discovery.uncovered_category`. An invariant's `covers` naming a
    category outside CANONICAL_CATEGORIES is the coverage-side twin of
    check_discovery_declaration's unknown-key finding — same id,
    `discovery.category_unknown`, because it's the same defect: something
    that isn't a real category. `covers` naming a category that IS real but
    declared `present: false` is `discovery.covers_absent_category` — a
    proof over an empty set proves nothing.

    Silent no-op if the declaration itself is missing/broken —
    check_discovery_declaration already reports that; this function isn't
    the one that should also flag it."""
    categories = _canonical_categories()
    index_path = harness_dir / "learned" / "repo-model" / "index.yaml"
    if not index_path.exists():
        return []

    data = load_yaml(index_path)
    declared = data.get("discovery_categories") or {}
    findings: list[Finding] = []
    covered: set[str] = set()

    for inv in invariants:
        if inv.get("state") != "ACTIVE":
            continue
        iid = inv.get("id", "?")
        for category in inv.get("covers") or []:
            if category not in categories:
                findings.append(
                    Finding(True, "discovery.category_unknown", f"{iid}.covers", f"names unknown category {category!r}")
                )
                continue
            entry = declared.get(category) or {}
            if entry.get("present") is not True:
                findings.append(
                    Finding(
                        True,
                        "discovery.covers_absent_category",
                        f"{iid}.covers",
                        f"covers {category!r}, but discovery_categories.{category}.present is not true "
                        "— a proof over an empty set proves nothing",
                    )
                )
                continue
            covered.add(category)

    for category, entry in declared.items():
        if category not in categories:
            continue  # already reported by check_discovery_declaration
        if (entry or {}).get("present") is True and category not in covered:
            findings.append(
                Finding(
                    True,
                    "discovery.uncovered_category",
                    category,
                    "present: true with no ACTIVE invariant listing it in covers",
                )
            )
    return findings


# --- non-vacuity of discovery ------------------------------------------------


def check_discovery_non_vacuous(
    tasks: list[dict[str, Any]],
    invariants: list[dict[str, Any]],
    pointers: tuple[tuple[str, str], ...],
) -> list[Finding]:
    """Every discovery step above ranges over whatever load_tasks() /
    load_invariants() / the doc-pointer registry happen to return — and a
    check that ranges over zero records reports "no violations found"
    indistinguishably from a genuinely clean ledger. That is precisely the
    shape of the defect this whole unit exists to close: INV-DB-0001's own
    history is check_revisions returning `(mutated, new)`, the test
    destructuring it as `mutated, _new` and discarding the coverage half —
    so the migration-immutability invariant read as enforced across four
    slices while the tenancy schema sat editable in place. A validator that
    silently finds nothing is worse than no validator: it suppresses the
    investigation that would have found the real problem. So a discovery
    step returning zero records is a hard FAIL here, independent of and
    prior to whatever that step concludes."""
    findings: list[Finding] = []
    if not tasks:
        findings.append(
            Finding(
                True,
                "discovery.vacuous",
                "tasks",
                "discovered 0 TASK-*.yaml records under .harness/tasks/ — a clean report "
                "over zero records is not evidence of a clean ledger",
            )
        )
    if not invariants:
        findings.append(
            Finding(
                True,
                "discovery.vacuous",
                "invariants",
                "discovered 0 INV-*.yaml records under .harness/learned/invariants/ — proof "
                "liveness checked nothing",
            )
        )
    elif not any(inv.get("state") == "ACTIVE" for inv in invariants):
        findings.append(
            Finding(
                True,
                "discovery.vacuous",
                "invariants.active",
                "invariant records exist but none are state: ACTIVE — proof liveness (check 3) "
                "ranged over zero records",
            )
        )
    if not pointers:
        findings.append(
            Finding(
                True,
                "discovery.vacuous",
                "doc_pointers",
                "the authoritative doc-pointer registry is empty — the doc-pointer check would "
                "trivially pass with nothing to check",
            )
        )
    return findings


# --- 7. doc pointers -----------------------------------------------------------


def check_doc_pointers(
    repo_root: Path = REPO_ROOT,
    pointers: tuple[tuple[str, str], ...] = AUTHORITATIVE_DOC_POINTERS,
) -> list[Finding]:
    findings: list[Finding] = []
    for source, rel_path in pointers:
        if not (repo_root / rel_path).exists():
            findings.append(
                Finding(True, "doc.pointer", rel_path, f"named as authoritative by {source}, but does not exist on disk")
            )
    return findings


# --- 8. kickoff/ledger contradiction -------------------------------------------


# Statuses kickoff.yaml has used, or is documented as using, to mean "this
# phase has not started yet." f9ff680 renamed the live vocabulary from
# "next" to "not-started"/"in-progress"/"complete" without check.py's own
# match condition being updated to follow — the check went dead against
# live data (a MEDIUM finding from the adversarial review): it would never
# fire again no matter what kickoff.yaml said, because no phase can carry
# the literal string "next" any more. Match on the SET of not-started
# spellings, not one literal, so a future vocabulary rename doesn't quietly
# repeat this.
NOT_STARTED_STATUSES = frozenset({"next", "not-started"})


def check_kickoff_consistency(
    kickoff: dict[str, Any], tasks: list[dict[str, Any]]
) -> list[Finding]:
    """Derive each phase's activity from the task ledger's gate results
    (not from `status`, which may itself be schema-invalid — see
    check_schema_conformance) and compare against kickoff.yaml's
    hand-written phase status. kickoff.py surfaces this as a blocking
    banner; it stays read-only (see tools/harness/kickoff.py) — the fix is
    derive-and-compare, not making it a writer."""
    findings: list[Finding] = []
    for phase in kickoff.get("phases") or []:
        phase_id = phase.get("id")
        phase_status = phase.get("status")
        phase_tasks = [t for t in tasks if t.get("phase") == phase_id]
        passing_task_ids = [
            t.get("id")
            for t in phase_tasks
            if any((t.get("gates") or {}).get(g, {}).get("status") == "pass" for g in REQUIRED_GATES)
        ]
        if phase_status in NOT_STARTED_STATUSES and passing_task_ids:
            findings.append(
                Finding(
                    True,
                    "kickoff.contradiction",
                    f"phase {phase_id}",
                    f"kickoff.yaml marks phase {phase_id} as {phase_status!r} (not started) "
                    f"but task(s) {passing_task_ids} in that phase already have a passing gate",
                )
            )
    return findings


# --- fix 16 U7: defect analyses — reproduction nodeid + forced full tier -------

# A RED commit, as this repo has actually written them (every defect task's
# history: `harness(TASK-0006-A): RED — …`, `harness(TASK-0007): RED — …`,
# `test(frontend): RED — …`, and fix-doc commits `harness(fix04): RED — …`):
# the word RED opens the subject, after an OPTIONAL conventional-commit
# prefix `type(scope): `. Nothing else in tools/ classified RED before this
# (check_commit_anchors orders commits, it does not name them), so this is
# the single definition — S8's commits-chain derivation should reuse it
# rather than grow a second regex. `\b` keeps REDIRECT/REDO out; a RED
# mentioned mid-subject (`GREEN — makes the RED test pass`) is not a RED
# commit.
_RED_SUBJECT_RE = re.compile(r"^(?:[\w./-]+(?:\([^)]*\))?:\s*)?RED\b")


def _is_red_subject(subject: str) -> bool:
    return bool(_RED_SUBJECT_RE.match(subject.strip()))


def _commit_subject(sha: str, repo_root: Path) -> str:
    rc, out = _run_shell(f"git log -1 --format=%s {sha}", repo_root)
    return out.strip() if rc == 0 else ""


def _red_commits(task: dict[str, Any], repo_root: Path) -> list[str]:
    """Every `commits:` entry of the task whose subject is RED-classified,
    in recorded order, resolved to full shas. Unresolvable entries are
    skipped here — check_commit_anchors already reports those."""
    reds: list[str] = []
    for entry in task.get("commits") or []:
        full = _resolve_commit(entry, repo_root)
        if full is not None and _is_red_subject(_commit_subject(full, repo_root)):
            reds.append(full)
    return reds


# `path::[Class::]test_name[params]` — the last `::` segment, minus any
# pytest parametrize suffix, is the function whose `def` must exist.
_NODEID_PARAM_SUFFIX_RE = re.compile(r"\[.*\]$")


def _nodeid_def_present_at(sha: str, nodeid: str, repo_root: Path) -> tuple[bool, str]:
    """Static resolution of a pytest nodeid at one commit: `(True, "")`
    when `git show <sha>:<path>` succeeds AND the content contains a
    `def <test_name>(` (sync or async, any indentation — class-based
    tests qualify), else `(False, <why>)`. Never executes the test:
    check.py must stay a reader of history, not a runner of it."""
    path = _proof_file(nodeid)
    tail = _proof_nodeid(nodeid)
    if not tail:
        return False, f"{nodeid!r} carries no `::test_name` segment"
    # Strip the parametrize suffix BEFORE splitting on `::` — a param id may
    # itself contain `::` (`test_ok[a::b]`), which would otherwise resolve
    # to the function name `b]`.
    test_name = _NODEID_PARAM_SUFFIX_RE.sub("", tail).split("::")[-1].strip()
    if not test_name:
        return False, f"{nodeid!r} carries no `::test_name` segment"
    rc, content = _run_shell(f"git show {sha}:{shlex.quote(path)}", repo_root)
    if rc != 0:
        return False, f"{path} does not exist at {sha[:12]}"
    if not re.search(rf"^\s*(?:async\s+)?def\s+{re.escape(test_name)}\s*\(", content, re.MULTILINE):
        return False, f"{path} at {sha[:12]} defines no `def {test_name}`"
    return True, ""


def check_analysis_defects(
    tasks: list[dict[str, Any]], harness_dir: Path, *, repo_root: Path = REPO_ROOT
) -> list[Finding]:
    """Fix 16 U7 (docs/harness-fixes/16-analysis-before-change.md §5): a
    `kind: defect` analysis is only evidence that the defect was
    REPRODUCED before it was fixed if `why.reproduction` names a test that
    really existed at a RED commit of the task. One blocking finding:

      analysis.reproduction_missing  - `why.reproduction` absent/blank; or
                                       the task has commits but none is
                                       RED-classified (`_is_red_subject`);
                                       or the nodeid does not resolve
                                       (`_nodeid_def_present_at`) at ANY
                                       RED commit of the task. "Any",
                                       deliberately: a multi-slice defect
                                       (TASK-0006: three RED/GREEN pairs)
                                       has no single "the RED sha", and
                                       the reproduction legitimately lives
                                       in whichever slice reproduced it.

    (A defect declared below `full` is `analysis.tier_understated` — emitted
    ONLY by `check_analysis_tier_understated` since batch integration R-B.
    `analysis_disposition.kind: predates` silences that; the reproduction
    rule here is NOT silenced by it: a static fact about the commits, not
    about attestation timing.)

    Tasks without an analysis file, or whose analysis is not `kind:
    defect`, are not checked. A task with no commits yet (proposed) gets
    only the blank-field check — there is nothing to resolve against."""
    findings: list[Finding] = []
    tasks_dir = harness_dir / "tasks"
    for task in tasks:
        tid = str(task.get("id", "?"))
        analysis_path = tasks_dir / f"{tid}.analysis.yaml"
        if not analysis_path.exists():
            continue
        try:
            analysis = load_yaml(analysis_path)
        except Exception:  # noqa: BLE001 — load_ledger owns this file's parse failure
            # load_ledger has ALREADY reported this file as record.duplicate_key /
            # record.unparseable (its own `except Exception`); a re-reader must
            # honour that contract — a finding, never a traceback — and the
            # parser's own exception classes are not ValueError subclasses.
            continue
        if analysis.get("kind") != "defect":
            continue
        # `why:` written as a scalar/list is a shape defect of the record, not a
        # reason to abort run_all: it simply carries no reproduction.
        why_raw = analysis.get("why")
        why: dict[str, Any] = why_raw if isinstance(why_raw, dict) else {}

        reproduction = why.get("reproduction")
        if not isinstance(reproduction, str) or not reproduction.strip():
            shape = (
                f"why is not a mapping ({type(why_raw).__name__})"
                if why_raw is not None and not isinstance(why_raw, dict)
                else "why.reproduction is absent/blank"
            )
            findings.append(
                Finding(
                    True,
                    "analysis.reproduction_missing",
                    tid,
                    f"kind: defect but {shape} — the RED test nodeid that "
                    "reproduced the defect must be recorded under why.reproduction",
                )
            )
            continue
        nodeid = reproduction.strip()

        if not (task.get("commits") or []):
            continue
        reds = _red_commits(task, repo_root)
        if not reds:
            findings.append(
                Finding(
                    True,
                    "analysis.reproduction_missing",
                    tid,
                    f"why.reproduction={nodeid!r} but no RED-classified commit among the task's "
                    "commits (subject must open with `RED` after an optional `type(scope):` prefix) "
                    "— nothing to resolve the reproduction against",
                )
            )
            continue
        reasons: list[str] = []
        for sha in reds:
            ok, reason = _nodeid_def_present_at(sha, nodeid, repo_root)
            if ok:
                break
            reasons.append(reason)
        else:
            findings.append(
                Finding(
                    True,
                    "analysis.reproduction_missing",
                    tid,
                    f"why.reproduction={nodeid!r} does not resolve at any RED commit of the task: "
                    + "; ".join(reasons),
                )
            )
    return findings


# --- orchestration -------------------------------------------------------------


def run_all(
    harness_dir: Path = DEFAULT_HARNESS_DIR,
    *,
    write: bool = False,
    repo_root: Path = REPO_ROOT,
    doc_pointers: tuple[tuple[str, str], ...] = AUTHORITATIVE_DOC_POINTERS,
    delegate_proof_kinds: frozenset[str] = frozenset(),
) -> list[Finding]:
    if write and delegate_proof_kinds:
        # Enforced at the engine boundary, not only in argparse:
        # tools/controlplane and tests call run_all directly. A delegated
        # proof was not run here, so nothing here may claim to know its
        # proof_status.
        raise ValueError(
            "--delegate-proof-kinds cannot be combined with --write: a delegated proof is not run "
            "here, so this run must never stamp its proof_status"
        )
    unknown = delegate_proof_kinds - DELEGATABLE_PROOF_KINDS.keys()
    if unknown:
        raise ValueError(f"illegal delegated proof kind(s) {sorted(unknown)}: only {sorted(DELEGATABLE_PROOF_KINDS)}")
    # Fix 03 §6: one call, per-file error handling — a corrupt file anywhere
    # under .harness/ becomes a finding (below) instead of aborting every
    # other check. Replaces the old load_yaml(SCHEMA.yaml) / load_tasks /
    # load_invariants / load_yaml(kickoff.yaml) sequence, which raised on
    # the first bad file before any check ran.
    ledger, strict_findings = load_ledger(harness_dir)
    schema = ledger["schema"]
    tasks = ledger["tasks"]
    invariants = ledger["invariants"]
    kickoff = ledger["kickoff"]
    current_head = _current_head_sha(repo_root)

    findings: list[Finding] = []
    findings += check_discovery_non_vacuous(tasks, invariants, doc_pointers)
    # Before schema conformance, deliberately: a duplicated key is invisible
    # to every check downstream of a plain load, because by then the losing
    # block has already been discarded.
    findings += strict_findings
    findings += check_schema_conformance(schema, tasks)
    findings += check_analysis_completeness(tasks, ledger["analyses"], harness_dir)
    findings += check_commit_anchors(tasks, current_head, repo_root=repo_root)
    findings += check_commit_chain(tasks, repo_root=repo_root)
    # Fix 16 (analysis-before-change) — after commit anchors, deliberately:
    # these rules skip a task whose `commits:` fix 04 already refused, so
    # the anchors findings are the ones that explain the silence.
    findings += check_analysis_attested_before_impl(tasks, harness_dir, repo_root=repo_root)
    findings += check_analysis_sites_touched(tasks, harness_dir, repo_root=repo_root)
    findings += check_predicted_files_drift(tasks, harness_dir)
    findings += check_analysis_defects(tasks, harness_dir, repo_root=repo_root)
    findings += check_analysis_tier_understated(tasks, harness_dir, repo_root=repo_root)
    findings += check_status_gate_entailment(tasks, current_head, repo_root=repo_root)
    findings += check_gate_unprovenanced_pass(tasks, current_head, repo_root=repo_root)
    findings += check_attestation_allowlist(repo_root=repo_root)
    findings += check_discovery_declaration(harness_dir, repo_root=repo_root)
    findings += check_discovery_coverage(invariants, harness_dir, repo_root=repo_root)
    findings += check_proof_command_hermetic(invariants)
    findings += check_proof_liveness(
        harness_dir,
        invariants,
        current_head,
        write=write,
        repo_root=repo_root,
        delegate_proof_kinds=delegate_proof_kinds,
    )

    if write:
        # Ordering artifact (team-lead finding): check_proof_liveness may
        # have just restamped proof_status/last_verified_sha on disk.
        # Every check below reads invariant fields proof_liveness can
        # mutate — evaluating them against the PRE-write snapshot loaded
        # above would judge a record against values already superseded in
        # this same pass (e.g. stale-memory computing staleness from a
        # last_verified_sha that was stale when read but has since been
        # advanced, or evals-drift comparing against a pre-restamp
        # proof_status). Reload so every remaining check sees what's
        # actually on disk right now.
        invariants = load_invariants(harness_dir)

    findings += check_quantification_mismatch(invariants)
    findings += check_evals_drift(harness_dir, invariants)
    findings += check_stale_memory(invariants, repo_root=repo_root, harness_dir=harness_dir, write=write)
    findings += check_doc_pointers(repo_root=repo_root, pointers=doc_pointers)
    findings += check_kickoff_consistency(kickoff, tasks)
    findings += check_record_id_mismatch(harness_dir)
    findings += check_proof_ids_mismatch(harness_dir, repo_root=repo_root)
    # Fix 09: check_sanctioned_exceptions_shape's version/malformed-entry
    # findings are real findings like any other, so they go through
    # apply_sanctioned_exceptions below too (a sanctioned.malformed finding
    # could theoretically itself be sanctioned — unlikely, but there is no
    # reason to special-case it out of the same mechanism). check_
    # limitations' output is NEVER downgradeable by apply_sanctioned_
    # exceptions below (its keys are (check_id, record) = ("limitation.*",
    # LIM-NNNN), never present in the exceptions list, which sanctions
    # (check_id, record) pairs from OTHER checks) — a known limitation is
    # already its own disposition; letting it also be silenced via
    # `exceptions` would be two unrelated forgiveness mechanisms for the
    # same fact.
    # Both functions independently call _load_disposition_ledger and both
    # return its sanctioned.version finding when the file's version is
    # wrong — deliberately, so each is standalone-complete for its own
    # unit tests (test_limits_ledger.py calls check_limitations alone and
    # expects the version finding present). Here, where both run in the
    # same pass, that would print the identical FAIL line twice; dedupe
    # rather than special-casing one function to omit it.
    limits_findings = check_sanctioned_exceptions_shape(repo_root=repo_root) + check_limitations(
        kickoff, repo_root=repo_root
    )
    seen_limits: set[tuple[bool, str, str, str]] = set()
    for f in limits_findings:
        key = (f.blocking, f.check_id, f.record, f.message)
        if key not in seen_limits:
            seen_limits.add(key)
            findings.append(f)

    # LAST, and by construction: this one judges the other findings, so it
    # needs the complete set. It is the property that used to live in
    # tests/harness/test_check.py and put a ledger-reading assertion inside
    # the pytest suite the developer_loop gate runs.
    findings = apply_sanctioned_exceptions(findings, load_sanctioned_exceptions(repo_root))

    if write:
        # Re-read once more: check_stale_memory may have just cleared or
        # set stale/stale_reason above (on top of proof_liveness's earlier
        # restamp), and the emitted evals file should reflect the latest
        # on-disk state even though stale/stale_reason aren't fields it
        # emits — this stays cheap and keeps "reload before the next
        # consumer" a consistent rule rather than an exception for the
        # last step.
        invariants = load_invariants(harness_dir)
        emit_evals_readme(harness_dir, invariants)

    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--harness-dir", type=Path, default=DEFAULT_HARNESS_DIR, help="Path to the .harness directory."
    )
    parser.add_argument(
        "--write",
        action="store_true",
        help="Persist last_verified_sha / proof_status: broken stamps and regenerate "
        "evals/README.yaml. Off by default so a plain run never collides with a "
        "concurrent agent editing the same .harness/ records.",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=REPO_ROOT,
        help="Repo root proof.command/doc pointers resolve against (default: this repo). "
        "Exists mainly so tests can point check.py at a fixture tree.",
    )
    parser.add_argument(
        "--delegate-proof-kinds",
        type=parse_delegate_proof_kinds,
        action=_AccumulateProofKinds,
        default=frozenset(),
        metavar="KINDS",
        help="Comma list of proof kinds NOT to run here because another CI job proves them "
        f"({'; '.join(f'{k} -> {v}' for k, v in DELEGATABLE_PROOF_KINDS.items())}). Each delegated "
        "invariant emits a non-blocking proof.delegated finding naming that job. Only these kinds "
        "are legal; may be repeated (occurrences accumulate); incompatible with --write.",
    )
    args = parser.parse_args(argv)

    if args.write and args.delegate_proof_kinds:
        # parser.error → exit 2, before run_all's own ValueError (which main
        # would otherwise report as exit 1 — a ledger-load failure code).
        parser.error(
            "--delegate-proof-kinds cannot be combined with --write: delegation must never stamp "
            "proof_status for a proof this run did not execute"
        )

    try:
        findings = run_all(
            args.harness_dir,
            write=args.write,
            repo_root=args.repo_root,
            delegate_proof_kinds=args.delegate_proof_kinds,
        )
    except (FileNotFoundError, ValueError) as exc:
        print(f"check.py: could not load the ledger: {exc}", file=sys.stderr)
        return 1

    blocking = [f for f in findings if f.blocking]
    warnings = [f for f in findings if not f.blocking]

    for finding in findings:
        print(finding)
    print()
    print(f"{len(blocking)} blocking finding(s), {len(warnings)} warning(s)")

    return 1 if blocking else 0


if __name__ == "__main__":
    raise SystemExit(main())
