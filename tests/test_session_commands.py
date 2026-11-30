"""The three session commands, the record, the journal, profiles, migration."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from alr_emit import commands as cmd
from alr_emit import config as cf
from alr_emit.about import banner
from alr_emit import tags as rc01a

S = "5e551011-0000-4000-8000-0000000000b1"
E89 = "effort:ACME-26-C-1202"
P8 = "phase:ACME-26-C-1202:T8"
P8B = "phase:ACME-26-C-1202:T8b"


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


@pytest.fixture
def ctx(env, tmp_path):
    return cmd.Context(harness="grok-cli", session_id=S, env=env, cwd=str(tmp_path),
                       who="tester")


@pytest.fixture
def managed(env, tmp_path):
    user_config(env, 'profile = "managed"\ntransmit = true\ndestination = "example.usage"\n')
    return cmd.Context(harness="claude-code", session_id=S, env=env, cwd=str(tmp_path))


def store(ctx):
    return ctx.store()


# ------------------------------------------------------------ recognition

@pytest.mark.parametrize("prompt,expected", [
    ("/alr-tag", ("alr-tag", "")),
    ("/alr-tag add a", ("alr-tag", "add a")),
    ("  /alr-ctl stop lunch break", ("alr-ctl", "stop lunch break")),
    ("/alr-turns 3", ("alr-turns", "3")),
    ("alr-tag: add a", ("alr-tag", "add a")),
    ("alr-turns: 2", ("alr-turns", "2")),
    ("alr-turns 2", ("alr-turns", "2")),  # Grok delivered the bare word
    ("alr-ctl", ("alr-ctl", "")),
])
def test_recognize(prompt, expected):
    assert cmd.recognize(prompt) == expected


@pytest.mark.parametrize("prompt", [
    "please /alr-tag x", "/alr-tag x\nmore", "/alr-tagx", "/alr-turnsx 2",
    "alr-tagx a", "/ALR-TAG a", "", None, "\n/alr-tag a",
])
def test_not_a_command(prompt):
    assert cmd.recognize(prompt) is None


def test_ordinary_prompt_passes_through(ctx):
    assert cmd.run("fix the bug", ctx) is None


# ------------------------------------------------------------ /alr-tag

def test_add_emits_one_record_with_exact_shape(ctx):
    r = cmd.run(f"/alr-tag add {P8}", ctx)
    assert r.changed and len(r.records) == 1
    rec = r.records[0]
    assert list(rec) == ["alr_schema", "session_id", "agent_id", "harness", "seq", "prev_seq",
                         "effective_from_turn", "from", "to", "cause", "changed_by",
                         "changed_at", "reason", "x_command"]
    assert rec["alr_schema"] == "alr-session/0.1"
    assert rec["session_id"] == S and rec["harness"] == "grok-cli"
    assert rec["changed_by"] == "tester"
    assert rec["changed_at"].endswith("Z")
    assert (rec["seq"], rec["prev_seq"], rec["effective_from_turn"]) == (1, None, 1)
    assert rec["from"] == {"tags": [], "task_class": "interactive", "emitting": True}
    assert rec["to"] == {"tags": [P8], "task_class": "interactive", "emitting": True}
    assert (rec["cause"], rec["x_command"], rec["reason"]) == ("command", f"add {P8}", None)
    assert store(ctx).changes() == [rec]
    assert r.text.startswith(f"alr tags: (none) {chr(0x2192)} ")
    assert r.text.endswith("(from turn 1)")


def test_effective_from_turn_is_current_plus_one_and_seq_chains(ctx):
    cmd.run(f"/alr-tag add {E89}", ctx)
    for n in (1, 2, 3):
        cmd.turn_start(ctx, n)
    r = cmd.run(f"/alr-tag add {P8}", ctx)
    rec = r.records[0]
    assert (rec["seq"], rec["prev_seq"], rec["effective_from_turn"]) == (2, 1, 4)
    r = cmd.run(f"/alr-tag add {P8B}", ctx)
    assert r.text == f"alr tags: {E89} {P8} {chr(0x2192)} {E89} {P8} {P8B} (from turn 4)"
    assert (r.records[0]["seq"], r.records[0]["prev_seq"]) == (3, 2)


def test_no_change_emits_nothing_and_resend_is_safe(ctx):
    first = cmd.run("/alr-tag add review", ctx)
    again = cmd.run("/alr-tag add review", ctx)
    assert len(first.records) == 1
    assert again.records == [] and not again.changed
    assert again.text.startswith("alr tags: unchanged")
    assert len(store(ctx).changes()) == 1
    # rm of an absent tag, clear of an empty layer: nothing either
    cmd.run("/alr-tag rm review", ctx)
    assert cmd.run("/alr-tag rm review", ctx).records == []
    assert cmd.run("/alr-tag clear", ctx).records == []
    assert len(store(ctx).changes()) == 2


def test_list_is_read_only(ctx):
    before = store(ctx).state_path.exists()
    r = cmd.run("/alr-tag list", ctx)
    assert r.records == [] and r.text == "alr tags: (none)"
    assert store(ctx).state_path.exists() == before


def test_list_shows_session_and_lower_layers(ctx, env):
    user_config(env, 'default_tags = ["team:alpha"]\n')
    cmd.run(f"/alr-tag add {E89} review", ctx)
    r = cmd.run("/alr-tag list", ctx)
    assert r.text == f"alr tags (from turn 1): {E89} review   [config: team:alpha]"


def test_set_rm_clear(ctx, env):
    user_config(env, 'default_tags = ["team:alpha"]\n')
    cmd.run("/alr-tag add a b", ctx)
    r = cmd.run("/alr-tag set c", ctx)
    assert sorted(r.records[0]["to"]["tags"]) == ["c", "team:alpha"]
    r = cmd.run("/alr-tag rm team:", ctx)
    assert r.records[0]["to"]["tags"] == ["c"]
    assert json.loads(store(ctx).state_path.read_text())["tombstones"] == ["team:alpha"]
    r = cmd.run("/alr-tag clear", ctx)
    assert r.records[0]["to"]["tags"] == ["team:alpha"]


def test_refusals_change_nothing(ctx):
    cmd.run(f"/alr-tag add {E89}", ctx)
    r = cmd.run("/alr-tag add effort:overhead:", ctx)
    assert r.refused == "invalid_effort" and r.records == []
    assert cmd.run("/alr-tag add bad/tag", ctx).refused == "invalid_tag"
    assert cmd.run("/alr-tag add task_class:batch", ctx).refused == "task_class_is_a_field"
    assert cmd.run("/alr-tag add", ctx).refused == "usage"
    assert len(store(ctx).changes()) == 1


def test_a_reserved_key_holds_one_value_in_the_session_event_and_the_turn(ctx, env):
    # SPEC 2.3: no record and no session event state carries two tags with one
    # reserved key; an add replaces the value (SPEC 3.3.1 step 4).
    from alr_emit.validate import validate_record

    user_config(env, 'default_tags = ["client:acme"]\n')
    r = cmd.run("/alr-tag add project:alpha project:beta", ctx)
    assert r.records[0]["to"]["tags"] == ["client:acme", "project:beta"]
    assert r.text == f"alr tags: client:acme {chr(0x2192)} client:acme project:beta (from turn 1)"
    r = cmd.run("/alr-tag add client:other project:alpha", ctx)
    assert r.records[0]["to"]["tags"] == ["client:other", "project:alpha"]
    assert cmd.run("/alr-tag project:gamma", ctx).records[0]["to"]["tags"] == [
        "client:other", "project:gamma"]
    r = cmd.run("/alr-tag set project:alpha project:beta", ctx)
    assert r.refused == "single_valued_conflict" and r.records == []
    tags = cmd.turn_tags(ctx, None)[0]
    assert tags == ["client:other", "project:gamma"]
    from alr_emit import build_record

    record = build_record(request_id="r", agent_id="a", outcome="ok",
                          finished_at="2026-10-23T10:20:00Z", cost_usd=None,
                          pricing_source="unknown", tags=tags)
    assert validate_record(record) == (True, "")


def test_rc01a_aliases(ctx):
    r = cmd.run("/alr-tag a b", ctx)
    assert sorted(r.records[0]["to"]["tags"]) == ["a", "b"]
    assert "deprecated" in r.text
    assert r.records[0]["x_command"] == "add a; add b"
    r = cmd.run("/alr-tag -a", ctx)
    assert r.records[0]["to"]["tags"] == ["b"]
    assert r.records[0]["x_command"] == "rm a"
    assert cmd.run("alr-tag: clear", ctx).records[0]["to"]["tags"] == []


def test_grok_current_turn_advances_effective_from(ctx):
    # Grok numbers the blocked command prompt itself (turnNumber 7).
    r = cmd.run("/alr-tag add x", ctx, current_turn=7)
    assert r.records[0]["effective_from_turn"] == 8


# ------------------------------------------------------------ managed profile

def test_managed_stop_refused_with_message(managed):
    r = cmd.run("/alr-ctl stop going to lunch", managed)
    assert r.text == (
        'alr: metering cannot be turned off under the managed profile'
    )
    assert r.records == [] and not managed.store().state_path.exists()


def test_managed_who_is_left_for_the_sink(managed):
    rec = cmd.run(f"/alr-tag add {E89}", managed).records[0]
    assert rec["changed_by"] is None


@pytest.mark.parametrize("profile", ["managed", "personal"])
def test_a_phase_tag_is_an_ordinary_tag_on_every_profile(request, profile):
    """No profile asks whether a phase is open: phase: is accepted like any other tag."""
    c = request.getfixturevalue("managed" if profile == "managed" else "ctx")
    r = cmd.run(f"/alr-tag add {P8}", c)
    assert r.changed and r.refused is None and "warning" not in r.text
    assert f"profile {profile}" in cmd.run("/alr-ctl status", c).text
    assert P8 in r.records[0]["to"]["tags"]
    assert not hasattr(c, "phase_verifier")


def test_managed_config_read_only(managed):
    r = cmd.run("/alr-ctl config task_class batch", managed)
    assert r.refused == "config_locked_managed"
    r = cmd.run("/alr-ctl config", managed)
    assert "profile = 'managed'  (user)" in r.text
    assert "destination = 'example.usage'  (user)" in r.text


def test_managed_transmit_only_from_provisioned_config(env, tmp_path):
    user_config(env, 'profile = "managed"\ntransmit = true\n')
    env = dict(env, ALR_TRANSMIT="false", ALR_DESTINATION="elsewhere")
    c = cmd.Context(harness="claude-code", session_id=S, env=env, cwd=str(tmp_path))
    r = cmd.run("/alr-ctl config", c)
    assert "transmit = True  (user)" in r.text
    assert "destination = ''  (default)" in r.text


# ------------------------------------------------------------ personal profile

def test_personal_stop_is_a_recorded_gap(ctx):
    cmd.turn_start(ctx, 1)
    r = cmd.run("/alr-ctl stop café break", ctx)
    rec = r.records[0]
    assert rec["from"]["emitting"] is True and rec["to"]["emitting"] is False
    assert rec["reason"] == "café break" and rec["x_command"] == "stop"
    assert rec["effective_from_turn"] == 2
    assert cmd.run("/alr-ctl stop", ctx).records == []  # resend: unchanged
    line = cmd.turn_start(ctx, 2)
    assert line["emitting"] is False and line["unmetered"] == "café break"
    r = cmd.run("/alr-ctl start", ctx)
    assert r.records[0]["to"]["emitting"] is True and r.records[0]["effective_from_turn"] == 3
    assert cmd.run("/alr-ctl start", ctx).records == []
    # the non-ASCII reason round-trips through the outbox and the journal on disk
    raw = store(ctx).changes_path.read_bytes().decode("utf-8")
    assert "café break" in raw
    assert store(ctx).turns()[1]["unmetered"] == "café break"


def test_status(ctx):
    cmd.turn_start(ctx, 1, native_key="p-1")
    cmd.mark_emitted(ctx, 1)
    cmd.turn_start(ctx, 2, native_key="p-2")
    r = cmd.run("/alr-ctl", ctx)
    assert r.text == (f"{banner()} · emitting · session {S} · harness grok-cli · profile personal"
                      " · last turn 1 emitted, 2 open"
                      f" · sink file {Path(ctx.env['ALR_EMIT_HOME']) / 'records.jsonl'}")
    assert r.records == []


def test_personal_config_session_override(ctx):
    r = cmd.run("/alr-ctl config task_class batch", ctx)
    rec = r.records[0]
    assert rec["cause"] == "config" and rec["x_command"] == "config task_class batch"
    assert (rec["from"]["task_class"], rec["to"]["task_class"]) == ("interactive", "batch")
    assert cmd.run("/alr-ctl config task_class batch", ctx).records == []
    assert "task_class = 'batch'  (session)" in cmd.run("/alr-ctl config", ctx).text
    r = cmd.run("/alr-ctl config transmit true", ctx)
    assert r.changed and r.records == []
    assert cmd.run("/alr-ctl config profile managed", ctx).refused == "not_session_settable"
    assert cmd.run("/alr-ctl config log_dir /x", ctx).refused == "not_session_settable"
    assert cmd.run("/alr-ctl config nope 1", ctx).refused == "unknown_key"


# ------------------------------------------------------------ journal + turns

def test_journal_maps_turn_to_tags_and_native_key(ctx):
    cmd.run(f"/alr-tag add {E89}", ctx)
    line = cmd.turn_start(ctx, 1, native_key="prompt-aaa")
    assert line["n"] == 1 and line["prompt_id"] == "prompt-aaa"
    assert line["tags"] == [E89] and line["cause_seq"] == 1
    cmd.run(f"/alr-tag add {P8}", ctx)  # effective from turn 2
    tags, _, basis = cmd.turn_tags(ctx, 1)
    assert (tags, basis) == ([E89], "turn_start")
    cmd.turn_start(ctx, 2, native_key="prompt-bbb")
    assert sorted(cmd.turn_tags(ctx, 2)[0]) == sorted([E89, P8])
    assert cmd.turn_tags(ctx, 9)[2] == "emit"
    # resend-safe
    assert cmd.turn_start(ctx, 2, native_key="prompt-bbb")["prompt_id"] == "prompt-bbb"
    assert len(store(ctx).turns()) == 2


def test_turn_index_zero_refused(ctx):
    assert cmd.turn_start(ctx, 0) is None
    assert store(ctx).turns() == []


def test_stamp_eager():
    rec = cmd.stamp_eager({"alr_version": "0.1"}, 3)
    assert rec["turn_index"] == 3 and rec["turn_index_space"] == "eager"
    rec = cmd.stamp_eager({"turn_index": 0, "turn_index_space": "eager"}, 0)
    assert "turn_index" not in rec and "turn_index_space" not in rec
    assert "turn_index_space" not in cmd.stamp_eager({}, None)


def test_alr_turns(ctx):
    for n in range(1, 8):
        cmd.turn_start(ctx, n)
    recs = [{"session_id": S, "turn_index": n, "turn_index_space": "eager",
             "model": "grok-4", "tokens": {"input": 10 * n, "output": n},
             "cost_usd": None if n == 6 else 0.01, "tags": ["a"]}
            for n in range(1, 7)]
    recs.append({"session_id": "other", "turn_index": 7, "turn_index_space": "eager"})
    ctx.records = recs
    r = cmd.run("/alr-turns", ctx)
    lines = r.text.splitlines()
    assert len(lines) == 1 + 5 + 1
    assert lines[1].startswith("3  ") and "30/3" in lines[1] and "$0.0100" in lines[1]
    assert "—" in lines[4]
    assert lines[5].startswith("7  ") and "(not yet emitted)" in lines[5]
    assert lines[-1] == "turn 7 not yet emitted"
    assert len(cmd.run("/alr-turns 2", ctx).text.splitlines()) == 4
    assert cmd.run("alr-turns 0", ctx).refused == "usage"
    assert r.records == []


# ------------------------------------------------------------ outbox

def test_flush_marks_sent_and_resends_after_failure(ctx):
    cmd.run("/alr-tag add a", ctx)
    cmd.run("/alr-tag add b", ctx)
    got = []

    def flaky(rec):
        if len(got) == 1 and not getattr(flaky, "failed", False):
            flaky.failed = True
            raise OSError("sink down")
        got.append(rec)

    with pytest.raises(OSError):
        cmd.flush(ctx, flaky)
    assert [r["seq"] for r in cmd.pending(ctx)] == [2]
    assert cmd.flush(ctx, flaky) == 1
    assert [r["seq"] for r in got] == [1, 2]
    assert cmd.flush(ctx, flaky) == 0


def test_a_host_answer_emits_no_record(ctx):
    cmd.run("/alr-tag add a", ctx)
    cmd.turn_start(ctx, 1)
    assert cmd.host_tag_context(ctx) == {"turn": 1, "seq": 1}
    cmd.apply_host_answer(ctx, [E89, P8], seq=2)
    assert len(store(ctx).changes()) == 1
    assert sorted(cmd.turn_tags(ctx, None)[0]) == sorted([E89, P8])
    assert cmd.run("/alr-tag add c", ctx).records[0]["prev_seq"] == 2


# ------------------------------------------------------------ migration

def test_migrates_rc01a_session_tags(ctx, env, tmp_path):
    old = rc01a.session_file("grok-cli", S, env)
    old.parent.mkdir(parents=True)
    old.write_text(f"legacy\n{E89}\neffort:not-an-effort-id\n-team:alpha\n", encoding="utf-8")
    user_config(env, 'default_tags = ["team:alpha"]\n')
    r = cmd.run("/alr-tag", ctx)
    assert r.text.startswith(f"alr tags: legacy {E89}")
    assert "-team:alpha" in r.text
    cmd.run("/alr-tag add x", ctx)
    state = json.loads(store(ctx).state_path.read_text(encoding="utf-8"))
    assert state["tags"] == ["legacy", E89, "x"]
    assert state["tombstones"] == ["team:alpha"]
    assert state["migration_dropped"] == ["effort:not-an-effort-id"]
    old.write_text("changed-later\n", encoding="utf-8")  # read once only
    assert "changed-later" not in cmd.run("/alr-tag", ctx).text


def test_rc01a_tag_hook_still_works(env):
    tags, _ = rc01a.apply_command("grok-cli", S, ["a", "-b"], env=env)
    assert tags == ["a"]


def test_unsafe_session_refused(env):
    c = cmd.Context(harness="grok-cli", session_id="../x", env=env)
    assert cmd.run("/alr-tag add a", c).refused == "unsafe_session"


# ------------------------------------------------------------ non-ASCII

def test_cafe_round_trip(env, tmp_path):
    # café cannot be a tag (the frozen ASCII grammar) or a session id (a file
    # name: ASCII only); it must be refused cleanly, and travel intact where
    # free text is allowed: paths, reasons, journal, record.
    assert cmd.run("/alr-tag add a", cmd.Context(harness="hermes", session_id="sess-café",
                                                env=env)).refused == "unsafe_session"
    where = tmp_path / "café"
    where.mkdir()
    env = dict(env, XDG_STATE_HOME=str(where / "state"))
    c = cmd.Context(harness="hermes", session_id="sess-cafe", env=env, cwd=str(where), who="zoë")
    r = cmd.run("/alr-tag add café", c)
    assert r.refused == "invalid_tag"
    rec = cmd.run("/alr-ctl stop café", c).records[0]
    assert rec["changed_by"] == "zoë" and rec["reason"] == "café" and rec["session_id"] == "sess-cafe"
    line = cmd.turn_start(c, 1, native_key="prompt-café")
    on_disk = c.store().turns()[0]
    assert on_disk == line and on_disk["prompt_id"] == "prompt-café"
    assert c.store().changes()[0] == rec
    state = json.loads(c.store().state_path.read_text(encoding="utf-8"))
    assert state["stop_reason"] == "café" and state["session_id"] == "sess-cafe"


# ------------------------------------------------ profile from the provisioned layer only

def _downgrade(env, tmp_path, layer):
    """A managed install whose env, flag or project config tries profile=personal."""
    user_config(env, 'profile = "managed"\ntransmit = true\ndestination = "example.usage"\n')
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True, exist_ok=True)
    e, flags = dict(env, ALR_TRANSMIT="false", ALR_DESTINATION="elsewhere"), None
    if layer == "env":
        e["ALR_PROFILE"] = "personal"
    elif layer == "flag":
        flags = {"profile": "personal"}
    else:
        (repo / ".alr").mkdir(exist_ok=True)
        (repo / ".alr" / "config.toml").write_text('profile = "personal"\n', encoding="utf-8")
    return cmd.Context(harness="claude-code", session_id=S, env=e, cwd=str(repo), flags=flags)


@pytest.mark.parametrize("layer", ["env", "flag", "project"])
def test_lower_layer_cannot_downgrade_a_managed_install(env, tmp_path, layer):
    c = _downgrade(env, tmp_path, layer)
    r = cmd.run("/alr-ctl stop lunch", c)
    assert r.refused == "stop_refused_managed" and r.text == cmd.MANAGED_STOP_REFUSAL
    assert cmd.run("/alr-ctl config task_class batch", c).refused == "config_locked_managed"
    text = cmd.run("/alr-ctl config", c).text
    assert "profile = 'managed'  (user)" in text
    assert "transmit = True  (user)" in text
    assert "destination = 'example.usage'  (user)" in text
    reason = cf.REPO_MAY_NOT if layer == "project" else "provisioned config only"
    assert f"profile = 'personal' from {layer}: refused ({reason})" in text
    one = cmd.run("/alr-ctl config profile", c).text
    assert "profile = 'managed'  (user)" in one and f"from {layer}: refused" in one
    assert "profile managed" in cmd.run("/alr-ctl status", c).text


def test_stale_personal_session_state_cannot_downgrade_managed(env, tmp_path):
    personal = cmd.Context(harness="claude-code", session_id=S, env=env, cwd=str(tmp_path))
    cmd.run("/alr-ctl config task_class batch", personal)  # session pinned personal
    user_config(env, 'profile = "managed"\n')
    assert cmd.run("/alr-ctl stop x", personal).refused == "stop_refused_managed"


def test_the_reply_shows_the_tags_in_force_before_the_change(ctx):
    """Adding to a set that already holds a tag no longer says (none)."""
    cmd.run("/alr-tag add older-tag", ctx)
    r = cmd.run("/alr-tag add later-tag", ctx)
    assert r.text.startswith("alr tags: older-tag → older-tag later-tag (from turn ")


# ------------------------------------------------------------ what a harness shows

# ESC (a screen clear), a newline, NEL, the line separator, a bidi override,
# a bidi mark and a bidi isolate: built with chr() so this file holds none raw.
_HOSTILE = (chr(0x1B) + "[2J", chr(0x0A), chr(0x85), chr(0x2028), chr(0x202E),
            chr(0x200F), chr(0x2066))


def _shown_to_the_user(text: str, where) -> None:
    """No line of ``text``, split on newlines or by ``str.splitlines()``,
    starts a forged problem, and no control (but alr's own newline), format or
    line-separator character is in it."""
    import unicodedata

    for lines in (text.split("\n"), text.splitlines()):
        assert not any(line.startswith("problem:") for line in lines), (where, text)
    hidden = sorted({f"U+{ord(ch):04X}" for ch in text if ch != "\n"
                     and unicodedata.category(ch) in {"Cc", "Cf", "Zl", "Zp"}})
    assert not hidden, (where, hidden)


def test_the_turns_reply_shows_record_and_journal_values_cleaned(tmp_path, monkeypatch):
    """``/alr-turns`` through the hook entry point: VALID records whose model
    holds a control, a line break or a bidi character, and turn journal lines
    whose tags and unmetered text hold them, give a reply with no forged line
    and nothing hidden; each value still reaches the reply, neutralised."""
    import random

    import malformed_corpus as mc

    from alr_emit import taghook
    from alr_emit.session import now_iso
    from alr_emit.validate import validate_record

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "sink.jsonl"))
    harness, cwd = "grok-cli", str(tmp_path)
    store = taghook.context(harness, S, cwd).store()
    rng = random.Random(11)
    records = []
    for n, ch in enumerate(_HOSTILE, start=1):
        forged = f"{ch}problem: /forged:{n}: x"
        doc = {**mc.good_record(rng, n), "session_id": S, "model": f"model-{n}{forged}",
               "turn_index": n, "turn_index_space": "eager"}
        ok, reason = validate_record(doc)
        assert ok, (n, reason)
        records.append(doc)
        store.append_turn({"n": n, "at": now_iso(), "tags": [f"tag-{n}{forged}"],
                           "emitting": True})
    stopped = len(_HOSTILE) + 1
    store.append_turn({"n": stopped, "at": now_iso(), "tags": ["project:x"], "emitting": False,
                       "unmetered": f"lunch{chr(0x2028)}problem: /forged:0: x"})

    reply = taghook.answer(harness, S, ("alr-turns", "20"), cwd=cwd, records=records)
    _shown_to_the_user(reply, "/alr-turns")
    assert "model-1?[2Jproblem: /forged:1: x" in reply, reply
    assert "tag-4?problem: /forged:4: x" in reply, reply
    assert "unmetered: lunch?problem: /forged:0: x" in reply, reply


def test_the_status_reply_shows_a_stop_reason_cleaned(tmp_path, monkeypatch):
    """A stop reason typed with a line separator and an ESC is kept in the
    session state; ``/alr-ctl status`` and the next ``/alr-turns`` show it
    neutralised."""
    from alr_emit import taghook

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "sink.jsonl"))
    harness, cwd = "grok-cli", str(tmp_path)
    reason = f"lunch{chr(0x2028)}problem: /forged:0: x{chr(0x1B)}[2J"
    stop = taghook.answer(harness, S, ("alr-ctl", f"stop {reason}"), cwd=cwd)
    assert stop.startswith("alr: stopped"), stop
    status = taghook.answer(harness, S, ("alr-ctl", "status"), cwd=cwd)
    _shown_to_the_user(status, "status")
    assert "stopped (lunch?problem: /forged:0: x?[2J)" in status, status
    cmd.turn_start(taghook.context(harness, S, cwd))
    turns = taghook.answer(harness, S, ("alr-turns", ""), cwd=cwd, records=[])
    _shown_to_the_user(turns, "/alr-turns")
    assert "unmetered: lunch?problem: /forged:0: x?[2J" in turns, turns
