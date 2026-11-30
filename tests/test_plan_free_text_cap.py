"""A plan's free text is capped at ``plans.MAX_FREE_TEXT_CHARS`` in every form: a task's
baseline_note, a baseline role's role, the plan's reason and its issued_by, in JSON,
TOML, CSV, a workbook and the interview. Longer is refused naming the field and the
task, never quoting the text, and nothing is written."""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys

import pytest

from alr_emit import plan_workbook as wb
from alr_emit import plans
from alr_emit.viewer import cli, plan_cli

CAP = plans.MAX_FREE_TEXT_CHARS
LONG = "q" * (CAP + 1)
EXACT = "q" * CAP


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    for name in list(os.environ):
        if name.startswith("ALR_"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ALR_EMIT_HOME", str(tmp_path / "emit"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(plan_cli, "now", lambda: "2026-10-22T09:00:00Z")
    monkeypatch.chdir(tmp_path)


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stderr(err):
        code = cli.main([str(a) for a in argv], out=out)
    return code, out.getvalue(), err.getvalue()


def new(tmp_path, path, *extra):
    sink = tmp_path / "records.jsonl"
    code, _, err = run("plan", "new", "--project", "P-1", "--basis", "metered", "--from", path,
                       "--by", "owner-1", "--file", sink, *extra)
    return code, err, sink


def task(note=None, role=None):
    entry = {"task": "P-1:a", "budget_usd": "5", "baseline_method": "estimate"}
    if role is None:
        entry.update(human_baseline=[], baseline_note=note or "n")
    else:
        entry["human_baseline"] = [{"role": role, "hours": "1", "rate_usd": "1"}]
        if note is not None:
            entry["baseline_note"] = note
    return entry


def test_the_cap_is_the_named_constant():
    assert plans.MAX_FREE_TEXT_CHARS == 1000


@pytest.mark.parametrize("field,entry,where", [
    ("baseline_note", task(note=LONG), "task P-1:a: baseline_note"),
    ("role", task(role=LONG), "task P-1:a: role 1"),
])
def test_a_json_plan_over_the_cap_is_refused_naming_the_field_and_task(tmp_path, field,
                                                                        entry, where):
    path = tmp_path / "plan.json"
    path.write_text(json.dumps({"tasks": [entry]}), encoding="utf-8")
    code, err, sink = new(tmp_path, path)
    assert code == 1 and not sink.exists()       # the builder's refusal, as for any member
    assert f"{where} is longer than {CAP} characters" in err, err
    assert LONG not in err and "qqqq" not in err


def test_a_json_plan_at_the_cap_is_accepted(tmp_path):
    path = tmp_path / "plan.json"
    path.write_text(json.dumps({"tasks": [task(note=EXACT, role=EXACT)]}), encoding="utf-8")
    code, err, sink = new(tmp_path, path)
    assert code == 0, err
    doc = json.loads(sink.read_text(encoding="utf-8").splitlines()[0])
    assert doc["tasks"][0]["baseline_note"] == EXACT


@pytest.mark.skipif(sys.version_info < (3, 11), reason="TOML plans need tomllib (3.11+)")
def test_a_toml_plan_over_the_cap_is_refused(tmp_path):
    path = tmp_path / "plan.toml"
    path.write_text('[[tasks]]\ntask = "P-1:a"\nbudget_usd = "5"\nbaseline_method = '
                    f'"estimate"\nhuman_baseline = []\nbaseline_note = "{LONG}"\n',
                    encoding="utf-8")
    code, err, sink = new(tmp_path, path)
    assert code == 1 and not sink.exists()
    assert f"task P-1:a: baseline_note is longer than {CAP} characters" in err, err


@pytest.mark.parametrize("column,row", [
    ("baseline_note", f"P-1:a,5,estimate,{LONG},,,"),
    ("role", f"P-1:a,5,estimate,,{LONG},1,1"),
])
def test_a_csv_plan_over_the_cap_names_line_column_and_task(tmp_path, column, row):
    path = tmp_path / "plan.csv"
    path.write_text("task,budget_usd,baseline_method,baseline_note,role,hours,rate_usd\n"
                    + row + "\n", encoding="utf-8")
    code, err, sink = new(tmp_path, path)
    assert code == 2 and not sink.exists()
    assert (f"line 2, column {column}: task P-1:a: {column} is longer than {CAP} "
            "characters") in err, err
    assert "qqqq" not in err


def _cell(ref, text):
    return f'<c r="{ref}" t="inlineStr"><is><t>{text}</t></is></c>'


def test_a_workbook_plan_over_the_cap_names_row_column_and_task(tmp_path):
    header = ["task", "budget_usd", "baseline_method", "baseline_note"]
    rows = "".join([
        '<row r="1">' + "".join(_cell(f"{wb.column_letter(i)}1", h)
                                for i, h in enumerate(header)) + "</row>",
        '<row r="2">' + "".join(_cell(f"{wb.column_letter(i)}2", v) for i, v in
                                enumerate(["P-1:a", "5", "estimate", "q" * (CAP + 1)]))
        + "</row>"])
    raw = io.BytesIO()
    import zipfile
    main = wb._MAIN
    with zipfile.ZipFile(raw, "w") as zf:
        zf.writestr("xl/workbook.xml", f'<workbook xmlns="{main}" xmlns:r="{wb._REL}"><sheets>'
                    '<sheet name="Plan" sheetId="1" r:id="rId1"/></sheets></workbook>')
        zf.writestr("xl/_rels/workbook.xml.rels",
                    f'<Relationships xmlns="{wb._PKG}"><Relationship Id="rId1" Type="x" '
                    'Target="worksheets/sheet1.xml"/></Relationships>')
        zf.writestr("xl/worksheets/sheet1.xml",
                    f'<worksheet xmlns="{main}"><sheetData>{rows}</sheetData></worksheet>')
    path = tmp_path / "plan.xlsx"
    path.write_bytes(raw.getvalue())
    code, err, sink = new(tmp_path, path)
    assert code == 2 and not sink.exists()
    assert (f"row 2, column baseline_note: task P-1:a: baseline_note is longer than {CAP} "
            "characters") in err, err


def test_a_reason_or_issued_by_over_the_cap_is_refused(tmp_path):
    path = tmp_path / "plan.json"
    path.write_text(json.dumps({"tasks": [task()]}), encoding="utf-8")
    code, err, sink = new(tmp_path, path, "--reason", LONG)
    assert code != 0 and not sink.exists()
    assert f"reason is longer than {CAP} characters" in err and "qqqq" not in err
    sink = tmp_path / "records.jsonl"
    code, _, err = run("plan", "new", "--project", "P-1", "--basis", "metered", "--from", path,
                       "--by", LONG, "--file", sink)
    assert code != 0 and not sink.exists()
    assert f"issued_by is longer than {CAP} characters" in err and "qqqq" not in err


class Script:
    def __init__(self, *answers):
        self.answers = list(answers)

    def __call__(self, prompt):
        return self.answers.pop(0)


def test_the_interview_asks_a_long_role_or_note_again(tmp_path):
    sink = tmp_path / "records.jsonl"
    script = Script("P-1", "metered", "a", "5", "", "", "", "",
                    LONG, "dev", "1", "1", "",           # a role: too long, then fine
                    "",                                  # method: the default
                    LONG, "fine",                        # note: too long, then fine
                    "", "", "n")
    args = cli.build_parser().parse_args(["plan", "--file", str(sink)])
    out = io.StringIO()
    code = plan_cli.cmd_plan_interactive(args, out, reader=script, isatty=lambda: True)
    text = out.getvalue()
    assert code == 0, text
    assert f"task P-1:a: role 1 is longer than {CAP} characters; shorten it; try again" in text
    assert (f"task P-1:a: baseline_note is longer than {CAP} characters; shorten it; try "
            "again") in text
    assert "qqqq" not in text
    saved = json.loads((tmp_path / "plan.json").read_text(encoding="utf-8"))
    assert saved["tasks"][0]["human_baseline"][0]["role"] == "dev"
    assert saved["tasks"][0]["baseline_note"] == "fine"


@pytest.mark.parametrize("field", ["evidence", "reason"])
def test_an_acceptance_evidence_or_reason_over_the_cap_is_refused(field):
    # the fourth review: a 5000-character withdrawal reason was accepted
    args = dict(project="P-1", task="P-1:a", seq=1, accepted_at="2026-11-01T00:00:00Z",
                accepted_by="o", withdrawn=field == "reason")
    at = "x" * (plans.MAX_FREE_TEXT_CHARS - 1) + "\U0001F600"
    assert plans.build_acceptance(**args, **{field: at})[field] == at
    with pytest.raises(plans.PlanError) as caught:
        plans.build_acceptance(**args, **{field: at + "x"})
    assert str(caught.value).startswith(
        f"{field} is longer than {plans.MAX_FREE_TEXT_CHARS} characters"), caught.value
    assert "xxxx" not in str(caught.value)
