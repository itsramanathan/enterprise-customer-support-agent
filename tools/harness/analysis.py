"""Analysis-before-change: `new` / `lint` / `sync` over per-task
`.harness/tasks/TASK-NNNN.analysis.yaml` records (fix 16 U1,
docs/harness-fixes/16-analysis-before-change.md, schema in
`.harness/tasks/ANALYSIS-SCHEMA.yaml`).

    python3 -m tools.harness.analysis new TASK-0004 --tier full --kind feature
    python3 -m tools.harness.analysis lint TASK-0004
    python3 -m tools.harness.analysis sync TASK-0004 [--dry-run]

The harness proves code was tested and reviewed; it does not prove anyone
understood WHY a change was needed or WHERE ELSE the same change belongs
before the first line was written. This module is the write/lint/derive
surface for that record — the mechanical entailment (a task's first
non-attestation commit refused without a complete, attested analysis; a
task's commits must touch every declared in-scope site) is check.py's job
in later units (U2-U5), not this one. This unit only writes, lints for
completeness, and derives `predicted_files`.

`exempt` and `cosmetic` tiers never get an analysis file at all — `new`
refuses for both (see ANALYSIS-SCHEMA.yaml's "Applicability" section).
"""
from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tools.harness._cli_ids import non_blank_id
from tools.harness._placeholder import PLACEHOLDER_MARK, is_placeholder
from tools.harness._store import DEFAULT_HARNESS_DIR, load_yaml, write_yaml_atomic
from tools.harness._yaml import DuplicateKeyError, dump_roundtrip, load_roundtrip, load_strict_file

REPO_ROOT = Path(__file__).resolve().parents[2]

TIERS = ("exempt", "cosmetic", "light", "full")
NO_FILE_TIERS = ("exempt", "cosmetic")
KINDS = ("defect", "design_change", "feature")

# `is_placeholder` / `PLACEHOLDER_MARK` come from tools/harness/_placeholder.py
# (fix 16 U2): one predicate shared with check.py, verify_experience.py and
# compile_experience.py, so lint and check never disagree on what is filled in.


def _tasks_dir(harness_dir: Path) -> Path:
    return harness_dir / "tasks"


def _analysis_path(harness_dir: Path, task_id: str) -> Path:
    return _tasks_dir(harness_dir) / f"{task_id}.analysis.yaml"


def _task_path(harness_dir: Path, task_id: str) -> Path:
    return _tasks_dir(harness_dir) / f"{task_id}.yaml"


# --------------------------------------------------------------------------
# new
# --------------------------------------------------------------------------


def build_skeleton(task_id: str, *, tier: str, kind: str) -> dict[str, Any]:
    """The placeholder-filled skeleton `new` writes. `kind: defect` forces
    `tier: full` regardless of what was requested — per the plan, a defect
    is unconditionally full-tier."""
    if kind == "defect":
        tier = "full"

    now = datetime.now(timezone.utc).isoformat()
    return {
        "id": task_id,
        "tier": tier,
        "kind": kind,
        "why": {
            "statement": f"{PLACEHOLDER_MARK} — root cause (defect) or motivation (feature/design_change)",
            "evidence": [],
            "reproduction": (
                f"{PLACEHOLDER_MARK} — RED test nodeid that reproduces the defect"
                if kind == "defect"
                else None
            ),
        },
        "class": f"{PLACEHOLDER_MARK} — the general pattern this change belongs to, not the instance",
        "impact": {
            "sites": [],
            "contracts": [],
            "invariants_affected": [],
            "adrs": [],
            "sole_instance": False,
            "sole_instance_reason": None,
        },
        "strategy": (
            f"{PLACEHOLDER_MARK} — how the class is closed, not the instance" if tier == "full" else None
        ),
        "reviewer_attestation": {
            "reviewer": None,
            "head_sha": None,
            "agreed": None,
            "notes": None,
        },
        "created_at": now,
        "updated_at": now,
    }


