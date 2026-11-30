import builtins
import io
import os
import shlex
import stat
import sys
from pathlib import Path

import pytest
from alr_harness_test import cli
from alr_harness_test import scenario as sc
from alr_harness_test.alr_assert import Evidence
from alr_harness_test.harness import PROFILES, ProbeError, probe_version, start_command
from alr_harness_test.runner import run_all, run_step
from alr_harness_test.sandbox import RunSandbox
from alr_harness_test.terminal import REAL_TMUX_ENV, Terminal, TerminalError
from pty_terminal import PtyTerminal

REPO = Path(__file__).resolve().parents[3]


def call(argv, **kw):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(argv, out=out, err=err, **kw)
    return code, out.getvalue(), err.getvalue()


def fake_binary(directory: Path, name: str, body: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


@pytest.fixture
def fake_claude(tmp_path, fake_tui):
    """A fake ``claude`` first on PATH: prints a version, or runs the fake TUI."""
    bin_dir = tmp_path / "bin"
    fake_binary(bin_dir, "claude",
                f'if [ "$1" = "--version" ]; then echo "2.1.999 (Claude Code)"; exit 0; fi\n'
                f'exec "{sys.executable}" "{fake_tui}"\n')
    return {"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp_path / "nohome"), "PYTHONDONTWRITEBYTECODE": "1"}


# ---- refusal and dry run ----------------------------------------------------

def test_run_refuses_without_live_or_dry_run_and_starts_nothing(tmp_path):
    code, out, err = call(["run", "--harness", "claude-code", "--runs-dir", str(tmp_path / "runs")])
    assert code == 2 and "--live" in err and "--dry-run" in err and out == ""
    assert not (tmp_path / "runs").exists()


def test_the_dry_run_prints_the_plan_and_the_exact_commands_and_starts_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr("subprocess.run", lambda *a, **k: pytest.fail("a dry run starts nothing"))
    monkeypatch.setattr("subprocess.Popen", lambda *a, **k: pytest.fail("a dry run starts nothing"))
    runs = tmp_path / "runs"
    code, out, err = call(["run", "--harness", "claude-code", "--dry-run", "--runs-dir", str(runs)])
    assert code == 0 and err == "" and not runs.exists()
    assert "version probe: claude --version   (live only)" in out
    assert "$ tmux -u -f /dev/null -S '<run dir>/t.sock' new-session -d -s '<session>' -x 200 -y 50" in out
    assert "ALR_EMIT_HOME=<run dir>/home" in out and "ALR_EMIT_SINK=<run dir>/records.jsonl" in out
    for sid in ("tag-command-replies", "control-command", "turns-command", "resend-safety"):
        assert f"scenario {sid}:" in out
    # a send is two separate calls: literal text, then Enter
    sock = "tmux -u -f /dev/null -S '<run dir>/t.sock'"
    assert f"$ {sock} send-keys -t '<session>' -l -- '/alr-tag add team:alpha review'" in out
    assert f"$ {sock} send-keys -t '<session>' Enter" in out
    assert f"$ {sock} kill-server" in out
    assert "read replies under the run directory" not in out and "no tmux call: reads replies" in out
    assert "paste-buffer" not in out
    assert "/alr-tag add café" in out


def test_the_dry_run_prints_exactly_the_argv_a_live_run_sends(fake_tmux, tmp_path_factory):
    """The plan's tmux lines, for a given run directory and session, equal the
    calls the real backend makes through the runner, in order: the start, the
    ready wait's screen read, each step, and the kill."""
    box = RunSandbox.create(tmp_path_factory.mktemp("d"), run_id="r")
    scenario = sc.scenario_from_dict({"id": "argv", "title": "t", "harness": "claude-code", "steps": [
        {"kind": "send", "text": "/alr-tag add a"},
        {"kind": "wait", "marker": "@prompt"},
        {"kind": "paste", "text": "one\ntwo"},
        {"kind": "expect_file", "file": "replies", "check": "count", "args": {"n": 0}},
        {"kind": "expect_screen", "contains": "fake>"}]})
    env = {"PATH": "/bin", "XDG_DATA_HOME": "/data", "ALR_TAGS": "dropped", "FAKE_TMUX_DIR": str(fake_tmux.state)}
    exe = str(fake_tmux.exe)
    plan = cli.plan_lines([scenario], "claude-code", "fake> ", env=env, tmux=exe, run=str(box.root),
                          session="S")
    printed = [line.strip()[2:] for line in plan if line.strip().startswith("$ ")]

    term = cli._tmux_factory(exe)(box, box.env(env), start_command(PROFILES["claude-code"]), "fake> ")
    term.screen()  # the ready wait reads the screen (until idle)
    evidence = Evidence(box)
    for step in scenario.steps:
        if step.kind == "wait":
            term.screen()  # a wait reads the screen until it is idle
        else:
            run_step(step, term, evidence, "fake> ")
    term.kill()
    real = [shlex.join([exe, *(a.replace(term._session, "S") for a in argv)]) for argv in fake_tmux.calls()]
    assert printed == real
    assert any("S-buf" in line for line in printed)


def test_the_dry_run_shows_stubs_and_honours_scenario_selection():
    code, out, err = call(["run", "--harness", "grok", "--dry-run"])
    assert code == 0 and "not written yet" in out
    code, out, err = call(["run", "--harness", "claude-code", "--dry-run", "--scenario", "resend-safety"])
    assert "scenario resend-safety:" in out and "scenario control-command:" not in out
    code, out, err = call(["run", "--harness", "claude-code", "--dry-run", "--scenario", "nope"])
    assert code == 2 and "unknown scenario: nope" in err


def test_dry_run_wins_over_live(monkeypatch):
    monkeypatch.setattr("subprocess.run", lambda *a, **k: pytest.fail("started something"))
    code, out, _err = call(["run", "--harness", "claude-code", "--live", "--dry-run"])
    assert code == 0 and "scenario tag-command-replies" in out


def test_an_unknown_harness_is_a_usage_error():
    code, _out, _err = call(["run", "--harness", "nope", "--dry-run"])
    assert code == 2


# ---- the version probe against a fake binary --------------------------------

def test_the_version_probe_reads_a_fake_binary_first_on_path(tmp_path, fake_claude):
    assert probe_version(PROFILES["claude-code"], fake_claude) == "2.1.999"


def test_the_version_probe_reports_a_missing_or_silent_binary(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(ProbeError, match="not on PATH"):
        probe_version(PROFILES["grok"], {"PATH": str(empty)})
    fake_binary(empty, "grok", "exit 3\n")
    with pytest.raises(ProbeError, match="no version"):
        probe_version(PROFILES["grok"], {"PATH": str(empty)})


def test_a_live_run_with_no_binary_stops_before_creating_anything(tmp_path):
    runs = tmp_path / "runs"
    code, _out, err = call(["run", "--harness", "claude-code", "--live", "--runs-dir", str(runs)],
                          env={"PATH": str(tmp_path / "nothing"), REAL_TMUX_ENV: "1"})
    assert code == 2 and "version probe failed" in err and not runs.exists()


# ---- the live path end to end, on the fake binary and a pty -----------------

def pty_factory(box, env, command, marker):
    return PtyTerminal(command, env={**env, "TERM": "xterm"}, cwd=box.work, out_dir=box.out)


def test_a_live_run_on_a_fake_binary_writes_results_and_the_table(tmp_path, fake_claude):
    runs = tmp_path / "runs"
    env = {**fake_claude, "ALR_TAGS": "inherited-and-dropped"}
    code, out, err = call(["run", "--harness", "claude-code", "--live", "--runs-dir", str(runs),
                           "--machine", "linux-host", "--marker", "fake> "], env=env, factory=pty_factory)
    assert code == 0, (out, err)
    assert out.splitlines()[0].startswith("| Machine | Harness (version) | tag-command-replies |")
    assert "| linux-host | Claude Code (2.1.999) | pass | pass | pass | pass |" in out
    [result] = list(runs.glob("*-result.json"))
    assert result.read_text(encoding="utf-8").count('"status": "pass"') == 4
    # four fresh run directories, each holding its own evidence
    dirs = sorted(p for p in runs.iterdir() if p.is_dir())
    assert len(dirs) == 4 and all((d / "home").is_dir() for d in dirs)
    assert (dirs[0] / "home" / "state" / "sessions").is_dir()
    # a second command with the same arguments reproduces the table from the file
    code2, out2, _ = call(["table", str(result)])
    assert code2 == 0 and out2 == out.split("result: ")[0].rstrip("\n") + "\n"


# Built by joining so this file does not itself spell a harness directory.
HARNESS_DIRS = tuple("." + n for n in ("claude", "grok", "hermes"))


def spy_on_file_access(monkeypatch) -> list[str]:
    """Record the path of every open, read, write and listing made through
    the routes Python offers for them, as full paths."""
    seen: list[str] = []

    def note(path):
        if isinstance(path, (str, bytes, os.PathLike)):
            seen.append(os.path.abspath(os.fsdecode(os.fspath(path))))

    for owner, name in ((builtins, "open"), (io, "open"), (os, "open"), (os, "listdir"), (os, "scandir")):
        real = getattr(owner, name)

        def spy(path=".", *a, _real=real, **k):
            note(path)
            return _real(path, *a, **k)

        monkeypatch.setattr(owner, name, spy)
    for name in ("open", "read_text", "read_bytes", "write_text", "write_bytes"):
        real = getattr(Path, name)

        def method_spy(self, *a, _real=real, **k):
            note(self)
            return _real(self, *a, **k)

        monkeypatch.setattr(Path, name, method_spy)
    return seen


def tree(root: Path) -> set[Path]:
    return set(root.rglob("*"))


def test_the_live_path_touches_no_harness_directory_and_creates_nothing_outside_its_runs(
        tmp_path, fake_claude, monkeypatch):
    """The real run path (cli.main, then run_all) on the fake binary and a pty,
    with HOME pointing at a home that holds each harness's directory and a
    config file in it: none of it is opened, read, listed or written, and
    nothing appears outside the runs directory."""
    home = tmp_path / "home"
    for d in HARNESS_DIRS:
        (home / d).mkdir(parents=True)
        (home / d / "settings.json").write_text("{}", encoding="utf-8")
    for var in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(var, str(home))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    runs = tmp_path / "runs"
    env = {**fake_claude, "HOME": str(home)}
    before = tree(tmp_path)
    seen = spy_on_file_access(monkeypatch)
    code, out, err = call(["run", "--harness", "claude-code", "--live", "--runs-dir", str(runs),
                           "--machine", "linux-host", "--marker", "fake> "], env=env, factory=pty_factory)
    monkeypatch.undo()
    assert code == 0, (out, err)
    assert seen, "the spy saw no file access at all"
    harness_dirs = [str(home / d) for d in HARNESS_DIRS]
    assert not [p for p in seen if any(p == d or p.startswith(d + os.sep) for d in harness_dirs)]
    assert not [p for p in seen if p.startswith(str(home) + os.sep)]
    created = tree(tmp_path) - before
    assert created and all(runs == p or runs in p.parents for p in created), sorted(created - tree(runs))
    run_dirs = [p for p in runs.iterdir() if p.is_dir()]
    assert len(run_dirs) == 4
    assert {p for p in runs.iterdir()} - set(run_dirs) == set(runs.glob("*-result.json"))


def test_a_live_run_whose_harness_never_shows_its_prompt_fails_and_exits_one(tmp_path, fake_claude):
    code, out, _err = call(["run", "--harness", "claude-code", "--live", "--runs-dir", str(tmp_path / "r"),
                            "--machine", "linux-host", "--marker", "never shown", "--ready-timeout", "1",
                            "--scenario", "resend-safety"], env=fake_claude, factory=pty_factory)
    assert code == 1
    assert "harness never showed its prompt" in out


def test_a_live_run_refuses_when_tmux_does_not_answer(tmp_path, fake_claude):
    fake_tmux = fake_binary(tmp_path / "tb", "tmux", "echo no >&2; exit 1\n")
    code, _out, err = call(["run", "--harness", "claude-code", "--live", "--runs-dir", str(tmp_path / "r"),
                           "--tmux", str(fake_tmux)], env={**fake_claude, REAL_TMUX_ENV: "1"})
    assert code == 2 and "tmux is not usable here" in err


def test_a_live_run_on_tmux_refuses_unless_real_tmux_is_turned_on(tmp_path, fake_claude):
    called = tmp_path / "tmux-ran"
    fake_tmux = fake_binary(tmp_path / "tb", "tmux", f'touch "{called}"\n')
    code, _out, err = call(["run", "--harness", "claude-code", "--live", "--runs-dir", str(tmp_path / "r"),
                           "--tmux", str(fake_tmux)], env=fake_claude)
    assert code == 2 and f"set {REAL_TMUX_ENV}=1" in err
    assert not called.exists() and not (tmp_path / "r").exists()


# ---- a terminal that fails is one failed scenario, not a lost run --------------

class ScriptedTerminal(Terminal):
    """Shows a prompt; ``wait_error`` makes reading the screen fail while waiting
    for it, ``kill_error`` makes the kill fail."""

    def __init__(self, wait_error=None, kill_error=None):
        self.wait_error = wait_error
        self.kill_error = kill_error
        self.killed = False

    def send_literal(self, text): pass
    def send_enter(self): pass
    def paste(self, text): pass
    def screen(self): return "prompt> "
    def kill(self):
        self.killed = True
        if self.kill_error is not None:
            raise self.kill_error

    def wait_idle(self, marker, stable_for=1.0, timeout=30.0):
        if self.wait_error is not None:
            raise self.wait_error
        return "prompt> "


def plain_scenario(sid):
    return sc.scenario_from_dict({"id": sid, "title": sid, "harness": "claude-code",
                                  "steps": [{"kind": "send", "text": "x"}]})


def test_a_terminal_error_at_start_or_ready_wait_fails_that_scenario_and_the_rest_run(tmp_path):
    runs = tmp_path / "runs"
    runs.mkdir()
    terms = {}

    def make_terminal(box):
        name = box.root.name
        if name == "start":
            raise TerminalError("tmux new-session failed (1): no server")
        terms[name] = ScriptedTerminal(TerminalError("tmux capture-pane failed: server exited")
                                       if name == "ready" else None)
        return terms[name]

    results = run_all([plain_scenario(s) for s in ("start", "ready", "fine")],
                      lambda n: RunSandbox.create(runs, run_id=n), make_terminal, "prompt> ")
    assert [(r.id, r.status) for r in results] == [("start", "fail"), ("ready", "fail"), ("fine", "pass")]
    assert results[0].reason == "the terminal did not start: tmux new-session failed (1): no server"
    assert results[1].reason == "waiting for the prompt: tmux capture-pane failed: server exited"
    assert terms["ready"].killed and terms["fine"].killed


def test_a_server_that_survives_its_kill_is_reported_in_the_results(tmp_path):
    runs = tmp_path / "runs"
    runs.mkdir()
    survivor = TerminalError("tmux kill-server failed (exit 1: kill failed); the server on /x.sock may still be running")
    made = []

    def make_terminal(box):
        made.append(ScriptedTerminal(kill_error=survivor if box.root.name == "survives" else None))
        return made[-1]

    results = run_all([plain_scenario(s) for s in ("survives", "next")],
                      lambda n: RunSandbox.create(runs, run_id=n), make_terminal, "prompt> ")
    assert [(r.id, r.status) for r in results] == [("survives", "fail"), ("next", "pass")]
    assert results[0].reason == f"server not stopped: {survivor}"
    assert all(t.killed for t in made)


def test_a_live_run_whose_terminal_never_starts_still_writes_its_result(tmp_path, fake_claude):
    def broken(box, env, command, marker):
        raise TerminalError("tmux new-session failed (1): no server")

    runs = tmp_path / "runs"
    code, out, err = call(["run", "--harness", "claude-code", "--live", "--runs-dir", str(runs),
                           "--machine", "linux-host", "--marker", "fake> "], env=fake_claude, factory=broken)
    assert code == 1 and err == "", err
    [result] = list(runs.glob("*-result.json"))
    assert result.read_text(encoding="utf-8").count("the terminal did not start") == 4
    assert "the terminal did not start" in out


# ---- user-config contract at run time ---------------------------------------

class TouchingTerminal(Terminal):
    """Changes a config file when Enter is sent, like a step that edits user config."""

    def __init__(self, path: Path):
        self.path = path
        self.killed = False

    def send_literal(self, text): pass
    def send_enter(self): self.path.write_text("changed by the step", encoding="utf-8")
    def paste(self, text): pass
    def screen(self): return "prompt> "
    def wait_idle(self, marker, stable_for=1.0, timeout=30.0): return "prompt> "
    def kill(self): self.killed = True


def touching_scenario(path: Path) -> sc.Scenario:
    return sc.scenario_from_dict({
        "id": "touches", "title": "t", "harness": "claude-code", "touches_user_config": [str(path)],
        "steps": [{"kind": "send", "text": "x"}]})


def test_a_scenario_that_changes_user_config_is_refused_without_the_flag(tmp_path):
    cfg = tmp_path / "fake" / "settings.json"
    cfg.parent.mkdir()
    cfg.write_text("original", encoding="utf-8")
    made = []
    [r] = run_all([touching_scenario(cfg)], lambda n: RunSandbox.create(tmp_path / "runs" if (tmp_path / "runs").mkdir() is None else tmp_path, run_id=n),
                  lambda box: made.append(1) or TouchingTerminal(cfg), "prompt> ")
    assert (r.status, r.reason) == ("fail", "needs --allow-user-config")
    assert cfg.read_text(encoding="utf-8") == "original" and not made


def test_with_the_flag_the_step_runs_and_the_file_is_restored_byte_for_byte(tmp_path):
    cfg = tmp_path / "fake" / "settings.json"
    cfg.parent.mkdir()
    cfg.write_bytes(b"original\r\n\xff")
    terms = []
    runs = tmp_path / "runs"
    runs.mkdir()
    [r] = run_all([touching_scenario(cfg)], lambda n: RunSandbox.create(runs, run_id=n),
                  lambda box: terms.append(TouchingTerminal(cfg)) or terms[-1], "prompt> ",
                  allow_user_config=True)
    assert r.status == "pass" and terms[0].killed
    assert cfg.read_bytes() == b"original\r\n\xff"
    assert (runs / "touches" / "out" / "user-config-backup" / "0.bak").read_bytes() == b"original\r\n\xff"


def test_the_cli_refuses_a_user_config_scenario_before_starting_anything(tmp_path, fake_claude, monkeypatch):
    cfg = tmp_path / "settings.json"
    cfg.write_text("original", encoding="utf-8")
    monkeypatch.setattr(cli, "scenarios_for", lambda h: [touching_scenario(cfg)])
    code, _out, err = call(["run", "--harness", "claude-code", "--live", "--runs-dir", str(tmp_path / "r")],
                          env=fake_claude)
    assert code == 2 and "--allow-user-config" in err and not (tmp_path / "r").exists()


# ---- the Makefile target ----------------------------------------------------

def test_the_make_target_needs_a_harness_and_passes_live_explicitly():
    text = (REPO / "Makefile").read_text(encoding="utf-8")
    assert "live-harness-test:" in text
    assert "run --live --harness $(HARNESS)" in text
    assert 'test -n "$(HARNESS)"' in text
    # no other target starts a harness
    assert text.count("--live") == 1 and os.path.exists(REPO / "Makefile")


def test_the_make_target_help_says_real_tmux_must_be_turned_on():
    text = (REPO / "Makefile").read_text(encoding="utf-8")
    help_text = " ".join(line.lstrip("# ") for line in text.split("\n.PHONY")[0].splitlines())
    assert f"{REAL_TMUX_ENV}=1 make live-harness-test" in help_text
    assert f"{REAL_TMUX_ENV}=1 turns on real tmux" in help_text
    assert "Without it the run refuses before starting anything" in help_text
