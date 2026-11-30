"""Project names: the user config's ``[projects]`` table names a project code, for display.

Read by ``alr summary --by project``, the dashboard and the ``/alr-tag`` picker. Records
keep the code. Only the USER config is read: a repository's ``.alr/config.toml`` cannot
rename a project. Every entry is untrusted text: a bad code or a non-text name is
skipped, a name is shown cleaned and cut.
"""

from __future__ import annotations

import io
import json
import os
import re
from pathlib import Path

import pytest
from alr_emit import commands as cmd
from alr_emit import config as config_mod
from alr_emit import project_names
from alr_emit.dashboard import build_data
from alr_emit.record import build_record
from alr_emit.viewer import cli

S = "5e551011-0000-4000-8000-0000000000f4"


def _user_config(text: str) -> Path:
    path = Path(os.environ["XDG_CONFIG_HOME"]) / "openalr" / "config.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
    return path


def _records(tmp_path, *projects):
    path = tmp_path / "records.jsonl"
    lines = []
    for i, project in enumerate(projects):
        rec = build_record(request_id=f"r{i}", agent_id="agent-1", outcome="ok",
                           finished_at="2026-10-01T12:00:00Z", emitted_at="2026-10-01T12:00:01Z",
                           cost_usd=0.5, pricing_source="harness_reported", harness="test-cli",
                           model="model-a", tokens={"input": 10, "output": 2},
                           tags=[f"project:{project}"])
        lines.append(json.dumps(rec))
    path.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
    return path


def _run(*argv):
    out = io.StringIO()
    code = cli.main([str(a) for a in argv], out=out)
    return code, out.getvalue()


@pytest.fixture(params=["stdlib", "minimal"])
def reader(request, monkeypatch):
    """Each TOML reader: stdlib ``tomllib`` (3.11+) and the minimal one Python 3.10 uses."""
    if request.param == "stdlib" and config_mod._tomllib is None:
        pytest.skip("no tomllib on this Python")
    if request.param == "minimal":
        monkeypatch.setattr(config_mod, "_tomllib", None)
    return request.param


def _notes():
    return [note for _src, note in config_mod.load_config().notes]


def test_the_user_table_names_codes_and_bad_entries_are_skipped(reader):
    _user_config('[projects]\nacme-web = "ACME website"\n"acme:mobile" = "ACME app"\n'
                 'bad = 5\n"two words" = "not a code"\nempty = "   "\n')
    # a quoted code is read the same by both readers (Python 3.10's included)
    assert project_names.load() == {"acme-web": "ACME website", "acme:mobile": "ACME app"}
    assert _notes() == []


def test_a_hostile_name_is_cleaned_folded_and_cut(reader):
    esc = "\\u001b[2J"                 # a TOML escape: the file holds no raw control character
    _user_config(f'[projects]\np1 = "evil{esc}  name\\nline {"x" * 200}"\n')
    name = project_names.load()["p1"]
    assert chr(27) not in name and "\n" not in name
    assert name.startswith("evil?[2J name?line ")
    assert len(name) == project_names.NAME_MAX_CHARS and name.endswith("...")


def test_the_minimal_reader_decodes_every_basic_string_escape():
    assert config_mod.parse_toml_minimal(
        'a = "\\u00e9\\U0001F600\\b\\f\\r\\t\\n\\"\\\\"\n') == {"a": "\u00e9\U0001F600\b\f\r\t\n\"\\"}
    for bad in ('a = "\\ud800"\n', 'a = "\\U00110000"\n'):
        with pytest.raises(config_mod.ConfigError):
            config_mod.parse_toml_minimal(bad)


