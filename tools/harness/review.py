"""The sole sanctioned writer of a task's `gates.agentic_loop` verdict.

    python3 -m tools.harness.review TASK-0001 \\
        --verdict pass|fail --range BASE..HEAD --reviewer <id> [--evidence "..."]

gate.py (tools/harness/gate.py) can never write this gate: `run_agentic_loop`
has no code path that returns `pass` because a script cannot read a diff and
judge it. That judgment is this tool's entire job. It writes the verdict plus
a provenance block (SCHEMA.yaml) binding it to a specific commit range, so a
later commit — or a forged/stale record — is mechanically detectable rather
than a discipline someone has to remember to check.

Honest limits, stated plainly: this is NOT tamper-proof against anyone with
write access to the repo. The ledger is YAML living in the same repository it
certifies; a person or agent with `git`/an editor can still hand-write a
plausible-looking block, including a `diff_sha256` that happens to be
internally consistent, if they go to the trouble of actually computing one
over a real diff. What this tool achieves is narrower and still real: it
refuses to record a verdict for the *easy*, common-case forgeries (self-review,
a dirty tree, a range that doesn't end at HEAD, an unresolvable range), it
raises the cost of a deliberate forgery to "reproduce a real diff's hash", and
most importantly it makes a verdict's staleness mechanical — head_sha binding
means the moment a real code commit lands, gate.py's and check.py's fail-closed
checks (tools/harness/_gate_provenance, the single shared definition) stop
counting the old verdict, with nobody needing to remember that "no verdict
carries forward across a code change" is the rule. That used to be enforced by
a reviewing agent doing it by hand across review rounds; now the ledger can
express it structurally.

`diff_sha256` is written here but is NOT self-certifying on its own — a
value nothing ever re-reads is decoration, not evidence. It is made
load-bearing by the reader: `_gate_provenance.gate_is_valid_pass`
recomputes `git diff base_sha..head_sha` at check time and refuses the
verdict if the hash no longer matches, so a hand-forged block would need a
`diff_sha256` that is internally consistent with a real diff over the
stated range, not merely present.
"""
from __future__ import annotations

import argparse
import hashlib
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from tools.harness import _gate_provenance
from tools.harness._cli_ids import non_blank_id
from tools.harness._yaml import DuplicateKeyError, dump_roundtrip, load_roundtrip

REPO_ROOT = Path(__file__).resolve().parents[2]
TASKS_DIR = REPO_ROOT / ".harness" / "tasks"
VALID_VERDICTS = ("pass", "fail")


@dataclass
class ReviewResult:
    ok: bool
    message: str


def _run(cmd: list[str], cwd: Path) -> tuple[int, str]:
    try:
        proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=600)
    except FileNotFoundError as exc:
        return 127, f"command not found: {exc}"
    return proc.returncode, proc.stdout + proc.stderr


def _current_head_sha(cwd: Path) -> str | None:
    returncode, output = _run(["git", "rev-parse", "HEAD"], cwd)
    return output.strip() if returncode == 0 else None


def _rev_parse(ref: str, cwd: Path) -> str | None:
    returncode, output = _run(["git", "rev-parse", ref], cwd)
    return output.strip() if returncode == 0 else None


def _parse_range(range_str: str) -> tuple[str, str]:
    if ".." not in range_str:
        raise ValueError(f"range must look like BASE..HEAD, got {range_str!r}")
    base, _, head = range_str.partition("..")
    if not base or not head:
        raise ValueError(f"range must look like BASE..HEAD, got {range_str!r}")
    return base, head