def _cmd_new(args: argparse.Namespace) -> int:
    harness_dir: Path = args.harness_dir
    task_id: str = args.task_id
    tier: str = args.tier
    kind: str = args.kind

    if tier not in TIERS:
        print(f"refuse: --tier {tier!r} is not one of {TIERS}", file=sys.stderr)
        return 1
    if kind not in KINDS:
        print(f"refuse: --kind {kind!r} is not one of {KINDS}", file=sys.stderr)
        return 1
    if tier in NO_FILE_TIERS:
        print(
            f"refuse: tier '{tier}' carries no analysis file by design — "
            f"'{tier}' tasks are exempt from analysis-before-change "
            f"(see ANALYSIS-SCHEMA.yaml's Applicability section). Nothing written.",
            file=sys.stderr,
        )
        return 1

    path = _analysis_path(harness_dir, task_id)
    if path.exists():
        print(f"refuse: {path} already exists — new never overwrites", file=sys.stderr)
        return 1

    task_path = _task_path(harness_dir, task_id)
    if not task_path.exists():
        print(f"refuse: no task file at {task_path}", file=sys.stderr)
        return 1

    skeleton = build_skeleton(task_id, tier=tier, kind=kind)
    write_yaml_atomic(path, skeleton)
    print(f"[new] wrote {path} (tier={skeleton['tier']}, kind={skeleton['kind']})")
    return 0


# --------------------------------------------------------------------------
# lint
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Finding:
    code: str
    message: str

    def __str__(self) -> str:
        return f"{self.code}: {self.message}"


def _is_blank(value: Any) -> bool:
    return not isinstance(value, str) or not value.strip()


# --- document shape: the ONE place a container's type is trusted ---------------
#
# Review round 3 (2026-09-04): `impact: 5`, `reviewer_attestation: yes`, a
# list-shaped document — every reader assumed mapping/list shapes (`doc.get(
# "impact") or {}` tolerates null, not a scalar) and raised AttributeError;
# under check.py's run_all that traceback aborted the whole check and hid
# every other task's findings (fix 03's failure mode). Round 2 closed the
# class for `sites[].path`'s TYPE only. Now no reader touches a raw
# container: `AnalysisShape` walks the document once, coerces every container to
# its expected type (empty when wrong) and records a finding per defect;
# `lint_analysis`, `in_scope_paths`, check.py's S3/S4/S5 rules and
# retrieve.reconcile all read through it.


class AnalysisShape:
    """One walk over an analysis document: the coerced containers every
    reader needs, plus a finding per shape defect. A `null` FIELD is
    "absent" (the skeleton writes nulls); a null ROOT is an empty file;
    any other wrong-typed value — including falsy ones such as `0`, `""`,
    `[]` — is a defect."""

    def __init__(self, doc: Any) -> None:
        self.findings: list[Finding] = []
        if isinstance(doc, dict):
            self.doc: dict[str, Any] = doc
        else:
            # Root null is NOT "absent": an empty / whitespace-only file
            # loads as None, and a file that exists but holds nothing
            # would otherwise exempt its task from S4/S5 silently.
            self.doc = {}
            what = "empty (loads as null)" if doc is None else f"{type(doc).__name__}, not a mapping"
            self.findings.append(Finding("document_not_mapping", f"document is {what}"))
        self.why = self._mapping(self.doc.get("why"), "why")
        self.impact = self._mapping(self.doc.get("impact"), "impact")
        self.attestation = self._mapping(self.doc.get("reviewer_attestation"), "reviewer_attestation")
        raw_sites = self._list(self.impact.get("sites"), "impact.sites")
        self.sites: list[dict[str, Any]] = [
            site for i, site in enumerate(raw_sites) if self._mapping(site, f"impact.sites[{i}]", absent_ok=False)
        ]
        self.contracts = self._list(self.impact.get("contracts"), "impact.contracts")
        self.adrs = self._list(self.impact.get("adrs"), "impact.adrs")

    def _mapping(self, value: Any, path: str, *, absent_ok: bool = True) -> dict[str, Any]:
        if isinstance(value, dict):
            return value
        if value is None and absent_ok:
            return {}
        self.findings.append(Finding("field_not_mapping", f"{path} is {type(value).__name__}, not a mapping"))
        return {}

    def _list(self, value: Any, path: str) -> list[Any]:
        if isinstance(value, list):
            return value
        if value is None:
            return []
        self.findings.append(Finding("field_not_list", f"{path} is {type(value).__name__}, not a list"))
        return []