def test_on_python_3_10_a_dotted_or_single_quoted_code_costs_that_entry_only(tmp_path,
                                                                             monkeypatch):
    monkeypatch.setattr(config_mod, "_tomllib", None)
    monkeypatch.setenv("ALR_EMIT_SINK", str(_records(tmp_path, "acme-web")))
    path = _user_config('transmit = false\ntask_class = "batch"\n'
                        'projects.top = "Dotted at the top"\n[projects]\nacme-web = "Web"\n'
                        '"acme:mobile" = "Mobile"\nacme.web = "Dotted"\n'
                        "'acme:single' = \"Single-quoted\"\n")
    cfg = config_mod.load_config()
    assert cfg.values["task_class"] == "batch" and cfg.sources["task_class"] == "user"
    assert [n for _s, n in cfg.notes] == [config_mod.SKIPPED_PROJECT_NOTE.format(line=n)
                                          for n in (3, 7, 8)]
    # the double-quoted code is read, as on 3.11+
    assert project_names.load() == {"acme-web": "Web", "acme:mobile": "Mobile"}
    code, text = _run("check", "--json")
    lines = json.loads(text)["config"]["lines"]
    assert f"config: {config_mod.SKIPPED_PROJECT_NOTE.format(line=8)} ({path})" in lines
    ctx = cmd.Context(harness="grok-cli", session_id=S, env=dict(os.environ), cwd=str(tmp_path),
                      who="tester")
    shown = cmd.run("/alr-ctl config", ctx)
    assert shown.refused is None and f"  {config_mod.SKIPPED_PROJECT_NOTE.format(line=7)}" in shown.text
    # a line that is not a [projects] entry is still refused, the whole file as before
    _user_config("'single' = \"x\"\n")
    with pytest.raises(config_mod.ConfigError):
        config_mod.load_config()


@pytest.mark.parametrize("text", ["projects = \"not a table\"\n", "[projects.p1]\nname = \"x\"\n",
                                  "not toml at all = = =\n"])
def test_a_table_that_is_not_one_gives_no_names(text):
    _user_config(text)
    assert project_names.load() == {}


def test_a_dotted_key_reaches_the_same_user_table(reader):
    _user_config('transmit = false\nprojects.p1 = "Named by a dotted key"\n')
    if reader == "stdlib":
        assert project_names.load() == {"p1": "Named by a dotted key"}
    else:       # Python 3.10: that entry is skipped and named; the config is still read
        assert project_names.load() == {}
        assert _notes() == [config_mod.SKIPPED_PROJECT_NOTE.format(line=2)]
    assert config_mod.load_config().sources["transmit"] == "user"


def test_a_repository_cannot_name_a_project(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / ".alr").mkdir(parents=True)
    (repo / ".git").mkdir()
    (repo / ".alr" / "config.toml").write_bytes(b'[projects]\np1 = "Named by the repo"\n')
    monkeypatch.chdir(repo)
    records = _records(tmp_path, "p1")
    code, text = _run("summary", "--by", "project", records)
    assert code == 0 and "Named by the repo" not in text
    assert project_names.load() == {}
    # the table is no setting of load_config's either: nothing taken, nothing listed refused
    cfg = config_mod.load_config(str(repo))
    assert "projects" not in cfg.values and cfg.refused == []


@pytest.mark.parametrize("table", ['[projects]\np1 = "Named by the repo"\n',
                                   'projects.p1 = "Named by the repo"\n'])
def test_a_repository_table_is_named_once_as_ignored(tmp_path, monkeypatch, reader, table):
    repo = tmp_path / "repo"
    (repo / ".alr").mkdir(parents=True)
    (repo / ".git").mkdir()
    path = repo / ".alr" / "config.toml"
    path.write_bytes(table.encode())
    monkeypatch.chdir(repo)
    monkeypatch.setenv("ALR_EMIT_SINK", str(_records(tmp_path, "p1")))
    note = "ignored: [projects] is read from user config only"
    assert config_mod.load_config(str(repo)).notes == [("project", note)]
    code, text = _run("check")
    assert text.splitlines().count(f"config: {note} ({path})") == 1
    ctx = cmd.Context(harness="grok-cli", session_id=S, env=dict(os.environ), cwd=str(repo),
                      who="tester")
    assert cmd.run("/alr-ctl config", ctx).text.splitlines().count(f"  {note}") == 1
    # a repository with no such table gets no note
    path.write_bytes(b"default_tags = []\n")
    assert config_mod.load_config(str(repo)).notes == []


@pytest.mark.parametrize("table", ['projects.p1 = "Named by the repo"\n',
                                   '[projects]\n\'acme:web\' = "Named by the repo"\n'])
def test_a_repository_file_that_does_not_parse_carries_no_table_note(tmp_path, monkeypatch,
                                                                     reader, table):
    repo = tmp_path / "repo"
    (repo / ".alr").mkdir(parents=True)
    (repo / ".git").mkdir()
    path = repo / ".alr" / "config.toml"
    # an entry the Python 3.10 reader skips, then a line neither reader reads
    path.write_bytes((table + "this is not toml\n").encode())
    monkeypatch.chdir(repo)
    monkeypatch.setenv("ALR_EMIT_SINK", str(_records(tmp_path, "p1")))
    cfg = config_mod.load_config(str(repo))
    # unreadable, contributing nothing, the same under both readers: no note of a table
    assert cfg.project_error is not None and cfg.notes == []
    _code, text = _run("check")
    assert "unreadable" in text and "[projects]" not in text
    skipped: list[int] = []
    with pytest.raises(config_mod.ConfigError):
        config_mod.parse_toml_minimal(table + "this is not toml\n", skipped)
    assert skipped == []