def write_verdict(
    task_id: str,
    verdict: str,
    range_str: str,
    reviewer: str,
    evidence: str | None = None,
    cwd: Path | None = None,
    tasks_dir: Path | None = None,
) -> ReviewResult:
    """Validate and, only if every check passes, write `gates.agentic_loop`
    for `task_id`. Never writes anything on a refusal path.

    `tasks_dir` overrides the module-level `TASKS_DIR` (default: this
    repo's `.harness/tasks`) — needed so `main()`'s `--repo-root` can point
    this at a temp harness for testing, without every OTHER caller (or the
    module-level default) needing to change."""
    cwd = cwd or REPO_ROOT
    tasks_dir = tasks_dir or TASKS_DIR

    if verdict not in VALID_VERDICTS:
        return ReviewResult(False, f"refuse: verdict must be one of {VALID_VERDICTS}, got {verdict!r}")

    # Fix 14: defense in depth. main()'s argparse `type=non_blank_id`
    # already refuses an empty/whitespace --reviewer at the CLI boundary
    # — this check exists because write_verdict is called IN-PROCESS by
    # tests and other callers that never go through argparse at all. The
    # bug this closes: an empty reviewer used to sail straight through to
    # `task.setdefault("gates", {})["agentic_loop"]["reviewer"] = reviewer`
    # below, writing `reviewer: ''` into the ledger. Stripped here (not
    # just rejected) so the self-review comparison right below compares
    # the same normalised form review.main()'s CLI path would.
    if not reviewer or not reviewer.strip():
        return ReviewResult(False, f"refuse: --reviewer must be a non-empty, non-whitespace id, got {reviewer!r}")
    reviewer = reviewer.strip()

    task_path = tasks_dir / f"{task_id}.yaml"
    if not task_path.exists():
        return ReviewResult(False, f"refuse: no task file at {task_path}")
    try:
        # Fix 07 §2: load_roundtrip (not load_yaml) — review.py owns only
        # gates.agentic_loop and updated_at; mutating those in place on the
        # loaded CommentedMap and dumping it back with dump_roundtrip
        # preserves every comment/blank-line/quote-style on every other
        # key. Raises the same normalised DuplicateKeyError load_yaml did.
        task = load_roundtrip(task_path)
    except DuplicateKeyError as exc:
        # Fix 03 §5: a tool must never write into a record it could not
        # load faithfully.
        return ReviewResult(False, f"refuse: {task_path}:{exc.line}: key {exc.key!r} repeated")

    implementer = task.get("agent")
    # `agent` is the task-level single source of truth for who implemented
    # it (SCHEMA.yaml) — read here rather than accepting an `--implementer`
    # flag, which would let the reviewer assert whoever they like and
    # reopens exactly the self-attestation problem review.py exists to
    # close. The cost is that this path needs a defined behavior when
    # `agent` is unset (both TASK-0001 and TASK-0002 currently have
    # `agent: null`): REFUSE. Independence cannot be established against an
    # implementer this tool doesn't know, and inventing/defaulting one here
    # would be exactly the backfill the rest of this mechanism refuses to
    # do elsewhere (SCHEMA.yaml's retro_normalized note, check.py's
    # entailment rule). An honest, actionable failure — "record `agent` on
    # the task first" — beats a verdict resting on an unverifiable claim.
    if not implementer:
        return ReviewResult(
            False,
            f"refuse: {task_id}.agent is not set — cannot establish reviewer independence "
            "because the task does not record who implemented it",
        )

    # Known-by-design limit, not a bug: this compares `--reviewer` (free
    # text) to the task's recorded `agent` field. It refuses the case where
    # someone passes the SAME id they implemented under; it cannot detect a
    # human or agent implementing as one identity and reviewing under a
    # second, invented one (`--reviewer bob2` defeats it). Distinguishing
    # those requires an identity system this repo doesn't have; documenting
    # the gap here rather than silently accepting the false sense of
    # coverage a comment-free check would imply.
    if reviewer == implementer:
        return ReviewResult(
            False,
            f"refuse: reviewer {reviewer!r} is the implementer recorded on {task_id} (self-review)",
        )

    # ignore_path: this task's OWN ledger record may already carry an
    # uncommitted edit from gate.py (developer_loop/browser_qa, written
    # earlier in the same session, before review.py runs to add
    # agentic_loop) — that must not read as a dirty tree and block the
    # review. Any other uncommitted change still does. Sibling fix to the
    # tree_clean bug found in gate.py — see _gate_provenance.tree_is_clean.
    ledger_relpath = str(task_path.relative_to(cwd))
    tree_clean = _gate_provenance.tree_is_clean(cwd, ignore_path=ledger_relpath)
    if tree_clean is not True:
        return ReviewResult(False, f"refuse: working tree is not clean (tree_clean={tree_clean!r})")

    try:
        base_ref, head_ref = _parse_range(range_str)
    except ValueError as exc:
        return ReviewResult(False, f"refuse: {exc}")

    base_sha = _rev_parse(base_ref, cwd)
    head_sha = _rev_parse(head_ref, cwd)
    if base_sha is None or head_sha is None:
        return ReviewResult(False, f"refuse: could not resolve range {range_str!r} to real commits")

    current_head = _current_head_sha(cwd)
    if current_head is None:
        return ReviewResult(False, "refuse: could not determine current HEAD")

    # Bounded review range (fix 01, docs/harness-fixes/01-attestation-freshness.md
    # §2): the range head must be EITHER current HEAD (unchanged rule), OR the
    # task's `commits[-1]` — the last recorded implementation commit — provided
    # every commit between it and current HEAD is attestation-only (§1). This is
    # what stops D6a: an attestation-only commit (a dream doc, a checkpoint, a
    # later task's ledger record) no longer forces every open task's review
    # range to keep growing to include it.
    if head_sha != current_head:
        commits = task.get("commits") or []
        if not commits:
            return ReviewResult(
                False,
                f"refuse: range {range_str!r} ends at {head_sha}, but current HEAD is {current_head} "
                f"(record implementation commits on {task_id} first)",
            )
        last_impl_ref = commits[-1]
        last_impl_sha = _rev_parse(str(last_impl_ref), cwd)
        if last_impl_sha is None or head_sha != last_impl_sha:
            return ReviewResult(
                False,
                f"refuse: range {range_str!r} ends at {head_sha}, but current HEAD is {current_head} "
                f"(record range head as current HEAD or as {task_id}.commits[-1], "
                f"which is {last_impl_sha or last_impl_ref!r})",
            )
        freshness = _gate_provenance.recorded_head_is_fresh_detailed(last_impl_sha, current_head, cwd)
        if not freshness.fresh:
            return ReviewResult(
                False,
                f"refuse: range {range_str!r} ends at {head_sha}, which is {task_id}.commits[-1] "
                f"but is not fresh against current HEAD {current_head}: {freshness.reason}",
            )

    diff_code, diff_output = _run(["git", "diff", f"{base_sha}..{head_sha}"], cwd)
    if diff_code != 0:
        return ReviewResult(False, f"refuse: could not compute diff for {range_str!r}: {diff_output}")
    diff_sha256 = hashlib.sha256(diff_output.encode("utf-8")).hexdigest()

    evidence_text = evidence if evidence else f"review.py verdict={verdict} over {base_sha}..{head_sha}"
    now = datetime.now(timezone.utc).isoformat()

    task.setdefault("gates", {})["agentic_loop"] = {
        "status": verdict,
        "base_sha": base_sha,
        "head_sha": head_sha,
        "tree_clean": True,
        "command": f"review.py {task_id} --verdict {verdict} --range {range_str} --reviewer {reviewer}",
        "evidence": evidence_text,
        "evidence_digest": hashlib.sha256(evidence_text.encode("utf-8")).hexdigest(),
        "diff_sha256": diff_sha256,
        "reviewer": reviewer,
        "implementer": implementer,
        "ran_at": now,
    }
    task["updated_at"] = now
    dump_roundtrip(task_path, task)
    return ReviewResult(True, f"recorded agentic_loop={verdict} for {task_id} at head_sha={head_sha}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("task_id", help="e.g. TASK-0001")
    parser.add_argument("--verdict", required=True, choices=list(VALID_VERDICTS))
    parser.add_argument("--range", required=True, dest="range_str", help="BASE..HEAD")
    parser.add_argument(
        "--reviewer",
        required=True,
        type=non_blank_id,
        help="reviewer id; must differ from the task's `agent`",
    )
    parser.add_argument("--evidence", default=None, help="reviewer's written verdict text")
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=None,
        help="Repo root whose .harness/tasks the task record lives under (default: this repo). "
        "Exists so tests can point this at a fixture tree.",
    )
    args = parser.parse_args(argv)

    tasks_dir = (args.repo_root / ".harness" / "tasks") if args.repo_root else None
    result = write_verdict(
        task_id=args.task_id,
        verdict=args.verdict,
        range_str=args.range_str,
        reviewer=args.reviewer,
        evidence=args.evidence,
        cwd=args.repo_root,
        tasks_dir=tasks_dir,
    )
    # Every OTHER message here already went to stdout (existing convention);
    # a refusal specifically also goes to stderr, since fix 03 §5's contract
    # ("refuse: ..., write nothing") is meant to be checkable the same way
    # for every tool under tools/harness/, not just the ones that already
    # used stderr.
    if not result.ok:
        print(result.message, file=sys.stderr)
    print(result.message)
    return 0 if result.ok else 1


if __name__ == "__main__":
    sys.exit(main())
