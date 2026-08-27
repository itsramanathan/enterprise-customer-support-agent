"""Risk-YAML lint and verify, per `.harness/tasks/RISK-SCHEMA.yaml` (M5).

    python3 -m tools.harness.risk lint TASK-0003
    python3 -m tools.harness.risk verify TASK-0003

The risk YAML is NOT the primary coverage mechanism (that's
`tests/invariants/`, universally quantified over code). It is the record of
what is SPECIFIC to one change: this state machine, these actors, this
contended pair. `lint` runs at proposal time, before implementation, and
checks the artifact is internally consistent — every claim the surface
implies has a matching evidence row. `verify` runs at gate time and checks
those evidence rows are actually true right now: the proof exists, collects
a real test, and passes at HEAD.

Both subcommands accept either a TASK-NNNN id (resolved via
`.harness/tasks/TASK-NNNN.yaml`'s `risk:` field) or a direct path to a
`*.risk.yaml` file.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tools.harness._store import load_yaml
from tools.harness._yaml import DuplicateKeyError

REPO_ROOT = Path(__file__).resolve().parents[2]
TASKS_DIR = REPO_ROOT / ".harness" / "tasks"

REQUIRED_SURFACE_SECTIONS = ("actors", "state", "atomicity", "concurrency", "trust", "evidence")
VALID_DISPOSITIONS = ("blocking", "accepted-risk", "deferred")

# Coarse privilege ordering used only for the equivalent_verbs tier check.
# Unrecognized role names are simply excluded from tier computation rather
# than guessed at — silently misranking an unknown role would be worse than
# not checking it.
_PRIVILEGE_ORDER = ["non-member", "guest", "viewer", "member", "editor", "admin", "owner"]
_PRIVILEGE_RANK = {name: i for i, name in enumerate(_PRIVILEGE_ORDER)}

_STOPWORDS = {
    "a", "an", "and", "the", "to", "of", "is", "in", "on", "or", "be", "at",
    "for", "with", "as", "it", "its", "not", "this", "that", "must", "than",
    "does", "when", "then", "into", "over", "under", "same", "own",
}
_WORD_RE = re.compile(r"[a-z0-9]+")


def _tokens(text: str) -> set[str]:
    return {w for w in _WORD_RE.findall(text.lower()) if w not in _STOPWORDS and len(w) > 2}


def _evidence_texts(surface: dict[str, Any]) -> list[str]:
    return [str(row.get("claim", "")) for row in surface.get("evidence") or []]


def _covered_by_tokens(needle: str, haystacks: list[str]) -> bool:
    """True if every significant word in `needle` appears in some single
    evidence claim (subset match, not fuzzy overlap). A plain word-overlap
    threshold produces false positives here: short generic words shared by
    every row of a matrix ("agent", "published", ...) satisfy a 2-word
    overlap against an unrelated claim. Requiring the full token set to be a
    subset of one claim avoids that while still tolerating paraphrase order
    and extra words in the claim."""
    needle_tokens = _tokens(needle)
    if not needle_tokens:
        return False
    return any(needle_tokens <= _tokens(text) for text in haystacks)


def _transition_head(transition: str) -> str:
    """Strip a trailing "(explanation ...)" so matching focuses on the
    before -> after states, not prose that need not be echoed verbatim."""
    return transition.split(" (", 1)[0]


def _covered_by_substring(needle: str, haystacks: list[str]) -> bool:
    needle_l = needle.lower()
    return any(needle_l in text.lower() for text in haystacks)


def _parse_iso(value: Any) -> datetime | None:
    """Parse an ISO-8601 timestamp, or None if absent/unparseable. A
    missing or malformed timestamp is never coerced to "now" or otherwise
    guessed at — callers must treat None as "can't verify" and fail closed.
    Naive timestamps (no offset) are assumed UTC so ordering comparisons
    between two parsed timestamps never raise on a naive/aware mismatch."""
    if not value or not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _is_high_risk_surface(surface: dict[str, Any], production_impacting: bool) -> bool:
    """HAR-004: whether a surface requires pre-implementation property
    framing (see `property_framing` in RISK-SCHEMA.yaml), derived from
    shape already declared elsewhere on the surface — never from a
    filename, task label, or hardcoded verb list, so a future surface that
    happens to share the same risk dimensions is covered without anyone
    having predicted it by name. Any ONE signal is enough:
      - a denied row in actors.matrix       (tenant isolation / authn)
      - a non-empty illegal_transitions     (destructive op / production-
                                              impacting state machine)
      - a non-empty concurrency.contended   (concurrency)
      - trust.below_ui_reachable: true, or
        a required trust input              (authentication / publication)
      - the task itself flagged production_impacting: true
    """
    if production_impacting:
        return True
    actors = surface.get("actors") or {}
    if any(row.get("allowed") is False for row in actors.get("matrix") or []):
        return True
    state = surface.get("state") or {}
    if state.get("illegal_transitions"):
        return True
    concurrency = surface.get("concurrency") or {}
    if concurrency.get("contended"):
        return True
    trust = surface.get("trust") or {}
    if trust.get("below_ui_reachable") is True:
        return True
    if any(inp.get("required") for inp in trust.get("inputs") or []):
        return True
    return False


# --------------------------------------------------------------------------
# lint
# --------------------------------------------------------------------------


def lint_risk(risk: dict[str, Any]) -> list[str]:
    """Return a list of lint error strings. Empty list = clean."""
    errors: list[str] = []
    surfaces = risk.get("surfaces") or []
    if not surfaces:
        errors.append("risk yaml declares no surfaces")
        return errors

    surface_by_id: dict[str, Any] = {s["id"]: s for s in surfaces if isinstance(s, dict) and s.get("id")}
    production_impacting = bool(risk.get("production_impacting"))

    for surface in surfaces:
        sid = surface.get("id", "<unnamed surface>")

        for section in REQUIRED_SURFACE_SECTIONS:
            if section not in surface or surface.get(section) is None:
                errors.append(f"surface '{sid}': missing required section '{section}'")
        if any(section not in surface for section in REQUIRED_SURFACE_SECTIONS):
            continue  # can't check deeper without the sections

        evidence_texts = _evidence_texts(surface)
        evidence_rows = surface.get("evidence") or []
        if not evidence_rows:
            # `evidence: []` satisfies "section present, not None" but
            # declares zero claims — every coverage check below would then
            # iterate zero times and report zero gaps, which is
            # indistinguishable from a genuinely fully-covered surface.
            # Empty discovery must fail loudly, not pass silently.
            errors.append(f"surface '{sid}': evidence list is empty — a surface must declare at least one proof claim")

        actors_matrix = (surface.get("actors") or {}).get("matrix") or []
        if not actors_matrix:
            errors.append(f"surface '{sid}': actors.matrix is empty — a surface must declare who can and cannot reach it")

        # --- every evidence row has a valid, accountable disposition -----
        for row in evidence_rows:
            disposition = row.get("disposition")
            claim = row.get("claim", "<unnamed claim>")
            if disposition not in VALID_DISPOSITIONS:
                errors.append(
                    f"surface '{sid}' claim '{claim}': disposition '{disposition}' "
                    f"not one of {VALID_DISPOSITIONS}"
                )
            if not kind_matches_proof(row):
                errors.append(
                    f"surface '{sid}' claim '{claim}': declares kind '{row.get('kind')}' but its "
                    f"proof '{_proof_file(row.get('proof') or '')}' resolves to the "
                    f"{proof_kind_for(row.get('proof') or '')} runner — the label a reader sees "
                    f"and the evidence that actually runs disagree"
                )

            if disposition == "accepted-risk":
                block = row.get("accepted_risk") or {}
                missing = [k for k in ("owner", "date", "reason") if not block.get(k)]
                if missing:
                    errors.append(
                        f"surface '{sid}' claim '{claim}': accepted-risk missing "
                        f"{missing} — an accepted-risk claim with no owner/date/reason "
                        f"is unaccountable, not accepted"
                    )

        # --- actors.matrix rows each need matching evidence ---------------
        actors = surface.get("actors") or {}
        for row in actors.get("matrix") or []:
            role = str(row.get("role", ""))
            if role and not _covered_by_tokens(role, evidence_texts):
                errors.append(f"surface '{sid}': actors row for role '{role}' has no matching evidence claim")

        # --- illegal_transitions each need matching evidence ---------------
        state = surface.get("state") or {}
        for transition in state.get("illegal_transitions") or []:
            if not _covered_by_tokens(_transition_head(str(transition)), evidence_texts):
                errors.append(
                    f"surface '{sid}': illegal_transition '{transition}' has no matching evidence claim"
                )

        # --- required trust.inputs each need matching evidence -------------
        trust = surface.get("trust") or {}
        for inp in trust.get("inputs") or []:
            if not inp.get("required"):
                continue
            name = inp.get("field") or inp.get("env") or inp.get("seed") or inp.get("cookie")
            if name and not _covered_by_substring(str(name), evidence_texts):
                errors.append(f"surface '{sid}': required trust input '{name}' has no matching evidence claim")

        # --- contended pairs (interleavings) need matching evidence --------
        concurrency = surface.get("concurrency") or {}
        for pair in concurrency.get("interleavings") or []:
            if not _covered_by_tokens(_transition_head(str(pair)), evidence_texts):
                errors.append(f"surface '{sid}': contended pair '{pair}' has no matching evidence claim")

        # --- hard error: atomicity.mechanism: none + contended resources ---
        atomicity = surface.get("atomicity") or {}
        contended = concurrency.get("contended") or []
        if atomicity.get("mechanism") == "none" and contended:
            errors.append(
                f"surface '{sid}': atomicity.mechanism is 'none' but concurrency.contended "
                f"is non-empty ({contended}) — a contended resource with no atomicity "
                f"mechanism is exactly the gap this field exists to force into the open"
            )

        # --- hard error: below_ui_reachable requires an api-kind proof -----
        if trust.get("below_ui_reachable") is True:
            kinds = {row.get("kind") for row in evidence_rows}
            if "api" not in kinds:
                errors.append(
                    f"surface '{sid}': trust.below_ui_reachable is true but no evidence row "
                    f"has kind: api — an API-reachable shape must have an API-level proof, "
                    f"not only browser-kind proofs"
                )

        # --- hard error: equivalent_verbs must not be reachable at a lower tier
        surface_tier = _surface_tier(surface)
        for ev in actors.get("equivalent_verbs") or []:
            verb = str(ev.get("verb", ""))
            other = _resolve_verb_surface(verb, surface_by_id)
            if other is None or surface_tier is None:
                continue  # can't verify without a matching surface in this file
            other_tier = _surface_tier(other)
            if other_tier is None:
                continue
            if other_tier < surface_tier:
                errors.append(
                    f"surface '{sid}': equivalent_verbs entry '{verb}' (surface "
                    f"'{other.get('id')}', tier '{_PRIVILEGE_ORDER[other_tier]}') is reachable "
                    f"at a lower tier than '{sid}' (tier '{_PRIVILEGE_ORDER[surface_tier]}') — "
                    f"verbs with overlapping effect must not be reachable at a lower tier"
                )

        # --- HAR-004: high-risk surfaces need attributable, pre-implementation
        # property framing. Only surfaces flagged high-risk by _is_high_risk_surface
        # need this — a trivial read-only surface with no denial, no illegal
        # transition, no contention, and no required trust input carries none of
        # this ceremony, matching the same proportionality as the six-section
        # requirement (which also only bites on surfaces that declare that shape).
        if _is_high_risk_surface(surface, production_impacting):
            framing = surface.get("property_framing")
            if not framing:
                errors.append(
                    f"surface '{sid}': high-risk (declares a denial, illegal transition, "
                    f"contended resource, or required/below-UI trust input) but has no "
                    f"property_framing — record who framed this property and when, "
                    f"before implementation starts"
                )
            else:
                author = framing.get("property_author")
                authored_at = _parse_iso(framing.get("authored_at"))
                if not author:
                    errors.append(f"surface '{sid}': property_framing.property_author is required on a high-risk surface")
                if not authored_at:
                    errors.append(
                        f"surface '{sid}': property_framing.authored_at is missing or not a "
                        f"valid ISO-8601 timestamp"
                    )
                approver = framing.get("independent_approver") or {}
                if approver:
                    approver_name = approver.get("name")
                    approved_at = _parse_iso(approver.get("approved_at"))
                    if not approver_name or not approved_at:
                        errors.append(
                            f"surface '{sid}': independent_approver is present but missing "
                            f"name/approved_at — an approver with no identity or timestamp is "
                            f"unaccountable, not independent"
                        )
                    elif author and approver_name == author:
                        errors.append(
                            f"surface '{sid}': independent_approver '{approver_name}' is the "
                            f"same identity as property_author — an approver must be distinct "
                            f"from the author"
                        )
                    elif authored_at and approved_at and approved_at < authored_at:
                        errors.append(
                            f"surface '{sid}': independent_approver.approved_at is before "
                            f"property_framing.authored_at — approval cannot precede the "
                            f"property it approves"
                        )

    return errors


def _surface_tier(surface: dict[str, Any]) -> int | None:
    """The least-privileged role allowed through this surface — the actual
    gate floor. None if no recognized role is allowed."""
    matrix = (surface.get("actors") or {}).get("matrix") or []
    ranks = [
        _PRIVILEGE_RANK[row["role"]]
        for row in matrix
        if row.get("allowed") and row.get("role") in _PRIVILEGE_RANK
    ]
    return min(ranks) if ranks else None


def _resolve_verb_surface(verb: str, surface_by_id: dict[str, Any]) -> dict[str, Any] | None:
    """Resolve an equivalent_verbs `verb` string to another surface in the
    same file. Matches by surface id, or by the verb's trailing dotted
    segment appearing in a surface id or route (e.g. "agent.archive" matches
    a surface whose route mentions "archive")."""
    if verb in surface_by_id:
        return surface_by_id[verb]
    tail = verb.rsplit(".", 1)[-1].lower()
    if not tail:
        return None
    for sid, surface in surface_by_id.items():
        haystack = f"{sid} {surface.get('route', '')}".lower()
        if tail in haystack:
            return surface
    return None


# --------------------------------------------------------------------------
# verify
# --------------------------------------------------------------------------


@dataclass
class ClaimResult:
    surface_id: str
    claim: str
    disposition: str
    proof: str | None
    passed: bool
    detail: str


@dataclass
class VerifyResult:
    ok: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    accepted_risk_register: list[dict[str, Any]] = field(default_factory=list)
    claims: list[ClaimResult] = field(default_factory=list)
    updated_risk: dict[str, Any] | None = None


def _run(cmd: list[str], cwd: Path) -> tuple[int, str]:
    try:
        proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=600)
    except FileNotFoundError as exc:
        return 127, f"command not found: {exc}"
    return proc.returncode, proc.stdout + proc.stderr


def _proof_file(proof: str) -> str:
    """A proof is `path::nodeid` or a bare path; return just the path part."""
    return proof.split("::", 1)[0]


def proof_kind_for(proof: str) -> str:
    """Which runner can execute this proof — decided by the file, not by the
    claim's declared `kind:`.

    The claim's `kind` says what SORT of evidence it is (api, browser, infra,
    static, interleaving); this says what program can run the file. They are
    related but not the same, and conflating them is how a claim ends up
    labelled `browser` while its proof is a pytest module, or vice versa. The
    file extension is the only thing that decides whether pytest or Playwright
    can load it.
    """
    path = _proof_file(proof)

    # Location, not extension. A Playwright spec and a Vitest file are both
    # TypeScript; only where they live says which program can run them. The
    # first version of this dispatched on extension alone and routed the 7
    # frontend unit tests to Playwright, which cannot execute them.
    if path.startswith("e2e/"):
        return "browser"
    if path.startswith("frontend/") and path.endswith((".test.ts", ".test.tsx")):
        return "vitest"
    if path.endswith((".ts", ".tsx", ".js", ".mjs")):
        # TypeScript outside both known homes. Treated as browser because e2e/
        # is where this repo's non-Vitest TypeScript tests live, and guessing
        # pytest would be strictly worse — pytest cannot load any of them.
        return "browser"
    return "pytest"


# Evidence kinds whose proof must be a browser spec. RISK-SCHEMA.yaml's
# vocabulary calls this `e2e`; `browser` is accepted as a synonym because
# check.py's invariant records and IMPLEMENTATION_LOOP both use that word, and
# a claim rejected over which of two names for one idea it used would be a
# tax on nothing.
_BROWSER_KINDS = {"e2e", "browser"}

# A frontend unit test is unit-shaped evidence: it runs against mocked fetch,
# no browser, no database. Labelling one `e2e` would describe a journey that
# never happened, so the kinds that may carry a Vitest proof are the same ones
# a pytest proof may carry.
_VITEST_KINDS = {"unit", "api", "static"}


_PY_ASSERT_RE = re.compile(r"^\s*(assert\b|self\.assert[A-Za-z]*\()")
_TS_ASSERT_RE = re.compile(r"(^|[^\w.])expect\s*\(")


def _file_at_commit(path: str, sha: str, repo_root: Path) -> str | None:
    """File content as of a commit, or None if it did not exist there."""
    rc, out = _run(["git", "show", f"{sha}:{path}"], repo_root)
    return out if rc == 0 else None


def count_assertions(source: str, path: str) -> int:
    """Assertion-bearing lines in a proof file.

    Coarse on purpose. It counts lines, not meaning: `assert` at the start of a
    statement for Python, `expect(` for Playwright. It does not parse, so it
    cannot tell a strong assertion from a weak one — that judgment stays with
    the reviewer.

    What it CAN do is refuse the lazy bad-faith case: a proof that lost
    assertions while its claim says it was strengthened. Comments and string
    literals are excluded, or the count could be inflated by writing the word
    in prose, which is exactly the move this exists to make harder.
    """
    total = 0
    is_ts = path.endswith((".ts", ".tsx", ".js", ".mjs"))
    in_block_comment = False
    in_docstring = False
    docstring_delim = ""
    in_template = False

    for raw in source.splitlines():
        line = raw.strip()

        # Python triple-quoted strings and TS template literals span lines and
        # routinely contain the words this counts. Every test file in this
        # repository has long docstrings, several using "assert" in prose to
        # describe what they check. Counting those inflates a proof's assertion
        # count — and inflating the BEFORE side is precisely what would let a
        # real weakening pass as non-decreasing.
        if in_docstring:
            if docstring_delim in line:
                in_docstring = False
            continue
        if in_template:
            if "`" in line:
                in_template = False
            continue
        if in_block_comment:
            if "*/" in line:
                in_block_comment = False
            continue

        if line.startswith("#") or line.startswith("//"):
            continue
        if line.startswith("/*"):
            in_block_comment = "*/" not in line
            continue

        if not is_ts:
            opened = ""
            for delim in ('"""', "'''"):
                if line.startswith(delim):
                    opened = delim
                    break
            if opened:
                # A one-line docstring opens and closes on the same line and is
                # simply skipped; an unbalanced one opens a multi-line block.
                if line.count(opened) == 1:
                    in_docstring = True
                    docstring_delim = opened
                continue

        if is_ts and line.count("`") % 2 == 1:
            # `continue`, not fall through: the regex below can only strip a
            # COMPLETE backtick pair, so text after an unterminated opening
            # backtick would stay exposed and be counted. Skipping the opening
            # line matches how the docstring branch above already behaves, and
            # keeps the error on the safe side — a missed assertion undercounts,
            # where a counted one inflates, and inflation is what masks a
            # weakening.
            in_template = True
            continue

        stripped = re.sub(r'("[^"]*"|\'[^\']*\'|`[^`]*`)', "", line)
        if is_ts:
            if _TS_ASSERT_RE.search(stripped):
                total += 1
        elif _PY_ASSERT_RE.match(stripped):
            total += 1
    return total