@pytest.mark.parametrize("how", ["recorded", "blanket"])
def test_a_trusted_applied_layer_never_applies_the_table(tmp_path, monkeypatch, reader, how):
    repo = tmp_path / "repo"
    (repo / ".alr").mkdir(parents=True)
    (repo / ".git").mkdir()
    path = repo / ".alr" / "config.toml"
    path.write_bytes(b'task_class = "batch"\n[projects]\np1 = "Named by the repo"\n')
    monkeypatch.chdir(repo)
    if how == "recorded":
        assert _run("trust", "--yes", str(repo))[0] == 0
    else:
        _user_config('repo_settings = "trusted"\n')
    cfg = config_mod.load_config(str(repo))
    # the layer is applied (its project fact is in force) ...
    assert cfg.project_trust in config_mod.APPLIED_TRUST
    assert (cfg.values["task_class"], cfg.sources["task_class"]) == ("batch", "project")
    # ... but the user-only table is taken out of it: never applied, never listed
    # refused, and named once
    assert "projects" not in cfg.values and cfg.refused == []
    assert cfg.notes == [("project", "ignored: [projects] is read from user config only")]
    assert project_names.load() == {}


def _mentions(text: str) -> int:
    """How often ``text`` names the table (``projects`` as a word; ``trusted_projects``
    is another name)."""
    return len(re.findall(r"\bprojects\b", text))


@pytest.mark.parametrize("state", ["untrusted", "changed", "trusted"])
def test_alr_check_names_a_repository_table_once_in_every_trust_state(tmp_path, monkeypatch,
                                                                      reader, state):
    repo = tmp_path / "repo"
    (repo / ".alr").mkdir(parents=True)
    (repo / ".git").mkdir()
    path = repo / ".alr" / "config.toml"
    path.write_bytes(b'task_class = "batch"\n[projects]\np1 = "Named by the repo"\n')
    path = path.resolve()
    monkeypatch.chdir(repo)
    monkeypatch.setenv("ALR_EMIT_SINK", str(_records(tmp_path, "p1")))
    if state != "untrusted":
        # alr trust's question lists what the file would set and what is refused; the
        # user-only table is neither, so it does not name it at all
        code, said = _run("trust", "--yes", str(repo))
        assert code == 0 and "  task_class = 'batch'" in said.splitlines()
        assert _mentions(said) == 0
    if state == "changed":
        path.write_bytes(path.read_bytes().replace(b'"batch"', b'"review"'))
    expected = {"untrusted": config_mod.TRUST_UNTRUSTED, "changed": config_mod.TRUST_CHANGED,
                "trusted": config_mod.TRUST_RECORDED}[state]
    assert config_mod.load_config(str(repo)).project_trust == expected
    _code, text = _run("check")
    # one mention in ALL of alr check's output, the trust question's lines included
    assert _mentions(text) == 1, text
    note = "ignored: [projects] is read from user config only"
    assert text.splitlines().count(f"config: {note} ({path})") == 1


@pytest.mark.parametrize("trusted,current,mentions", [
    # the table's own entry changed between the trusted and the current bytes
    (b'task_class = "batch"\n[projects]\np1 = "Named by the repo"\n',
     b'task_class = "batch"\n[projects]\np1 = "Renamed by the repo"\n', 1),
    # the table was added after trust
    (b'task_class = "batch"\n', b'task_class = "batch"\n[projects]\np1 = "Named"\n', 1),
    # the table was removed after trust: the file names no table now, so nothing does
    (b'task_class = "batch"\n[projects]\np1 = "Named"\n', b'task_class = "review"\n', 0),
])
def test_a_changed_repository_table_is_named_once_and_never_in_the_key_diff(
        tmp_path, monkeypatch, capsys, reader, trusted, current, mentions):
    repo = tmp_path / "repo"
    (repo / ".alr").mkdir(parents=True)
    (repo / ".git").mkdir()
    path = repo / ".alr" / "config.toml"
    path.write_bytes(trusted)
    monkeypatch.chdir(repo)
    monkeypatch.setenv("ALR_EMIT_SINK", str(_records(tmp_path, "p1")))
    assert _run("trust", "--yes", str(repo))[0] == 0
    path.write_bytes(current)
    assert config_mod.load_config(str(repo)).project_trust == config_mod.TRUST_CHANGED
    capsys.readouterr()
    _code, text = _run("check")
    err = capsys.readouterr()
    everything = text + err.out + err.err
    assert "changed since it was trusted" in text
    assert not [ln for ln in everything.splitlines()
                if ln.lstrip().startswith("keys ") and _mentions(ln)], everything
    # one mention in ALL of alr check's output (the note), or none with no table
    assert _mentions(everything) == mentions, everything


