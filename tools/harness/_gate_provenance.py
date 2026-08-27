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
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tools.harness._yaml import DuplicateKeyError, load_strict_file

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

# Fix 01 (docs/harness-fixes/01-attestation-freshness.md): the floor above
# is deliberately narrow, and D6 is the cost — committing a dream doc, an
# experience record, or an assessment stales every gate in the repo. This
# is the widening: a declared, repo-local, fail-closed ALLOWLIST of paths
# that are ATTESTATION (they record evidence/learning about the code) as
# opposed to IMPLEMENTATION (they change the code). A commit counts as
# attestation-only iff every file it touches matches the floor OR one of
# these patterns.
ATTESTATION_PATHS_REL = Path(".harness") / "attestation-paths.yaml"

# A pattern that could match anything under these prefixes — or any of
# these exact files — is refused outright and excluded from the effective
# allowlist (the floor still applies). These are the paths whose commits
# MUST invalidate old evidence: real code, tests, tooling, and the harness
# records that define what a verdict even means (SCHEMA.yaml, RISK-SCHEMA,
# a `*.risk.yaml` claim, the sanctioned-exceptions allowlist, and this
# allowlist file itself — a pattern permitted to rewrite its own gate
# would be a self-widening trust surface). Represented as concrete probe
# paths rather than prefix strings so "forbidden" is defined the same way
# it's tested: feed each probe to a candidate pattern; any match forbids
# it.
FORBIDDEN_PROBE_PATHS: tuple[str, ...] = (
    "src/x.py",
    "src/enterprise_support_agent/api/routes/x.py",
    "tests/x.py",
    "tests/harness/x.py",
    "tools/x.py",
    "tools/harness/x.py",
    "frontend/src/x.ts",
    "e2e/x.spec.ts",
    "migrations/x.py",
    ".harness/tasks/SCHEMA.yaml",
    ".harness/tasks/RISK-SCHEMA.yaml",
    ".harness/tasks/TASK-0001.risk.yaml",
    ".harness/sanctioned-exceptions.yaml",
    str(ATTESTATION_PATHS_REL),
    # Fix 01b (review of fix 01): the probe list above was enumerable-only
    # — a pattern like `^docs/.*` or `.*\.md$` matched none of it and was
    # silently accepted. These are the paths that gap would have let
    # through: frozen specs, learned records retrieval depends on, and
    # project/build/CI config — none of it attestation, all of it changes
    # what a gate's evidence is actually about.
    "docs/specs/x.md",
    "CLAUDE.md",
    "README.md",
    "IMPLEMENTATION_LOOP.md",
    ".harness/learned/invariants/INV-0001.yaml",
    ".harness/learned/skills/x.md",
    ".harness/learned/repo-model/index.yaml",
    ".harness/kickoff.yaml",
    "pyproject.toml",
    "alembic.ini",
    "docker-compose.yml",
    "Dockerfile",
    "frontend/package.json",
    "frontend/next.config.js",
    "e2e/playwright.config.ts",
    "e2e/fixtures.ts",
    ".env.example",
    ".github/workflows/ci.yml",
)


@dataclass(frozen=True)
class AttestationAllowlist:
    """Result of loading `.harness/attestation-paths.yaml`.

    `loadable` is False — and `patterns` empty — for every failure mode the
    design calls out: file missing, unreadable, not valid YAML, not a
    mapping, or `version != 1`. Callers must treat `loadable is False` as
    "use the floor only", never as an error to propagate past freshness
    (fail closed, not fail loud) — check.py is what surfaces it as a
    blocking finding.

    `forbidden` lists every declared pattern that was excluded for
    matching a FORBIDDEN_PROBE_PATHS probe, as (pattern, matched_probe)
    pairs — present even when `loadable` is True, so check.py can flag a
    forbidden pattern in an otherwise well-formed file.
    """

    patterns: tuple[re.Pattern[str], ...] = field(default_factory=tuple)
    forbidden: tuple[tuple[str, str], ...] = field(default_factory=tuple)
    loadable: bool = False
    error: str = ""


def _pattern_matches_forbidden_probe(compiled: re.Pattern[str]) -> str | None:
    """The first FORBIDDEN_PROBE_PATHS entry this pattern matches, or None."""
    for probe in FORBIDDEN_PROBE_PATHS:
        if compiled.match(probe):
            return probe
    return None