def amendment_is_consistent_with_diff(before: str, after: str, path: str) -> bool:
    """False when a proof LOST assertions across the task's commits.

    Equality passes deliberately: tightening `assert x` into `assert x == 1`
    strengthens a test without changing the count, and it is the commonest
    honest correction. Refusing it would recreate the original defect —
    punishing authors for improving a weak test — one layer down.
    """
    return count_assertions(after, path) >= count_assertions(before, path)


def kind_matches_proof(claim: dict[str, Any]) -> bool:
    """True when a claim's declared evidence kind agrees with the runner its
    proof file actually resolves to.

    `proof_kind_for` decides the RUNNER from the extension, which is correct —
    a label cannot change what program can load a file. This is the other half:
    the label must not disagree with the evidence. A claim reading `kind: api`
    whose proof is a Playwright spec describes something that never happened,
    and the ledger is read by people who will not re-derive the runner from the
    extension.

    A claim with no proof is NOT a mismatch. That is the honest
    pre-implementation state and verify already reports it; emitting a second
    error for one condition would train authors to ignore both.
    """
    proof = claim.get("proof")
    if not proof:
        return True

    declared = (claim.get("kind") or "").strip().lower()
    if not declared:
        return True  # absent kind is a separate schema concern, not a mismatch

    runner = proof_kind_for(proof)
    if runner == "vitest":
        return declared in _VITEST_KINDS
    return (declared in _BROWSER_KINDS) == (runner == "browser")


