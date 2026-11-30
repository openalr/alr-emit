"""The old profile name is accepted for one release and says so: one fixed
line, shown by `/alr-ctl status` and `/alr-ctl config` and written once to
stderr by the `alr` viewer, and nowhere else."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_viewer import rec, run, write_jsonl

from alr_emit import commands as cmd
from alr_emit import config as cf
from alr_emit import paths
from alr_emit.viewer import cli

S = "5e551011-0000-4000-8000-0000000000e1"
OLD = "fab" + "ric"
LINE = ('alr: profile "' + OLD + '" is deprecated; use "managed" '
        "(accepted until the next release)")


@pytest.fixture
def env(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    return {"HOME": str(home), "XDG_STATE_HOME": str(tmp_path / "state"),
            "XDG_CONFIG_HOME": str(tmp_path / "config"),
            "ALR_EMIT_HOME": str(tmp_path / "emit")}


def user_config(env, text):
    path = Path(env["XDG_CONFIG_HOME"]) / "openalr"
    path.mkdir(parents=True, exist_ok=True)
    # Every project file these tests write is meant to apply (alr trust is tested apart).
    trusted = "" if "repo_settings" in text else 'repo_settings = "trusted"\n'
    (path / "config.toml").write_text(trusted + text, encoding="utf-8")


def make(env, tmp_path, spelled, extra=""):
    user_config(env, f'profile = "{spelled}"\n{extra}')
    return cmd.Context(harness="claude-code", session_id=S, env=env, cwd=str(tmp_path))


def all_journal_text(ctx):
    store = ctx.store()
    parts = [row["reply"] for row in store.replies()]
    for path in (store.state_path, store.turns_path, store.changes_path):
        if path.exists():
            parts.append(path.read_text(encoding="utf-8"))
    return parts


def test_the_line_is_the_fixed_text():
    assert cf.deprecation_line(OLD) == LINE
    assert LINE == 'alr: profile "fabric" is deprecated; use "managed" (accepted until the next release)'


def test_status_shows_it_once_under_the_old_name(env, tmp_path):
    ctx = make(env, tmp_path, OLD)
    result = cmd.run("/alr-ctl status", ctx)
    assert result.text.count(LINE) == 1 and result.text.endswith("\n" + LINE)
    assert "profile managed" in result.text
    assert result.journal.endswith("\n" + LINE)


def test_bare_alr_ctl_is_a_status(env, tmp_path):
    assert cmd.run("/alr-ctl", make(env, tmp_path, OLD)).text.endswith("\n" + LINE)


@pytest.mark.parametrize("line", [
    "config", "config profile", "config task_class", "config task_class batch",
    "config transmit true", "config nonsense", "config task_class batch extra words",
])
def test_config_shows_it_under_the_old_name(env, tmp_path, line):
    result = cmd.run("/alr-ctl " + line, make(env, tmp_path, OLD))
    assert result.text.count(LINE) == 1 and result.text.endswith("\n" + LINE)
    assert result.journal.endswith("\n" + LINE)


def test_the_refusal_keeps_its_own_code_and_gains_only_the_line(env, tmp_path):
    result = cmd.run("/alr-ctl config task_class batch", make(env, tmp_path, OLD))
    assert result.refused == "config_locked_managed" and result.records == [] and not result.changed
    assert result.text.endswith("nothing changed\n" + LINE)


@pytest.mark.parametrize("line", ["status", "config", "config profile", "config task_class batch"])
def test_nothing_is_shown_under_the_new_name(env, tmp_path, line):
    result = cmd.run("/alr-ctl " + line, make(env, tmp_path, "managed"))
    assert "deprecated" not in result.text and "deprecated" not in (result.journal or "")


def test_nothing_is_shown_for_a_personal_profile(env, tmp_path):
    user_config(env, "")
    ctx = cmd.Context(harness="claude-code", session_id=S, env=env, cwd=str(tmp_path))
    assert "deprecated" not in cmd.run("/alr-ctl status", ctx).text


@pytest.mark.parametrize("line", [
    "/alr-ctl stop now", "/alr-ctl start", "/alr-ctl bogus", "/alr-tag add team:alpha",
    "/alr-tag", "/alr-turns",
])
def test_other_commands_do_not_show_it(env, tmp_path, line):
    result = cmd.run(line, make(env, tmp_path, OLD))
    assert "deprecated" not in result.text and "deprecated" not in (result.journal or "")


def test_it_is_not_printed_on_a_hook_invocation(env, tmp_path, capsys):
    ctx = make(env, tmp_path, OLD)
    assert cmd.turn_start(ctx, 1) is not None
    cmd.turn_tags(ctx, 1)
    cmd.mark_emitted(ctx, 1)
    cmd.turn_start(ctx, 2)
    cmd.turn_tags(ctx, None)
    cmd.numbering_of(ctx)
    cf.load_config(tmp_path, env)
    captured = capsys.readouterr()
    assert captured.err == "" and captured.out == ""


def test_it_never_reaches_a_record_or_a_journal_beyond_the_two_replies(env, tmp_path):
    ctx = make(env, tmp_path, OLD)
    cmd.run("/alr-ctl status", ctx)
    cmd.run("/alr-ctl config", ctx)
    cmd.run("/alr-ctl stop now", ctx)
    result = cmd.run("/alr-tag add team:alpha", ctx)
    cmd.turn_start(ctx, 1)
    assert result.records and LINE not in json.dumps(result.records) and OLD not in json.dumps(
        result.records)
    rows = ctx.store().replies()
    assert [LINE in row["reply"] for row in rows] == [True, True, False, False]
    for row in rows:
        assert row["reply"].count(LINE) == (1 if row["command"] in ("/alr-ctl status",
                                                                     "/alr-ctl config") else 0)
    state = json.loads(ctx.store().state_path.read_text(encoding="utf-8"))
    assert state["profile"] == "managed"
    assert not any(OLD in text for text in all_journal_text(ctx)[len(rows):])


def test_a_refused_attempt_to_use_the_old_name_is_not_an_alias_in_effect(env, tmp_path):
    user_config(env, "")
    ctx = cmd.Context(harness="claude-code", session_id=S, env=dict(env, ALR_PROFILE=OLD),
                      cwd=str(tmp_path))
    text = cmd.run("/alr-ctl config", ctx).text
    assert "deprecated" not in text
    assert f"profile = '{OLD}' from env: refused (provisioned config only)" in text
    assert "profile = 'managed' from" not in text
    assert "profile = 'personal'  (default)" in text


@pytest.mark.parametrize("layer", ["env", "flag", "project"])
def test_an_attempted_old_name_is_listed_as_typed_under_a_managed_install(env, tmp_path, layer):
    user_config(env, 'profile = "managed"\n')
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    e, flags = dict(env), {}
    if layer == "env":
        e["ALR_PROFILE"] = OLD
    elif layer == "flag":
        flags = {"profile": OLD}
    else:
        (repo / ".alr").mkdir()
        (repo / ".alr" / "config.toml").write_text(f'profile = "{OLD}"\n', encoding="utf-8")
    ctx = cmd.Context(harness="claude-code", session_id=S, env=e, cwd=str(repo), flags=flags)
    result = cmd.run("/alr-ctl config profile", ctx)
    assert result.text.splitlines() == [
        "alr config: profile = 'managed'  (user)",
        f"  profile = '{OLD}' from {layer}: refused ("
        + (cf.REPO_MAY_NOT if layer == "project" else "provisioned config only") + ")"]
    assert f"profile = ?{OLD}? from {layer}: refused" in result.journal


def test_a_saved_state_with_the_old_name_alone_shows_nothing(env, tmp_path):
    user_config(env, "")
    ctx = cmd.Context(harness="claude-code", session_id=S, env=env, cwd=str(tmp_path))
    store = ctx.store()
    state = store.fresh("personal")
    state["profile"] = OLD
    store.dir.mkdir(parents=True, exist_ok=True)
    store.state_path.write_text(json.dumps(state), encoding="utf-8")
    result = cmd.run("/alr-ctl status", ctx)
    assert "profile managed" in result.text and "deprecated" not in result.text


# ------------------------------------------------------------ the alr viewer

def _viewer(tmp_path, monkeypatch, profile):
    cfg = tmp_path / "xdg" / "openalr"
    cfg.mkdir(parents=True)
    (cfg / "config.toml").write_text(f'profile = "{profile}"\n', encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    return write_jsonl(tmp_path / "r.jsonl", [rec(alr_id="a1", cost_usd=1.0, tags=[])])


def test_the_viewer_writes_it_once_to_stderr(tmp_path, monkeypatch, capsys):
    path = _viewer(tmp_path, monkeypatch, OLD)
    code, out = run("summary", str(path), "--json")
    captured = capsys.readouterr()
    assert code == 0 and json.loads(out)["total"]["records"] == 1
    assert captured.err.splitlines().count(LINE) == 1
    assert LINE not in out and LINE not in captured.out


def test_the_viewer_says_nothing_under_the_new_name(tmp_path, monkeypatch, capsys):
    path = _viewer(tmp_path, monkeypatch, "managed")
    code, _ = run("summary", str(path), "--json")
    assert code == 0 and "deprecated" not in capsys.readouterr().err


# ------------------------------------------- every alr command, from one place

def _no_sink_env(tmp_path, monkeypatch, profile):
    """A user config naming ``profile`` (None: no profile key), no
    ``$ALR_EMIT_SINK`` (so the record file is found through the config), and
    one record at the default record file."""
    cfg = tmp_path / "xdg" / "openalr"
    cfg.mkdir(parents=True)
    text = "" if profile is None else f'profile = "{profile}"\n'
    (cfg / "config.toml").write_text(text, encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("ALR_EMIT_SINK", raising=False)
    monkeypatch.chdir(tmp_path)
    sink = paths.default_records_path()
    sink.parent.mkdir(parents=True, exist_ok=True)
    write_jsonl(sink, [rec(alr_id="a1", cost_usd=1.0, tags=[])])
    return sink


def _alr_commands(tmp_path):
    return {
        "summary": ["summary"],
        "summary FILE": ["summary", str(paths.default_records_path())],
        "turns last": ["turns", "last"],
        "report --html": ["report", "--html", str(tmp_path / "r.html")],
        "check": ["check", "--home", str(tmp_path)],
        "tail": ["tail"],
        "grade": ["grade", "last", "3", "--grader", "tester"],
        "tag": ["tag", "last", "team:alpha", "--by", "tester"],
        "uninstall --purge": ["uninstall", "claude-code", "--purge", "--home", str(tmp_path)],
    }


COMMANDS = ("summary", "summary FILE", "turns last", "report --html", "check", "tail",
            "grade", "tag", "uninstall --purge")


def _lines(err):
    return err.splitlines().count(LINE)


@pytest.mark.parametrize("name", COMMANDS)
def test_each_alr_command_writes_it_exactly_once(tmp_path, monkeypatch, capsys, name):
    _no_sink_env(tmp_path, monkeypatch, OLD)
    run(*_alr_commands(tmp_path)[name])
    captured = capsys.readouterr()
    assert _lines(captured.err) == 1
    assert LINE not in captured.out


@pytest.mark.parametrize("profile", ["managed", None])
@pytest.mark.parametrize("name", COMMANDS)
def test_no_alr_command_writes_it_under_the_new_name_or_personal(tmp_path, monkeypatch,
                                                                  capsys, name, profile):
    _no_sink_env(tmp_path, monkeypatch, profile)
    run(*_alr_commands(tmp_path)[name])
    assert "deprecated" not in capsys.readouterr().err


def test_a_command_that_loads_the_config_twice_writes_it_once(tmp_path, monkeypatch, capsys):
    _no_sink_env(tmp_path, monkeypatch, OLD)
    calls = []
    real = cf.load_config

    def counting(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(cf, "load_config", counting)
    monkeypatch.setattr(cli, "load_config", counting)
    code, _ = run("summary")
    assert code == 0 and len(calls) == 2
    assert _lines(capsys.readouterr().err) == 1


def test_two_commands_in_one_process_each_write_it_once(tmp_path, monkeypatch, capsys):
    _no_sink_env(tmp_path, monkeypatch, OLD)
    run("summary")
    run("tail")
    assert _lines(capsys.readouterr().err) == 2


def test_a_refused_command_still_writes_it(tmp_path, monkeypatch, capsys):
    sink = _no_sink_env(tmp_path, monkeypatch, OLD)
    sink.unlink()
    code, _ = run("grade", "last", "3", "--grader", "tester")
    err = capsys.readouterr().err
    assert code == 1 and "alr: " in err and _lines(err) == 1
    assert err.splitlines()[-1] == LINE


def test_a_failing_command_still_writes_it(tmp_path, monkeypatch, capsys):
    _no_sink_env(tmp_path, monkeypatch, OLD)

    def boom(args, out):
        cli._required_tags()
        raise RuntimeError("failed")

    monkeypatch.setattr(cli, "cmd_summary", boom)
    with pytest.raises(RuntimeError):
        run("summary")
    assert _lines(capsys.readouterr().err) == 1


def test_a_config_that_fails_after_the_profile_still_writes_it(tmp_path, monkeypatch, capsys):
    sink = _no_sink_env(tmp_path, monkeypatch, OLD)
    # The failing value is the user config's own (a project file never fails the load).
    user = tmp_path / "xdg" / "openalr" / "config.toml"
    user.write_text(user.read_text(encoding="utf-8") + "task_class = 5\n", encoding="utf-8")
    code, _ = run("summary", str(sink))
    err = capsys.readouterr().err
    assert code == 0 and "config unreadable" in err and _lines(err) == 1


def test_a_command_that_never_reads_the_config_writes_nothing(tmp_path, monkeypatch, capsys):
    _no_sink_env(tmp_path, monkeypatch, OLD)
    run("install", "claude-code", "--home", str(tmp_path))
    assert "deprecated" not in capsys.readouterr().err


def test_alr_hook_never_writes_it(tmp_path, monkeypatch, capsys):
    from alr_emit import kit

    _no_sink_env(tmp_path, monkeypatch, OLD)
    loaded = []

    def target(argv):
        loaded.append(cf.load_config(str(tmp_path)).profile_alias)
        return 0

    monkeypatch.setitem(kit.HOOK_TARGETS, "claude-code", target)
    code, _ = run("hook", "claude-code")
    assert code == 0 and loaded == [OLD]
    assert "deprecated" not in capsys.readouterr().err


def test_the_line_is_never_written_from_per_command_code(tmp_path, monkeypatch, capsys):
    _no_sink_env(tmp_path, monkeypatch, OLD)
    assert cli._required_tags() == []
    assert cli.resolve_sink_path() == paths.default_records_path()
    assert "deprecated" not in capsys.readouterr().err
