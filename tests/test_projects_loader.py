"""The project list loader: ``alr-projects.csv``: the file, how it is found, and the module."""

from __future__ import annotations

import os

import pytest

from alr_emit import projects
from alr_emit.viewer.resolve import AMBIGUOUS

HEADER = "project,name,client,cost_center,owner,status,opened,closed\n"


def write(tmp_path, text, *, name="alr-projects.csv", raw=None):
    path = tmp_path / name
    path.write_bytes(raw if raw is not None else text.encode("utf-8"))
    return path


def levels(problems, level="problem"):
    return [p for p in problems if p.level == level]


def test_a_plain_file_loads_every_column(tmp_path):
    path = write(tmp_path, HEADER
                 + "ACME-1,Billing rebuild,acme,CC-10,ana,open,2026-01-05,\n"
                 + "ACME-2,Old thing,,,bo,closed,2025-02-01,2025-12-31\n")
    rows, problems = projects.load(path)
    assert problems == []
    assert list(rows) == ["ACME-1", "ACME-2"]
    one = rows["ACME-1"]
    assert (one.name, one.client, one.cost_center, one.owner) == (
        "Billing rebuild", "acme", "CC-10", "ana")
    assert (one.status, one.opened, one.closed, one.line) == ("open", "2026-01-05", None, 2)
    assert rows["ACME-2"].client is None and rows["ACME-2"].closed == "2025-12-31"


def test_column_order_is_free_and_missing_optional_columns_are_fine(tmp_path):
    path = write(tmp_path, "name,project\nSecond,P2\nFirst,P1\n")
    rows, problems = projects.load(path)
    assert problems == []
    assert rows["P1"].name == "First" and rows["P2"].client is None


def test_a_byte_order_mark_and_crlf_are_accepted(tmp_path):
    body = (HEADER + "P1,One,,,,,,\n").replace("\n", "\r\n")
    path = write(tmp_path, "", raw=b"\xef\xbb\xbf" + body.encode("utf-8"))
    rows, problems = projects.load(path)
    assert problems == []
    assert rows["P1"].name == "One"


def test_utf8_names_and_quoted_cells(tmp_path):
    path = write(tmp_path, 'project,name\nP1,"Caf\u00e9, ""north"""\n')
    rows, problems = projects.load(path)
    assert problems == []
    assert rows["P1"].name == 'Caf\u00e9, "north"'


def test_a_quoted_multi_line_cell_does_not_shift_line_numbers(tmp_path):
    path = write(tmp_path, 'project,name,status\nP1,"two\nlines",open\nP2,Two,nope\n')
    rows, problems = projects.load(path)
    assert [(p.line, p.level) for p in problems] == [(2, "warning"), (4, "problem")]
    assert rows["P2"].status is None and rows["P1"].status == "open"


def test_a_line_break_in_a_cell_is_a_warning_naming_its_lines(tmp_path):
    path = write(tmp_path, 'project,name,owner\nP1,"two\nlines","a\r\nb"\nP2,Two,\n')
    rows, problems = projects.load(path)
    assert levels(problems) == []
    (warning,) = levels(problems, "warning")
    assert warning.line == 2
    assert warning.message.startswith(
        "a cell holds a line break (lines 2 to 4, column 'name', 'owner')")
    assert rows["P1"].name == "two\nlines" and rows["P2"].name == "Two"


def test_two_stray_quotes_that_pair_up_are_a_warning_not_silent(tmp_path):
    path = write(tmp_path, 'project,name\nP1,"open\nP2,b\nP3,"\nP4,Four\n')
    rows, problems = projects.load(path)
    assert levels(problems) == []
    (warning,) = levels(problems, "warning")
    assert warning.line == 2 and "lines 2 to 4" in warning.message
    assert "stray pair of quotes" in warning.message
    assert list(rows) == ["P1", "P4"]


def test_a_line_break_in_a_header_cell_is_a_warning_too(tmp_path):
    path = write(tmp_path, 'project,"na\nme"\nP1,One\n')
    _, problems = projects.load(path)
    assert [(p.line, p.level) for p in problems if "line break" in p.message] == [(1, "warning")]


def test_a_single_line_row_has_no_line_break_warning(tmp_path):
    path = write(tmp_path, HEADER + "P1,One,,,,,,\r\nP2,Two,,,,,,\r\n")
    assert projects.load(path)[1] == []


def test_an_unterminated_quote_is_a_problem_at_its_line_and_swallows_nothing(tmp_path):
    path = write(tmp_path, 'project,name\nP0,Zero\nP1,"open\nP2,Two\nP3,Three\n')
    rows, problems = projects.load(path)
    bad = levels(problems)
    assert [(p.line, "not readable as CSV" in p.message) for p in bad] == [(3, True)]
    assert "no row from line 3 on is read" in bad[0].message
    assert list(rows) == ["P0"] and rows["P0"].name == "Zero"   # no row folded into a cell