def amendment_is_declared(claim: dict[str, Any]) -> bool:
    """True when a claim declares, with a reason, that its proof was amended
    during this task — and declares it as a strengthening.

    Replaces a rule that counted commits. Counting could only ask "was this
    file touched more than once", which conflates weakening a test after it
    failed (the thing worth stopping) with strengthening one after it passed
    for the wrong reason (the thing worth encouraging). TASK-0005 did the
    latter twice; one of those corrections fixed an assertion that passed
    without checking anything.

    The rule keeps its teeth in three ways: an undeclared amendment still
    fails, a declaration without a real reason still fails, and a declaration
    that honestly says "weakened" still fails. Declaring makes an amendment
    visible and reviewable; it does not make it permitted.
    """
    amendment = claim.get("proof_amended")
    if not isinstance(amendment, dict):
        return False

    reason = amendment.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        return False

    # Absent `direction` is treated as strengthened only when the reason is
    # substantive; the point is a human sentence a reviewer can weigh, not a
    # field being present.
    direction = (amendment.get("direction") or "strengthened").strip().lower()
    if direction != "strengthened":
        return False

    return len(reason.strip()) >= 20


def _collects_and_passes(proof: str, repo_root: Path) -> tuple[bool, str]:
    """Collect, then run — the two-step shape matters and is preserved for both
    runners. A proof that no longer collects has stopped being a proof even if
    nothing reports a failure, which is the whole point of proof liveness.

    Until this dispatched on the runner, every proof went through pytest, so a
    Playwright spec could never be attached to a claim at all (see
    tests/harness/test_risk_proof_dispatch.py, and D1 in
    docs/harness-defects-2026-08-26.md).
    """
    runner = proof_kind_for(proof)
    if runner == "browser":
        return _browser_collects_and_passes(proof, repo_root)
    if runner == "vitest":
        return _vitest_collects_and_passes(proof, repo_root)
    return _pytest_collects_and_passes(proof, repo_root)


