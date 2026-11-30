"""``/alr-tag`` with no arguments lists numbered choices; ``/alr-tag <N>`` picks one.

The choices: the projects of the issued plans, the current project's planned tasks, and
the work types (the starter list, then the configured ``work_types``). A pick is applied
as ``/alr-tag add <tag>`` is (the same checks, the same session event). The listing is
kept in the session, so the number a listing shows is the number a pick uses; a pick
with no listing, out of range, or no longer offered is refused, never guessed. It is a
hook command on every harness: the hook answers it as it answers the other commands.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
from alr_emit import commands as cmd
from alr_emit import taghook
from alr_emit.reserved import WORK_TYPE_STARTER
from alr_emit.viewer import cli

S = "5e551011-0000-4000-8000-0000000000f1"


@pytest.fixture
def env(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    return {"HOME": str(home), "XDG_STATE_HOME": str(tmp_path / "state"),
            "XDG_CONFIG_HOME": str(tmp_path / "config"),
            "ALR_EMIT_HOME": str(tmp_path / "emit"),
            "ALR_EMIT_SINK": str(tmp_path / "records.jsonl")}


def _user_config(env, text):
    path = Path(env["XDG_CONFIG_HOME"]) / "openalr"
    path.mkdir(parents=True, exist_ok=True)
    (path / "config.toml").write_text(text, encoding="utf-8")


@pytest.fixture
def ctx(env, tmp_path):
    return cmd.Context(harness="grok-cli", session_id=S, env=env, cwd=str(tmp_path), who="tester")


def _issue_plan(env, tmp_path, project, *tasks):
    plan = tmp_path / f"plan-{project}.json"
    plan.write_text(json.dumps({"tasks": [{"task": t, "budget_usd": 5} for t in tasks]}),
                    encoding="utf-8")
    out = io.StringIO()
    rc = cli.main(["plan", "new", "--project", project, "--basis", "metered", "--from", str(plan),
                   "--by", "tester", "--file", env["ALR_EMIT_SINK"]], out=out)
    assert rc == 0, out.getvalue()


def _numbered(text):
    """{N: choice} as the listing shows it."""
    out = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and line.startswith("  ") and parts[0].isdigit():
            out[int(parts[0])] = parts[1]
    return out


def _number_of(text, choice):
    return next(n for n, c in _numbered(text).items() if c == choice)


def test_the_listing_numbers_projects_tasks_and_work_types(ctx, env, tmp_path):
    _issue_plan(env, tmp_path, "beta", "beta:build")
    _issue_plan(env, tmp_path, "alpha", "alpha:design", "alpha:review")
    _user_config(env, 'work_types = ["pairing"]\n')
    cmd.run("/alr-tag add project:alpha", ctx)
    r = cmd.run("/alr-tag", ctx)
    assert r.records == [] and not r.changed and r.refused is None
    assert r.text.splitlines()[0] == "alr tags (from turn 1): project:alpha"
    wanted = (["project:alpha", "project:beta", "task:alpha:design", "task:alpha:review"]
              + [f"work_type:{w}" for w in WORK_TYPE_STARTER] + ["work_type:pairing"])
    assert _numbered(r.text) == dict(enumerate(wanted, 1))
    assert "projects (issued plans):" in r.text and "tasks of project:alpha:" in r.text
    assert "work types:" in r.text
    assert r.journal == r.text           # alr's own words and tag-grammar values only


def test_with_no_plan_and_no_project_only_work_types_are_offered(ctx):
    r = cmd.run("/alr-tag", ctx)
    assert "projects (issued plans): none" in r.text
    assert "tasks of" not in r.text
    assert list(_numbered(r.text).values()) == [f"work_type:{w}" for w in WORK_TYPE_STARTER]


def test_a_pick_applies_the_tag_exactly_as_typing_it(ctx, env, tmp_path):
    _issue_plan(env, tmp_path, "alpha", "alpha:design")
    listing = cmd.run("/alr-tag", ctx).text
    picked = cmd.run(f"/alr-tag {_number_of(listing, 'project:alpha')}", ctx)
    assert picked.changed and picked.refused is None
    typed_ctx = cmd.Context(harness="grok-cli", session_id=S.replace("f1", "f2"), env=env,
                            cwd=str(tmp_path), who="tester")
    typed = cmd.run("/alr-tag add project:alpha", typed_ctx)
    assert picked.text == typed.text
    skip = {"session_id", "changed_at"}
    assert ({k: v for k, v in picked.records[0].items() if k not in skip}
            == {k: v for k, v in typed.records[0].items() if k not in skip})
    assert picked.records[0]["x_command"] == "add project:alpha"


@pytest.mark.parametrize("checks", ["warn", "refuse"])
def test_a_pick_takes_the_same_checks_as_a_typed_tag(ctx, env, tmp_path, monkeypatch, checks):
    _user_config(env, f'tag_checks = "{checks}"\n')
    seen = []

    def check(live, ctx_, before, after):
        seen.append(list(after))
        return [("work_type_unlisted", "a synthetic finding")]

    monkeypatch.setattr(cmd, "_reserved_value_checks", check)
    listing = cmd.run("/alr-tag", ctx).text
    picked = cmd.run(f"/alr-tag {_number_of(listing, 'work_type:build')}", ctx)
    typed_ctx = cmd.Context(harness="grok-cli", session_id=S.replace("f1", "f3"), env=env,
                            cwd=str(tmp_path), who="tester")
    typed = cmd.run("/alr-tag add work_type:build", typed_ctx)
    assert seen == [["work_type:build"], ["work_type:build"]]
    assert (picked.text, picked.refused, picked.changed) == (typed.text, typed.refused,
                                                             typed.changed)
    assert picked.changed is (checks == "warn")


def test_a_choice_no_longer_offered_is_stale(ctx, env, tmp_path):
    _user_config(env, 'work_types = ["pairing"]\n')
    listing = cmd.run("/alr-tag", ctx).text
    _user_config(env, "")                               # pairing is no longer configured
    r = cmd.run(f"/alr-tag {_number_of(listing, 'work_type:pairing')}", ctx)
    assert r.refused == "stale_listing" and ctx.store().changes() == []


def test_the_number_shown_is_the_number_picked_within_the_session(ctx, env, tmp_path):
    _issue_plan(env, tmp_path, "alpha", "alpha:design")
    listing = cmd.run("/alr-tag", ctx).text
    n = _number_of(listing, "work_type:review")
    # a plan issued after the listing would move the numbers of a new listing; the pick
    # still means what this session's listing showed
    _issue_plan(env, tmp_path, "aardvark", "aardvark:x")
    r = cmd.run(f"/alr-tag {n}", ctx)
    assert r.changed and r.records[0]["to"]["tags"] == ["work_type:review"]


def test_a_task_of_a_project_no_longer_current_is_stale(ctx, env, tmp_path):
    _issue_plan(env, tmp_path, "alpha", "alpha:design")
    _issue_plan(env, tmp_path, "beta", "beta:build")
    cmd.run("/alr-tag add project:alpha", ctx)
    listing = cmd.run("/alr-tag", ctx).text
    cmd.run("/alr-tag add project:beta", ctx)
    before = len(ctx.store().changes())
    r = cmd.run(f"/alr-tag {_number_of(listing, 'task:alpha:design')}", ctx)
    assert r.refused == "stale_listing"
    assert r.text == ("alr tags: refused (stale_listing): choice 3 is no longer offered; "
                      "type /alr-tag for a new listing; nothing changed")
    assert len(ctx.store().changes()) == before


@pytest.mark.parametrize("word", ["0", "-1", "-0", "99", "1000000", "9" * 5000])
def test_out_of_range_and_negative_numbers_are_refused(ctx, word):
    cmd.run("/alr-tag", ctx)
    r = cmd.run(f"/alr-tag {word}", ctx)
    assert r.refused == "not_a_choice" and not r.changed
    assert ctx.store().changes() == []
    assert len(r.text) < 200


def test_a_pick_with_no_listing_is_refused(ctx):
    r = cmd.run("/alr-tag 1", ctx)
    assert r.refused == "no_listing" and ctx.store().changes() == []
    assert "type /alr-tag" in r.text


def test_a_damaged_or_linked_listing_is_no_listing(ctx, tmp_path):
    cmd.run("/alr-tag", ctx)
    path = ctx.store().picks_path
    path.write_bytes(b'{"schema": "openalr-picks/0.1", "choices": ["ok", "bad tag"]}\n')
    assert cmd.run("/alr-tag 1", ctx).refused == "no_listing"
    path.write_bytes(b"\xff\xfe not json")
    assert cmd.run("/alr-tag 1", ctx).refused == "no_listing"
    outside = tmp_path / "outside.json"
    outside.write_bytes(b'{"schema": "openalr-picks/0.1", "choices": ["work_type:build"]}\n')
    path.unlink()
    try:
        path.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("no symlinks here")
    assert cmd.run("/alr-tag 1", ctx).refused == "no_listing"


def test_a_listing_read_back_takes_the_state_file_guards(ctx, monkeypatch):
    from alr_emit import session as session_mod
    cmd.run("/alr-tag", ctx)
    path = ctx.store().picks_path
    good = '{"schema": "openalr-picks/0.1", "choices": ["work_type:build"]'
    deep = "[" * 100 + "]" * 100              # deeper than the guard, shallow for Python
    path.write_text(good + f', "x": {deep}}}\n', encoding="utf-8")
    assert cmd.run("/alr-tag 1", ctx).refused == "no_listing"
    path.write_text(good + ', "at": "\\ud800"}\n', encoding="utf-8")   # a lone surrogate
    assert cmd.run("/alr-tag 1", ctx).refused == "no_listing"
    # the listing is read through the module's one session-file parse (the one
    # state.json takes; test_plan_sink_reader pins session.py at one parse)
    seen = []
    real = session_mod._parse_session_json
    monkeypatch.setattr(session_mod, "_parse_session_json",
                        lambda text: seen.append(text) or real(text))
    path.write_text(good + "}\n", encoding="utf-8")
    assert cmd.run("/alr-tag 1", ctx).changed
    assert any('"openalr-picks/0.1"' in t for t in seen)


@pytest.mark.parametrize("words", ["3 4", "1.5", "1_0", "0x1", "-1.5", "+2e3", "1 x1",
                                   "x1 2", "-x1 3", "３", "3 -4"])
def test_anything_but_one_pick_number_is_refused_and_writes_nothing(ctx, words):
    cmd.run("/alr-tag add keep", ctx)
    cmd.run("/alr-tag", ctx)
    before = ctx.store().changes()
    r = cmd.run(f"/alr-tag {words}", ctx)
    assert r.refused == "not_a_choice" and not r.changed and r.records == []
    assert ctx.store().changes() == before
    assert cmd.run("/alr-tag list", ctx).text.count("keep") == 1


def test_a_word_that_is_not_a_number_is_still_the_deprecated_add(ctx):
    r = cmd.run("/alr-tag x1", ctx)
    assert r.changed and r.records[0]["to"]["tags"] == ["x1"]


def test_hostile_configured_values_are_never_offered_and_long_ones_are_cut(ctx, env, tmp_path):
    long_task = "alpha:" + "t" * 117                   # 123 characters: a valid task
    _issue_plan(env, tmp_path, "alpha", long_task)
    # a TOML escape, so the file itself holds no raw control character
    _user_config(env, 'work_types = ["ok\\u001b[2J", "two words", "fine"]\n')
    cmd.run("/alr-tag add project:alpha", ctx)
    r = cmd.run("/alr-tag", ctx)
    assert chr(27) not in r.text and "two words" not in r.text
    assert "work_type:fine" in _numbered(r.text).values()
    assert max(len(line) for line in r.text.splitlines()) <= 80
    shown = [c for c in _numbered(r.text).values() if c.startswith("task:")]
    assert shown and shown[0].endswith("...") and len(shown[0]) == 60
    # the pick adds the whole task, not the cut text shown
    picked = cmd.run(f"/alr-tag {_number_of(r.text, shown[0])}", ctx)
    assert f"task:{long_task}" in picked.records[0]["to"]["tags"]


def test_the_listing_is_capped(ctx, env, tmp_path):
    from alr_emit.session import PICKS_MAX_CHOICES

    names = ", ".join(f'"w{i}"' for i in range(80))
    _user_config(env, f"work_types = [{names}]\n")
    r = cmd.run("/alr-tag", ctx)
    assert len(_numbered(r.text)) == PICKS_MAX_CHOICES
    assert len(ctx.store().load_picks()) == PICKS_MAX_CHOICES


def test_the_listing_is_journalled_and_a_pick_as_the_command(ctx):
    cmd.run("/alr-tag", ctx)
    cmd.run("/alr-tag 2", ctx)
    rows = ctx.store().replies()
    assert [row["command"] for row in rows] == ["/alr-tag", "/alr-tag"]
    assert "pick one with /alr-tag <N>" in rows[0]["reply"]


def test_claude_code_answers_the_listing_and_a_pick_in_the_hook(env, tmp_path, monkeypatch):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    transcript = tmp_path / "t.jsonl"
    transcript.write_bytes(b"")

    def submit(prompt):
        return json.loads(taghook.claude_response({
            "hook_event_name": "UserPromptSubmit", "session_id": S, "prompt": prompt,
            "transcript_path": str(transcript), "cwd": str(tmp_path)}))

    listing = submit("/alr-tag")
    assert listing["decision"] == "block" and "pick one with /alr-tag <N>" in listing["reason"]
    n = _number_of(listing["reason"], "work_type:build")
    picked = submit(f"/alr-tag {n}")
    assert picked["decision"] == "block" and "work_type:build" in picked["reason"]


def test_grok_answers_a_pick_in_its_dispatcher(env, tmp_path, monkeypatch):
    for key, value in env.items():
        monkeypatch.setenv(key, value)

    def submit(prompt):
        return json.loads(taghook.grok_response({
            "hook_event_name": "UserPromptSubmit", "sessionId": S, "prompt": prompt,
            "cwd": str(tmp_path)}))

    listing = submit("/alr-tag")
    picked = submit(f"/alr-tag {_number_of(listing['reason'], 'work_type:test')}")
    assert picked["decision"] == "block" and "work_type:test" in picked["reason"]


def test_hermes_answers_a_pick_through_the_core(env, tmp_path, monkeypatch):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    listing = taghook.answer("hermes", S, ("alr-tag", ""), cwd=str(tmp_path))
    n = _number_of(listing, "work_type:docs")
    assert "work_type:docs" in taghook.answer("hermes", S, ("alr-tag", str(n)), cwd=str(tmp_path))