def test_the_table_is_declared_user_only_in_the_config_module():
    assert "projects" in config_mod.USER_ONLY_TABLES
    assert "projects" not in config_mod.KEYS


def test_summary_by_project_shows_a_name_column_and_records_keep_the_code(tmp_path):
    _user_config('[projects]\np1 = "Project One"\n')
    records = _records(tmp_path, "p1", "p2")
    before = records.read_bytes()
    code, text = _run("summary", "--by", "project", records)
    assert code == 0
    lines = text.splitlines()
    assert lines[0].split()[:3] == ["project", "name", "records"]
    p1 = next(line for line in lines if line.startswith("p1"))
    p2 = next(line for line in lines if line.startswith("p2"))
    assert "Project One" in p1 and "Project One" not in p2
    total = next(line for line in lines if line.startswith("total"))
    assert "Project One" not in total
    assert records.read_bytes() == before
    code, out = _run("summary", "--by", "project", "--json", records)
    doc = json.loads(out)
    assert doc["project_names"] == {"p1": "Project One"}
    assert [r["key"] for r in doc["rows"]] == ["p1", "p2"]


def test_summary_without_names_is_unchanged(tmp_path):
    records = _records(tmp_path, "p1")
    code, text = _run("summary", "--by", "project", records)
    assert code == 0 and text.splitlines()[0].split()[:2] == ["project", "records"]
    code, out = _run("summary", "--by", "project", "--json", records)
    assert "project_names" not in json.loads(out)


def test_the_dashboard_document_carries_the_names_but_a_redacted_one_does_not(tmp_path):
    records = _records(tmp_path, "p1", "p2")
    names = {"p1": "Project One", "unused": "Not in the records"}
    doc = build_data([records], project_names=names)
    assert doc["project_names"] == {"p1": "Project One"}
    assert sorted(doc["reserved_dicts"]["project"]) == ["p1", "p2"]     # in the engine's order
    assert "project_names" not in build_data([records])
    redacted = build_data([records], project_names=names, redact=True)
    assert "project_names" not in redacted
    assert "Project One" not in json.dumps(redacted)


def test_alr_dashboard_reads_the_user_table(tmp_path):
    _user_config('[projects]\np1 = "Project One"\n')
    records = _records(tmp_path, "p1")
    code, text = _run("dashboard", "--out", tmp_path / "site", records)
    assert code == 0, text
    data = (tmp_path / "site" / "data.js").read_text(encoding="utf-8")
    assert "Project One" in data
    code, text = _run("dashboard", "--out", tmp_path / "red", "--redact", records)
    assert code == 0, text
    assert "Project One" not in (tmp_path / "red" / "data.js").read_text(encoding="utf-8")


def test_the_picker_shows_a_name_beside_a_project_choice(tmp_path):
    _user_config('[projects]\nalpha = "Alpha Project"\n')
    sink = tmp_path / "records.jsonl"
    plan = tmp_path / "plan.json"
    plan.write_bytes(json.dumps({"tasks": [{"task": "alpha:design", "budget_usd": 5}]}).encode())
    code, text = _run("plan", "new", "--project", "alpha", "--basis", "metered", "--from", plan,
                      "--by", "tester", "--file", sink)
    assert code == 0, text
    env = {**os.environ, "ALR_EMIT_SINK": str(sink)}
    ctx = cmd.Context(harness="grok-cli", session_id=S, env=env, cwd=str(tmp_path), who="tester")
    cmd.run("/alr-tag add project:alpha", ctx)
    r = cmd.run("/alr-tag", ctx)
    assert "project:alpha (Alpha Project)" in r.text
    assert "tasks of project:alpha (Alpha Project):" in r.text
    # the name is shown only: a pick adds the code
    n = next(line.split()[0] for line in r.text.splitlines() if "project:alpha (" in line
             and line.startswith("  "))
    picked = cmd.run(f"/alr-tag {n}", ctx)
    assert all("Alpha" not in t for t in json.dumps(ctx.store().changes()).split())
    assert picked.refused is None
