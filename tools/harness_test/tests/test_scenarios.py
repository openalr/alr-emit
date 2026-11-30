"""The Claude Code scenarios, run against the fake TUI, which answers with alr's own command code."""

import json
import os
import shutil
import sys
import time
from pathlib import Path

import pytest
from alr_harness_test import alr_assert
from alr_harness_test import scenario as sc
from alr_harness_test.alr_assert import Evidence, Failed, run_check
from alr_harness_test.runner import run_all, run_scenario
from alr_harness_test.sandbox import RunSandbox
from alr_harness_test.scenarios import (
    CLAUDE_CODE_DATA,
    GROK_DATA,
    HERMES_DATA,
    scenarios_for,
)
from alr_harness_test.terminal import REAL_TMUX_ENV, Terminal, TmuxTerminal
from pty_terminal import PtyTerminal

from alr_emit import commands

PROMPT = "fake> "


# ---- data validation (no terminal needed) ----------------------------------

def test_every_scenario_validates_and_ids_are_unique():
    for harness in ("claude-code", "grok", "hermes"):
        loaded = scenarios_for(harness)
        assert [s.id for s in loaded] == [s["id"] for s in CLAUDE_CODE_DATA]
    assert {s.id for s in scenarios_for("claude-code")} == {
        "tag-command-replies", "control-command", "turns-command", "resend-safety"}


def test_claude_code_scenarios_have_steps_and_the_others_are_stubs():
    assert all(s.steps and not s.pending for s in scenarios_for("claude-code"))
    for harness in ("grok", "hermes"):
        assert all(s.pending and not s.steps for s in scenarios_for(harness))
    assert len(GROK_DATA) == len(HERMES_DATA) == len(CLAUDE_CODE_DATA)


def test_scenarios_are_plain_data():
    json.dumps(CLAUDE_CODE_DATA)  # JSON-able, so they can live in a file too


@pytest.mark.parametrize("bad, why", [
    ({"id": "x", "title": "t", "harness": "h", "steps": [{"kind": "dance"}]}, "unknown step kind"),
    ({"id": "x", "title": "t", "harness": "h", "steps": [{"kind": "send", "text": "a\nb"}]}, "no newline"),
    ({"id": "x", "title": "t", "harness": "h", "steps": [{"kind": "send"}]}, "needs text"),
    ({"id": "x", "title": "t", "harness": "h", "steps": [{"kind": "send", "text": "a", "x": 1}]}, "takes no x"),
    ({"id": "x", "title": "t", "harness": "h",
      "steps": [{"kind": "expect_file", "file": "nope", "check": "count"}]}, "unknown file"),
    ({"id": "x", "title": "t", "harness": "h",
      "steps": [{"kind": "expect_file", "file": "records", "check": "nope"}]}, "unknown check"),
    ({"id": "x", "title": "t", "harness": "h", "steps": [{"kind": "expect_screen"}]}, "needs contains"),
    ({"id": "x", "title": "t", "harness": "h"}, "steps or is pending"),
    ({"id": "x", "title": "t", "harness": "h", "pending": True, "steps": [{"kind": "wait", "marker": "m"}]},
     "steps or is pending"),
    ({"title": "t", "harness": "h"}, "lacks id"),
])
def test_malformed_scenario_data_is_refused(bad, why):
    with pytest.raises(sc.ScenarioError, match=why):
        sc.scenario_from_dict(bad)


def test_duplicate_ids_are_refused():
    one = {"id": "x", "title": "t", "harness": "h", "pending": True}
    with pytest.raises(sc.ScenarioError, match="duplicate"):
        sc.load([one, one])


# ---- the assertion module on files -----------------------------------------