def shape_findings(doc: Any) -> list[Finding]:
    """Every shape defect of one analysis document (see `AnalysisShape`). Empty
    list = every container is the type its readers expect. check.py's S5
    rule is the ONE reporter of these as blocking `analysis.malformed` (S4
    reads the same coerced document); S3 sees them through `lint_analysis`."""
    return AnalysisShape(doc).findings


# --- reviewer_attestation: the ONE shape predicate --------------------------------
#
# Batch integration R-A (2026-09-05). `review.py --attest-analysis` (fix 16
# U6) is the only sanctioned writer of this block and writes exactly
# ATTESTATION_KEYS: `reviewer` (a non-blank id), `head_sha` (`git rev-parse
# HEAD` — a full object id), `agreed` (a bool), `notes` (str or null). The
# skeleton writes the same four keys all-null. Anything else — a short or
# missing sha beside a reviewer, `agreed: yes`, an extra key, a blank
# reviewer — was typed by hand, and `attestation.hand_written` names it.
#
# Why a shape rule rather than "must be null at lint time": lint is run by
# THREE readers with different timing — the author (pre-attestation),
# check.py's completeness rule (any time, including after attestation) and
# check.py's first-impl-commit rule (reading the analysis at an ancestor sha
# where the attestation is, by definition, present). Under the null rule the
# second and third readers each grew their own escape hatch (a
# `attestation_must_be_null=False` switch; a per-finding code filter in
# review.py), and the moment the first attestation was written every
# correctly attested analysis in the ledger became blocking
# `analysis.incomplete`. One predicate, no switches, no filters.

ATTESTATION_KEYS = ("reviewer", "head_sha", "agreed", "notes")
# A full git object id (SHA-1; SHA-256 repos write 64 hex). `git rev-parse
# HEAD` never abbreviates, so a shorter value was not written by review.py.
_GIT_OBJECT_ID_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")


def attestation_hand_written_reason(attestation: Any) -> str | None:
    """None when `attestation` is the skeleton (every key null) or exactly
    what `review.py --attest-analysis` writes; otherwise the first reason it
    cannot have come from that tool. Never raises: a non-mapping is itself
    a reason (the shape walker reports the container type separately)."""
    if not isinstance(attestation, dict):
        return f"reviewer_attestation is {type(attestation).__name__}, not a mapping"
    if all(v is None for v in attestation.values()):
        return None  # the skeleton — not yet attested
    extra = sorted(str(k) for k in attestation if k not in ATTESTATION_KEYS)
    if extra:
        return f"unexpected key(s) {extra} — the writer emits exactly {list(ATTESTATION_KEYS)}"
    reviewer = attestation.get("reviewer")
    if not isinstance(reviewer, str) or not reviewer.strip():
        return f"reviewer={reviewer!r} is not a non-blank id"
    head_sha = attestation.get("head_sha")
    if not isinstance(head_sha, str) or not _GIT_OBJECT_ID_RE.match(head_sha):
        return f"head_sha={head_sha!r} is not a full git object id (the writer records `git rev-parse HEAD`)"
    agreed = attestation.get("agreed")
    if not isinstance(agreed, bool):
        return f"agreed={agreed!r} is not a bool"
    notes = attestation.get("notes")
    if notes is not None and not isinstance(notes, str):
        return f"notes={notes!r} is neither null nor a string"
    return None