def test_a_character_after_a_closing_quote_is_a_problem(tmp_path):
    path = write(tmp_path, 'project,name\nP1,"One"x\nP2,Two\n')
    rows, problems = projects.load(path)
    assert [(p.line, "not readable as CSV" in p.message) for p in levels(problems)] == [(2, True)]
    assert rows == {}


def test_blank_lines_and_empty_spreadsheet_rows_are_skipped(tmp_path):
    path = write(tmp_path, "project,name\n\nP1,One\n,\n,,\n")
    rows, problems = projects.load(path)
    assert problems == [] and list(rows) == ["P1"]


def test_cells_are_trimmed(tmp_path):
    path = write(tmp_path, "project , name\n  P1 ,  One  \n")
    rows, problems = projects.load(path)
    assert problems == [] and rows["P1"].name == "One"


def test_an_empty_name_loads_and_looks_up_as_none(tmp_path):
    path = write(tmp_path, "project,name\nP1,\nP2,Two\n")
    rows, problems = projects.load(path)
    assert problems == []
    assert projects.lookup(rows, "P1") is None
    assert projects.lookup(rows, "P2") == "Two"
    assert projects.lookup(rows, "P3") is None


def test_a_duplicate_code_leaves_out_every_copy_and_names_each_line(tmp_path):
    path = write(tmp_path, "project,name\nP1,One\nP2,Two\nP1,Uno\n")
    rows, problems = projects.load(path)
    assert list(rows) == ["P2"]
    bad = levels(problems)
    assert [p.line for p in bad] == [2, 4]
    assert all("duplicate project code 'P1'" in p.message and "lines 2, 4" in p.message for p in bad)
    assert str(bad[0]) == f"{path}:2: {bad[0].message}"
    assert [p.duplicate for p in bad] == ["P1", "P1"]      # the check reads the code from here
    assert all(p.duplicate is None for p in problems if p not in bad)


def test_a_missing_project_column_is_one_problem_on_the_header(tmp_path):
    path = write(tmp_path, "name,client\nOne,acme\n")
    rows, problems = projects.load(path)
    assert rows == {}
    assert [(p.line, "no project column" in p.message) for p in problems] == [(1, True)]


def test_an_empty_file_and_a_header_only_file(tmp_path):
    rows, problems = projects.load(write(tmp_path, "", name="a.csv"))
    assert rows == {} and "empty file" in problems[0].message
    rows, problems = projects.load(write(tmp_path, HEADER, name="b.csv"))
    assert rows == {} and problems == []


@pytest.mark.parametrize("cell,fragment", [
    ("2026-13-01", "opened '2026-13-01' is not a full-date"),
    ("2026-1-5", "opened '2026-1-5' is not a full-date"),
    ("20260105", "opened '20260105' is not a full-date"),
    ("2026-01-05T00:00:00Z", "not a full-date"),
    ("05/01/2026", "not a full-date"),
])
def test_bad_dates_are_problems_with_the_line_and_read_as_empty(tmp_path, cell, fragment):
    path = write(tmp_path, f"project,opened\nP1,{cell}\n")
    rows, problems = projects.load(path)
    assert [(p.line, fragment in p.message) for p in levels(problems)] == [(2, True)]
    assert rows["P1"].opened is None


def test_closed_before_opened_is_a_problem(tmp_path):
    path = write(tmp_path, "project,opened,closed\nP1,2026-05-01,2026-04-30\nP2,2026-05-01,2026-05-01\n")
    rows, problems = projects.load(path)
    assert [(p.line, "before opened" in p.message) for p in levels(problems)] == [(2, True)]
    assert rows["P1"].closed is None and rows["P2"].closed == "2026-05-01"


@pytest.mark.parametrize("cell", ["Open", "done", "OPEN", "active"])
def test_a_bad_status_is_a_problem(tmp_path, cell):
    path = write(tmp_path, f"project,status\nP1,{cell}\n")
    rows, problems = projects.load(path)
    assert [(p.line, "is not open or closed" in p.message) for p in levels(problems)] == [(2, True)]
    assert rows["P1"].status is None


def test_an_empty_status_and_both_statuses_are_fine(tmp_path):
    path = write(tmp_path, "project,status\nP1,\nP2,open\nP3,closed\n")
    assert projects.load(path)[1] == []