_PASSED_COUNT_RE = re.compile(r"(\d+)\s+passed", re.IGNORECASE)
_SKIPPED_COUNT_RE = re.compile(r"(\d+)\s+skipped", re.IGNORECASE)


def proof_output_shows_a_test_ran(output: str) -> tuple[bool, str]:
    """Did this proof actually execute at least one test, and skip none?

    The question every runner has to answer, asked once here rather than three
    times differently. All three variants previously asked only "did the
    command fail?", and a skip is not a failure — so a proof file whose only
    test was skipped came back as passing evidence in the ledger,
    indistinguishable from evidence that genuinely ran.

    Strict on skips, matching gate.py's SKIPPED_BLOCKING_MARKER stance: a proof
    that is partly unexecuted is partly unproven, and the claim resting on it
    cannot say which part. This project's CLAUDE.md forbids skips outside that
    one deliberate pattern anyway — but a checker that assumes the policy is
    obeyed has stopped checking.

    Fails closed on an unrecognised summary. Silence is not evidence: a runner
    whose output shape changes should refuse rather than be assumed fine.
    """
    skipped = _SKIPPED_COUNT_RE.search(output or "")
    if skipped and int(skipped.group(1)) > 0:
        return False, (
            f"proof reports {skipped.group(1)} skipped test(s) — an unexecuted test is not "
            "evidence, and a partly-skipped proof cannot say which part of its claim held"
        )

    passed = _PASSED_COUNT_RE.search(output or "")
    if not passed:
        return False, (
            "proof output reports no passing tests; a run that executed nothing cannot support "
            "a claim (output tail: " + " ".join((output or "").split()[-12:]) + ")"
        )
    if int(passed.group(1)) < 1:
        return False, "proof reports 0 passing tests"

    return True, f"{passed.group(1)} passing test(s)"


