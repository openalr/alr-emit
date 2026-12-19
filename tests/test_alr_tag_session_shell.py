"""``alr tag --session <id> --from-now <tag>... [-<tag>...]``: a live session's tags from a shell.

The shell changes a running session's tags in force from its NEXT turn, with nobody at the
harness: the same checks ``/alr-tag`` makes (one validator), the session found in the
harness's own session state, the write path of ``--move --from-now`` (the record file's lock,
then the session's), one session event with ``cause`` ``shell``, ``--by`` and ``--reason``,
and ``/alr-tag undo`` reverts it. ``alr tag --session <id> <tag>`` without ``--from-now`` is
the record form and stays exactly as it was: it retags past records and never touches the
session layer. Claude Code, Hermes and Grok Build sessions, each attached through its own
entry point; every home is a tmp_path one.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import threading
from pathlib import Path

import pytest
import syslog_support

from alr_emit import commands, taghook
from alr_emit.adapters import hermes
from alr_emit.record import build_record
from alr_emit.session import SessionStore
from alr_emit.sink import JsonlSink
from alr_emit.validate import validate_session_event
from alr_emit.viewer import cli
from alr_emit.viewer.corpus import load

ROOT = Path(__file__).resolve().parents[1]
CLAUDE_SID = "5e551011-0000-4000-8000-00000000d0e1"
GROK_SID = "01a13f74-0000-7000-8000-00000000d0e2"
HERMES_SID = "hermes-shell-1"
SIDS = {taghook.CLAUDE_HARNESS: CLAUDE_SID, taghook.GROK_HARNESS: GROK_SID,
        hermes.HARNESS: HERMES_SID}
HARNESSES = sorted(SIDS)


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    values = {"HOME": str(home), "XDG_STATE_HOME": str(tmp_path / "state"),
              "XDG_CONFIG_HOME": str(tmp_path / "config"),
              "ALR_EMIT_HOME": str(tmp_path / "emit"),
              "ALR_EMIT_SINK": str(tmp_path / "records.jsonl")}
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("ALR_TAGGER", "tester")
    monkeypatch.chdir(home)
    return values


def _sink(env) -> Path:
    return Path(env["ALR_EMIT_SINK"])


def _ctx(env, harness: str) -> commands.Context:
    return commands.Context(harness=harness, session_id=SIDS[harness], cwd=env["HOME"])


def _in_session(env, harness: str, command: str) -> str:
    """``command`` typed in the harness, through that harness's own entry point."""
    sid = SIDS[harness]
    if harness == taghook.CLAUDE_HARNESS:
        out = taghook.claude_response({"hook_event_name": "UserPromptSubmit", "session_id": sid,
                                       "cwd": env["HOME"], "transcript_path": "x",
                                       "prompt": command})
        return json.loads(out)["reason"]
    if harness == taghook.GROK_HARNESS:
        out = taghook.grok_response({"hook_event_name": "UserPromptSubmit", "sessionId": sid,
                                     "cwd": env["HOME"], "prompt": command, "promptId": "p-1"})
        return json.loads(out)["reason"]
    obs = hermes.AlrEmitObserver(agent_id="test-agent", record_sink=JsonlSink(_sink(env)))
    name, rest = command.lstrip("/").split(" ", 1)
    return obs.run_command(name, rest, session_id=sid)


def _attach(env, harness: str) -> commands.Context:
    """A live session with ``team:web`` in force and NO record written yet."""
    assert "refused" not in _in_session(env, harness, "/alr-tag add team:web")
    assert not _sink(env).exists()
    return _ctx(env, harness)