def test_unknown_columns_warn_once_naming_them_and_are_ignored(tmp_path):
    path = write(tmp_path, "project,name,budget,Region\nP1,One,100,emea\nP2,Two,5,apac\n")
    rows, problems = projects.load(path)
    assert levels(problems) == []
    warns = levels(problems, "warning")
    assert len(warns) == 1 and warns[0].line == 1
    assert "'budget'" in warns[0].message and "'Region'" in warns[0].message
    assert not hasattr(rows["P1"], "budget") and rows["P1"].name == "One"


def test_an_empty_or_unusable_code_is_a_problem_and_the_row_is_left_out(tmp_path):
    path = write(tmp_path, 'project,name\n,Nameless\n"has space",Two\nok-1,Three\n')
    rows, problems = projects.load(path)
    assert list(rows) == ["ok-1"]
    assert [p.line for p in levels(problems)] == [2, 3]
    assert "empty" in problems[0].message and "cannot be a tag value" in problems[1].message


def test_extra_cells_beyond_the_header_are_a_problem(tmp_path):
    path = write(tmp_path, "project,name\nP1,One,surprise\nP2,Two,\n")
    rows, problems = projects.load(path)
    assert [p.line for p in levels(problems)] == [2]
    assert list(rows) == ["P1", "P2"]


def test_a_duplicate_header_column_is_a_problem(tmp_path):
    path = write(tmp_path, "project,name,name\nP1,One,Two\n")
    _, problems = projects.load(path)
    assert [(p.line, "duplicate column" in p.message) for p in levels(problems)] == [(1, True)]


def test_invalid_utf8_is_one_problem(tmp_path):
    path = write(tmp_path, "", raw=b"project,name\nP1,\xff\xfe\n")
    rows, problems = projects.load(path)
    assert rows == {} and "not valid UTF-8" in problems[0].message


def test_an_unreadable_path_is_a_problem_not_a_crash(tmp_path):
    rows, problems = projects.load(tmp_path / "nope.csv")
    assert rows == {} and "cannot read" in problems[0].message


def test_formula_looking_cells_load_as_plain_text(tmp_path):
    path = write(tmp_path, 'project,name,owner\nP1,"=HYPERLINK(""x"")",@bo\nP2,+1,-2\n')
    rows, problems = projects.load(path)
    assert problems == []
    assert rows["P1"].name == '=HYPERLINK("x")' and rows["P1"].owner == "@bo"
    assert (rows["P2"].name, rows["P2"].owner) == ("+1", "-2")


def test_load_never_writes_the_file(tmp_path):
    path = write(tmp_path, "project,name\nP1,One\nP1,Uno\n")
    before = (path.read_bytes(), path.stat().st_mtime_ns)
    projects.load(path)
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["alr-projects.csv"]


# ------------------------------------------------------------------ discovery