def lint_analysis(doc: Any) -> list[Finding]:
    """Return every completeness finding for one analysis record. Empty
    list = clean. Never raises on a structurally short document — every
    lookup below is defensive (`or {}` / `or []`) so a document missing a
    whole section reports as findings, not a crash; `analysis.py` is meant
    to be run against an incomplete, in-progress file.

    ONE rule set for every reader (author-time `analysis.py lint`, check.py's
    completeness wrapper, check.py's ancestor-sha read, review.py's
    attest-mode refusal): an attested document is not dirty for being
    attested — `attestation_hand_written_reason` decides whether the block
    is the writer's shape or a hand-typed one (batch integration R-A)."""
    shape = AnalysisShape(doc)
    findings: list[Finding] = list(shape.findings)
    doc = shape.doc

    tier = doc.get("tier")
    kind = doc.get("kind")

    # --- placeholder / empty prose fields ----------------------------------
    why = shape.why
    statement = why.get("statement")
    if is_placeholder(statement):
        findings.append(Finding("placeholder_field", "why.statement still contains PLACEHOLDER"))
    elif _is_blank(statement):
        findings.append(Finding("empty_block", "why.statement is empty"))

    cls = doc.get("class")
    if is_placeholder(cls):
        findings.append(Finding("placeholder_field", "class still contains PLACEHOLDER"))
    elif _is_blank(cls):
        findings.append(Finding("empty_block", "class is empty"))

    # --- impact.sites --------------------------------------------------------
    impact = shape.impact
    sites = shape.sites
    sole_instance = bool(impact.get("sole_instance"))
    sole_instance_reason = impact.get("sole_instance_reason")

    if not sites and not sole_instance:
        findings.append(
            Finding(
                "sites_empty",
                "impact.sites is empty and sole_instance is not true — a class was named "
                "but nowhere was said to hold it",
            )
        )
    if sole_instance and _is_blank(sole_instance_reason):
        findings.append(
            Finding(
                "sole_instance_without_reason",
                "impact.sole_instance is true but impact.sole_instance_reason is empty",
            )
        )

    for site in sites:
        path = site.get("path")
        if not isinstance(path, str) or not path.strip():
            findings.append(
                Finding(
                    "site_path_not_string",
                    f"site path {path!r} is not a non-empty string — quote numeric-looking paths",
                )
            )
        in_scope = site.get("in_scope")
        if not isinstance(in_scope, bool):
            # A listed site must SAY whether it is in scope: `in_scope_paths`
            # reads only `true`, so a missing / null / 0 / "no" value made the
            # site vanish from S4/S5 with no finding anywhere (S3 round-3
            # re-review NB1; batch integration R-F).
            findings.append(
                Finding(
                    "site_in_scope_not_bool",
                    f"site '{site.get('path')}' has in_scope: {in_scope!r} — must be true or false "
                    "(false requires a reason)",
                )
            )
        elif in_scope is False and _is_blank(site.get("reason")):
            findings.append(
                Finding(
                    "site_out_of_scope_without_reason",
                    f"site '{site.get('path')}' has in_scope: false with no reason",
                )
            )

    # --- tier-gated requirements ---------------------------------------------
    if tier in NO_FILE_TIERS:
        findings.append(
            Finding(
                "tier_carries_no_file",
                f"tier: {tier} carries no analysis file by design (`analysis.py new` refuses it) — "
                "this file should not exist, or its tier is wrong",
            )
        )
    if tier == "full":
        strategy = doc.get("strategy")
        if is_placeholder(strategy) or _is_blank(strategy):
            findings.append(Finding("full_missing_strategy", "tier: full requires a non-empty strategy"))
        if not shape.adrs:
            findings.append(Finding("full_missing_adrs", "tier: full requires a non-empty impact.adrs"))

    # --- defect kind -----------------------------------------------------------
    if kind == "defect":
        if tier != "full":
            findings.append(
                Finding("defect_tier_not_full", f"kind: defect requires tier: full, got tier: {tier!r}")
            )
        reproduction = why.get("reproduction")
        if is_placeholder(reproduction) or _is_blank(reproduction):
            findings.append(
                Finding("defect_missing_reproduction", "kind: defect requires a non-empty why.reproduction")
            )

    # --- reviewer attestation: the writer's shape or the skeleton, nothing else ---
    # (a non-mapping block is already a `field_not_mapping` shape finding
    # above; `shape.attestation` is then `{}`, i.e. read as the skeleton.)
    hand_written = attestation_hand_written_reason(shape.attestation)
    if hand_written is not None:
        findings.append(
            Finding(
                "attestation.hand_written",
                f"reviewer_attestation is not what review.py --attest-analysis writes ({hand_written}) "
                "— only that tool may write it",
            )
        )

    return findings


def _cmd_lint(args: argparse.Namespace) -> int:
    path = _analysis_path(args.harness_dir, args.task_id)
    if not path.exists():
        print(f"refuse: no analysis file at {path}", file=sys.stderr)
        return 1
    doc = load_yaml(path)
    findings = lint_analysis(doc)
    if not findings:
        print(f"[lint] {path}: clean")
        return 0
    print(f"[lint] {path}: {len(findings)} finding(s)")
    for finding in findings:
        print(f"  - {finding}")
    return 1