def load_attestation_allowlist(repo_root: Path) -> AttestationAllowlist:
    """Load and validate `.harness/attestation-paths.yaml` under `repo_root`.

    Never raises: a missing file, a YAML parse error, a non-mapping
    document, or `version != 1` all come back as `loadable=False` with an
    explanatory `error` — the caller (recorded_head_is_fresh_detailed)
    falls back to the LEDGER_TASK_RECORD_RE floor, and check.py turns
    `loadable=False` into a blocking `attestation.allowlist_unloadable`
    finding rather than a crash."""
    path = repo_root / ATTESTATION_PATHS_REL
    if not path.exists():
        return AttestationAllowlist(error=f"{ATTESTATION_PATHS_REL} does not exist")

    try:
        raw = load_strict_file(path)
    except DuplicateKeyError as exc:
        return AttestationAllowlist(
            error=f"{ATTESTATION_PATHS_REL}:{exc.line}: key {exc.key!r} repeated under {exc.parent!r}"
        )
    except Exception as exc:
        return AttestationAllowlist(error=f"{ATTESTATION_PATHS_REL} is not valid YAML: {exc}")

    if not isinstance(raw, dict):
        return AttestationAllowlist(error=f"{ATTESTATION_PATHS_REL} did not parse to a YAML mapping")

    if raw.get("version") != 1:
        return AttestationAllowlist(
            error=f"{ATTESTATION_PATHS_REL} version={raw.get('version')!r} (required: 1)"
        )

    patterns_raw = raw.get("patterns")
    if not isinstance(patterns_raw, list):
        return AttestationAllowlist(error=f"{ATTESTATION_PATHS_REL} `patterns` is missing or not a list")

    accepted: list[re.Pattern[str]] = []
    forbidden: list[tuple[str, str]] = []
    for entry in patterns_raw:
        if not isinstance(entry, str):
            forbidden.append((str(entry), "<not a string>"))
            continue
        try:
            compiled = re.compile(entry)
        except re.error as exc:
            forbidden.append((entry, f"<invalid regex: {exc}>"))
            continue
        probe = _pattern_matches_forbidden_probe(compiled)
        if probe is not None:
            forbidden.append((entry, probe))
        else:
            accepted.append(compiled)

    return AttestationAllowlist(patterns=tuple(accepted), forbidden=tuple(forbidden), loadable=True)


@dataclass(frozen=True)
class FreshnessResult:
    """Full reasoning behind a freshness verdict, not just the bool.

    `offending` is the (sha, path) of the first non-attestation file found
    in the first non-attestation commit between `recorded_head` and
    `current_head` (walked oldest-to-newest, so "first" means chronologically
    first) — the concrete evidence `gate_is_valid_pass`'s stale message
    names. `skipped_commits` lists every commit that WAS accepted as
    attestation-only before the offending one was hit (or every intervening
    commit, if none was offending)."""

    fresh: bool
    reason: str
    skipped_commits: list[str] = field(default_factory=list)
    offending: tuple[str, str] | None = None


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


def recorded_head_is_fresh_detailed(
    recorded_head: str | None, current_head: str | None, cwd: Path
) -> FreshnessResult:
    """A recorded `head_sha` is fresh if it equals current HEAD, or is an
    ancestor of it reached only through commits that are ATTESTATION-only:
    every file each intervening commit touches matches either
    LEDGER_TASK_RECORD_RE (the unconditional floor) or an accepted pattern
    from `.harness/attestation-paths.yaml` under `cwd` (fix 01 — see
    AttestationAllowlist; a missing/malformed/forbidden-pattern allowlist
    degrades to the floor only, never widens silently).

    The ancestor case is what makes an exit-0 (or check.py-clean) state
    reachable at all: writing a gate's result, or committing a review
    verdict, or noting a dream/checkpoint, is itself an attestation-only
    commit that must not immediately stale out the very thing it just
    recorded. The moment any intervening commit touches something else —
    code, tests, tooling, the schema itself, or risk evidence — freshness
    is refused, and the reason names the first such commit and file."""
    if recorded_head is None or current_head is None:
        return FreshnessResult(False, "recorded head_sha or current HEAD is unknown")
    if recorded_head == current_head:
        return FreshnessResult(True, "recorded head_sha equals current HEAD")

    is_ancestor_rc, _ = _run(["git", "merge-base", "--is-ancestor", recorded_head, current_head], cwd)
    if is_ancestor_rc != 0:
        return FreshnessResult(
            False, f"{recorded_head} is not an ancestor of current HEAD {current_head}"
        )

    # --reverse: oldest first, so "the first offending commit" below means
    # chronologically first, not git-log order.
    rev_list_rc, rev_list_out = _run(
        ["git", "rev-list", "--reverse", f"{recorded_head}..{current_head}"], cwd
    )
    if rev_list_rc != 0:
        return FreshnessResult(False, f"could not list commits {recorded_head}..{current_head}")

    allowlist = load_attestation_allowlist(cwd)
    commits = [c for c in rev_list_out.split() if c]
    skipped: list[str] = []

    for commit in commits:
        diff_rc, diff_out = _run(["git", "diff-tree", "--no-commit-id", "--name-only", "-r", commit], cwd)
        if diff_rc != 0:
            return FreshnessResult(
                False, f"could not read files changed by {commit}", skipped_commits=skipped
            )
        changed_files = [line for line in diff_out.splitlines() if line]
        for path in changed_files:
            if LEDGER_TASK_RECORD_RE.match(path):
                continue
            if any(pattern.match(path) for pattern in allowlist.patterns):
                continue
            return FreshnessResult(
                False,
                f"commit {commit} touches {path!r}, which is not attestation-only "
                "(matches neither the task-ledger floor nor .harness/attestation-paths.yaml)",
                skipped_commits=skipped,
                offending=(commit, path),
            )
        skipped.append(commit)

    return FreshnessResult(True, "every intervening commit is attestation-only", skipped_commits=skipped)


def recorded_head_is_fresh(recorded_head: str | None, current_head: str | None, cwd: Path) -> bool:
    """Thin bool-returning wrapper over recorded_head_is_fresh_detailed, kept
    for callers (and tests) that only need the yes/no answer."""
    return recorded_head_is_fresh_detailed(recorded_head, current_head, cwd).fresh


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

    freshness = recorded_head_is_fresh_detailed(gate.get("head_sha"), current_head, cwd)
    if not freshness.fresh:
        return False, (
            f"stale — recorded head_sha={gate.get('head_sha')!r}, current HEAD={current_head!r}: "
            f"{freshness.reason}"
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
