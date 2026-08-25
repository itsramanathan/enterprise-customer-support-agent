"""Shared provenance and freshness rules for a task's `gates.*` blocks.

gate.py and check.py both have to answer the same two questions — "does
this gate block count as a genuine pass?" and "is a recorded head_sha still
fresh?" — and they were built independently, which is exactly how they
drifted: gate.py accepted a hand-forged `{status: pass, head_sha: HEAD}`
with no other provenance, while check.py's `verified` entailment demanded
byte-exact head_sha equality, so committing a `verified` promotion
immediately staled it out (a task can never durably reach `verified`, so it
settles at `gated` forever — precisely the status where the forged-gate hole
is invisible, since gate.py's fail-closed check only looked at `gated`-and-
below). Two independently-reimplemented notions of "valid" is the defect
class this module exists to close: import from here, don't reimplement.

Honest limits, unchanged from review.py's own: none of this stops someone
with repo write access from constructing a FULLY populated, internally
consistent forged block — a plausible reviewer id, a real evidence string,
a diff_sha256 that actually matches a real `git diff` over the stated
range. What requiring the full field set (and recomputing diff_sha256, not
just storing it) buys is raising the cost of forgery from "edit one line"
to "reconstruct a consistent evidence chain by hand", and making a
retroactive change to the code, the ledger's own schema, or the rules a
verdict depended on mechanically detectable rather than a discipline
someone has to remember to check.
"""
from __future__ import annotations

import hashlib
import re
import subprocess
from pathlib import Path
from typing import Any

# Shape defined once in SCHEMA.yaml's "Provenance fields" comment block,
# identical across all three gates. diff_sha256 is agentic_loop-only (a
# sibling field per SCHEMA.yaml, not inside the common block) and is
# checked separately below, not listed here.
GATE_PROVENANCE_FIELDS: tuple[str, ...] = (
    "base_sha",
    "head_sha",
    "tree_clean",
    "command",
    "evidence",
    "evidence_digest",
    "ran_at",
)

REQUIRED_GATES: tuple[str, ...] = ("developer_loop", "agentic_loop", "browser_qa")

# A recorded head_sha is exempt from staleness ONLY across commits matching
# this pattern. Deliberately narrow: `.harness/tasks/TASK-NNNN.yaml` task
# records only. NOT `.harness/tasks/SCHEMA.yaml` (that file DEFINES what
# "pass" and the entailment rule mean — a change to it must invalidate
# verdicts recorded under the old rules) and NOT `*.risk.yaml` (a risk
# claim can be flipped from `blocking` to `accepted-risk`, which changes
# what the verdict is evidence FOR). NOT `tools/harness/**` or `tests/**`
# either — a changed tool or test genuinely invalidates evidence produced
# by the previous version of it. Confirmed by execution: merge commits and
# side-branch code changes are correctly refused; this pattern is the fix
# for the one hole found (SCHEMA.yaml / *.risk.yaml being swept in under
# the old directory-prefix exemption).
LEDGER_TASK_RECORD_RE = re.compile(r"^\.harness/tasks/TASK-\d{4}\.yaml$")


def _run(cmd: list[str], cwd: Path) -> tuple[int, str]:
    try:
        proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=600)
    except FileNotFoundError as exc:
        return 127, f"command not found: {exc}"
    return proc.returncode, proc.stdout + proc.stderr


def current_head_sha(cwd: Path) -> str | None:
    """Return the repo's current HEAD sha, or None if `cwd` isn't a git repo
    (or git isn't available). Callers must treat None as "can't verify" and
    fail closed, not as a green light."""
    rc, out = _run(["git", "rev-parse", "HEAD"], cwd)
    return out.strip() if rc == 0 else None


def tree_is_clean(cwd: Path, *, ignore_path: str | None = None) -> bool | None:
    """True if `git status --porcelain` is empty, or — when `ignore_path` is
    given — empty except for exactly that one path. None if it couldn't be
    determined (not a git repo). Never coerce None to True — an
    undeterminable tree state is not a clean one.

    `ignore_path` exists for one reason, the sibling of the head_sha
    ancestry fix: a task's own ledger record (`.harness/tasks/TASK-NNNN.yaml`)
    is written by BOTH review.py and gate.py, at different moments in the
    same evidence-gathering session, and neither commits its own write.
    Whichever tool runs second sees the OTHER tool's uncommitted edit to
    that one file and, without this exemption, reads the tree as dirty
    because of the harness's own bookkeeping — not because of anything a
    reviewer or a test run actually changed. Confirmed live: TASK-0002's
    developer_loop and browser_qa both recorded `tree_clean: false` while
    `git status --porcelain` showed exactly one dirty file, that task's own
    ledger record. Pass ONLY the specific task's own record path here —
    never a directory prefix — so a change to any OTHER file (including
    another task's ledger record, or a tracked file a test run genuinely
    modified) still counts as real dirt and still fails this check."""
    rc, out = _run(["git", "status", "--porcelain"], cwd)
    if rc != 0:
        return None
    lines = [line for line in out.splitlines() if line.strip()]
    if not lines:
        return True
    if ignore_path is None:
        return False
    for line in lines:
        # Porcelain short format: "XY PATH" or, for a rename/copy,
        # "XY ORIG -> PATH" — the path that matters is the one after "-> ".
        path = line[3:].strip()
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        if path != ignore_path:
            return False
    return True


