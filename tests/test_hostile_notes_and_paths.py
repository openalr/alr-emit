"""One hostile-value pin per module for the notes and paths of the plan,
acceptance, projects, journal and syslog commands: a newline, U+202E and a C1
character in a path or an exception's text never start a line or reorder one,
and an exception's own message is never shown (display.exception_detail)."""

from __future__ import annotations

import csv
import io
import threading
import types
import unicodedata
from datetime import date

import pytest
import syslog_support
from hostile_names import pick
from journal_support import rec, write_map

from alr_emit import config, display, plans, projects, sink
from alr_emit.viewer import cli, glmap, journal, plan_cli
from alr_emit.viewer.corpus import build as build_corpus

MARK = "SEKRETVALUE"
# A newline, U+202E (right-to-left override) and U+0085 (a C1 control, NEL).
HOSTILE = "\n" + chr(0x202E) + chr(0x85)
HOSTILE_MESSAGE = MARK + HOSTILE + "end"
HOSTILE_NAME = "x" + HOSTILE + "y"
# A FILE of that name: on Windows (no newline in a name) U+2028 stands for it.
HOSTILE_FILE_NAME = pick(HOSTILE_NAME, "x" + chr(0x2028) + chr(0x202E) + chr(0x85) + "y")


def _one_clean_line(text: str) -> str:
    """``text`` is exactly one line, every character printable, and returns it."""
    assert text.endswith("\n") and text.count("\n") == 1, repr(text)
    line = text[:-1]
    assert all(ch.isprintable() for ch in line), repr(line)
    return line


def _run(argv):
    out = io.StringIO()
    code = cli.main([str(a) for a in argv], out=out)
    return code, out.getvalue()


@pytest.fixture
def _plan_world(monkeypatch):
    monkeypatch.setattr(plan_cli, "now", lambda: "2026-10-22T09:00:00Z")
    monkeypatch.delenv("ALR_PRINCIPAL", raising=False)


# ------------------------------------------------------------------ plans.py

def test_a_plan_file_decoder_message_is_never_shown(tmp_path, capsys, monkeypatch, _plan_world):
    """read_plan_json shows the decoder's class, never its message."""
    def loads(*_args, **_kwargs):
        raise ValueError(HOSTILE_MESSAGE)
    monkeypatch.setattr(plans, "json", types.SimpleNamespace(loads=loads))
    source = tmp_path / "plan.json"
    source.write_text("{}", encoding="utf-8")
    code, out = _run(["plan", "new", "--project", "P-1", "--basis", "metered",
                      "--from", source, "--file", tmp_path / "records.jsonl", "--by", "owner-1"])
    err = capsys.readouterr().err
    assert (code, out) == (1, "")
    line = _one_clean_line(err)
    assert MARK not in line
    assert "not a JSON plan file: ValueError; nothing was written" in line


# ------------------------------------------------------------------ projects.py

def test_a_project_list_reader_message_is_never_shown(tmp_path, monkeypatch):
    """alr projects check names the CSV reader's class, never its message."""
    class _Reader:
        line_num = 0

        def __iter__(self):
            return self

        def __next__(self):
            raise csv.Error(HOSTILE_MESSAGE)

    def reader(*_args, **_kwargs):
        return _Reader()
    monkeypatch.setattr(projects, "csv", types.SimpleNamespace(reader=reader, Error=csv.Error))
    listing = tmp_path / "p.csv"
    listing.write_text("project,name\nA,Alpha\n", encoding="utf-8")
    records = tmp_path / "records.jsonl"
    records.write_text("", encoding="utf-8")
    code, text = _run(["projects", "check", "--projects", listing, records])
    assert code == 1
    assert MARK not in text
    assert all(ch.isprintable() for line in text.splitlines() for ch in line), repr(text)
    assert f"{listing}:1: not readable as CSV: Error; no row from line 1 on is read" in text


# ------------------------------------------------------------------ syslog_send.py