def _alr(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    return cli.main(list(argv), out), out.getvalue()


def _shell(harness: str, *tags: str, reason: str | None = "sprint moved",
           by: str | None = "ops") -> tuple[int, str]:
    argv = ["tag", "--session", SIDS[harness], "--from-now", *tags]
    if reason is not None:
        argv += ["--reason", reason]
    if by is not None:
        argv += ["--by", by]
    return _alr(*argv)


def _events(ctx: commands.Context) -> list[dict]:
    return ctx.store().changes()


def _in_force(ctx: commands.Context) -> list[str]:
    return commands._open(ctx).tags()


def _state_bytes(env) -> dict[Path, bytes]:
    return {p: p.read_bytes() for p in sorted(Path(env["XDG_STATE_HOME"]).rglob("*"))
            if p.is_file() and not p.name.endswith(".lock")}


def _turn(sid: str, n: int, harness: str, tags: list[str]) -> dict:
    record = build_record(request_id=f"{sid}:t{n:04d}", agent_id="agent", outcome="ok",
                          finished_at=f"2026-11-06T10:00:{n:02d}Z", cost_usd=0.01 * n,
                          pricing_source="harness_reported", harness=harness, session_id=sid,
                          turn_index=n, tags=list(tags))
    return commands.stamp_eager(record, n)


def _past_records(env, harness: str, n: int = 3) -> Path:
    write = JsonlSink(_sink(env))
    for i in range(1, n + 1):
        write(_turn(SIDS[harness], i, harness, ["team:web"]))
    return _sink(env)


# ------------------------------------------------- 1. validation: /alr-tag's, one copy

@pytest.mark.parametrize("harness", HARNESSES)
def test_the_tags_change_from_the_next_turn_for_each_harness(env, harness, capsys):
    ctx = _attach(env, harness)
    code, out = _shell(harness, "sprint-9", "-team:web", "project:P-1")
    assert code == 0, capsys.readouterr().err
    assert f"{harness} session {SIDS[harness]}: team:web" in out and "(from turn" in out
    assert sorted(_in_force(ctx)) == ["project:P-1", "sprint-9"]


@pytest.mark.parametrize("harness", HARNESSES)
def test_a_reserved_key_holds_one_value_as_alr_tag_add_leaves_it(env, harness, capsys):
    ctx = _attach(env, harness)
    assert _shell(harness, "project:A", "project:B")[0] == 0, capsys.readouterr().err
    assert [t for t in _in_force(ctx) if t.startswith("project:")] == ["project:B"]
    # The same words typed in the harness leave the same tags.
    twin = commands.Context(harness=harness, session_id="twin-1", cwd=env["HOME"])
    commands.run("/alr-tag add team:web", twin)
    commands.run("/alr-tag add project:A project:B", twin)
    assert sorted(_in_force(twin)) == sorted(_in_force(ctx))


@pytest.mark.parametrize("bad, code", [
    ("effort:bogus", "invalid_effort"),
    ("effort:overhead", "invalid_effort"),
    ("task_class:review", "task_class_is_a_field"),
    ("a$b", "invalid_tag"),
])
@pytest.mark.parametrize("harness", HARNESSES)
def test_a_tag_alr_tag_refuses_is_refused_and_nothing_is_written(env, harness, bad, code, capsys):
    ctx = _attach(env, harness)
    held = _state_bytes(env)
    assert _shell(harness, "sprint-9", bad)[0] == 1
    err = capsys.readouterr().err
    assert f"alr: {code}: " in err and err.rstrip().endswith("nothing was written")
    assert "Traceback" not in err
    assert _state_bytes(env) == held and not _sink(env).exists()
    # /alr-tag refuses the same tag with the same code.
    assert commands.run(f"/alr-tag add {bad}", ctx).refused == code


def _refuse_config(env, extra: str = "") -> None:
    path = Path(env["XDG_CONFIG_HOME"]) / "openalr"
    path.mkdir(parents=True, exist_ok=True)
    (path / "config.toml").write_text(f'tag_checks = "refuse"\nclients = ["acme"]\n{extra}',
                                      encoding="utf-8")


@pytest.mark.parametrize("harness", HARNESSES)
def test_tag_checks_refuse_an_unlisted_value_and_warn_otherwise(env, harness, capsys):
    ctx = _attach(env, harness)
    _refuse_config(env)
    held = _state_bytes(env)
    assert _shell(harness, "client:bogus")[0] == 1
    err = capsys.readouterr().err
    assert "client_unlisted: the client: value is on neither" in err
    assert "nothing was written" in err and _state_bytes(env) == held
    assert _shell(harness, "client:acme")[0] == 0
    (Path(env["XDG_CONFIG_HOME"]) / "openalr" / "config.toml").write_text(
        'tag_checks = "warn"\nclients = ["acme"]\n', encoding="utf-8")
    code, out = _shell(harness, "client:other")
    assert code == 0 and "(warning: the client: value is on neither" in out
    assert "client:other" in _in_force(ctx)


def test_the_shell_runs_the_one_validator_alr_tag_runs(env, monkeypatch, capsys):
    ctx = _attach(env, taghook.CLAUDE_HARNESS)
    seen = []
    real_layer, real_checks = commands.mixed_layer, commands._reserved_value_checks

    def layer(*a, **k):
        seen.append("mixed_layer")
        return real_layer(*a, **k)

    def checks(*a, **k):
        seen.append("value_checks")
        return real_checks(*a, **k)

    monkeypatch.setattr(commands, "mixed_layer", layer)
    monkeypatch.setattr(commands, "_reserved_value_checks", checks)
    assert _shell(taghook.CLAUDE_HARNESS, "sprint-9")[0] == 0, capsys.readouterr().err
    assert seen == ["mixed_layer", "value_checks"]
    seen.clear()
    commands.run("/alr-tag sprint-10 -sprint-9", ctx)     # the bare in-harness form
    assert seen == ["mixed_layer", "value_checks"]


# -------------------------------------- 2. resolution: from the session state, by harness

@pytest.mark.parametrize("harness", HARNESSES)
def test_a_session_with_no_record_yet_is_found_in_its_state(env, harness, capsys):
    ctx = _attach(env, harness)
    assert commands.session_harnesses(SIDS[harness]) == [harness]
    assert _shell(harness, "sprint-9")[0] == 0, capsys.readouterr().err
    assert _events(ctx)[-1]["harness"] == harness


def test_an_unknown_session_exits_non_zero_naming_it(env, capsys):
    _attach(env, taghook.CLAUDE_HARNESS)
    code, out = _alr("tag", "--session", "no-such-session", "--from-now", "sprint-9",
                     "--reason", "r")
    err = capsys.readouterr().err
    assert code == 1 and out == ""
    assert "unknown_session: no session no-such-session in this machine's session state" in err
    assert "Traceback" not in err


def test_no_session_store_at_all_is_an_unknown_session(env, capsys):
    assert _alr("tag", "--session", CLAUDE_SID, "--from-now", "a", "--reason", "r")[0] == 1
    assert "unknown_session" in capsys.readouterr().err


def test_a_session_id_two_harnesses_hold_is_ambiguous_naming_both(env, capsys):
    for harness in (taghook.CLAUDE_HARNESS, hermes.HARNESS):
        commands.run("/alr-tag add team:web",
                     commands.Context(harness=harness, session_id="shared-1", cwd=env["HOME"]))
    held = _state_bytes(env)
    code, _out = _alr("tag", "--session", "shared-1", "--from-now", "a", "--reason", "r")
    err = capsys.readouterr().err
    assert code == 1
    assert "ambiguous_session: session shared-1 is a session of claude-code, hermes" in err
    assert _state_bytes(env) == held


@pytest.mark.parametrize(("sid", "why"), [
    ("../x", "it holds a path separator or '..'"),
    ("a/b", "it holds a path separator or '..'"),
    ("a\\b", "it holds a path separator or '..'"),
    ("..", "it holds a path separator or '..'"),
    ("", "it is empty"),
    (" ", "it holds whitespace"),
    ("a b", "it holds whitespace"),
    ("a\x1bb", "it holds a control character"),
    ("a\nb", "it holds a control character"),
    ("a" * 129, "it is longer than 128 characters"),
    ("CON", "it is a reserved device name, such as CON or NUL"),
    ("nul.txt", "it is a reserved device name, such as CON or NUL"),
    ("a@b", "it holds a character other than letters, digits, '.', '_' and '-'"),
    ("a.", "it ends in a dot"),
])
def test_a_session_id_that_names_no_session_is_refused_naming_why(env, sid, why, capsys):
    with pytest.raises(commands.MoveRefused) as caught:
        commands.session_harnesses(sid)
    assert (caught.value.code, caught.value.detail) == (
        "unsafe_session", f"the session id cannot name a session ({why})")
    code, out = _alr("tag", "--session", sid, "--from-now", "a", "--reason", "r")
    err = capsys.readouterr().err
    assert code == 1 and out == "" and "Traceback" not in err
    assert (f"unsafe_session: the session id cannot name a session ({why}); nothing was "
            "written") in err
    assert "\x1b" not in err


def _case_folded(path) -> Path | None:
    """``path`` as a case-insensitive file system finds it: a part that is not there is
    matched against its directory's names by case. Built on ``os`` only, never on the
    ``Path`` methods it stands in for."""
    parts = Path(path).parts
    found = Path(parts[0])
    for part in parts[1:]:
        if os.path.lexists(found / part):
            found = found / part
            continue
        try:
            names = os.listdir(found)
        except OSError:
            return None
        same = [n for n in names if n.casefold() == part.casefold()]
        if not same:
            return None
        found = found / same[0]
    return found


@pytest.fixture
def case_insensitive(monkeypatch):
    """Path lookups behave as on a case-insensitive file system (the macOS and Windows
    defaults); a directory listing still gives each name as it was created."""
    def lookup(test):
        def patched(self, *_args, **_kwargs):
            folded = _case_folded(self)
            return folded is not None and test(folded)
        return patched

    monkeypatch.setattr(Path, "exists", lookup(os.path.exists))
    monkeypatch.setattr(Path, "is_file", lookup(os.path.isfile))
    monkeypatch.setattr(Path, "is_dir", lookup(os.path.isdir))


def test_a_session_id_resolves_by_its_exact_name(env, capsys):
    ctx = _attach(env, taghook.CLAUDE_HARNESS)
    assert commands.session_harnesses(CLAUDE_SID) == [taghook.CLAUDE_HARNESS]
    assert commands.session_harnesses(CLAUDE_SID.upper()) == []
    assert _shell(taghook.CLAUDE_HARNESS, "sprint-9")[0] == 0, capsys.readouterr().err
    assert _events(ctx)[-1]["session_id"] == CLAUDE_SID


def test_an_id_in_another_case_is_an_unknown_session_on_a_case_insensitive_system(
        env, case_insensitive, capsys):
    _attach(env, taghook.CLAUDE_HARNESS)
    typed = CLAUDE_SID.upper()
    from alr_emit.paths import state_root

    state = state_root(env) / "sessions" / taghook.CLAUDE_HARNESS / typed / "state.json"
    assert state.is_file()          # the file system finds the session under the typed case
    held = _state_bytes(env)
    assert commands.session_harnesses(typed) == []
    assert commands.session_harnesses(CLAUDE_SID) == [taghook.CLAUDE_HARNESS]
    code, out = _alr("tag", "--session", typed, "--from-now", "sprint-9", "--reason", "r")
    err = capsys.readouterr().err
    assert code == 1 and out == ""
    assert f"unknown_session: no session {typed} in this machine's session state" in err
    assert "Traceback" not in err
    assert _state_bytes(env) == held


# ----------------------------------------------- 3. write path: locks, next turn, no past

@pytest.mark.parametrize("harness", HARNESSES)
def test_no_past_record_is_written_and_the_next_turn_carries_the_change(env, harness, capsys):
    ctx = _attach(env, harness)
    sink = _past_records(env, harness)
    before = sink.read_bytes()
    turn = commands.turn_start(ctx)
    assert "sprint-9" not in turn["tags"]
    assert _shell(harness, "sprint-9")[0] == 0, capsys.readouterr().err
    assert sink.read_bytes() == before                     # nothing on a past record
    event = _events(ctx)[-1]
    assert event["effective_from_turn"] == turn["n"] + 1
    nxt = commands.turn_start(ctx)
    assert nxt["n"] == turn["n"] + 1 and "sprint-9" in nxt["tags"]
    assert "sprint-9" in commands.turn_tags(ctx, nxt["n"])[0]
    assert "sprint-9" not in commands.turn_tags(ctx, turn["n"])[0]


def test_the_record_file_lock_is_taken_before_the_session_lock(env, monkeypatch, capsys):
    _attach(env, taghook.CLAUDE_HARNESS)
    _past_records(env, taghook.CLAUDE_HARNESS)
    order = []
    real_sink, real_store = JsonlSink.locked, SessionStore.locked

    @contextlib.contextmanager
    def sink_locked(self, timeout=None):
        order.append("record file")
        with real_sink(self, timeout):
            yield

    @contextlib.contextmanager
    def store_locked(self):
        order.append("session")
        with real_store(self):
            yield

    monkeypatch.setattr(JsonlSink, "locked", sink_locked)
    monkeypatch.setattr(SessionStore, "locked", store_locked)
    assert _shell(taghook.CLAUDE_HARNESS, "sprint-9")[0] == 0, capsys.readouterr().err
    assert order == ["record file", "session"]


def test_no_record_file_yet_makes_no_lock_file(env, capsys):
    _attach(env, taghook.CLAUDE_HARNESS)
    assert _shell(taghook.CLAUDE_HARNESS, "sprint-9")[0] == 0, capsys.readouterr().err
    assert not _sink(env).exists()
    assert not list(_sink(env).parent.glob("records.jsonl*"))


# ---------------------------------------------- 4. and 8. cause, --by and --reason recorded

@pytest.mark.parametrize("harness", HARNESSES)
def test_the_event_records_cause_shell_the_tagger_and_the_reason(env, harness, capsys):
    ctx = _attach(env, harness)
    in_harness = _events(ctx)[-1]
    assert in_harness["cause"] == "command"
    assert _shell(harness, "sprint-9", "-team:web", reason="moved to sprint 9",
                  by="night-ops")[0] == 0, capsys.readouterr().err
    event = _events(ctx)[-1]
    assert event["cause"] == "shell" and event["cause"] != in_harness["cause"]
    assert event["changed_by"] == "night-ops"
    assert event["reason"] == "moved to sprint 9"
    assert event["x_command"] == "sprint-9 -team:web"
    assert event["from"]["tags"] == ["team:web"] and event["to"]["tags"] == ["sprint-9"]


def test_by_defaults_as_every_alr_tag_resolves_it(env, capsys):
    ctx = _attach(env, taghook.CLAUDE_HARNESS)
    assert _shell(taghook.CLAUDE_HARNESS, "sprint-9", by=None)[0] == 0, capsys.readouterr().err
    assert _events(ctx)[-1]["changed_by"] == "tester"          # $ALR_TAGGER


@pytest.mark.parametrize("reason", [None, "", "   "])
def test_a_missing_reason_is_refused_as_the_move_refuses_it(env, reason, capsys):
    _attach(env, taghook.CLAUDE_HARNESS)
    held = _state_bytes(env)
    assert _shell(taghook.CLAUDE_HARNESS, "sprint-9", reason=reason)[0] == 1
    err = capsys.readouterr().err
    assert err == "alr: --from-now needs --reason TEXT (why the tags change); nothing was written\n"
    assert _state_bytes(env) == held
    # the record form's refusal has the same shape
    assert _alr("tag", CLAUDE_SID, "--session", "--move", "a", "b")[0] == 1
    assert capsys.readouterr().err == ("alr: --move needs --reason TEXT (why the tag moves); "
                                       "nothing was written\n")


def test_no_tagger_at_all_is_refused_never_a_traceback(env, monkeypatch, capsys):
    _attach(env, taghook.CLAUDE_HARNESS)
    monkeypatch.delenv("ALR_TAGGER")

    def no_user():
        raise OSError("no user database")

    monkeypatch.setattr(cli.getpass, "getuser", no_user)
    held = _state_bytes(env)
    assert _shell(taghook.CLAUDE_HARNESS, "sprint-9", by=None)[0] == 1
    assert capsys.readouterr().err == ("alr: --from-now needs --by NAME (who changes the tags; "
                                       "or set $ALR_TAGGER); nothing was written\n")
    assert _state_bytes(env) == held


def test_no_tags_and_options_of_the_record_form_are_refused(env, capsys):
    _attach(env, taghook.CLAUDE_HARNESS)
    held = _state_bytes(env)
    assert _shell(taghook.CLAUDE_HARNESS)[0] == 1
    assert "--from-now needs the tags to change" in capsys.readouterr().err
    assert _shell(taghook.CLAUDE_HARNESS, "a", "--remove")[0] == 1
    assert "give no --remove" in capsys.readouterr().err
    assert _shell(taghook.CLAUDE_HARNESS, "a", "--turns", "1")[0] == 1
    assert "give no --turns" in capsys.readouterr().err
    assert _shell(taghook.CLAUDE_HARNESS, "a", "--reasn", "x")[0] == 1
    assert "unknown option '--reasn'" in capsys.readouterr().err
    assert _state_bytes(env) == held


# ------------------------------------------------------- 5. /alr-tag undo reverts it

@pytest.mark.parametrize("harness", HARNESSES)
def test_alr_tag_undo_reverts_a_shell_change(env, harness, capsys):
    ctx = _attach(env, harness)
    assert _shell(harness, "sprint-9", "-team:web")[0] == 0, capsys.readouterr().err
    shell_seq = _events(ctx)[-1]["seq"]
    reply = _in_session(env, harness, "/alr-tag undo")
    assert "undo" in reply and "refused" not in reply
    assert _in_force(ctx) == ["team:web"]
    undo = _events(ctx)[-1]
    assert undo[commands.UNDOES_FIELD] == shell_seq and undo["cause"] == "command"


# --------------------------------------------- 6. the race: the session lock decides

def _race(env, monkeypatch, harness: str, first: str) -> tuple[dict, dict]:
    """A turn start and the shell change at the same moment, driven by the session lock:
    ``first`` takes it and holds it until the other is waiting on it; no sleep."""
    ctx = _attach(env, harness)
    _past_records(env, harness)
    holding, waiting = threading.Event(), threading.Event()
    real_open, real_locked = commands._open, SessionStore.locked

    def gated_open(c):
        live = real_open(c)
        if threading.current_thread().name == first:
            holding.set()
            assert waiting.wait(30), "the other side never reached the session lock"
        return live

    @contextlib.contextmanager
    def watched(self):
        if threading.current_thread().name not in (first, "MainThread"):
            waiting.set()
        with real_locked(self):
            yield

    monkeypatch.setattr(commands, "_open", gated_open)
    monkeypatch.setattr(SessionStore, "locked", watched)
    done: dict[str, object] = {}

    def turn():
        done["turn"] = commands.turn_start(_ctx(env, harness))

    def shell():
        done["shell"] = _shell(harness, "sprint-9")

    threads = {"turn": threading.Thread(target=turn, name="turn"),
               "shell": threading.Thread(target=shell, name="shell")}
    threads[first].start()
    assert holding.wait(30)
    second = next(n for n in threads if n != first)
    threads[second].start()
    for t in threads.values():
        t.join(60)
        assert not t.is_alive()
    monkeypatch.setattr(commands, "_open", real_open)
    monkeypatch.setattr(SessionStore, "locked", real_locked)
    assert done["shell"][0] == 0
    return done["turn"], _events(ctx)[-1]


@pytest.mark.parametrize("harness", HARNESSES)
def test_the_race_shell_first_the_starting_turn_carries_the_change(env, monkeypatch, harness):
    turn, event = _race(env, monkeypatch, harness, first="shell")
    assert event["effective_from_turn"] == turn["n"]
    assert "sprint-9" in turn["tags"]


@pytest.mark.parametrize("harness", HARNESSES)
def test_the_race_turn_first_the_change_starts_at_the_turn_after(env, monkeypatch, harness):
    turn, event = _race(env, monkeypatch, harness, first="turn")
    assert event["effective_from_turn"] == turn["n"] + 1
    assert "sprint-9" not in turn["tags"]
    nxt = commands.turn_start(_ctx(env, harness))
    assert nxt["n"] == turn["n"] + 1 and "sprint-9" in nxt["tags"]


# ------------------------------- 7. the record form is unchanged; the two never mix

def test_the_record_form_writes_the_same_lines_and_says_the_same_words(env, capsys):
    ctx = _attach(env, taghook.CLAUDE_HARNESS)
    sink = _past_records(env, taghook.CLAUDE_HARNESS)
    held = _state_bytes(env)
    code, out = _alr("tag", "--session", CLAUDE_SID, "sprint-3", "--by", "me", "--reason", "why")
    assert code == 0, capsys.readouterr().err
    assert out == (f"tagged sprint-3 on 3 requests: {CLAUDE_SID}:t0001, {CLAUDE_SID}:t0002, "
                   f"{CLAUDE_SID}:t0003\n")
    lines = [d for d in (json.loads(x) for x in sink.read_text(encoding="utf-8").splitlines())
             if d["alr_schema"] == "alr-tag/0.1"]
    assert [(d["request_id"], d["tag"], d["action"], d["tagged_by"], d["reason"])
            for d in lines] == [(f"{CLAUDE_SID}:t{n:04d}", "sprint-3", "add", "me", "why")
                                for n in (1, 2, 3)]
    assert _state_bytes(env) == held                     # never the session layer
    assert "sprint-3" not in _in_force(ctx)
    # the id after the flag, as the production form types it, is the same command
    assert _alr("tag", CLAUDE_SID, "--session", "sprint-4", "--by", "me")[0] == 0
    assert _state_bytes(env) == held


def test_from_now_never_writes_a_past_record(env, capsys):
    _attach(env, taghook.CLAUDE_HARNESS)
    sink = _past_records(env, taghook.CLAUDE_HARNESS)
    before = sink.read_bytes()
    assert _shell(taghook.CLAUDE_HARNESS, "sprint-3")[0] == 0, capsys.readouterr().err
    assert sink.read_bytes() == before


def test_from_now_without_session_is_still_refused(env, capsys):
    _past_records(env, taghook.CLAUDE_HARNESS)
    assert _alr("tag", CLAUDE_SID, "task:b", "--from-now")[0] == 1
    assert "--from-now goes with --move" in capsys.readouterr().err


@pytest.mark.parametrize("argv, tags", [
    (["--from-now", "a", "-b", "c"], ["a", "-b", "c"]),
    (["--from-now", "-b", "a"], ["-b", "a"]),
    (["--from-now", "a", "--by", "me", "-b", "--reason=r", "c"], ["a", "-b", "c"]),
    (["--from-now", "--", "-b", "a"], ["-b", "a"]),
    (["--from-now", "--", "-hotfix", "a"], ["-hotfix", "a"]),
])
def test_the_tags_keep_the_order_typed(env, monkeypatch, argv, tags):
    seen = {}

    def fake(args, out):
        seen["tags"], seen["request"] = args.live_tags, args.request
        return 0

    monkeypatch.setattr(cli, "_cmd_live_session", fake)
    assert cli.main(["tag", "--session", "S-1", "--reason", "r", *argv], io.StringIO()) == 0
    assert seen == {"tags": tags, "request": "S-1"}


def test_a_removal_then_an_add_of_one_tag_applies_in_that_order(env, capsys):
    ctx = _attach(env, taghook.CLAUDE_HARNESS)
    assert _shell(taghook.CLAUDE_HARNESS, "sprint-9", "-sprint-9")[0] == 0
    assert "sprint-9" not in _in_force(ctx)
    assert _shell(taghook.CLAUDE_HARNESS, "-sprint-9", "sprint-9")[0] == 0
    assert "sprint-9" in _in_force(ctx)


# ------------------------------------- 9. cause=shell validates and every reader takes it

def _flushed(env) -> tuple[commands.Context, Path]:
    ctx = _attach(env, taghook.CLAUDE_HARNESS)
    sink = _past_records(env, taghook.CLAUDE_HARNESS)
    assert _shell(taghook.CLAUDE_HARNESS, "sprint-9")[0] == 0
    assert commands.flush(ctx, JsonlSink(sink)) == 2
    shell = [d for d in (json.loads(x) for x in sink.read_text(encoding="utf-8").splitlines())
             if d.get("cause") == "shell"]
    assert len(shell) == 1
    return ctx, sink


def test_a_shell_event_validates(env):
    ctx, _sink_path = _flushed(env)
    for event in _events(ctx):
        assert validate_session_event(event) == (True, "")


def test_the_schema_takes_any_cause_so_shell_needs_no_schema_change():
    """The shipped schema is the spec's, pinned byte for byte: its ``cause`` is any non-empty
    text, producer-extensible, with no list of values to add ``shell`` to."""
    schema = json.loads((ROOT / "spec" / "schema" / "alr-session-0.1.schema.json")
                        .read_text(encoding="utf-8"))
    cause = schema["properties"]["cause"]
    assert cause["type"] == "string" and cause["minLength"] == 1
    assert "enum" not in cause and "const" not in cause and "pattern" not in cause
    assert "producer-extensible" in cause["description"]
    assert commands.SHELL_CAUSE == "shell"


def test_the_spec_validator_accepts_the_shell_event(env):
    import importlib.util
    import sys

    tools = ROOT / "tests" / "fixtures" / "openalr_tools"
    spec = importlib.util.spec_from_file_location("openalr_validate_shell", tools / "validate.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    _ctx_, sink = _flushed(env)
    out = io.StringIO()
    lines = sink.read_text(encoding="utf-8").splitlines()
    _valid, invalid = module.validate_stream(lines, module.load_validators(ROOT / "spec" / "schema"),
                                             filename="records.jsonl", out=out)
    assert invalid == 0, out.getvalue()


@pytest.mark.parametrize("argv", [
    ["summary"], ["turns", CLAUDE_SID], ["check"], ["tail", "-n", "50"],
    ["syslog", "send", "--to", f"tcp://{syslog_support.LOOPBACK}:1", "--dry-run"],
])
def test_every_reader_reads_a_file_holding_a_shell_event(env, argv, capsys):
    _ctx_, sink = _flushed(env)
    capsys.readouterr()
    code, out = _alr(*argv, str(sink))
    err = capsys.readouterr().err
    assert code == 0, err
    assert "Traceback" not in err and "invalid alr-session" not in out + err


def test_the_viewer_corpus_counts_the_shell_event_and_finds_no_problem(env):
    _ctx_, sink = _flushed(env)
    corpus = load([sink])
    assert corpus.problems == []
    assert dict(corpus.other) == {"alr-session/0.1": 2}     # the in-harness add, the shell's


def test_the_dashboard_and_the_plan_reader_take_the_file(env, tmp_path, capsys):
    _ctx_, sink = _flushed(env)
    code, _out = _alr("dashboard", "--out", str(tmp_path / "site"), str(sink))
    assert code == 0, capsys.readouterr().err
    from alr_emit.viewer.plan_cli import read_plan_documents

    assert read_plan_documents([sink], refuse_unreadable=True) is not None


# ------------------------------------------------------------- help and documents

def test_alr_tag_help_names_the_live_session_form(capsys):
    with pytest.raises(SystemExit):
        cli.main(["tag", "-h"], io.StringIO())
    text = " ".join(capsys.readouterr().out.split())
    assert "change a live session's tags in force from its next turn" in text
    assert "cause shell; /alr-tag undo reverts it" in text


def test_the_generated_reference_page_names_the_live_session_form():
    import importlib.util
    import sys

    spec = importlib.util.spec_from_file_location("gen_docs_reference_shell",
                                                  ROOT / "tools" / "gen_docs_reference.py")
    gen = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = gen
    spec.loader.exec_module(gen)
    page = " ".join(gen.cli_page().split())
    assert "with --session and --from-now, change a live session's tags from its next turn" in page
    assert "With --session and no --move: change a live session's tags in force" in page


def test_the_readme_and_manual_document_the_form_and_the_race():
    readme = " ".join((ROOT / "README.md").read_text(encoding="utf-8").split())
    manual = " ".join((ROOT / "MANUAL.md").read_text(encoding="utf-8").split())
    form = "alr tag --session <session_id> --from-now"
    assert form in readme and form in manual
    assert "a turn that starts at the same moment" in readme
    assert "cause `shell`" in manual