def _pytest_collects_and_passes(proof: str, repo_root: Path) -> tuple[bool, str]:
    rc, out = _run([sys.executable, "-m", "pytest", "--collect-only", "-q", proof], repo_root)
    if rc != 0 or "no tests ran" in out.lower() or "0 collected" in out.lower():
        return False, f"collection failed:\n{out}"
    rc, out = _run([sys.executable, "-m", "pytest", "-q", proof], repo_root)
    if rc != 0:
        return False, f"proof did not pass at HEAD:\n{out}"
    ran, reason = proof_output_shows_a_test_ran(out)
    if not ran:
        return False, f"{reason}\n{out}"
    return True, out


def _vitest_collects_and_passes(proof: str, repo_root: Path) -> tuple[bool, str]:
    """Frontend unit tests, run from `frontend/` where the config and
    node_modules live.

    Classifying a proof as vitest without being able to RUN one would be worse
    than the misclassification it replaces: the claim would look attachable and
    then fail at verify time with an error about Playwright.

    Vitest has no separate collect step, so the collect-and-run property is
    expressed as: the run must report at least one passing test. A run that
    matched no files exits 1 with "No test files found", which is caught here
    rather than read as a pass.
    """
    frontend_root = repo_root / "frontend"
    if not frontend_root.exists():
        return False, f"vitest proof {proof!r} but no frontend/ directory exists at {frontend_root}"

    path = _proof_file(proof)
    relative = path[len("frontend/"):] if path.startswith("frontend/") else path

    rc, out = _run(["npx", "vitest", "run", relative], frontend_root)
    if rc != 0:
        return False, f"vitest proof did not pass at HEAD:\n{out}"
    ran, reason = proof_output_shows_a_test_ran(out)
    if not ran:
        return False, f"vitest proof {relative!r}: {reason}\n{out}"
    return True, out