def test_a_hostile_records_file_name_cannot_start_a_syslog_line(tmp_path, capsys):
    """alr syslog send --dry-run names a bad line's file clean (no network is used)."""
    records = tmp_path / ("r" + HOSTILE_FILE_NAME + ".jsonl")
    records.write_bytes(b"not json\n")
    code, out = _run(["syslog", "send", "--to", f"tcp://{syslog_support.LOOPBACK}:1", "--dry-run", records])
    err = capsys.readouterr().err
    assert (code, out) == (1, "")
    noted = [line for line in err.splitlines() if ":1: " in line]
    assert len(noted) == 1, err
    assert noted[0].startswith(f"alr: {display.clean(records)}:1: "), err
    assert "x???y" in noted[0]
    assert all(ch.isprintable() for line in err.splitlines() for ch in line), repr(err)


# ------------------------------------------------------------------ sink.py

def test_the_refused_task_class_note_stays_one_clean_line(tmp_path, capsys, monkeypatch):
    """The sink's refused-task_class note shows the reason it names clean."""
    proj = tmp_path / "proj"
    (proj / ".git").mkdir(parents=True)
    (proj / ".alr").mkdir()
    (proj / ".alr" / "config.toml").write_text('task_class = "Batch"\n', encoding="utf-8")
    (tmp_path / "cfg" / "openalr").mkdir(parents=True)
    (tmp_path / "cfg" / "openalr" / "config.toml").write_text('repo_settings = "trusted"\n',
                                                             encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.delenv("ALR_EMIT_SINK", raising=False)
    monkeypatch.delenv("ALR_TASK_CLASS", raising=False)
    monkeypatch.setattr(config, "refusal_reason", lambda key: "why" + HOSTILE_NAME)
    sink.resolve_sink_path(cwd=proj)
    err = capsys.readouterr().err
    notes = [line for line in err.splitlines() if "task_class from" in line]
    assert len(notes) == 1, err
    line = _one_clean_line(notes[0] + "\n")
    assert "task_class from project refused (whyx???y); using " in line


# ------------------------------------------------------------------ viewer/accept_cli.py

def test_a_refused_acceptance_stays_one_clean_line(tmp_path, capsys, monkeypatch, _plan_world):
    """alr accept hands plans' own refusal on whole; refusal_text shows it clean."""
    records = tmp_path / "records.jsonl"
    source = tmp_path / "plan.json"
    source.write_text('{"tasks": [{"task": "P-1:design", "budget_usd": "6"}]}',
                      encoding="utf-8")
    assert _run(["plan", "new", "--project", "P-1", "--basis", "metered", "--from", source,
                 "--file", records, "--by", "owner-1"])[0] == 0
    capsys.readouterr()

    def refuse(**_fields):
        raise plans.PlanError("evidence " + HOSTILE_NAME + " is refused")
    monkeypatch.setattr(plans, "build_acceptance", refuse)
    code, out = _run(["accept", "--project", "P-1", "--task", "P-1:design", "--file", records,
                      "--by", "reviewer-1"])
    err = capsys.readouterr().err
    assert (code, out) == (1, "")
    line = _one_clean_line(err)
    assert line.endswith("evidence x???y is refused; nothing was written"), line


# ------------------------------------------------------------------ viewer/cli.py

def test_a_hostile_project_list_name_cannot_start_a_line(tmp_path, capsys):
    """alr projects check names a missing --projects file clean (exit 2)."""
    missing = tmp_path / ("p" + HOSTILE_FILE_NAME + ".csv")
    records = tmp_path / "records.jsonl"
    records.write_text("", encoding="utf-8")
    code, out = _run(["projects", "check", "--projects", missing, records])
    err = capsys.readouterr().err
    assert (code, out) == (2, "")
    line = _one_clean_line(err)
    assert f"{display.clean(missing)} does not exist or is not a file" in line
    assert "px???y.csv" in line


# ------------------------------------------------------------------ viewer/glmap.py

def test_a_hostile_map_file_name_cannot_start_a_journal_line(tmp_path, capsys):
    """alr journal hands load_map's own refusal on whole; it names the map clean."""
    mapping = tmp_path / ("map" + HOSTILE_FILE_NAME + ".toml")
    mapping.write_text('nonsense = "x"\n', encoding="utf-8")
    records = tmp_path / "records.jsonl"
    records.write_text("", encoding="utf-8")
    code, out = _run(["journal", "--period", "2026-10-01..2026-10-31", "--map", mapping,
                      records])
    err = capsys.readouterr().err
    assert (code, out) == (1, "")
    line = _one_clean_line(err)
    assert f"{display.clean(mapping)}: " in line and "mapx???y.toml" in line
    assert line.endswith("; nothing was written"), line


# ------------------------------------------------------------------ viewer/plan_cli.py

def test_a_usage_error_stays_one_clean_line(tmp_path, capsys, monkeypatch, _plan_world):
    """alr plan's exit-2 line shows the usage error through refusal_text."""
    def check_project(value, field):
        raise plans.PlanError(f"{field} " + HOSTILE_NAME + " cannot be a project")
    monkeypatch.setattr(plans, "check_project", check_project)
    source = tmp_path / "plan.json"
    source.write_text('{"tasks": [{"task": "P-1:design", "budget_usd": "6"}]}',
                      encoding="utf-8")
    code, out = _run(["plan", "new", "--project", "P-1", "--basis", "metered",
                      "--from", source, "--file", tmp_path / "records.jsonl", "--by", "owner-1"])
    err = capsys.readouterr().err
    assert (code, out) == (2, "")
    assert _one_clean_line(err) == "alr: --project x???y cannot be a project"


# ------------------------------------------- alr's own refusal classes, at the raise
#
# MapError, SinkLockTimeout, JournalError and PlanError are handed on whole
# (the exception-note scan's OWN_SENTENCES): each message must already be a
# shown form where it is raised, whoever shows it.

# A newline, U+202E, U+0085 (a C1 control) and ESC.
HOSTILE_ESC = HOSTILE + chr(0x1B) + "[2J"
HOSTILE_ESC_NAME = "x" + HOSTILE_ESC + "y"
# A FILE of that name: on Windows U+2028 and the 8-bit CSI (U+009B) stand for the
# newline and ESC.
HOSTILE_ESC_FILE_NAME = pick(HOSTILE_ESC_NAME, "x" + chr(0x2028) + chr(0x202E) + chr(0x85)
                             + chr(0x9B) + "[2Jy")


def _shown_form(text: str) -> str:
    """``text`` holds no control, format or line-separator character."""
    hidden = [ch for ch in text if unicodedata.category(ch) in display.HIDDEN]
    assert hidden == [], repr(text)
    return text


def test_a_map_error_names_a_hostile_map_and_table_in_a_shown_form(tmp_path):
    """MapError: the --map path, a table name and a ConfigError are shown forms."""
    missing = tmp_path / ("gone" + HOSTILE_ESC_FILE_NAME + ".toml")
    with pytest.raises(glmap.MapError) as raised:
        glmap.load_map(missing)
    assert _shown_form(str(raised.value)).startswith(display.clean(missing))

    unreadable = tmp_path / ("bad" + HOSTILE_ESC_FILE_NAME + ".toml")
    unreadable.write_text('version = "' + MARK + "\n", encoding="utf-8")
    with pytest.raises(glmap.MapError) as raised:
        glmap.load_map(unreadable)
    text = _shown_form(str(raised.value))
    assert MARK not in text and text.startswith(f"{display.clean(unreadable)}: not a readable map (")

    data = config.load_toml(write_map(tmp_path))
    data["t" + HOSTILE_ESC_NAME] = {"key": "project", "value": "X", "account": "6110 Acme",
                                    "bogus": "1"}
    with pytest.raises(glmap.MapError) as raised:
        glmap.parse_map(data)
    assert _shown_form(str(raised.value)).startswith("[tx????[2Jy]: unknown field 'bogus'")


def _enter(context) -> None:
    """Enter and leave ``context`` (it raises on entry when the lock is busy)."""
    with context:
        pass


def test_a_sink_lock_timeout_names_a_hostile_lock_in_a_shown_form(tmp_path, monkeypatch):
    """SinkLockTimeout names the configured lock clean; plan_cli hands it on whole."""
    records = sink.JsonlSink(tmp_path / ("r" + HOSTILE_ESC_FILE_NAME + ".jsonl"))
    shown = display.clean(records.lock_path)
    # Another writer holds the lock: a second thread (the lock re-enters at
    # once in the thread that already holds it).
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with records.locked():
            held.set()
            release.wait(30)

    holder = threading.Thread(target=hold, daemon=True)
    holder.start()
    assert held.wait(10)
    try:
        with pytest.raises(sink.SinkLockTimeout) as raised:
            _enter(records.locked(timeout=0))
        monkeypatch.setattr(plan_cli, "LOCK_TIMEOUT_S", 0)
        with pytest.raises(cli.Refusal) as refused:
            _enter(plan_cli._Lock(records))
    finally:
        release.set()
        holder.join(10)
    assert not holder.is_alive()
    assert _shown_form(str(raised.value)) == f"sink lock busy ({shown}) after 0s"
    assert _shown_form(str(refused.value)) == (
        f"sink lock busy ({shown}) after 0s; nothing was written")


def test_a_journal_error_names_a_hostile_period_and_table_in_a_shown_form(tmp_path):
    """JournalError: the --period argument (repr of a str) is a shown form;
    so is an account mark's table name (clean) in the qbo Name warning.
    ("period ends before it starts" is reached only by two valid ISO dates.)"""
    for period in ("2026-10-01" + HOSTILE_ESC, "2026-10-01.." + HOSTILE_ESC_NAME):
        with pytest.raises(journal.JournalError) as raised:
            journal.parse_period(period)
        assert repr(period) in _shown_form(str(raised.value))

    data = config.load_toml(write_map(tmp_path))
    data["pay" + HOSTILE_ESC_NAME] = {"account": "2100 Accrued AI Spend" + chr(0x202E),
                                      "account_type": "ap"}
    data["offset_account"] = "2100 Accrued AI Spend" + chr(0x202E)
    gl = glmap.parse_map(data)
    docs = [rec(request_id="a", alr_id="a1", cost_usd=1.25, tags=["project:ACME-1"])]
    built = journal.build_journal(build_corpus([("m:1", docs[0])]), gl,
                                  date(2026, 10, 1), date(2026, 10, 31), "utc")
    journal.render_journal(built, "qbo")      # written: a missing Name only warns
    [warning] = journal.qbo_name_warnings(built)
    text = _shown_form(warning)
    assert text.endswith('name = "..." to [payx????[2Jy]'), text
    assert repr("2100 Accrued AI Spend" + chr(0x202E)) in text


def test_a_plan_error_names_a_hostile_value_in_a_shown_form():
    """PlanError: plans.short() shows a str by json.dumps and anything else by
    repr and clean, so no value carries a raw character into the message."""
    for value in (HOSTILE_ESC_NAME, [HOSTILE_ESC_NAME], {"k": HOSTILE_ESC_NAME},
                  plans.JsonNumber("1" + HOSTILE_ESC)):
        _shown_form(plans.short(value))
    assert plans.short(HOSTILE_ESC_NAME) == '"x\\n\\u202e\\u0085\\u001b[2Jy"'
    with pytest.raises(plans.PlanError) as raised:
        plans.check_project("P" + HOSTILE_ESC, "--project")
    _shown_form(str(raised.value))
    with pytest.raises(plans.PlanError) as raised:
        plans.money(plans.JsonNumber("1" + HOSTILE_ESC), "budget_usd")
    _shown_form(str(raised.value))
