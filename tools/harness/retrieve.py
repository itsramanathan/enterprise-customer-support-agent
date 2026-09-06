"""Retrieval: given a task (or explicit files), print the memories worth
pasting into the agent's prompt before it starts work.

    python3 -m tools.harness.retrieve TASK-0002
    python3 -m tools.harness.retrieve --files docker-compose.yml
    python3 -m tools.harness.retrieve TASK-0002 --diff BASE..HEAD
    python3 -m tools.harness.retrieve reconcile TASK-0002 --range BASE..HEAD

Deliberately simple matching — no embeddings, no vector store, the corpus is
a handful of YAML files:

  * path overlap between predicted_files and each experience's scope.files,
    including directory-prefix matches;
  * keyword overlap between the task's title/contracts_touched and each
    experience's trigger.when;
  * every ACTIVE invariant derived from a matched experience comes along.

On top of that similarity-based matching, two things do NOT depend on a
match at all:

  * every ACTIVE `severity: critical` invariant prints unconditionally, in
    its own section — D7's fix. Retrieval provisions context; it is not
    where critical invariants are enforced (that's tests/invariants/, M4).
    A critical rule must not vanish just because the new task doesn't
    resemble the incident that produced it.
  * a record flagged stale (by check.py, or by any `proof_status` other
    than "passing"/unset — fix 05b: `broken`, `blocked`, and any future
    non-passing value alike) is withheld from normal results rather than
    silently dropped, and named in its own "stale memory withheld" section
    — the original defect (a dead invariant going unnoticed) must not be
    reproduced by retrieval quietly doing the same thing in a new form.

Only ACTIVE records are ever returned as similarity hits or as unconditional
criticals. Non-ACTIVE, non-stale states (e.g. SUPERSEDED — it has a
successor, that's not the defect class this exists for) stay silently
excluded, as before. Hits are ranked, capped at 15; criticals and withheld
items are not capped.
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

from tools.harness._cli_ids import non_blank_id, non_blank_range
from tools.harness._store import (
    DEFAULT_HARNESS_DIR,
    REPO_ROOT,
    load_experiences,
    load_invariants,
    load_yaml,
)
from tools.harness._yaml import DuplicateKeyError, dump_roundtrip, load_roundtrip, load_strict_file
from tools.harness.analysis import in_scope_paths

_TASK_ID_RE = re.compile(r"^TASK-\d{4}$")


class MalformedFieldError(Exception):
    """Fix 18-B: a ledger field whose declared SCHEMA.yaml shape is
    violated in a way `reconcile()` cannot safely proceed past.

    The real crash this exists to prevent: `retrieve reconcile TASK-0006
    --range ...` raised `TypeError: cannot use
    'ruamel.yaml.comments.CommentedMap' as a set element` because a
    `contracts_touched` list item written as an unquoted `- key: value`
    parses as a one-key YAML mapping, not a string — SCHEMA.yaml declares
    `contracts_touched` as a list of strings, but nothing checked that
    shape before `set(predicted_contracts)` tried to hash the unhashable
    element. `reconcile()` now validates the shape up front and raises
    this instead, naming the task, the field, and the offending element —
    the same "raise a stable, catchable object at the refuse boundary"
    pattern `DuplicateKeyError` (tools/harness/_yaml.py) already uses.
    `run_reconcile()` catches it and prints a `refuse:` line, never a
    traceback."""

    def __init__(self, *, task_id: str, field: str, element: Any) -> None:
        self.task_id = task_id
        self.field = field
        self.element = element
        super().__init__(
            f"{task_id}: {field} contains a non-string element {element!r} — SCHEMA.yaml "
            f"declares {field} as a list of strings; an unquoted '- key: value' list item "
            "parses as a one-key mapping, not a string"
        )

MAX_HITS = 15
_WORD_RE = re.compile(r"[a-z0-9]+")
_STOPWORDS = {
    "a", "an", "and", "the", "to", "of", "is", "in", "on", "or", "be", "at",
    "for", "with", "as", "it", "its", "not", "this", "that", "must", "than",
}

# Relative-import specifiers only (first-degree, no package/bare-specifier
# resolution) — `from '...'`, `import '...'`, `require('...')`, and Python's
# `from .x import y` / `import .x`.
_TS_IMPORT_RE = re.compile(r"""(?:from|import|require\()\s*['"](\.[^'"]+)['"]""")
_PY_IMPORT_RE = re.compile(r"""^\s*from\s+(\.[\w.]*)\s+import\b""", re.MULTILINE)

_SOURCE_SUFFIXES = (".ts", ".tsx", ".js", ".jsx", ".py")


def _tokenize(text: str) -> set[str]:
    return {w for w in _WORD_RE.findall(text.lower()) if w not in _STOPWORDS and len(w) > 2}


def _path_parts_match(a: str, b: str) -> bool:
    """True if one path is a prefix of the other's directory segments."""
    a_parts = Path(a).parts
    b_parts = Path(b).parts
    shorter, longer = (a_parts, b_parts) if len(a_parts) <= len(b_parts) else (b_parts, a_parts)
    return len(shorter) > 0 and longer[: len(shorter)] == shorter


def _is_stale(record: dict[str, Any]) -> tuple[bool, str | None]:
    """Read check.py's staleness signals defensively — check.py may not have
    landed yet (it's a concurrent unit), so absence of every signal means
    "nothing flagged", not an error. Three signals are read, all optional:
    an explicit `stale: true` field, a non-passing `proof_status`, and
    `state: STALE` (distinct from the ordinary ACTIVE/SUPERSEDED lifecycle
    states already handled by the caller).

    Fix 05b: `proof_status` withholding is `not in (None, "passing")`, not
    an equality check against the single literal "broken". Fix 05 gave
    check.py a second non-passing value (`blocked` — the environment a
    proof depends on was unavailable, distinct from the proof itself being
    broken) and kickoff.py already documents a third ("pending", an
    UNENFORCED marker). An unproven claim is not evidence regardless of
    WHY it is unproven, so this withholds on every value except the two
    that mean "verified clean" (`passing`) or "never stamped" (`None`) —
    a status this enumeration doesn't yet know about defaults to withheld,
    not served, which is the fail-closed direction to be wrong in."""
    if record.get("stale"):
        reason = record.get("stale_reason") or "flagged stale"
        return True, reason
    proof_status = record.get("proof_status")
    if proof_status not in (None, "passing"):
        return True, f"proof_status: {proof_status}"
    if record.get("state") == "STALE":
        return True, "state: STALE"
    return False, None


@dataclass
class Hit:
    kind: str  # "experience" | "invariant"
    id: str
    score: int
    reasons: list[str] = field(default_factory=list)
    record: dict[str, Any] = field(default_factory=dict)


@dataclass
class Withheld:
    kind: str  # "experience" | "invariant"
    id: str
    reason: str


@dataclass
class RetrievalResult:
    hits: list[Hit] = field(default_factory=list)
    critical: list[Hit] = field(default_factory=list)
    withheld: list[Withheld] = field(default_factory=list)


def _match_experiences(
    experiences: list[dict[str, Any]], predicted_files: list[str], keywords: set[str]
) -> tuple[list[Hit], list[Withheld]]:
    hits: list[Hit] = []
    withheld: list[Withheld] = []
    for exp in experiences:
        state = exp.get("state")
        if state != "ACTIVE" and state != "STALE":
            continue
        reasons: list[str] = []
        score = 0

        scope_files = exp.get("scope", {}).get("files", [])
        for pf in predicted_files:
            for sf in scope_files:
                if _path_parts_match(pf, sf):
                    reasons.append(f"path overlap: predicted_files '{pf}' ~ scope.files '{sf}'")
                    score += 10

        trigger_text = " ".join(exp.get("trigger", {}).get("when", []))
        trigger_tokens = _tokenize(trigger_text)
        shared = keywords & trigger_tokens
        for tok in sorted(shared):
            reasons.append(f"keyword overlap: '{tok}' in trigger.when and task title/contracts_touched")
            score += 1

        if not reasons:
            continue

        stale, stale_reason = _is_stale(exp)
        if stale:
            withheld.append(Withheld(kind="experience", id=exp["id"], reason=stale_reason or "stale"))
            continue

        hits.append(Hit(kind="experience", id=exp["id"], score=score, reasons=reasons, record=exp))
    return hits, withheld


def _match_invariants(
    invariants: list[dict[str, Any]], matched_experience_ids: dict[str, int]
) -> tuple[list[Hit], list[Withheld]]:
    hits: list[Hit] = []
    withheld: list[Withheld] = []
    for inv in invariants:
        state = inv.get("state")
        if state != "ACTIVE" and state != "STALE":
            continue
        derived_from = inv.get("derived_from", [])
        matched = [exp_id for exp_id in derived_from if exp_id in matched_experience_ids]
        if not matched:
            continue

        stale, stale_reason = _is_stale(inv)
        if stale:
            withheld.append(Withheld(kind="invariant", id=inv["id"], reason=stale_reason or "stale"))
            continue

        score = max(matched_experience_ids[exp_id] for exp_id in matched)
        reasons = [f"derived_from matched experience {exp_id}" for exp_id in matched]
        hits.append(Hit(kind="invariant", id=inv["id"], score=score, reasons=reasons, record=inv))
    return hits, withheld


def _unconditional_critical(invariants: list[dict[str, Any]]) -> tuple[list[Hit], list[Withheld]]:
    """Every ACTIVE `severity: critical` invariant, regardless of whether it
    matched anything above — D7's fix. A stale-flagged critical invariant is
    withheld, not printed (retrieval refuses to serve stale records at all,
    even critical ones)."""
    critical: list[Hit] = []
    withheld: list[Withheld] = []
    for inv in invariants:
        if inv.get("severity") != "critical":
            continue
        state = inv.get("state")
        if state != "ACTIVE" and state != "STALE":
            continue

        stale, stale_reason = _is_stale(inv)
        if stale:
            withheld.append(Withheld(kind="invariant", id=inv["id"], reason=stale_reason or "stale"))
            continue
        if state != "ACTIVE":
            continue

        critical.append(
            Hit(
                kind="invariant",
                id=inv["id"],
                score=0,
                reasons=["severity: critical — prints unconditionally"],
                record=inv,
            )
        )
    return critical, withheld


def retrieve(
    harness_dir: Path, predicted_files: list[str], title: str, contracts_touched: list[str]
) -> RetrievalResult:
    experiences = load_experiences(harness_dir)
    invariants = load_invariants(harness_dir)

    keywords = _tokenize(title) | _tokenize(" ".join(contracts_touched))

    exp_hits, exp_withheld = _match_experiences(experiences, predicted_files, keywords)
    exp_scores = {h.id: h.score for h in exp_hits}
    inv_hits, inv_withheld = _match_invariants(invariants, exp_scores)
    critical, crit_withheld = _unconditional_critical(invariants)

    all_hits = exp_hits + inv_hits
    all_hits.sort(key=lambda h: (-h.score, h.id))

    withheld = exp_withheld + inv_withheld + crit_withheld
    # de-dupe (an invariant can be withheld both via match and via the
    # unconditional-critical pass)
    seen: set[tuple[str, str]] = set()
    deduped_withheld: list[Withheld] = []
    for w in withheld:
        key = (w.kind, w.id)
        if key in seen:
            continue
        seen.add(key)
        deduped_withheld.append(w)
    deduped_withheld.sort(key=lambda w: w.id)

    critical.sort(key=lambda h: h.id)

    return RetrievalResult(hits=all_hits[:MAX_HITS], critical=critical, withheld=deduped_withheld)


# --------------------------------------------------------------------------
# --diff mode: retrieve against actually-changed files, not just predicted
# ones — D8. First-degree imports only (direct importers/importees of a
# changed file); no transitive closure walker.
# --------------------------------------------------------------------------


def _git(repo_root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo_root), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout


def _changed_files(repo_root: Path, base: str, head: str) -> list[str]:
    out = _git(repo_root, "diff", "--name-only", f"{base}..{head}")
    return [line.strip() for line in out.splitlines() if line.strip()]


def _repo_files(repo_root: Path) -> list[str]:
    out = _git(repo_root, "ls-files")
    return [line.strip() for line in out.splitlines() if line.strip()]


def _extract_relative_imports(text: str) -> list[str]:
    specifiers = [m.group(1) for m in _TS_IMPORT_RE.finditer(text)]
    specifiers += [m.group(1) for m in _PY_IMPORT_RE.finditer(text)]
    return specifiers


def _resolve_specifier(importing_file: str, specifier: str, known_files: set[str]) -> str | None:
    """Resolve a relative import specifier against the importing file's
    directory to one of `known_files`. Tries the specifier as-is, then with
    each source suffix appended, then (NodeNext ESM) a `.js`-suffixed
    specifier resolved against the on-disk `.ts` source."""
    base_dir = Path(importing_file).parent
    candidate = (base_dir / specifier).as_posix()
    candidate = str(Path(candidate))  # normalize ./ and ../

    tries = [candidate]
    for suffix in _SOURCE_SUFFIXES:
        tries.append(candidate + suffix)
        tries.append(f"{candidate}/index{suffix}")
    if candidate.endswith(".js"):
        stem = candidate[: -len(".js")]
        for suffix in (".ts", ".tsx"):
            tries.append(stem + suffix)

    for t in tries:
        normalized = t.replace("\\", "/")
        if normalized in known_files:
            return normalized
    return None


def _first_degree_related(repo_root: Path, changed_files: list[str]) -> dict[str, str]:
    """Returns {file_path: reason} for every direct importer or importee of
    a changed file, excluding the changed files themselves."""
    all_files = _repo_files(repo_root)
    known = set(all_files)
    changed_set = set(changed_files)
    related: dict[str, str] = {}

    # importees: files a changed file directly imports
    for cf in changed_files:
        full = repo_root / cf
        if not full.is_file():
            continue
        try:
            text = full.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for specifier in _extract_relative_imports(text):
            resolved = _resolve_specifier(cf, specifier, known)
            if resolved and resolved not in changed_set:
                related.setdefault(resolved, f"imported by changed file '{cf}'")

    # importers: files that directly import a changed file
    for other in all_files:
        if other in changed_set:
            continue
        full = repo_root / other
        if not full.is_file() or full.suffix not in _SOURCE_SUFFIXES:
            continue
        try:
            text = full.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for specifier in _extract_relative_imports(text):
            resolved = _resolve_specifier(other, specifier, known)
            if resolved in changed_set:
                related.setdefault(other, f"imports changed file '{resolved}'")

    return related


def retrieve_diff(
    harness_dir: Path,
    repo_root: Path,
    base: str,
    head: str,
    predicted_files: list[str],
    title: str,
    contracts_touched: list[str],
) -> RetrievalResult:
    changed = _changed_files(repo_root, base, head)
    related = _first_degree_related(repo_root, changed)

    surface = list(dict.fromkeys(predicted_files + changed + list(related.keys())))
    result = retrieve(harness_dir, surface, title, contracts_touched)

    # Annotate hits that matched only via an actually-changed (not predicted)
    # file, so the report can call out an unpredicted surface.
    unpredicted = (set(changed) | set(related.keys())) - set(predicted_files)
    if unpredicted:
        for h in result.hits:
            for path in unpredicted:
                if any(path in r for r in h.reasons):
                    continue
                scope_files = h.record.get("scope", {}).get("files", []) if h.kind == "experience" else []
                if any(_path_parts_match(path, sf) for sf in scope_files):
                    h.reasons.append(f"diff match (not predicted): '{path}'")
    return result


# --------------------------------------------------------------------------
# reconcile: compare predicted_files against actually-changed files at
# completion — D9.
# --------------------------------------------------------------------------


def _contract_stems(files: list[str]) -> list[str]:
    return sorted({Path(f).stem for f in files if "src/contracts/" in f.replace("\\", "/")})


def reconcile(
    harness_dir: Path, repo_root: Path, task_id: str, range_spec: str, *, dry_run: bool = False
) -> dict[str, Any]:
    """Raises `tools.harness._yaml.DuplicateKeyError` (uncaught here, on
    purpose) if `task_id`'s record can't be loaded faithfully — fix 03 §5:
    a tool must never write into a record it could not load faithfully.
    `main()` catches it, prints `refuse: ...`, and exits non-zero WITHOUT
    reaching the write below.

    Fix 18-B: also raises `MalformedFieldError` (uncaught here, same
    pattern) if `contracts_touched` contains a non-string element — an
    unquoted `- key: value` list item parses as a one-key YAML mapping,
    which crashes `set(predicted_contracts)` below with an unhashable-type
    TypeError if not caught first. `run_reconcile()` catches it the same
    way it catches `DuplicateKeyError`.

    Fix 06 §2/§3: the whole reconciliation block is computed FIRST; the
    task record is written exactly once, at the very end, via
    `dump_roundtrip` — an exception raised anywhere before that single
    write (a bad range spec, a git failure, `DuplicateKeyError`) leaves the
    task file byte-identical to what it was before this call, never
    partially updated. `dry_run=True` computes and returns the block
    exactly as normal but skips the write entirely — the caller can print
    it without touching the ledger.

    Fix 07 §2: `load_roundtrip` (not `load_strict_file`) — reconcile()
    owns only `reconciliation` and `updated_at`; setting those on the
    loaded CommentedMap and dumping it back with `dump_roundtrip`
    preserves every comment/blank-line/quote-style on every other key."""
    task_path = harness_dir / "tasks" / f"{task_id}.yaml"
    task: Any = load_roundtrip(task_path) or {}

    predicted_files = list(task.get("predicted_files", []) or [])
    predicted_contracts = list(task.get("contracts_touched", []) or [])

    # Fix 18-B: validate the shape BEFORE anything downstream (in
    # particular `set(predicted_contracts)`) tries to hash an element that
    # turned out not to be a string — see MalformedFieldError's docstring
    # for the crash this prevents.
    for element in predicted_contracts:
        if not isinstance(element, str):
            raise MalformedFieldError(task_id=task_id, field="contracts_touched", element=element)

    base, _, head = range_spec.partition("..")
    actual_files = _changed_files(repo_root, base, head)
    unpredicted = sorted(set(actual_files) - set(predicted_files))
    actual_contracts = _contract_stems(actual_files)
    unpredicted_contracts = sorted(set(actual_contracts) - set(predicted_contracts))

    block: dict[str, Any] = {
        "predicted_files": predicted_files,
        "actual_files": actual_files,
        "unpredicted": unpredicted,
        "predicted_contracts": predicted_contracts,
        "actual_contracts": actual_contracts,
        "unpredicted_contracts": unpredicted_contracts,
    }

    # Fix 16 §4 (U5): `impact.sites` is authoritative, so reconcile against
    # it too — `unpredicted_sites` are actual files no in-scope site
    # covers (the "was this a sibling I missed?" question, asked while it
    # can still be answered), `untouched_sites` are in-scope sites the
    # range never touched. Only when an analysis file exists; the block
    # keeps its pre-fix-16 shape otherwise. Loaded BEFORE the single write
    # below, via the strict loader: a `DuplicateKeyError` here propagates
    # exactly like the task record's own (fix 03 §5 / fix 06) — refuse,
    # write nothing.
    analysis_path = harness_dir / "tasks" / f"{task_id}.analysis.yaml"
    if analysis_path.exists():
        analysis_doc = load_strict_file(analysis_path)
        sites = set(in_scope_paths(analysis_doc if isinstance(analysis_doc, dict) else {}))
        block["unpredicted_sites"] = sorted(set(actual_files) - sites)
        block["untouched_sites"] = sorted(sites - set(actual_files))

    block["ran_at"] = datetime.now(timezone.utc).isoformat()

    if not dry_run:
        task["reconciliation"] = block
        # Fix 07 §2: `updated_at` is a declared owned key for this writer
        # (docs/harness-fixes/07-record-preservation.md §2's table), matching
        # gate.py/review.py's stamp — previously never written here.
        task["updated_at"] = block["ran_at"]
        dump_roundtrip(task_path, task)

    return block


def format_report(header: str, result: RetrievalResult) -> str:
    lines = [header, ""]

    if result.critical:
        lines.append("### CRITICAL invariants (always print, regardless of match)")
        for hit in result.critical:
            rec = hit.record
            lines.append(f"  INV {hit.id} [{rec.get('severity', '?')}] proof_status: {rec.get('proof_status', '?')}")
            lines.append(f"    statement: {rec.get('statement', '').strip()}")
        lines.append("")

    if not result.hits:
        lines.append("No experiences or invariants matched.")
        if not result.critical:
            lines.append("Nothing to retrieve.")
    else:
        for hit in result.hits:
            rec = hit.record
            if hit.kind == "experience":
                lines.append(f"### EXP {hit.id} [{rec.get('scope', {}).get('area', '?')}] — score {hit.score}")
                for reason in hit.reasons:
                    lines.append(f"  matched on: {reason}")
                lines.append(f"  rule: {rec.get('correct_rule', '').strip()}")
                lines.append(f"  required_check: {rec.get('required_check', '').strip()}")
            else:
                lines.append(f"### INV {hit.id} [{rec.get('severity', '?')}] — score {hit.score}")
                for reason in hit.reasons:
                    lines.append(f"  matched on: {reason}")
                lines.append(f"  statement: {rec.get('statement', '').strip()}")
                proof_status = rec.get("proof_status", "?")
                lines.append(f"  proof_status: {proof_status}")
            lines.append("")

    if result.withheld:
        lines.append("### stale memory withheld:")
        for w in result.withheld:
            lines.append(f"  {w.kind} {w.id}: {w.reason}")
        lines.append("")

    return "\n".join(lines)


def _normalize_task_id(raw: str) -> str:
    return raw if raw.startswith("TASK-") else f"TASK-{raw}"


def _validate_task_id(raw: str, parser: argparse.ArgumentParser) -> str:
    """Normalize `raw` (`0002` -> `TASK-0002`) and require the result match
    `^TASK-\\d{4}$`. A shape that doesn't match after normalization is a
    PARSE error — `parser.error()`, exit 2, message names the expected
    shape — not a "no task found" (exit 1, reserved for a well-shaped id
    that genuinely isn't on disk)."""
    candidate = _normalize_task_id(raw)
    if not _TASK_ID_RE.match(candidate):
        parser.error(f"invalid task id {raw!r} — expected TASK-NNNN (4 digits), e.g. TASK-0002")
    return candidate


def build_retrieve_parser() -> argparse.ArgumentParser:
    """Fix 06 §1: a standalone parser with no `add_subparsers` and no
    positional shared with `build_reconcile_parser()` below — the two
    parsers are dispatched between in `main()` by literally checking
    `argv[0] == "reconcile"`, never by argparse subcommand resolution
    (that resolution is exactly what mis-bound `retrieve.py TASK-0002` at
    HEAD, since the parent parser's own `task_id` positional collided with
    the `reconcile` subparser's)."""
    parser = argparse.ArgumentParser(
        prog="retrieve",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("task_id", nargs="?", type=non_blank_id, help="Task id, e.g. TASK-0002")
    parser.add_argument("--files", nargs="+", default=None, help="Explicit file paths instead of a task id")
    parser.add_argument("--diff", metavar="BASE..HEAD", default=None, help="retrieve against actual git diff")
    parser.add_argument("--repo", type=Path, default=REPO_ROOT)
    parser.add_argument("--harness-dir", type=Path, default=DEFAULT_HARNESS_DIR)
    return parser


def build_reconcile_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="retrieve reconcile",
        description="Reconcile predicted_files against actually-changed files at completion.",
    )
    parser.add_argument("task_id", type=non_blank_id)
    parser.add_argument("--range", required=True, type=non_blank_range, help="BASE..HEAD")
    parser.add_argument("--repo", type=Path, default=REPO_ROOT)
    parser.add_argument("--harness-dir", type=Path, default=DEFAULT_HARNESS_DIR)
    parser.add_argument(
        "--dry-run", action="store_true", help="print the reconciliation block, write nothing to the task record"
    )
    return parser


def _task_path(harness_dir: Path, task_id: str) -> Path:
    return harness_dir / "tasks" / f"{task_id}.yaml"


def _report_task_not_found(task_id: str, harness_dir: Path) -> int:
    print(f"no task found with id {task_id} under {harness_dir / 'tasks'}", file=sys.stderr)
    return 1


def run_reconcile(args: argparse.Namespace) -> int:
    # Fix 06b: the missing-task check is made ONCE, at the dispatch
    # boundary in main() below, before this function is ever called — see
    # that check's docstring for why. By the time we're here, args.task_id
    # is known to name a file that exists.
    try:
        block = reconcile(args.harness_dir, args.repo, args.task_id, args.range, dry_run=args.dry_run)
    except DuplicateKeyError as exc:
        print(f"refuse: {exc.path}:{exc.line}: key {exc.key!r} repeated", file=sys.stderr)
        return 1
    except MalformedFieldError as exc:
        print(f"refuse: {exc}", file=sys.stderr)
        return 1
    print(f"## Reconciliation for {args.task_id}" + (" (dry run, not written)" if args.dry_run else ""))
    print(f"  unpredicted files: {block['unpredicted'] or 'none'}")
    print(f"  unpredicted contracts: {block['unpredicted_contracts'] or 'none'}")
    return 0


def run_retrieve(args: argparse.Namespace) -> int:
    # Fix 06b: same guarantee as run_reconcile above — args.task_id, when
    # set, already names a file that exists (checked once at the dispatch
    # boundary in main()).
    if args.task_id:
        task = load_yaml(_task_path(args.harness_dir, args.task_id))
        predicted_files = task.get("predicted_files", []) or (args.files or [])
        title = task.get("title", "")
        contracts_touched = task.get("contracts_touched", [])
        header = f"## Retrieved memory for {args.task_id}: {title}"
    else:
        predicted_files = args.files
        title = ""
        contracts_touched = []
        header = f"## Retrieved memory for files: {', '.join(predicted_files)}"

    if args.diff:
        base, _, head = args.diff.partition("..")
        result = retrieve_diff(
            args.harness_dir, args.repo, base, head, predicted_files, title, contracts_touched
        )
    else:
        result = retrieve(args.harness_dir, predicted_files, title, contracts_touched)

    print(format_report(header, result))
    return 0


def main(argv: list[str] | None = None) -> int:
    """Fix 06 §1: `argv` is accepted so tests can drive this in-process, but
    the real defect this fix closes only shows up through argparse's own
    process-level exit-code/usage-text behavior — see
    tests/harness/test_retrieve_cli.py, which drives every case via
    `subprocess.run`, not by calling `main()` directly.

    Fix 06b: every documented command that NAMES a task (`TASK-NNNN`,
    `TASK-NNNN --diff ...`, `reconcile TASK-NNNN --range ...`, with or
    without `--dry-run`) shares this ONE existence check, right here at
    the dispatch boundary, before either `run_reconcile` or `run_retrieve`
    is called. Before this fix, `reconcile()` had its own path deep inside
    it (an uncaught `FileNotFoundError` from `load_strict_file` — fix 06's
    deviation 5) while `run_retrieve` had a second, differently-shaped one
    (`load_tasks()` + a linear scan for a matching `id`) — two checks that
    happened to agree today is not the same guarantee as one check that
    cannot drift from itself."""
    argv = sys.argv[1:] if argv is None else argv

    if argv and argv[0] == "reconcile":
        reconcile_parser = build_reconcile_parser()
        args = reconcile_parser.parse_args(argv[1:])
        args.task_id = _validate_task_id(args.task_id, reconcile_parser)
        if not _task_path(args.harness_dir, args.task_id).exists():
            return _report_task_not_found(args.task_id, args.harness_dir)
        return run_reconcile(args)

    retrieve_parser = build_retrieve_parser()
    args = retrieve_parser.parse_args(argv)
    if args.task_id is not None:
        args.task_id = _validate_task_id(args.task_id, retrieve_parser)
    if not args.task_id and not args.files:
        retrieve_parser.error("provide a task id or --files")
    if args.task_id and not _task_path(args.harness_dir, args.task_id).exists():
        return _report_task_not_found(args.task_id, args.harness_dir)
    return run_retrieve(args)


if __name__ == "__main__":
    raise SystemExit(main())