def test_the_option_beats_the_variable_beats_the_default(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    (home / "alr-projects.csv").write_text("project\nD\n", encoding="utf-8")
    var = write(tmp_path, "project\nV\n", name="var.csv")
    opt = write(tmp_path, "project\nO\n", name="opt.csv")
    env = {"ALR_EMIT_HOME": str(home), "ALR_PROJECTS": str(var)}
    assert projects.discover(str(opt), env).source == "--projects"
    assert projects.discover(str(opt), env).path == opt
    assert projects.discover(None, env).source == "ALR_PROJECTS"
    assert projects.discover(None, env).path == var
    default = projects.discover(None, {"ALR_EMIT_HOME": str(home)})
    assert default.source == "default" and default.path == home / "alr-projects.csv"


def test_an_empty_variable_is_unset(tmp_path):
    env = {"ALR_EMIT_HOME": str(tmp_path), "ALR_PROJECTS": ""}
    assert projects.discover(None, env).source == "default"


@pytest.mark.parametrize("value", ["", "  "])
def test_an_empty_named_option_is_an_error_not_unset(tmp_path, value):
    env = {"ALR_EMIT_HOME": str(tmp_path)}
    with pytest.raises(projects.ProjectsError, match="--projects"):
        projects.discover(value, env)


def test_a_missing_default_is_not_an_error(tmp_path):
    found = projects.discover(None, {"ALR_EMIT_HOME": str(tmp_path / "none")})
    assert found.path is None and found.problems == ()
    assert found.looked_at == tmp_path / "none" / "alr-projects.csv"
    listing = projects.open_list(None, {"ALR_EMIT_HOME": str(tmp_path / "none")})
    assert listing.rows == {} and listing.problems == [] and listing.lookup("P1") is None


def test_a_missing_named_file_is_an_error(tmp_path):
    with pytest.raises(projects.ProjectsError, match="--projects"):
        projects.discover(str(tmp_path / "gone.csv"), {})
    with pytest.raises(projects.ProjectsError, match="ALR_PROJECTS"):
        projects.discover(None, {"ALR_PROJECTS": str(tmp_path / "gone.csv")})
    with pytest.raises(projects.ProjectsError):       # a directory is not a file
        projects.discover(str(tmp_path), {})


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need privileges on Windows")
def test_a_default_symlinked_out_of_the_home_is_followed_and_said_so(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    outside = write(tmp_path, "project,name\nP1,One\n", name="elsewhere.csv")
    (home / "alr-projects.csv").symlink_to(outside)
    listing = projects.open_list(None, {"ALR_EMIT_HOME": str(home)})
    assert listing.rows["P1"].name == "One"
    assert len(listing.problems) == 1
    assert "symbolic link out of" in listing.problems[0].message
    assert str(outside.resolve()) in listing.problems[0].message


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need privileges on Windows")
def test_a_default_symlink_inside_the_home_is_quiet_and_a_broken_one_is_a_problem(tmp_path):
    home = tmp_path / "home"
    (home / "data").mkdir(parents=True)
    (home / "data" / "list.csv").write_text("project,name\nP1,One\n", encoding="utf-8")
    link = home / "alr-projects.csv"
    link.symlink_to(home / "data" / "list.csv")
    listing = projects.open_list(None, {"ALR_EMIT_HOME": str(home)})
    assert listing.rows["P1"].name == "One" and listing.problems == []
    link.unlink()
    link.symlink_to(home / "data" / "missing.csv")
    broken = projects.open_list(None, {"ALR_EMIT_HOME": str(home)})
    assert broken.rows == {} and "broken symbolic link" in broken.problems[0].message


# ------------------------------------------------- precedence: the record wins

ROW = projects.Project("P1", "One", "acme", "CC-10", "ana", "open", None, None, 2)


def test_a_records_own_tag_beats_the_file_default():
    tags = ["project:P1", "client:globex", "cost_center:CC-99"]
    assert projects.default_for("client", tags, ROW) == "globex"
    assert projects.default_for("cost_center", tags, ROW) == "CC-99"


def test_the_file_default_applies_only_when_the_record_has_no_such_tag():
    assert projects.default_for("client", ["project:P1"], ROW) == "acme"
    assert projects.default_for("cost_center", ["project:P1", "client:globex"], ROW) == "CC-10"
    assert projects.default_for("client", ["project:P1"], None) is None
    bare = projects.Project("P2", None, None, None, None, None, None, None, 3)
    assert projects.default_for("client", [], bare) is None


def test_an_ambiguous_record_tag_is_never_settled_by_the_default():
    got = projects.default_for("client", ["client:a", "client:b"], ROW)
    assert got is AMBIGUOUS


def test_only_client_and_cost_center_have_project_defaults():
    with pytest.raises(ValueError):
        projects.default_for("task", ["project:P1"], ROW)


def test_the_default_never_rewrites_the_tags():
    tags = ["project:P1"]
    projects.default_for("client", tags, ROW)
    assert tags == ["project:P1"]


# ---------------------------------------------------------------- visible()

def test_visible_escapes_control_bidi_and_invisible_characters():
    text = "a\x1b[2Jb\u202ec\u200bd\u2028e\ufeff\U000e0041f\tg\nh\u00a0i"
    shown = projects.visible(text)
    assert shown == ("a\\u001b[2Jb\\u202ec\\u200bd\\u2028e\\ufeff\\U000e0041f"
                     "\\u0009g\\u000ah\\u00a0i")
    assert shown.isprintable()


@pytest.mark.parametrize("point", [
    0x115F, 0x1160, 0x3164, 0xFFA0,                  # Hangul fillers (letters that show nothing)
    0xFE00, 0xFE07, 0xFE0F,                          # variation selectors
    0xE0100, 0xE0150, 0xE01EF,                       # variation selectors supplement
])
def test_visible_escapes_hangul_fillers_and_variation_selectors(point):
    shown = projects.visible("a" + chr(point) + "b")
    escape = f"\\u{point:04x}" if point <= 0xFFFF else f"\\U{point:08x}"
    assert shown == "a" + escape + "b"
    assert chr(point) not in shown


def test_visible_keeps_neighbours_of_the_escaped_ranges():
    for point in (0x115E, 0x1161, 0x3163, 0x3165, 0xFF9F, 0xFFA1, 0xFDFB, 0xFE10):
        assert projects.visible(chr(point)) == chr(point)


def test_visible_keeps_ordinary_text_and_spaces():
    assert projects.visible("Caf\u00e9 \u65e5\u672c =1+1") == "Caf\u00e9 \u65e5\u672c =1+1"
