"""Fix 03 (docs/harness-fixes/03-strict-yaml-loading.md) — `tools/harness/
_yaml.py`'s `load_strict`/`load_strict_file`, built on ruamel.yaml
(`YAML(typ="rt")`, `allow_duplicate_keys=False`). `yaml.safe_load` silently
keeps the LAST of two duplicate keys, at ANY depth — not just top-level,
which is all the retired `duplicate_top_level_keys` raw-text scanner could
ever see. `load_strict` raises `DuplicateKeyError` (normalised: `path`,
`key`, `line`, `column`, `parent`) instead.

Every case `tests/harness/test_duplicate_ledger_keys.py` covered is
migrated here (that file is retired in the GREEN commit alongside
`duplicate_top_level_keys`); new cases close what a column-zero-only
scanner could never see: duplicates below the top level.
"""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml as pyyaml

from tools.harness._yaml import DuplicateKeyError, load_strict, load_strict_file

REPO_ROOT = Path(__file__).resolve().parents[2]
LEDGER_ROOT = REPO_ROOT / ".harness"


# --- migrated from test_duplicate_ledger_keys.py -----------------------------


def test_top_level_duplicate_key_raises() -> None:
    text = "id: TASK-9999\nstatus: proposed\nreconciliation:\n  a: 1\nreconciliation:\n  b: 2\n"
    with pytest.raises(DuplicateKeyError) as exc_info:
        load_strict(text)
    assert exc_info.value.key == "reconciliation"


def test_clean_record_with_nested_same_key_under_different_gates_does_not_raise() -> None:
    """Not a duplicate: `status` repeating under two DIFFERENT parents
    (`developer_loop`, `browser_qa`) is ordinary, or every gates block in
    this repo would trip this."""
    text = "id: TASK-9998\ngates:\n  developer_loop:\n    status: pass\n  browser_qa:\n    status: pass\n"
    result = load_strict(text)
    assert result["gates"]["developer_loop"]["status"] == "pass"
    assert result["gates"]["browser_qa"]["status"] == "pass"


def test_plain_yaml_safe_load_silently_keeps_the_last_duplicate() -> None:
    """Why a dedicated strict loader is needed at all: the standard loader
    accepts the broken document without complaint."""
    text = "a: 1\na: 2\n"
    assert pyyaml.safe_load(text) == {"a": 2}
    with pytest.raises(DuplicateKeyError):
        load_strict(text)


def test_quoted_duplicate_key_is_detected() -> None:
    text = '"status": proposed\nfoo: 1\n"status": gated\n'
    assert pyyaml.safe_load(text) == {"status": "gated", "foo": 1}
    with pytest.raises(DuplicateKeyError) as exc_info:
        load_strict(text)
    assert exc_info.value.key == "status"


def test_single_quoted_duplicate_key_is_detected() -> None:
    text = "'status': proposed\nfoo: 1\n'status': gated\n"
    with pytest.raises(DuplicateKeyError) as exc_info:
        load_strict(text)
    assert exc_info.value.key == "status"


def test_hyphenated_duplicate_key_is_detected() -> None:
    text = "foo-bar: 1\nbaz: 2\nfoo-bar: 3\n"
    assert pyyaml.safe_load(text) == {"foo-bar": 3, "baz": 2}
    with pytest.raises(DuplicateKeyError) as exc_info:
        load_strict(text)
    assert exc_info.value.key == "foo-bar"


def test_quoted_and_unquoted_spelling_of_one_key_is_the_same_key() -> None:
    text = 'status: proposed\nfoo: 1\n"status": gated\n'
    assert pyyaml.safe_load(text) == {"status": "gated", "foo": 1}
    with pytest.raises(DuplicateKeyError) as exc_info:
        load_strict(text)
    assert exc_info.value.key == "status"


def test_colon_inside_a_quoted_scalar_is_not_read_as_a_key() -> None:
    text = 'title: "a: b"\nnote: "c: d"\n'
    result = load_strict(text)
    assert result == {"title": "a: b", "note": "c: d"}


# --- new cases: duplicates below the top level -------------------------------


def test_nested_duplicate_under_gates_is_detected() -> None:
    text = "gates:\n  developer_loop:\n    status: pass\n    status: fail\n"
    with pytest.raises(DuplicateKeyError) as exc_info:
        load_strict(text)
    assert exc_info.value.key == "status"
    assert exc_info.value.line == 4
    assert "developer_loop" in exc_info.value.parent


def test_duplicate_inside_a_list_item_mapping_is_detected() -> None:
    text = "retrieval:\n  experiences:\n    - id: EXP-0001\n      id: EXP-0002\n"
    with pytest.raises(DuplicateKeyError) as exc_info:
        load_strict(text)
    assert exc_info.value.key == "id"


def test_duplicate_at_depth_three_is_detected() -> None:
    text = "a:\n  b:\n    c: 1\n    c: 2\n"
    with pytest.raises(DuplicateKeyError) as exc_info:
        load_strict(text)
    assert exc_info.value.key == "c"
    assert exc_info.value.parent == "a.b"


def test_escaped_quote_inside_a_key_is_detected() -> None:
    text = '"foo\\"bar": 1\n"foo\\"bar": 2\n'
    with pytest.raises(DuplicateKeyError) as exc_info:
        load_strict(text)
    assert exc_info.value.key == 'foo"bar'


