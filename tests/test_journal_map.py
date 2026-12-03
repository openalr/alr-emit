"""The GL-mapping file for ``alr journal``: format, validation, refusals."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

from alr_emit.config import parse_toml_minimal
from alr_emit.viewer.glmap import GLMap, MapError, load_map, parse_map

GOOD = """\
# GL map for the journal export
version = "2026-10"
default_account = "6100 AI Compute"
offset_account = "2100 Accrued AI Spend"
ambiguous_account = "6199 AI Spend Ambiguous"
rounding_account = "6190 Rounding"

[acme]
key = "project"
value = "ACME-2026-14"
account = "6110 AI Compute: Acme"
dimension = "Delivery"

[cc-eng]
key = "cost_center"
value = "engineering"
account = "6120 AI Compute: Engineering"

[vendor]
key = "provider"
value = "anthropic"
account = "6130 AI Compute: Anthropic"
"""


def write(tmp_path, text, name="map.toml"):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def refused(text, tmp_path):
    with pytest.raises(MapError) as info:
        load_map(write(tmp_path, text))
    return str(info.value)


def test_a_good_map_loads_in_file_order(tmp_path):
    m = load_map(write(tmp_path, GOOD))
    assert isinstance(m, GLMap)
    assert m.version == "2026-10"
    assert m.default_account == "6100 AI Compute"
    assert m.offset_account == "2100 Accrued AI Spend"
    assert m.ambiguous_account == "6199 AI Spend Ambiguous"
    assert m.rounding_account == "6190 Rounding"
    assert [(r.key, r.value, r.account, r.dimension) for r in m.lines] == [
        ("project", "ACME-2026-14", "6110 AI Compute: Acme", "Delivery"),
        ("cost_center", "engineering", "6120 AI Compute: Engineering", ""),
        ("provider", "anthropic", "6130 AI Compute: Anthropic", ""),
    ]
    assert m.tag_keys_used == {"project", "cost_center"}


PARITY_TEST = "test_the_format_reads_the_same_without_tomllib"
NO_TOMLLIB = "tomllib is in the standard library only from Python 3.11, so there is nothing to compare with"


@pytest.mark.skipif(sys.version_info < (3, 11), reason=NO_TOMLLIB)
def test_the_format_reads_the_same_without_tomllib():
    # Python 3.10 has no tomllib; the map must stay inside the subset the
    # minimal reader understands, and mean the same thing there.
    import tomllib

    assert parse_toml_minimal(GOOD) == tomllib.loads(GOOD)
    assert parse_map(parse_toml_minimal(GOOD)) == parse_map(tomllib.loads(GOOD))


def test_tomllib_is_imported_only_by_the_parity_test_which_skips_before_3_11():
    # Every other journal test reads a map through alr_emit.config.load_toml,
    # which works on every supported Python.
    here = Path(__file__).parent
    files = sorted(here.glob("test_journal*.py")) + [here / "journal_support.py"]
    importers = []
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        owner = {}                          # each node -> the innermost function holding it
        for func in ast.walk(tree):
            if isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for node in ast.walk(func):
                    if node is not func:
                        owner[node] = func  # an inner function is walked later, so it wins
        for node in ast.walk(tree):
            names = ([a.name for a in node.names] if isinstance(node, ast.Import) else
                     [node.module] if isinstance(node, ast.ImportFrom) else [])
            if any(n and n.split(".")[0] == "tomllib" for n in names):
                importers.append((path.name, owner.get(node)))
    assert [(name, f.name if f else None) for name, f in importers] == [
        ("test_journal_map.py", PARITY_TEST)]
    guards = [d for d in importers[0][1].decorator_list
              if isinstance(d, ast.Call) and ast.unparse(d.func) == "pytest.mark.skipif"]
    assert guards and ast.unparse(guards[0].args[0]) == "sys.version_info < (3, 11)"


def _readme_map_example():
    readme = Path(__file__).resolve().parent.parent / "MANUAL.md"
    section = readme.read_text(encoding="utf-8").split("### The GL-mapping file", 1)[1]
    return section.split("```toml\n", 1)[1].split("```", 1)[0]


def test_the_readme_example_map_is_valid_and_names_accounts_plainly():
    # Accounts go by name: no number prefix, and no ':' (an accounting
    # system may read it as Parent:Child).
    m = parse_map(parse_toml_minimal(_readme_map_example()))
    accounts = [m.default_account, m.offset_account, m.ambiguous_account, m.rounding_account,
                *(line.account for line in m.lines)]
    assert len(accounts) == 6
    for account in accounts:
        assert ":" not in account, account
        assert not account[:1].isdigit(), account


def test_a_map_without_lines_is_valid(tmp_path):
    text = "\n".join(GOOD.split("\n")[:6])
    m = load_map(write(tmp_path, text))
    assert m.lines == () and m.tag_keys_used == frozenset()


@pytest.mark.parametrize("field", ["version", "default_account", "offset_account",
                                   "ambiguous_account", "rounding_account"])
def test_a_missing_top_level_field_is_named(tmp_path, field):
    text = "\n".join(l for l in GOOD.split("\n") if not l.startswith(field + " "))
    assert field in refused(text, tmp_path)


def test_unknown_top_level_key_is_refused(tmp_path):
    msg = refused(GOOD.replace('version = "2026-10"', 'version = "2026-10"\nfoo = "x"'), tmp_path)
    assert "foo" in msg


def test_bad_version_is_refused(tmp_path):
    assert "version" in refused(GOOD.replace('"2026-10"', '"two words"'), tmp_path)
    assert "version" in refused(GOOD.replace('"2026-10"', '""'), tmp_path)
    assert "version" in refused(GOOD.replace('"2026-10"', "3"), tmp_path)


def test_unknown_line_key_is_refused_with_the_allowed_ones(tmp_path):
    msg = refused(GOOD.replace('key = "project"', 'key = "model"'), tmp_path)
    assert "[acme]" in msg and "project" in msg and "provider" in msg


def test_a_line_missing_its_account_is_refused(tmp_path):
    msg = refused(GOOD.replace('account = "6120 AI Compute: Engineering"\n', ""), tmp_path)
    assert "[cc-eng]" in msg and "account" in msg


def test_unknown_field_in_a_line_is_refused(tmp_path):
    msg = refused(GOOD.replace('dimension = "Delivery"', 'dimension = "Delivery"\nsplit = "50"'), tmp_path)
    assert "split" in msg


def test_duplicate_key_and_value_in_two_lines_is_refused(tmp_path):
    text = GOOD + '\n[again]\nkey = "project"\nvalue = "ACME-2026-14"\naccount = "6140 X"\n'
    msg = refused(text, tmp_path)
    assert "again" in msg and "acme" in msg


def test_offset_account_must_differ_from_every_debit_account(tmp_path):
    msg = refused(GOOD.replace('offset_account = "2100 Accrued AI Spend"',
                               'offset_account = "6100 AI Compute"'), tmp_path)
    assert "offset_account" in msg
    msg = refused(GOOD.replace('account = "6130 AI Compute: Anthropic"',
                               'account = "2100 Accrued AI Spend"'), tmp_path)
    assert "offset_account" in msg


def test_an_account_with_control_characters_or_empty_is_refused(tmp_path):
    assert "default_account" in refused(GOOD.replace('"6100 AI Compute"', '""'), tmp_path)
    assert "default_account" in refused(GOOD.replace('"6100 AI Compute"', '"6100\\tX"'), tmp_path)


def test_a_table_given_as_an_array_of_tables_is_refused():
    with pytest.raises(MapError) as info:
        parse_map({"version": "v", "default_account": "a", "offset_account": "b",
                   "ambiguous_account": "c", "rounding_account": "d",
                   "line": [{"key": "project", "value": "x", "account": "e"}]})
    assert "line" in str(info.value)


def test_unparseable_and_missing_files_are_refused(tmp_path):
    assert "map.toml" in refused("version = = 3", tmp_path)
    with pytest.raises(MapError) as info:
        load_map(tmp_path / "absent.toml")
    assert "absent.toml" in str(info.value)


MARK = """
[payable]
account = "2100 Accrued AI Spend"
account_type = "ap"
name = "Acme Cloud Ltd"
"""


def test_an_account_can_be_marked_payable_or_receivable_with_a_name(tmp_path):
    m = load_map(write(tmp_path, GOOD + MARK + MARK.replace("payable", "owed").replace(
        "2100 Accrued AI Spend", "6110 AI Compute: Acme").replace('"ap"', '"ar"')))
    assert [(k.account, k.account_type, k.name) for k in m.marks] == [
        ("2100 Accrued AI Spend", "ap", "Acme Cloud Ltd"),
        ("6110 AI Compute: Acme", "ar", "Acme Cloud Ltd")]
    assert m.mark_of("2100 Accrued AI Spend").account_type == "ap"
    assert m.mark_of("6100 AI Compute") is None
    assert len(m.lines) == 3                      # a mark is not a map line


def test_a_mark_with_a_bad_type_or_a_stray_field_or_a_twin_is_refused(tmp_path):
    assert "account_type" in refused(GOOD + MARK.replace('"ap"', '"payable"'), tmp_path)
    assert "key" in refused(GOOD + MARK + 'key = "project"\n', tmp_path)
    assert "payable" in refused(GOOD + MARK + MARK.replace("[payable]", "[again]"), tmp_path)
    assert "account is required" in refused(GOOD + '\n[x]\naccount_type = "ap"\n', tmp_path)