def recorded_head_is_fresh(recorded_head: str | None, current_head: str | None, cwd: Path) -> bool:
    """A recorded `head_sha` is fresh if it equals current HEAD, or is an
    ancestor of it reached only through commits matching
    LEDGER_TASK_RECORD_RE. The ancestor case is what makes an exit-0 (or
    check.py-clean) state reachable at all: writing a gate's result, or
    committing a review verdict, is itself a task-ledger-only commit that
    must not immediately stale out the very thing it just recorded. The
    moment any intervening commit touches something else — code, tests,
    tooling, the schema itself, or risk evidence — freshness is refused."""
    if recorded_head is None or current_head is None:
        return False
    if recorded_head == current_head:
        return True

    is_ancestor_rc, _ = _run(["git", "merge-base", "--is-ancestor", recorded_head, current_head], cwd)
    if is_ancestor_rc != 0:
        return False

    rev_list_rc, rev_list_out = _run(["git", "rev-list", f"{recorded_head}..{current_head}"], cwd)
    if rev_list_rc != 0:
        return False

    for commit in rev_list_out.split():
        diff_rc, diff_out = _run(["git", "diff-tree", "--no-commit-id", "--name-only", "-r", commit], cwd)
        if diff_rc != 0:
            return False
        changed_files = [line for line in diff_out.splitlines() if line]
        if any(not LEDGER_TASK_RECORD_RE.match(f) for f in changed_files):
            return False
    return True


def _diff_sha256_matches(gate: dict[str, Any], cwd: Path) -> tuple[bool, str]:
    """agentic_loop-only: recompute `git diff base_sha..head_sha` right now
    and compare against the recorded diff_sha256. review.py computes this
    hash once, at review time; nothing previously re-read it, which makes
    it decoration rather than evidence (a write-only provenance field is
    worse than none — it implies a check that doesn't exist). Recomputing
    it here is what makes it load-bearing: a base_sha/head_sha pair that no
    longer produces the recorded hash means the reviewed content is not
    what's on record (a rewritten commit, or a hand-edited hash on a
    forged block that never had a real diff behind it)."""
    base_sha = gate.get("base_sha")
    head_sha = gate.get("head_sha")
    recorded_digest = gate.get("diff_sha256")
    if not base_sha or not head_sha or not recorded_digest:
        return False, "missing base_sha/head_sha/diff_sha256"
    rc, diff_out = _run(["git", "diff", f"{base_sha}..{head_sha}"], cwd)
    if rc != 0:
        return False, f"could not recompute diff {base_sha}..{head_sha}: {diff_out}"
    actual_digest = hashlib.sha256(diff_out.encode("utf-8")).hexdigest()
    if actual_digest != recorded_digest:
        return False, (
            f"diff_sha256 mismatch: recorded={recorded_digest}, "
            f"recomputed={actual_digest} — reviewed content no longer matches what's on record"
        )
    return True, ""


def gate_is_valid_pass(
    gate_name: str, gate: dict[str, Any], current_head: str | None, cwd: Path
) -> tuple[bool, str]:
    """The single definition of "this gate block counts as a genuine pass".
    A gate missing any provenance field is an ASSERTION, not a pass — see
    module docstring. Returns (ok, reason); reason is empty on ok."""
    if gate.get("status") != "pass":
        return False, f"status={gate.get('status')!r} (required: pass)"

    missing = [f for f in GATE_PROVENANCE_FIELDS if gate.get(f) in (None, "")]
    if missing:
        return False, f"missing provenance field(s): {missing}"

    if not recorded_head_is_fresh(gate.get("head_sha"), current_head, cwd):
        return False, (
            f"stale — recorded head_sha={gate.get('head_sha')!r}, current HEAD={current_head!r} "
            "(not reachable through task-ledger-only commits)"
        )

    if gate.get("tree_clean") is not True:
        return False, f"tree_clean={gate.get('tree_clean')!r} (required: true)"

    if gate_name == "agentic_loop":
        reviewer = gate.get("reviewer")
        implementer = gate.get("implementer")
        if not reviewer or not implementer:
            return False, "agentic_loop requires both reviewer and implementer to be set"
        if reviewer == implementer:
            return False, f"agentic_loop reviewer == implementer ({reviewer!r}) — self-review"
        diff_ok, diff_reason = _diff_sha256_matches(gate, cwd)
        if not diff_ok:
            return False, diff_reason

    return True, ""