def _browser_collects_and_passes(proof: str, repo_root: Path) -> tuple[bool, str]:
    """Playwright equivalent, run from `e2e/` because that is where the config
    and node_modules live.

    Two traps this has to handle, both learned the hard way in TASK-0005:

    1. `npx playwright test --list` reports `Total: 0 tests in 0 files` for the
       WHOLE suite when ANY spec fails to import — so a zero-collection result
       says nothing about THIS proof specifically. The message therefore names
       the possibility rather than blaming the proof.
    2. Paths are given relative to the repository root (`e2e/tests/x.spec.ts`)
       but Playwright resolves them relative to `e2e/`, so the prefix is
       stripped before handing the path over.
    """
    e2e_root = repo_root / "e2e"
    if not e2e_root.exists():
        return False, f"browser proof {proof!r} but no e2e/ directory exists at {e2e_root}"

    path = _proof_file(proof)
    relative = path[len("e2e/"):] if path.startswith("e2e/") else path

    rc, out = _run(["npx", "playwright", "test", "--list", relative], e2e_root)
    if rc != 0 or "0 tests" in out.lower():
        return False, (
            f"collection failed for browser proof {relative!r}:\n{out}\n"
            "(note: Playwright reports 0 tests for the entire suite when any one spec fails to "
            "import, so this may be another file's broken import rather than this proof)"
        )

    rc, out = _run(["npx", "playwright", "test", relative], e2e_root)
    if rc != 0:
        return False, f"browser proof did not pass at HEAD:\n{out}"
    ran, reason = proof_output_shows_a_test_ran(out)
    if not ran:
        return False, f"{reason}\n{out}"
    return True, out


def _current_head_sha(repo_root: Path) -> str | None:
    rc, out = _run(["git", "rev-parse", "HEAD"], repo_root)
    return out.strip() if rc == 0 else None


def _first_appearance_sha(path: str, repo_root: Path) -> str | None:
    """Sha of the commit that first added `path`, or None if it has no
    history in this repo (e.g. still untracked)."""
    rc, out = _run(["git", "log", "--diff-filter=A", "--format=%H", "--reverse", "--", path], repo_root)
    if rc != 0:
        return None
    lines = [line for line in out.strip().splitlines() if line]
    return lines[0] if lines else None


def _is_ancestor(ancestor: str, descendant: str, repo_root: Path) -> bool:
    rc, _ = _run(["git", "merge-base", "--is-ancestor", ancestor, descendant], repo_root)
    return rc == 0


def _commits_touching(path: str, commits: list[str], repo_root: Path) -> list[str]:
    touching = []
    for sha in commits:
        # --root: an initial commit (no parent) shows no diff from
        # diff-tree without it, which would silently miss a proof file
        # introduced in a task's first commit.
        rc, out = _run(["git", "diff-tree", "--no-commit-id", "--name-only", "-r", "--root", sha], repo_root)
        if rc == 0 and path in out.splitlines():
            touching.append(sha)
    return touching


