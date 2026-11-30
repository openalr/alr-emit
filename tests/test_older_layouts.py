"""Files an earlier release wrote are read by this one, or refused clearly.

``fixtures/older-layouts/first-release`` is a home directory as the first
release of this package left it (written by that release's own code), and
``replies-release`` holds the reply journal as the release that introduced it
wrote it. Each test copies the tree into ``tmp_path`` and reads it the way a
user's next run would.
"""

from __future__ import annotations

import io
import json
import shutil
from pathlib import Path

import pytest

from alr_emit import commands as cmd
from alr_emit import config, kit, paths, sink
from alr_emit.session import SessionStore
from alr_emit.validate import validate_record
from alr_emit.viewer import cli
from alr_emit.viewer.corpus import load

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "older-layouts"
SESSION = "older-sess-1"
RELATIVE_SESSION = Path(".local/state/openalr/sessions/claude-code") / SESSION


@pytest.fixture
def old_home(tmp_path, monkeypatch):
    """The first release's home directory, with no relocation in force."""
    home = tmp_path / "home"
    shutil.copytree(FIXTURES / "first-release" / "userdir", home)
    for name in ("ALR_EMIT_HOME", "ALR_EMIT_SINK", "ALR_LOG_DIR", "XDG_STATE_HOME",
                 "XDG_CONFIG_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(home))
    # and as Windows names it: Path.home() (where the first release kept its tag files)
    # reads USERPROFILE there, not HOME
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(sink, "_older_layout_noted", False)
    return home


def env_of(home: Path) -> dict[str, str]:
    return {"HOME": str(home)}


def raw_records(home: Path) -> list[dict]:
    path = home / ".alr-emit" / "records.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def run(argv):
    out = io.StringIO()
    return cli.main(argv, out), out.getvalue()


# ------------------------------------------------------------- the records

def test_records_without_the_newer_optional_fields_give_the_same_totals(old_home):
    docs = raw_records(old_home)
    records = [d for d in docs if d["alr_schema"] == "alr/0.1"]
    newer = {"cost_share_usd", "cost_allocation", "provider", "credential",
             "turn_index_space", "parent_request_id", "parent_inclusion"}
    assert records and not any(newer & set(r) for r in records)
    assert all(validate_record(r)[0] for r in records)
    path = old_home / ".alr-emit" / "records.jsonl"
    code, out = run(["summary", "--json", str(path)])
    doc = json.loads(out)
    assert code == 0 and doc["problems"] == [] and doc["other_schemas"] == {}
    assert doc["total"]["records"] == len(records) == 3
    reported = sum(r["cost_usd"] for r in records if r["cost_usd"] is not None)
    total = doc["total"]
    assert total["reported"]["unstated"]["cost_usd"] == pytest.approx(reported) == pytest.approx(0.75)
    assert total["unknown_cost_records"] == 1
    assert total["tokens"]["input"] == sum(r["tokens"]["input"] for r in records) == 600
    assert total["tokens"]["output"] == sum(r["tokens"]["output"] for r in records) == 60
    corpus = load([path])
    assert len(corpus.grades) == 1 and len(corpus.tag_events) == 1


def test_records_carrying_the_extension_space_field_read_like_the_standard_one(old_home):
    records = [d for d in raw_records(old_home) if d["alr_schema"] == "alr/0.1"]
    legacy = [r for r in records if "turn_index" in r]
    assert legacy and all(r["x_turn_index_space"] == "eager" for r in legacy)
    assert not any("turn_index_space" in r for r in records)
    standard = []
    for r in records:
        copy = dict(r)
        if "x_turn_index_space" in copy:
            copy["turn_index_space"] = copy.pop("x_turn_index_space")
        standard.append(copy)
    ctx = cmd.Context(harness="claude-code", session_id=SESSION, env=env_of(old_home),
                      cwd=str(old_home), who="reader", records=records)
    old = cmd.run("/alr-turns", ctx)
    ctx.records = standard
    new = cmd.run("/alr-turns", ctx)
    assert old.text == new.text
    assert {cmd.index_space_of(r) for r in legacy} == {"eager"}


def test_turns_of_older_records_show_every_record(old_home):
    path = old_home / ".alr-emit" / "records.jsonl"
    code, out = run(["turns", SESSION, "--json", str(path)])
    doc = json.loads(out)
    assert code == 0 and doc["record_count"] == 3
    assert [t["turn_index"] for t in doc["turns"]] == [1, 2, None]


# ------------------------------------------------- the pre-override layout

def test_the_default_home_layout_is_still_where_alr_looks(old_home):
    env = env_of(old_home)
    cfg = config.load_config(None, {**env, "XDG_CONFIG_HOME": str(old_home / "c")})
    assert config.record_file(cfg, env) == old_home / ".alr-emit" / "records.jsonl"
    assert paths.state_root(env) == old_home / ".local" / "state" / "openalr"
    assert paths.kit_dir(old_home, env) == old_home / ".alr-emit" / "kit"
    assert paths.older_layout(env) == []          # nothing is outside what is read


def test_an_older_layout_under_a_relocation_is_named_and_refused(old_home, tmp_path, monkeypatch, capsys):
    target = tmp_path / "relocated"
    monkeypatch.setenv("ALR_EMIT_HOME", str(target))
    found = paths.older_layout(env_of(old_home) | {"ALR_EMIT_HOME": str(target)})
    names = {p.relative_to(old_home).as_posix() for p in found}
    assert names == {".alr-emit/records.jsonl", ".alr-emit/kit/state.json",
                     ".local/state/openalr/sessions"}
    code, _ = run(["summary", "--json"])
    err = capsys.readouterr().err
    assert code == 1
    assert "no records yet" in err and str(target / "records.jsonl") in err
    assert str(old_home / ".alr-emit" / "records.jsonl") in err
    assert "Move them there, or unset ALR_EMIT_HOME" in err


# ------------------------------------------------------------- the kit state

def test_the_older_kit_state_file_still_drives_an_uninstall(old_home):
    state_file = old_home / ".alr-emit" / "kit" / "state.json"
    written = json.loads(state_file.read_text(encoding="utf-8"))
    assert kit.load_state(old_home) == written and len(written) == 4
    assert (old_home / ".claude" / "commands" / "alr-tag.md").is_file()
    code, _ = run(["uninstall", "claude-code", "--yes", "--home", str(old_home)])
    assert code == 0
    assert not (old_home / ".claude" / "commands" / "alr-tag.md").exists()
    assert not state_file.exists()


def test_a_damaged_kit_state_file_is_not_read_as_an_empty_one(old_home):
    state_file = old_home / ".alr-emit" / "kit" / "state.json"
    state_file.write_bytes(b'{"claude-code:.claude/settings.json": \xff')
    with pytest.raises(kit.KitError) as raised:
        kit.load_state(old_home)
    assert str(state_file) in str(raised.value)
    assert "\xff" not in str(raised.value)


# ----------------------------------------------------------- session files

def test_the_older_session_state_loads_and_answers_a_tag_listing(old_home):
    ctx = cmd.Context(harness="claude-code", session_id=SESSION, env=env_of(old_home),
                      cwd=str(old_home), who="reader")
    store = ctx.store()
    assert store.dir == old_home / RELATIVE_SESSION
    state = store.load("personal")
    assert state["tags"] == ["project:older"] and state["seq"] == 2
    assert state["next_turn"] == 3 and state["stop_reason"] == "lunch"
    assert [t["n"] for t in store.turns()] == [1, 2]
    assert "project:older" in cmd.run("/alr-tag", ctx).text


def test_the_rc01a_tag_file_is_migrated_when_the_session_has_no_state(old_home):
    store = SessionStore("claude-code", "older-tags-1", env_of(old_home))
    state = store.load("personal")
    assert state["tags"] == ["project:older", "free"]
    assert state["tombstones"] == ["client:gone"]
    assert state["migrated_from"] == str(
        old_home / ".alr-emit" / "sessions" / "claude-code" / "older-tags-1.tags")


def test_older_outbox_entries_are_named_once_and_not_sent(old_home, capsys):
    ctx = cmd.Context(harness="claude-code", session_id=SESSION, env=env_of(old_home),
                      cwd=str(old_home), who="reader")
    store = ctx.store()
    assert [r["schema"] for r in store.changes()] == ["alr-tag-change/0.1"] * 2
    assert cmd.pending(ctx) == []
    sent: list[dict] = []
    assert cmd.flush(ctx, sent.append) == 0 and sent == []
    err = capsys.readouterr().err
    assert str(store.changes_path) in err and "entry seq 1" in err and "entry seq 2" in err
    assert "kept in the file and not sent" in err
    assert cmd.flush(ctx, sent.append) == 0
    assert capsys.readouterr().err == ""          # named once: the outbox is now past them
    # a command run after the upgrade continues the numbering and is sent
    cmd.run("/alr-tag add project:newer", ctx)
    assert cmd.flush(ctx, sent.append) == 1
    assert sent[0]["alr_schema"] == "alr-session/0.1" and sent[0]["seq"] == 3
    assert sent[0]["from"]["tags"] == ["project:older"]


def test_an_event_without_an_integer_seq_is_named_not_passed_over(old_home, capsys):
    """An outbox event whose seq is not an integer is a damaged line, named by
    file and line; an entry of another shape is not called an older release's."""
    from alr_emit import session

    assert session.EVENT_SCHEMA == cmd.CHANGE_SCHEMA
    ctx = cmd.Context(harness="claude-code", session_id=SESSION, env=env_of(old_home),
                      cwd=str(old_home), who="reader")
    store = ctx.store()
    with store.changes_path.open("a", encoding="utf-8") as fh:
        for seq in ('"7"', "true", "1.5"):
            fh.write('{"alr_schema":"alr-session/0.1","session_id":"older-sess-1","seq":'
                     + seq + "}\n")
        fh.write('{"alr_schema":"alr/0.1","seq":9}\n')
    docs, damaged = store.changes_checked()
    assert damaged == [f"{store.changes_path}:{n}: {session.SEQ_NOT_INTEGER}" for n in (3, 4, 5)]
    assert len(docs) == 3 and cmd.pending(ctx) == []
    assert cmd.flush(ctx, [].append) == 0
    err = capsys.readouterr().err
    for n in (3, 4, 5):
        assert f"{store.changes_path}:{n}: {session.SEQ_NOT_INTEGER}; it is kept" in err
    assert "entry seq 9 has another shape" in err
    assert "entry seq 1 was written by an older release" in err


def test_a_turn_line_with_a_wrong_typed_field_is_named_not_shown(old_home):
    """A turn line whose tags are a string (or whose n is not a number) is a
    damaged line: named by file and line in the turn table, never spelled out."""
    ctx = cmd.Context(harness="claude-code", session_id=SESSION, env=env_of(old_home),
                      cwd=str(old_home), who="reader")
    store = ctx.store()
    with store.turns_path.open("a", encoding="utf-8") as fh:
        fh.write('{"n":3,"at":"2026-10-28T11:42:00.000Z","tags":"notalist"}\n')
        fh.write('{"n":"4","at":"2026-10-28T11:42:01.000Z","tags":[]}\n')
        fh.write('{"n":true,"at":"2026-10-28T11:42:02.000Z","tags":[]}\n')
    docs, damaged = store.turns_checked()
    assert [d["n"] for d in docs] == [1, 2]
    assert damaged == [f"{store.turns_path}:3: a turn line whose tags is not a list of text",
                       f"{store.turns_path}:4: a turn line whose n is not a positive integer",
                       f"{store.turns_path}:5: a turn line whose n is not a positive integer"]
    text = cmd.run("/alr-turns", ctx).text
    assert "n o t a l i s t" not in text and "notalist" not in text
    assert "3 turn journal lines could not be used: turns.jsonl:3: a turn line whose tags" in text
    assert str(old_home) not in text


def test_the_older_reply_journal_reads_and_continues(tmp_path, monkeypatch):
    monkeypatch.delenv("ALR_EMIT_HOME", raising=False)
    home = tmp_path / "home"
    shutil.copytree(FIXTURES / "replies-release" / "userdir", home)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    store = SessionStore("claude-code", SESSION, env_of(home))
    docs, damaged = store.replies_checked()
    assert damaged == [] and [d["seq"] for d in docs] == [1, 2, 3]
    assert docs[1]["applies_from_turn"] is None and docs[2]["applies_from_turn"] == 4
    with store.locked():
        entry = store.append_reply("/alr-turns", "again", None)
    assert entry["seq"] == 4
    assert [d["seq"] for d in store.replies()] == [1, 2, 3, 4]
