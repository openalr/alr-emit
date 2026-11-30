"""A tag move applies the SAME ``tag_checks`` to the NEW tag as ``/alr-tag add`` does.

Past turns and from-now alike, in the in-harness form (``/alr-tag move``) and the shell form
(``alr tag --move``): a ``task:`` outside its project's issued plan, a ``client:`` or
``cost_center:`` on neither its list nor its config list, a ``work_type:`` on neither the
starter list nor ``work_types``. Under ``tag_checks = "warn"`` (the default) the move is made
and each problem is one ``(warning: ...; accepted)`` line; under ``"refuse"`` the move is
refused and writes nothing (all or nothing). ``tag_checks`` has no other value, so these two
are every mode.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from alr_emit import commands
from alr_emit.record import build_record
from alr_emit.sink import JsonlSink
from alr_emit.viewer import cli

ROOT = Path(__file__).resolve().parents[1]
SID = "5e551011-0000-4000-8000-00000000c0de"
PROJECT = "project:P-1"

# case: (old tag, new tag, the tags a turn carries, refusal code, the check's words)
CASES = {
    "task": ("task:P-1:a", "task:P-1:zz", [PROJECT, "task:P-1:a"], "task_not_in_plan",
             "the task: value is not a task of its project's issued plan"),
    "work_type": ("work_type:build", "work_type:pairing", [PROJECT, "work_type:build"],
                  "work_type_unlisted",
                  "the work_type: value is on neither the starter list nor the configured "
                  "work_types"),
    "client": ("client:acme", "client:bogus", [PROJECT, "client:acme"], "client_unlisted",
               "the client: value is on neither alr-clients.csv nor the configured clients"),
    "cost_center": ("cost_center:cc1", "cost_center:bogus", [PROJECT, "cost_center:cc1"],
                    "cost_center_unlisted",
                    "the cost_center: value is on neither alr-cost-centers.csv nor the "
                    "configured cost_centers"),
}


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
    monkeypatch.chdir(tmp_path)
    return values


def _config(env, checks: str) -> None:
    path = Path(env["XDG_CONFIG_HOME"]) / "openalr"
    path.mkdir(parents=True, exist_ok=True)
    (path / "config.toml").write_text(
        f'tag_checks = "{checks}"\nclients = ["acme"]\ncost_centers = ["cc1"]\n', encoding="utf-8")


def _turns(env, tags: list[str]) -> Path:
    sink = Path(env["ALR_EMIT_SINK"])
    write = JsonlSink(sink)
    for n in range(1, 5):
        record = build_record(request_id=f"{SID}:t{n:04d}", agent_id="agent", outcome="ok",
                              finished_at=f"2026-11-06T10:00:{n:02d}Z", cost_usd=0.01 * n,
                              pricing_source="harness_reported", harness="claude-code",
                              session_id=SID, turn_index=n, tags=list(tags))
        write(commands.stamp_eager(record, n))
    plan = Path(env["ALR_EMIT_HOME"]).parent / "plan.json"
    plan.write_text(json.dumps({"tasks": [{"task": "P-1:a", "budget_usd": 5},
                                          {"task": "P-1:b", "budget_usd": 5}]}), encoding="utf-8")
    out = io.StringIO()
    assert cli.main(["plan", "new", "--project", "P-1", "--basis", "metered", "--from",
                     str(plan), "--by", "tester", "--file", str(sink)], out=out) == 0, out.getvalue()
    return sink


def _ctx(env) -> commands.Context:
    return commands.Context(harness="claude-code", session_id=SID, env=env, cwd=env["HOME"],
                            who="tester")


def _in_force(env, *tags: str) -> commands.Context:
    ctx = _ctx(env)
    for tag in tags:
        assert commands.run(f"/alr-tag add {tag}", ctx).refused is None
    return ctx


def _shell(old: str, new: str, *extra: str) -> tuple[int, str, str]:
    import contextlib

    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stderr(err):
        code = cli.main(["tag", SID, "--session", "--turns", "1-2", "--move", old, new,
                         "--reason", "wrong", *extra], out)
    return code, out.getvalue(), err.getvalue()


def _warning(words: str) -> str:
    return f"(warning: {words}; accepted)"


@pytest.mark.parametrize("from_now", [False, True], ids=["past-turns", "from-now"])
@pytest.mark.parametrize("case", sorted(CASES))
def test_the_shell_move_warns_under_warn(env, case, from_now):
    old, new, tags, _code, words = CASES[case]
    sink = _turns(env, tags)
    _in_force(env, PROJECT, old)
    _config(env, "warn")
    before = sink.read_bytes()
    code, out, err = _shell(old, new, *(["--from-now"] if from_now else []))
    assert code == 0, err
    assert _warning(words) in out
    assert sink.read_bytes() != before                       # the move was made


@pytest.mark.parametrize("from_now", [False, True], ids=["past-turns", "from-now"])
@pytest.mark.parametrize("case", sorted(CASES))
def test_the_shell_move_is_refused_under_refuse_and_writes_nothing(env, case, from_now):
    old, new, tags, refusal, words = CASES[case]
    sink = _turns(env, tags)
    _in_force(env, PROJECT, old)
    _config(env, "refuse")
    state = sorted(Path(env["XDG_STATE_HOME"]).rglob("*"))
    held = {p: p.read_bytes() for p in state if p.is_file()}
    before = sink.read_bytes()
    code, out, err = _shell(old, new, *(["--from-now"] if from_now else []))
    assert code == 1, (out, err)
    assert f"{refusal}: {words}" in err and "nothing was written" in err
    assert sink.read_bytes() == before
    assert {p: p.read_bytes() for p in Path(env["XDG_STATE_HOME"]).rglob("*") if p.is_file()} == held


@pytest.mark.parametrize("from_now", ["", " from-now"], ids=["past-turns", "from-now"])
@pytest.mark.parametrize("case", sorted(CASES))
def test_the_in_harness_move_warns_under_warn(env, case, from_now):
    old, new, tags, _code, words = CASES[case]
    sink = _turns(env, tags)
    ctx = _in_force(env, PROJECT, old)
    _config(env, "warn")
    before = sink.read_bytes()
    r = commands.run(f"/alr-tag move {old} {new} turn 1-2{from_now} wrong", ctx)
    assert r.refused is None, r.text
    assert _warning(words) in r.text and _warning(words) in r.journal
    assert sink.read_bytes() != before


@pytest.mark.parametrize("from_now", ["", " from-now"], ids=["past-turns", "from-now"])
@pytest.mark.parametrize("case", sorted(CASES))
def test_the_in_harness_move_is_refused_under_refuse_and_writes_nothing(env, case, from_now):
    old, new, tags, refusal, words = CASES[case]
    sink = _turns(env, tags)
    ctx = _in_force(env, PROJECT, old)
    _config(env, "refuse")
    before = sink.read_bytes()
    state = commands.run("/alr-tag list", ctx).text
    r = commands.run(f"/alr-tag move {old} {new} turn 1-2{from_now} wrong", ctx)
    assert r.refused == refusal and words in r.text
    assert not r.records and sink.read_bytes() == before
    assert commands.run("/alr-tag list", ctx).text == state


@pytest.mark.parametrize("checks", ["warn", "refuse"])
def test_a_move_to_a_listed_value_says_nothing(env, checks):
    sink = _turns(env, [PROJECT, "task:P-1:a", "client:acme"])
    _in_force(env, PROJECT, "task:P-1:a")
    _config(env, checks)
    code, out, err = _shell("task:P-1:a", "task:P-1:b")
    assert code == 0 and "warning" not in out + err, (out, err)
    ctx = _in_force(env)
    r = commands.run("/alr-tag move client:acme client:acme turn 1 x", ctx)
    assert r.refused is not None                              # the same tag: not a move
    assert sink.exists()


def test_the_readme_says_a_move_applies_the_tag_checks_to_the_new_tag():
    readme = " ".join((ROOT / "README.md").read_text(encoding="utf-8").split())
    assert ("A move checks the NEW tag exactly as `/alr-tag add` does, past turns and "
            "`from-now` alike, in `/alr-tag move` and in `alr tag --move`") in readme
    assert "nothing is written" in readme


def _broken_config(env) -> None:
    path = Path(env["XDG_CONFIG_HOME"]) / "openalr"
    path.mkdir(parents=True, exist_ok=True)
    (path / "config.toml").write_text('tag_checks = "refuse"\nclients = [\n', encoding="utf-8")


@pytest.mark.parametrize("from_now", [False, True], ids=["past-turns", "from-now"])
def test_the_shell_move_is_refused_by_name_when_the_config_cannot_be_read(env, from_now):
    old, new, tags, _code, _words = CASES["client"]
    sink = _turns(env, tags)
    _in_force(env, PROJECT, old)
    _broken_config(env)
    held = {p: p.read_bytes() for p in Path(env["XDG_STATE_HOME"]).rglob("*") if p.is_file()}
    before = sink.read_bytes()
    code, out, err = _shell(old, new, *(["--from-now"] if from_now else []))
    assert code == 1 and out == "", (out, err)
    assert "config_error:" in err and "nothing was written" in err
    assert "Traceback" not in err
    assert sink.read_bytes() == before
    assert {p: p.read_bytes() for p in Path(env["XDG_STATE_HOME"]).rglob("*")
            if p.is_file()} == held


# ---- a plain `alr tag TARGET TAG` (an add) checks the tag as `/alr-tag add` does

def _plain(tag: str, *extra: str) -> tuple[int, str, str]:
    import contextlib

    target = SID if "--session" in extra else f"{SID}:t0001"
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stderr(err):
        code = cli.main(["tag", target, tag, "--reason", "r", *extra], out)
    return code, out.getvalue(), err.getvalue()


PLAIN_FORMS = {"request": [], "session": ["--session"], "turns": ["--session", "--turns", "1-2"]}


@pytest.mark.parametrize("form", sorted(PLAIN_FORMS))
@pytest.mark.parametrize("case", sorted(CASES))
def test_a_plain_shell_add_warns_under_warn(env, case, form):
    _old, new, tags, _code, words = CASES[case]
    sink = _turns(env, tags)
    _config(env, "warn")
    before = sink.read_bytes()
    code, out, err = _plain(new, *PLAIN_FORMS[form])
    assert code == 0, err
    assert _warning(words) in out
    assert sink.read_bytes() != before


@pytest.mark.parametrize("form", sorted(PLAIN_FORMS))
@pytest.mark.parametrize("case", sorted(CASES))
def test_a_plain_shell_add_is_refused_under_refuse_and_writes_nothing(env, case, form):
    _old, new, tags, refusal, words = CASES[case]
    sink = _turns(env, tags)
    _config(env, "refuse")
    before = sink.read_bytes()
    code, out, err = _plain(new, *PLAIN_FORMS[form])
    assert code == 1 and out == "", (out, err)
    assert f"{refusal}: {words}" in err and "nothing was written" in err
    assert sink.read_bytes() == before


@pytest.mark.parametrize("checks", ["warn", "refuse"])
def test_a_plain_shell_add_of_a_listed_value_or_a_free_tag_says_nothing(env, checks):
    sink = _turns(env, [PROJECT])
    _config(env, checks)
    for tag in ("client:acme", "cost_center:cc1", "work_type:build", "task:P-1:b", "sprint-3"):
        code, out, err = _plain(tag)
        assert code == 0 and "warning" not in out + err, (tag, out, err)
    assert sink.exists()


def test_a_plain_shell_add_of_a_key_with_no_list_is_unchecked(env):
    sink = _turns(env, [PROJECT])
    path = Path(env["XDG_CONFIG_HOME"]) / "openalr"
    path.mkdir(parents=True, exist_ok=True)
    (path / "config.toml").write_text('tag_checks = "refuse"\n', encoding="utf-8")
    before = sink.read_bytes()
    code, out, err = _plain("client:anything")
    assert code == 0 and "warning" not in out + err, (out, err)
    assert sink.read_bytes() != before


@pytest.mark.parametrize("form", sorted(PLAIN_FORMS))
def test_a_plain_shell_add_is_refused_by_name_when_the_config_cannot_be_read(env, form):
    sink = _turns(env, [PROJECT])
    _broken_config(env)
    before = sink.read_bytes()
    code, out, err = _plain("client:acme", *PLAIN_FORMS[form])
    assert code == 1 and out == "", (out, err)
    assert "config_error:" in err and "nothing was written" in err and "Traceback" not in err
    assert sink.read_bytes() == before


@pytest.mark.parametrize("config", ["refuse", "broken"])
def test_a_shell_remove_is_never_checked(env, config):
    sink = _turns(env, [PROJECT, "client:bogus"])
    if config == "broken":
        _broken_config(env)
    else:
        _config(env, "refuse")
    before = sink.read_bytes()
    code, out, err = _plain("client:bogus", "--remove")
    assert code == 0 and "warning" not in out + err, (out, err)
    assert sink.read_bytes() != before


def test_the_readme_names_every_form_that_checks_and_the_project_a_task_is_judged_against():
    readme = " ".join((ROOT / "README.md").read_text(encoding="utf-8").split())
    assert ("Every form that adds a tag makes these checks: `/alr-tag add`, `/alr-tag move`, "
            "a plain `alr tag TARGET TAG` (with or without `--session`), and `alr tag --move`; "
            "`alr tag --remove` is never checked") in readme
    assert ("In `/alr-tag add`, `/alr-tag move`, and `alr tag --move --from-now`, that is the "
            "session's project in force. In a plain `alr tag` and in `alr tag --move` without "
            "`--from-now`, it is the one `project:` every targeted turn carries") in readme
    assert ("decides what happens to a value that is none of its key's valid values, in every "
            "form that adds a tag (`/alr-tag add`, `/alr-tag move`, a plain `alr tag`, and "
            "`alr tag --move`; never `--remove`)") in readme
    assert "governs a value on none of" not in readme


def test_the_move_check_comment_names_only_the_modes_tag_checks_has():
    from alr_emit import config

    assert config.TAG_CHECKS == ("warn", "refuse")
    source = (ROOT / "alr_emit" / "commands.py").read_text(encoding="utf-8")
    comment = source.split("The NEW tag is checked as", 1)[1].split("move = write_move", 1)[0]
    assert '"off"' not in comment
    assert '"refuse"' in comment and '"warn"' in comment


def test_the_tag_checks_comment_names_the_four_reserved_keys_it_governs():
    source = (ROOT / "alr_emit" / "config.py").read_text(encoding="utf-8")
    comment = source.split('"tag_checks": "warn"', 1)[0].rsplit('"cost_centers": []', 1)[1]
    for key in ("work_type", "client", "cost_center", "task"):
        assert key in comment, key
    assert "every form that adds a tag" in comment