def verify_risk(risk: dict[str, Any], *, repo_root: Path, task: dict[str, Any] | None = None) -> VerifyResult:
    result = VerifyResult(ok=True)
    head_sha = _current_head_sha(repo_root)
    task_commits: list[str] = (task or {}).get("commits") or []

    surfaces = risk.get("surfaces") or []
    if not surfaces:
        # `for surface in risk.get("surfaces") or []` over an empty list
        # would otherwise iterate zero times and leave ok=True with no
        # errors — indistinguishable from a genuinely fully-verified risk
        # yaml. Zero surfaces discovered must fail loudly, not pass
        # vacuously (the same failure shape as U5's string-annotation bug:
        # a check that silently finds nothing looks identical to a clean
        # pass).
        result.errors.append("risk yaml declares no surfaces — nothing to verify")
        result.ok = False
        result.updated_risk = risk
        return result

    production_impacting = bool(risk.get("production_impacting"))

    for surface in surfaces:
        sid = surface.get("id", "<unnamed surface>")

        # --- HAR-004: high-risk property framing must predate implementation.
        # By verify (gate) time the implementation exists, so unlike lint
        # (proposal time, when implementation_started_at is legitimately
        # still null) its absence here is itself a hard error. A late
        # independent_approver.approved_at does NOT satisfy the ordering
        # check — a post-implementation approval is real evidence but is
        # never relabeled as pre-implementation framing (kept in its own
        # field, never collapsed into authored_at).
        if _is_high_risk_surface(surface, production_impacting):
            framing = surface.get("property_framing") or {}
            impl_started = _parse_iso(framing.get("implementation_started_at"))
            if not impl_started:
                result.errors.append(
                    f"surface '{sid}': high-risk surface has no "
                    f"property_framing.implementation_started_at — required by gate time"
                )
                result.ok = False
            else:
                authored_at = _parse_iso(framing.get("authored_at"))
                approver = framing.get("independent_approver") or {}
                approved_at = _parse_iso(approver.get("approved_at"))
                author_ok = authored_at is not None and authored_at <= impl_started
                approver_ok = approved_at is not None and approved_at <= impl_started
                if not author_ok and not approver_ok:
                    result.errors.append(
                        f"surface '{sid}': property_framing was not established before "
                        f"implementation started (authored_at={framing.get('authored_at')!r}, "
                        f"independent_approver.approved_at={approver.get('approved_at')!r}, "
                        f"implementation_started_at={framing.get('implementation_started_at')!r}) "
                        f"— a property framed only after implementation began is a defective "
                        f"oracle: implementation and verification share the same assumptions"
                    )
                    result.ok = False

        evidence_rows = surface.get("evidence") or []
        if not evidence_rows:
            result.errors.append(f"surface '{sid}': has no evidence rows — nothing to verify")
            result.ok = False
            continue
        for row in evidence_rows:
            claim = row.get("claim", "<unnamed claim>")
            disposition = row.get("disposition")
            proof = row.get("proof")

            if disposition in ("accepted-risk", "deferred"):
                result.accepted_risk_register.append(
                    {"surface": sid, "claim": claim, "disposition": disposition, "accepted_risk": row.get("accepted_risk")}
                )
                result.claims.append(ClaimResult(sid, claim, disposition, proof, passed=False, detail="not counted as proof (by design)"))
                continue

            if not proof:
                msg = f"surface '{sid}' claim '{claim}': disposition '{disposition}' has no proof"
                if disposition == "blocking":
                    result.errors.append(msg)
                    result.ok = False
                result.claims.append(ClaimResult(sid, claim, disposition, proof, passed=False, detail=msg))
                continue

            proof_path = _proof_file(proof)
            if not (repo_root / proof_path).exists():
                msg = f"surface '{sid}' claim '{claim}': proof file '{proof_path}' does not exist"
                result.errors.append(msg)
                result.ok = False
                result.claims.append(ClaimResult(sid, claim, disposition, proof, passed=False, detail=msg))
                continue

            passed, detail = _collects_and_passes(proof, repo_root)
            if not passed and disposition == "blocking":
                result.errors.append(f"surface '{sid}' claim '{claim}': {detail}")
                result.ok = False
            result.claims.append(ClaimResult(sid, claim, disposition, proof, passed=passed, detail=detail))
            if passed and head_sha:
                row["verified_sha"] = head_sha

            # --- ancestry: proof introduced after implementation began -----
            # (flag only, per plan: a legitimately TDD'd fix has the test
            # landing first, so a violation is worth a human look, not an
            # automatic reject.)
            if task_commits:
                first_sha = _first_appearance_sha(proof_path, repo_root)
                first_commit = task_commits[0]
                if first_sha and first_sha != first_commit and not _is_ancestor(first_sha, first_commit, repo_root):
                    result.warnings.append(
                        f"surface '{sid}' claim '{claim}': proof '{proof_path}' was first "
                        f"committed at {first_sha[:12]}, which is not an ancestor of this "
                        f"task's first commit {first_commit[:12]} — the proof may have been "
                        f"written after the implementation it proves"
                    )

                # --- hard error: proof modified within the same task -------
                touching = _commits_touching(proof_path, task_commits, repo_root)
                # Second layer, when an amendment IS declared: check the
                # declaration against what the commits actually did. The
                # declaration carries the human reason a reviewer needs; this
                # refuses the case a plausible sentence cannot rescue — a proof
                # that LOST assertions while claiming to be strengthened.
                if len(touching) > 1 and amendment_is_declared(row):
                    first_content = _file_at_commit(proof_path, touching[0], repo_root)
                    last_content = _file_at_commit(proof_path, touching[-1], repo_root)
                    if first_content is not None and last_content is not None:
                        if not amendment_is_consistent_with_diff(
                            first_content, last_content, proof_path
                        ):
                            result.errors.append(
                                f"surface '{sid}' claim '{claim}': proof '{proof_path}' declares "
                                f"proof_amended direction 'strengthened', but it LOST assertions "
                                f"across this task's commits "
                                f"({count_assertions(first_content, proof_path)} -> "
                                f"{count_assertions(last_content, proof_path)}). A declaration "
                                f"cannot make a weakening admissible."
                            )
                            result.ok = False

                if len(touching) > 1 and not amendment_is_declared(row):
                    result.errors.append(
                        f"surface '{sid}' claim '{claim}': proof '{proof_path}' was modified "
                        f"in {len(touching)} commits within this task ({[s[:12] for s in touching]}) "
                        f"— the proof is itself a mutation surface. If the proof was "
                        f"STRENGTHENED, declare it on the claim: proof_amended: {{reason: "
                        f"'<what changed and why the earlier version was too weak>', direction: "
                        f"strengthened}}. An undeclared amendment, an empty reason, or a "
                        f"declared weakening all still fail."
                    )
                    result.ok = False

    result.updated_risk = risk
    return result