# --------------------------------------------------------------------------
# sync
# --------------------------------------------------------------------------


def in_scope_paths(doc: Any) -> list[str]:
    """Every `impact.sites[].in_scope: true` path, as strings. The ONE
    reader of `site["path"]` for check.py (sites_touched, predicted_files
    drift), retrieve.py (reconcile) and `sync` — all of them sort or join
    the result, and an unquoted `path: 0099` parses as an int, so the
    type is settled here rather than trusted at every caller (review
    round 2, 2026-09-04: one such file raised TypeError inside `sorted`
    and aborted the whole check). Coerced, not dropped: the malformed
    site stays visible, so the rules downstream report it (untouched /
    unpredicted) instead of silently forgetting it; `lint_analysis` names
    the defect itself (`site_path_not_string`). Container SHAPE is settled
    the same way — through `AnalysisShape` (review round 3): a non-mapping
    `impact`, a scalar `sites`, a scalar site entry yield no paths here
    and a finding from `shape_findings` / `lint_analysis`."""
    return [
        str(s["path"])
        for s in AnalysisShape(doc).sites
        if s.get("in_scope") and s.get("path") not in (None, "")
    ]


def _cmd_sync(args: argparse.Namespace) -> int:
    harness_dir: Path = args.harness_dir
    task_id: str = args.task_id

    analysis_path = _analysis_path(harness_dir, task_id)
    if not analysis_path.exists():
        print(f"refuse: no analysis file at {analysis_path}", file=sys.stderr)
        return 1
    doc = load_yaml(analysis_path)
    derived = in_scope_paths(doc)

    task_path = _task_path(harness_dir, task_id)
    if not task_path.exists():
        print(f"refuse: no task file at {task_path}", file=sys.stderr)
        return 1

    task = load_roundtrip(task_path)
    current = list(task.get("predicted_files") or [])

    added = [p for p in derived if p not in current]
    removed = [p for p in current if p not in derived]

    print(f"[sync] {task_id}: predicted_files derived from {len(derived)} in-scope site(s)")
    for p in added:
        print(f"  + {p}")
    for p in removed:
        print(f"  - {p}")
    if not added and not removed:
        print("  (no change)")

    if not args.dry_run:
        task["predicted_files"] = derived
        dump_roundtrip(task_path, task)
    else:
        print("  (--dry-run: not written)")

    return 0


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def _add_harness_dir(p: argparse.ArgumentParser) -> None:
    # Attached to each SUBparser, not the top-level parser: argparse only
    # accepts a flag positioned after its own parser's options, and every
    # test in this suite (matching risk.py's/check.py's own CLI usage)
    # passes `--harness-dir` after the subcommand token
    # (`sync TASK-0004 --harness-dir ...`), which only the subparser sees.
    p.add_argument("--harness-dir", type=Path, default=DEFAULT_HARNESS_DIR, help="Path to the .harness directory.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    new_p = sub.add_parser("new", help="write a placeholder analysis skeleton for a task")
    new_p.add_argument("task_id", type=non_blank_id)
    new_p.add_argument("--tier", choices=TIERS, default="light")
    new_p.add_argument("--kind", choices=KINDS, default="feature")
    _add_harness_dir(new_p)
    new_p.set_defaults(func=_cmd_new)

    lint_p = sub.add_parser("lint", help="check an analysis file for completeness")
    lint_p.add_argument("task_id", type=non_blank_id)
    _add_harness_dir(lint_p)
    lint_p.set_defaults(func=_cmd_lint)

    sync_p = sub.add_parser("sync", help="derive predicted_files from in-scope impact.sites")
    sync_p.add_argument("task_id", type=non_blank_id)
    sync_p.add_argument("--dry-run", action="store_true", help="report the diff but don't write")
    _add_harness_dir(sync_p)
    sync_p.set_defaults(func=_cmd_sync)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except DuplicateKeyError as exc:
        print(f"refuse: {exc.path}:{exc.line}: key {exc.key!r} repeated", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