def test_clean_record_with_same_key_under_two_different_top_level_parents_passes() -> None:
    text = "a:\n  status: x\nb:\n  status: y\n"
    result = load_strict(text)
    assert result == {"a": {"status": "x"}, "b": {"status": "y"}}


# --- error carries a path when loading a file --------------------------------


def test_load_strict_file_error_carries_the_path(tmp_path: Path) -> None:
    record = tmp_path / "dupe.yaml"
    record.write_text("a: 1\na: 2\n", encoding="utf-8")
    with pytest.raises(DuplicateKeyError) as exc_info:
        load_strict_file(record)
    assert exc_info.value.path == record


# --- type preservation --------------------------------------------------------


def test_load_strict_preserves_datetime_typed_fields_on_a_real_record() -> None:
    """`created_at`/`last_verified` on a real invariant record are unquoted
    ISO dates — ruamel must parse them to `datetime.date` exactly like
    PyYAML did, or every reader that does date arithmetic on these fields
    silently breaks."""
    import datetime

    record_path = LEDGER_ROOT / "learned" / "invariants" / "INV-SEC-0001.yaml"
    text = record_path.read_text(encoding="utf-8")
    strict_result = load_strict(text)
    pyyaml_result = pyyaml.safe_load(text)

    assert isinstance(strict_result["created_at"], datetime.date)
    assert strict_result["created_at"] == pyyaml_result["created_at"]
    assert isinstance(strict_result["last_verified"], datetime.date)
    assert strict_result["last_verified"] == pyyaml_result["last_verified"]


def test_load_strict_does_not_misparse_a_git_sha_as_a_float() -> None:
    """Found live in TASK-0001.yaml: `86e3462` and `10e2974` are real short
    shas that also happen to match `<digits>e<digits>` — ruamel's built-in
    float resolver (both YAML 1.1 and 1.2) accepts that shape with no
    decimal point required, unlike PyYAML's SafeLoader (verified: PyYAML
    keeps both as `str`). Silently becoming `float('inf')` (the exponent
    overflows) would corrupt every reader of a `commits:` entry with this
    shape and no error anywhere."""
    text = "commits:\n  - 37f2bc6\n  - 86e3462\n  - 10e2974\n  - 672f65d\n"
    result = load_strict(text)
    assert result["commits"] == ["37f2bc6", "86e3462", "10e2974", "672f65d"]
    assert all(isinstance(c, str) for c in result["commits"])


def test_load_strict_still_parses_genuine_floats_and_infinity() -> None:
    """The fix for the sha-misparsed-as-float bug above must not go too far
    the other way — a real float (with a decimal point) or an explicit
    `.inf`/`.nan` literal must still parse as one, exactly like PyYAML."""
    text = "a: 3.14\nb: .inf\nc: -.inf\nd: .nan\ne: 1e10\n"
    result = load_strict(text)
    pyyaml_result = pyyaml.safe_load(text)
    assert result["a"] == pyyaml_result["a"] == 3.14
    assert result["b"] == float("inf")
    assert result["c"] == float("-inf")
    import math

    assert math.isnan(result["d"])
    # "1e10" has no decimal point — PyYAML keeps it as the string "1e10",
    # not the float 10000000000.0; load_strict must match that exactly.
    assert result["e"] == pyyaml_result["e"] == "1e10"


def test_load_strict_returns_plain_dict_and_list_not_ruamel_types() -> None:
    """Every existing reader assumes `isinstance(x, dict)`/plain-dict
    semantics (and pyyaml.safe_dump, still used by review.py/gate.py's
    writers, cannot represent ruamel's CommentedMap/CommentedSeq) — the
    round-trip result must be converted, not handed back as-is."""
    text = "a:\n  b: [1, 2, 3]\n"
    result = load_strict(text)
    assert type(result) is dict
    assert type(result["a"]) is dict
    assert type(result["a"]["b"]) is list


# --- widened real-ledger test (was test_no_ledger_record_has_duplicate_top_level_keys) ---


def _all_harness_yaml_files() -> list[Path]:
    if not LEDGER_ROOT.is_dir():
        return []
    return sorted(LEDGER_ROOT.rglob("*.yaml"))


def test_discovery_finds_harness_yaml_files() -> None:
    files = _all_harness_yaml_files()
    assert files, f"No YAML files discovered under {LEDGER_ROOT}"
    assert len(files) >= 5, f"Only {len(files)} file(s) discovered; expected the full ledger."


@pytest.mark.parametrize("record", _all_harness_yaml_files(), ids=lambda p: str(p.relative_to(LEDGER_ROOT)))
def test_no_harness_yaml_file_has_a_duplicate_key_at_any_depth(record: Path) -> None:
    """Widened from the old top-level-only, three-directory-only real-ledger
    test: every `.harness/**/*.yaml` file, checked at every depth."""
    try:
        load_strict_file(record)
    except DuplicateKeyError as exc:
        pytest.fail(
            f"{record.relative_to(LEDGER_ROOT)}:{exc.line}: key {exc.key!r} repeated "
            f"under {exc.parent!r}"
        )