def write_rows(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


@pytest.fixture
def evidence(tmp_path):
    box = RunSandbox.create(tmp_path, run_id="r")
    write_rows(box.sink, [{"turn_index": 1, "tags": ["a"]}, {"turn_index": 2, "tags": ["a", "b"]}])
    sess = box.sessions / "claude-code" / "s1"
    write_rows(sess / "changes.jsonl", [{"seq": 1, "effective_from_turn": 1}])
    write_rows(sess / "replies.jsonl", [{"seq": 1, "reply": "alr tags: (none) → a (from turn 1)"},
                                        {"seq": 2, "reply": "line one\nline two"}])
    return Evidence(box)


def test_checks_pass_on_matching_files(evidence):
    run_check(evidence, "records", "count", {"n": 2})
    run_check(evidence, "records", "sequence", {"field": "turn_index", "values": [1, 2]})
    run_check(evidence, "records", "field_equals", {"index": -1, "field": "tags", "value": ["a", "b"]})
    run_check(evidence, "changes", "count", {"n": 1})
    run_check(evidence, "replies", "field_startswith", {"index": 0, "field": "reply", "prefix": "alr tags:"})
    run_check(evidence, "replies", "field_contains", {"index": 0, "field": "reply", "text": "→"})
    run_check(evidence, "replies", "count_at_least", {"n": 1})


@pytest.mark.parametrize("which, check, args, reason", [
    ("records", "count", {"n": 3}, "records: expected 3, found 2"),
    ("records", "sequence", {"field": "turn_index", "values": [1]}, "expected [1], found [1, 2]"),
    ("changes", "field_equals", {"index": 0, "field": "effective_from_turn", "value": 2},
     "expected 2, found 1"),
    ("changes", "field_equals", {"index": 5, "field": "seq", "value": 1}, "no row at 5"),
    ("replies", "field_startswith", {"index": 0, "field": "reply", "prefix": "nope"}, "to start with 'nope'"),
    ("replies", "field_contains", {"index": 0, "field": "missing", "text": "x"}, "found None"),
])
def test_a_failed_check_gives_a_short_reason(evidence, which, check, args, reason):
    with pytest.raises(Failed) as err:
        run_check(evidence, which, check, args)
    assert reason in str(err.value) and len(str(err.value)) < 120


def test_missing_files_are_no_rows_and_a_bad_line_is_a_failure(evidence, tmp_path):
    empty = Evidence(RunSandbox.create(tmp_path, run_id="empty"))
    assert empty.records() == [] and empty.changes() == [] and empty.replies() == []
    run_check(empty, "changes", "count", {"n": 0})
    evidence.box.sink.write_text("{not json}\n", encoding="utf-8")
    with pytest.raises(Failed, match="line 1 is not JSON"):
        evidence.records()
    with pytest.raises(ValueError, match="unknown file"):
        evidence.rows("nope")
    with pytest.raises(ValueError, match="unknown check"):
        run_check(evidence, "records", "nope", {})


def test_the_reply_cross_check_ignores_wrapping_and_catches_a_difference(evidence):
    alr_assert.reply_on_screen(evidence, "banner\nline one\nline two\nfake> ", "last")
    with pytest.raises(Failed, match="screen lacks"):
        alr_assert.reply_on_screen(evidence, "banner\nline one\nfake> ", "last")
    alr_assert.reply_on_screen(evidence, "alr tags: (none) → a (from turn 1)", 0)


def alr_reply(tmp_path, prompt):
    """What alr itself shows and journals for ``prompt``, in a session under tmp_path."""
    env = {"ALR_EMIT_HOME": str(tmp_path / "alr"), "ALR_EMIT_SINK": str(tmp_path / "records.jsonl"),
           "XDG_CONFIG_HOME": str(tmp_path / "cfg"), "XDG_STATE_HOME": str(tmp_path / "state"),
           "HOME": str(tmp_path / "home")}
    ctx = commands.Context(harness="claude-code", session_id="s1", env=env, cwd=str(tmp_path))
    return commands.run(prompt, ctx)


def one_reply(tmp_path, reply):
    box = RunSandbox.create(tmp_path, run_id="one")
    write_rows(box.sessions / "claude-code" / "s1" / "replies.jsonl", [{"seq": 1, "reply": reply}])
    return Evidence(box)


def test_a_refusal_is_cross_checked_on_what_alr_both_journals_and_shows(tmp_path):
    result = alr_reply(tmp_path, "/alr-tag add café")
    assert result.refused and result.journal != result.text  # the journal leaves the detail out
    evidence = one_reply(tmp_path, result.journal)
    alr_assert.reply_on_screen(evidence, f"/alr-tag add café\n{result.text}\nfake> ")
    with pytest.raises(Failed, match="screen lacks"):
        alr_assert.reply_on_screen(evidence, result.text.replace("invalid_tag", "usage") + "\nfake> ")
    with pytest.raises(Failed, match="screen lacks"):
        alr_assert.reply_on_screen(evidence, result.text.replace("; nothing changed", "") + "\nfake> ")


def test_a_value_alr_journals_as_a_token_matches_its_characters_on_screen(tmp_path):
    shown = "alr tags: unchanged (café)"
    evidence = one_reply(tmp_path, "alr tags: unchanged (caf?)")
    alr_assert.reply_on_screen(evidence, shown)
    with pytest.raises(Failed, match="screen lacks"):
        alr_assert.reply_on_screen(evidence, "alr tags: unchanged (cafe!)")


# ---- the scenarios against the fake TUI ------------------------------------

@pytest.fixture(params=["pty", "tmux"])
def factory(request, fake_tui, tmp_path_factory):
    """The scenarios run on both backends. The tmux one skips, with the reason,
    unless ALR_HARNESS_REAL_TMUX=1 is set and tmux answers the probe."""
    if request.param == "tmux":
        request.getfixturevalue("require_tmux")
    made = []

    def make_box(name):
        return RunSandbox.create(tmp_path_factory.mktemp("runs"), run_id=name)

    def make_terminal(box):
        env = box.env({"PATH": os.environ.get("PATH", "")})
        env["FAKE_HARNESS"] = "claude-code"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        if request.param == "pty":
            term = PtyTerminal([sys.executable, str(fake_tui)], env={**os.environ, **env, "TERM": "xterm"},
                               cwd=box.work, out_dir=box.out)
            made.append(term)
            return term
        term = TmuxTerminal([sys.executable, str(fake_tui)], socket_path=box.socket_path(), cwd=box.work,
                            env=env, out_dir=box.out)
        made.append(box.socket_path())
        return term

    return make_box, make_terminal, made


def test_the_backend_fixture_says_when_the_tmux_backend_runs():
    doc = factory.__doc__ or ""
    assert f"unless {REAL_TMUX_ENV}=1 is set" in " ".join(doc.split())
    assert "cannot show a screen" not in doc


def assert_cleaned_up(made):
    """Every terminal the run made is gone: no process (pty) or no socket file (tmux)."""
    for item in made:
        if hasattr(item, "proc"):
            assert item.proc.poll() is not None
        else:
            assert not item.exists()


def test_all_claude_code_scenarios_pass_against_the_fake(factory):
    make_box, make_terminal, made = factory
    results = run_all(scenarios_for("claude-code"), make_box, make_terminal, PROMPT)
    assert [(r.id, r.status, r.reason) for r in results] == [
        (s["id"], "pass", "") for s in CLAUDE_CODE_DATA]
    assert made
    assert_cleaned_up(made)


def test_stub_scenarios_are_reported_as_not_run(factory):
    make_box, make_terminal, made = factory
    results = run_all(scenarios_for("grok"), make_box, make_terminal, PROMPT)
    assert {r.status for r in results} == {"not_run"} and not made


def test_a_wrong_expectation_fails_with_the_step_and_a_saved_screen(factory, tmp_path):
    make_box, make_terminal, made = factory
    bad = sc.scenario_from_dict({
        "id": "wrong", "title": "t", "harness": "claude-code",
        "steps": [{"kind": "send", "text": "/alr-tag add one"}, {"kind": "wait", "marker": "@prompt"},
                  {"kind": "expect_file", "file": "changes", "check": "count", "args": {"n": 2}, "timeout": 0.5}]})
    [r] = run_all([bad], make_box, make_terminal, PROMPT)
    assert r.status == "fail" and r.reason == "step 3: changes: expected 2, found 1"
    assert "alr tags:" in Path(r.screen).read_text(encoding="utf-8")
    assert_cleaned_up(made)


class ScriptedTerminal(Terminal):
    """A terminal whose screen is a fixed script: each read shows the next
    text, the last one repeating. It counts its reads."""

    def __init__(self, *screens):
        self.screens = list(screens)
        self.reads = 0
        self.killed = False

    def send_literal(self, text):
        pass

    def send_enter(self):
        pass

    def paste(self, text):
        pass

    def screen(self):
        self.reads += 1
        return self.screens[min(self.reads, len(self.screens)) - 1]

    def wait_idle(self, marker, stable_for=1.0, timeout=30.0):
        return self.screen()

    def kill(self):
        self.killed = True


def run_screen_check(tmp_path, step, *screens):
    """Run a one-step scenario through run_all on a scripted terminal, with a
    journalled reply that the screen never shows."""
    terms = []

    def make_box(name):
        box = RunSandbox.create(tmp_path / "runs", run_id=name)
        write_rows(box.sessions / "claude-code" / "s1" / "replies.jsonl",
                   [{"seq": 1, "reply": "alr tags: one → one, two (from turn 2)"}])
        return box

    def make_terminal(box):
        terms.append(ScriptedTerminal(*screens))
        return terms[-1]

    scenario = sc.scenario_from_dict({"id": "screen", "title": "t", "harness": "claude-code",
                                      "steps": [{"kind": "send", "text": "/alr-tag add two"}, step]})
    started = time.monotonic()
    [r] = run_all([scenario], make_box, make_terminal, PROMPT)
    return r, time.monotonic() - started, terms[0]


@pytest.mark.parametrize("step, reason", [
    ({"kind": "expect_screen", "matches_reply": "last", "timeout": 0.6},
     "step 2: screen lacks the journalled line 'alr tags: one → one, two (from turn 2)'"),
    ({"kind": "expect_screen", "contains": "two (from turn 2)", "timeout": 0.6},
     "step 2: screen lacks 'two (from turn 2)'"),
], ids=["matches_reply", "contains"])
def test_a_screen_check_that_never_holds_fails_at_its_timeout_with_a_saved_screen(tmp_path, step, reason):
    shown = "fake> /alr-tag add two\nsomething else\nfake> "
    r, elapsed, term = run_screen_check(tmp_path, step, shown)
    assert (r.status, r.reason) == ("fail", reason)
    assert elapsed >= 0.6 and term.reads > 2  # it kept reading until its deadline
    assert Path(r.screen).read_text(encoding="utf-8") == shown + "\n"
    assert term.killed


@pytest.mark.parametrize("step", [
    {"kind": "expect_screen", "matches_reply": "last", "timeout": 5},
    {"kind": "expect_screen", "contains": "two (from turn 2)", "timeout": 5},
], ids=["matches_reply", "contains"])
def test_a_screen_check_passes_once_the_reply_appears(tmp_path, step):
    late = "fake> /alr-tag add two\nalr tags: one → one, two (from turn 2)\nfake> "
    r, _elapsed, term = run_screen_check(tmp_path, step, "fake> ", "fake> /alr-tag add two", late)
    assert (r.status, r.reason) == ("pass", "")
    assert term.reads >= 3


def test_a_wait_that_never_settles_fails_loudly(factory):
    make_box, make_terminal, _made = factory
    bad = sc.scenario_from_dict({
        "id": "stuck", "title": "t", "harness": "claude-code",
        "steps": [{"kind": "wait", "marker": "never shown", "timeout": 1.0, "stable_for": 0.2}]})
    [r] = run_all([bad], make_box, make_terminal, PROMPT)
    assert r.status == "fail" and r.reason == "step 1: screen did not settle" and r.screen


def test_a_resend_of_a_changed_command_would_be_caught(factory):
    """The resend scenario expects ONE change; a harness that writes two fails it."""
    make_box, make_terminal, _made = factory
    twice = sc.scenario_from_dict({
        "id": "twice", "title": "t", "harness": "claude-code",
        "steps": [{"kind": "send", "text": "/alr-tag add a"}, {"kind": "wait", "marker": "@prompt"},
                  {"kind": "send", "text": "/alr-tag rm a"}, {"kind": "wait", "marker": "@prompt"},
                  {"kind": "expect_file", "file": "changes", "check": "count", "args": {"n": 1}, "timeout": 0.5}]})
    [r] = run_all([twice], make_box, make_terminal, PROMPT)
    assert r.status == "fail" and "expected 1, found 2" in r.reason


def test_a_scenario_reply_that_drifts_from_alr_wording_fails(fake_tui, tmp_path):
    """The fake answers with alr's own code, so the scenario data is checked
    against alr's wording: in a copy of alr_emit whose start reply says
    something else, the control scenario fails at that reply."""
    alt = tmp_path / "alt"
    shutil.copytree(Path(commands.__file__).parent, alt / "alr_emit",
                    ignore=shutil.ignore_patterns("__pycache__"))
    source = alt / "alr_emit" / "commands.py"
    text = source.read_text(encoding="utf-8")
    said = 'f"alr: {word} from turn'
    assert text.count(said) == 2  # the reply shown and the reply journalled
    source.write_text(text.replace(said, 'f"alr: {word} since turn'), encoding="utf-8")
    runs = tmp_path / "runs"
    runs.mkdir()
    made = []

    def make_terminal(box):
        env = {**os.environ, **box.env({"PATH": os.environ.get("PATH", "")}), "TERM": "xterm",
               "PYTHONPATH": str(alt), "PYTHONDONTWRITEBYTECODE": "1"}
        made.append(PtyTerminal([sys.executable, str(fake_tui)], env=env, cwd=box.work, out_dir=box.out))
        return made[-1]

    control = [s for s in scenarios_for("claude-code") if s.id == "control-command"]
    [r] = run_all(control, lambda name: RunSandbox.create(runs, run_id=name), make_terminal, PROMPT)
    assert r.status == "fail", r
    assert "expected to start with 'alr: emitting from turn 1'" in r.reason
    assert "since turn" in Path(r.screen).read_text(encoding="utf-8")
    assert_cleaned_up(made)


def test_run_scenario_pending_needs_no_terminal(tmp_path):
    [s] = [x for x in scenarios_for("hermes")][:1]
    r = run_scenario(s, None, None, PROMPT)
    assert (r.status, r.reason) == ("not_run", "not written yet")