# --------------------------------------------------------------------------
# file resolution + CLI
# --------------------------------------------------------------------------

_TASK_ID_RE = re.compile(r"^TASK-\d{4}$")


def _resolve_risk_path(arg: str) -> Path:
    if _TASK_ID_RE.match(arg):
        task_path = TASKS_DIR / f"{arg}.yaml"
        if not task_path.exists():
            raise FileNotFoundError(f"no task file at {task_path}")
        task = load_yaml(task_path)
        risk_field = task.get("risk")
        if not risk_field or risk_field == "retro":
            raise ValueError(f"{arg} has no risk yaml (risk: {risk_field!r})")
        return TASKS_DIR / risk_field
    return Path(arg)


def _resolve_task(risk: dict[str, Any]) -> dict[str, Any] | None:
    task_id = risk.get("task")
    if not task_id:
        return None
    task_path = TASKS_DIR / f"{task_id}.yaml"
    if not task_path.exists():
        return None
    return load_yaml(task_path)


def _dump_yaml(path: Path, data: Any) -> None:
    import yaml

    with path.open("w", encoding="utf-8") as fh:
        yaml.safe_dump(data, fh, sort_keys=False, allow_unicode=True, width=88)


def _cmd_lint(args: argparse.Namespace) -> int:
    path = _resolve_risk_path(args.target)
    risk = load_yaml(path)
    errors = lint_risk(risk)
    if not errors:
        print(f"[lint] {path}: clean")
        return 0
    print(f"[lint] {path}: {len(errors)} error(s)")
    for err in errors:
        print(f"  - {err}")
    return 1


def _cmd_verify(args: argparse.Namespace) -> int:
    path = _resolve_risk_path(args.target)
    risk = load_yaml(path)
    task = _resolve_task(risk)
    result = verify_risk(risk, repo_root=REPO_ROOT, task=task)

    for claim in result.claims:
        mark = "PASS" if claim.passed else ("SKIP" if claim.disposition != "blocking" else "FAIL")
        print(f"[{mark}] {claim.surface_id} :: {claim.claim} ({claim.disposition})")

    if result.accepted_risk_register:
        print("\n--- accepted-risk / deferred register (never counted as proof) ---")
        for row in result.accepted_risk_register:
            print(f"  - {row['surface']} :: {row['claim']} ({row['disposition']}) {row.get('accepted_risk')}")

    if result.warnings:
        print("\n--- warnings (flagged, not fatal) ---")
        for w in result.warnings:
            print(f"  - {w}")

    if result.errors:
        print("\n--- hard errors ---")
        for e in result.errors:
            print(f"  - {e}")

    if not args.dry_run and result.updated_risk is not None:
        result.updated_risk["updated_at"] = datetime.now(timezone.utc).isoformat()
        _dump_yaml(path, result.updated_risk)

    return 0 if result.ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    lint_p = sub.add_parser("lint", help="check a risk yaml is internally consistent")
    lint_p.add_argument("target", help="TASK-NNNN or a path to a *.risk.yaml file")
    lint_p.set_defaults(func=_cmd_lint)

    verify_p = sub.add_parser("verify", help="check every evidence row's proof actually passes at HEAD")
    verify_p.add_argument("target", help="TASK-NNNN or a path to a *.risk.yaml file")
    verify_p.add_argument("--dry-run", action="store_true", help="don't write verified_sha back to the file")
    verify_p.set_defaults(func=_cmd_verify)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except DuplicateKeyError as exc:
        # Fix 03 §5: a tool must never write into a record it could not
        # load faithfully.
        print(f"refuse: {exc.path}:{exc.line}: key {exc.key!r} repeated", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
