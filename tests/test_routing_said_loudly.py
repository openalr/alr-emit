"""A route from a project file is said loudly: ``alr check`` and
``/alr-ctl config`` name each routed value's file, its hash and the user rule
that let it in; every refusal is listed with its reason; the first turn of a
session in that repository carries one notice line, once.

Everything runs in-process on synthetic homes and repositories under the
test's own directory; no address is ever dialled (no transmitter exists)."""

from __future__ import annotations

import io
import os
import re
from pathlib import Path
from typing import NamedTuple

import pytest

from alr_emit import commands as cmd
from alr_emit import config as cf
from alr_emit import sink
from alr_emit.adapters import hermes
from alr_emit.viewer import cli as viewer_cli

S = "5e551011-0000-4000-8000-0000000000f7"
DEST = "syslog+tls://log.corp.invalid:6514"
DEST_PATTERN = "syslog+tls://*.corp.invalid:6514"
ADAPTERS = Path(sink.__file__).parent / "adapters"


@pytest.fixture(params=["this python", "stdlib-free reader"])
def reader(request, monkeypatch):
    """Each test twice: with this interpreter's TOML reader, and with the
    stdlib-free reader Python 3.10 uses (forced here on any Python)."""
    if request.param == "stdlib-free reader":
        monkeypatch.setattr(cf, "_tomllib", None)
    return request.param


class Where(NamedTuple):
    env: dict[str, str]
    clone: Path
    user: Path
    proj: Path
    tmp: Path


@pytest.fixture
def where(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    env = {"HOME": str(home), "XDG_CONFIG_HOME": str(tmp_path / "cfg"),
           "XDG_STATE_HOME": str(tmp_path / "state"), "ALR_EMIT_HOME": str(tmp_path / "emit")}
    for name in list(os.environ):
        if name.startswith("ALR_"):
            monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    clone = tmp_path / "clone"
    (clone / ".git").mkdir(parents=True)
    (clone / ".alr").mkdir()
    proj = clone / ".alr" / "config.toml"
    user = Path(env["XDG_CONFIG_HOME"]) / "openalr" / "config.toml"
    user.parent.mkdir(parents=True)
    (tmp_path / "srv" / "alr" / "team").mkdir(parents=True)
    monkeypatch.chdir(clone)
    sink._SESSION_NOTED.clear()
    return Where(env, clone, user, proj.resolve(), tmp_path.resolve())


ROUTE_ALL = ('[routing]\nlog_dir = "from_project_file"\ntransmit = "from_project_file"\n'
             'destination = "from_project_file"\n')


def _alr(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    return viewer_cli.main(list(argv), out=out), out.getvalue()


def _setup(where: Where, user_body: str, proj_body: str, *, trust: bool = True) -> cf.Config:
    where.user.write_bytes(user_body.encode())
    where.proj.write_bytes(proj_body.encode())
    if trust:
        assert _alr("trust", "--yes")[0] == 0
    return cf.load_config(where.clone, where.env)


def _limits(where: Where) -> str:
    return (f'allow_destinations = ["{DEST_PATTERN}"]\n'
            f"allow_log_dirs = ['{where.tmp / 'srv' / 'alr' / '*'}']\n")


def _routed(where: Where) -> cf.Config:
    team = where.tmp / "srv" / "alr" / "team"
    return _setup(where, ROUTE_ALL + _limits(where),
                  f"log_dir = '{team}'\ntransmit = true\ndestination = \"{DEST}\"\n")


def _ctx(where: Where) -> cmd.Context:
    return cmd.Context(harness="grok-cli", session_id=S, env=dict(where.env),
                       cwd=str(where.clone), who="tester")


def _sha16(where: Where) -> str:
    return cf.file_sha256(where.proj.read_bytes())[:16]


# ----------------------------------------------------- alr check and /alr-ctl config

def test_alr_check_names_each_routed_value_its_file_hash_and_rule(where, reader):
    _routed(where)
    team = where.tmp / "srv" / "alr" / "team"
    lines = viewer_cli._config_refused_lines()
    head = f"from {where.proj} (trusted, sha256 {_sha16(where)}); allowed by "
    # the product shows a routed value repr'd (doubled backslashes on Windows) and
    # the rule's pattern as the user wrote it
    pattern = where.tmp / "srv" / "alr" / "*"
    assert (f"config: log_dir = {str(team)!r}  ({head}your [routing] log_dir = "
            f"\"from_project_file\" and allow_log_dirs \"{pattern}\")") in lines
    assert (f"config: destination = '{DEST}'  ({head}your [routing] destination = "
            f"\"from_project_file\" and allow_destinations \"{DEST_PATTERN}\")") in lines
    assert (f"config: transmit = True  ({head}your [routing] transmit = "
            "\"from_project_file\" with the destination from the same file)") in lines
    assert not [x for x in lines if x.startswith("warning: routing")]


def test_alr_ctl_config_names_each_routed_value_its_file_hash_and_rule(where, reader):
    _routed(where)
    text = cmd.run("/alr-ctl config", _ctx(where)).text
    head = f"from {where.proj} (trusted, sha256 {_sha16(where)}); allowed by "
    assert (f"destination = '{DEST}'  ({head}your [routing] destination = "
            f"\"from_project_file\" and allow_destinations \"{DEST_PATTERN}\")") in text
    single = cmd.run("/alr-ctl config log_dir", _ctx(where)).text
    assert single.startswith(
        f"alr config: log_dir = {str(where.tmp / 'srv' / 'alr' / 'team')!r}  ({head}")


def test_the_reply_journal_keeps_only_the_source_label(where, reader):
    _routed(where)
    result = cmd.run("/alr-ctl config", _ctx(where))
    assert "destination = " in result.journal
    assert "allowed by" not in result.journal and "(repo (trusted))" in result.journal


REFUSALS = [
    # (user config, project file, the line alr check lists)
    ("untrusted", ROUTE_ALL, f'destination = "{DEST}"\n',
     (f"warning: routing: destination = '{DEST}' from project ({{proj}}): refused "
     f"({cf.ROUTE_UNTRUSTED})")),
    ("unmatched", ROUTE_ALL + 'allow_destinations = ["syslog+tls://*.other.invalid:6514"]\n',
     f'destination = "{DEST}"\n',
     (f"warning: routing: destination = '{DEST}' from project ({{proj}}): refused "
     f"({cf.ROUTE_DEST_UNMATCHED})")),
    ("inside", ROUTE_ALL + "allow_log_dirs = ['{tmp}/*/*']\n", "log_dir = '{clogs}'\n",
     ("warning: routing: log_dir = {clogs_shown} from project ({proj}): refused "
     f"({cf.ROUTE_LOG_INSIDE})")),
    ("relative", ROUTE_ALL + "allow_log_dirs = ['{tmp}/*']\n", "log_dir = 'logs'\n",
     ("warning: routing: log_dir = 'logs' from project ({proj}): refused "
     f"({cf.ROUTE_LOG_RELATIVE})")),
    ("unknown name", '[routing]\ncolour = "blue"\n', "",
     ("warning: routing: [routing] colour = 'blue' from user ({user}): refused "
     f"({cf.ROUTING_UNKNOWN_NAME})")),
    ("disabled", '[routing]\ntransmit = "disable"\n', "transmit = true\n",
     ("warning: routing: transmit = True from project ({proj}): refused "
     f"({cf.ROUTE_DISABLED_WHY})")),
]


@pytest.mark.parametrize("case,user_body,proj_body,line", REFUSALS,
                         ids=[r[0] for r in REFUSALS])
def test_every_refusal_is_listed_with_its_reason(where, reader, case, user_body, proj_body,
                                                  line):
    clogs = str(where.clone / "logs")
    fill = {"tmp": where.tmp, "clone": where.clone, "proj": where.proj, "user": where.user,
            "clogs": clogs, "clogs_shown": repr(clogs)}
    _setup(where, user_body.format(**fill), proj_body.format(**fill),
           trust=case != "untrusted")
    assert line.format(**fill) in viewer_cli._config_refused_lines()
    text = cmd.run("/alr-ctl config", _ctx(where)).text
    shown = line.format(**fill).removeprefix("warning: ")
    shown = re.sub(r" from (\w+) \([^)]*\): refused", r" from \1: refused", shown)
    assert f"  {shown}" in text


def test_a_repository_setting_routing_is_listed_by_name(where, reader):
    _setup(where, "", ROUTE_ALL)
    warning = [x for x in viewer_cli._config_refused_lines() if x.startswith("warning: ")]
    assert warning == [(f"warning: project config {where.proj}: refused routing "
                       "(a repository may not set these); see Configuration in the alr-emit manual, "
        "https://github.com/openalr/alr-emit/blob/main/MANUAL.md#configuration")]
    text = cmd.run("/alr-ctl config", _ctx(where)).text
    assert f"from project: refused ({cf.ROUTING_NOT_FROM_REPO})" in text


def test_a_disabled_key_is_refused_for_the_session(where):
    _setup(where, '[routing]\ntransmit = "disable"\n', "")
    result = cmd.run("/alr-ctl config transmit true", _ctx(where))
    assert result.refused == "routing_disabled"
    assert result.text == ("alr config: refused (routing_disabled): transmit: "
                           f"{cf.ROUTE_DISABLED_WHY}; nothing changed")


def test_the_trust_question_shows_the_routes_it_would_take(where, reader):
    team = where.tmp / "srv" / "alr" / "team"
    where.user.write_bytes((ROUTE_ALL + _limits(where)).encode())
    where.proj.write_bytes(f"log_dir = '{team}'\nprovider = \"x\"\n".encode())
    code, out = _alr("trust", "--yes")
    assert code == 0
    assert f"  routes, if within your [routing] limits: log_dir = {str(team)!r}" in out
    assert "  refused (a repository may not set these): provider" in out
    lines = viewer_cli._config_refused_lines()
    assert f"config: log_dir = {str(team)!r}  (from {where.proj} (trusted, sha256 " in "\n".join(lines)


def test_without_routing_the_trust_question_still_refuses_log_dir(where):
    where.proj.write_bytes(b"log_dir = '/srv/x'\n")
    _code, out = _alr("trust", "--yes")
    assert "  refused (a repository may not set these): log_dir" in out
    assert "routes, if" not in out


# ----------------------------------------------------- the first-turn notice

def test_the_first_turn_says_where_records_go_once(where, reader, capsys):
    c = _routed(where)
    team = where.tmp / "srv" / "alr" / "team"
    capsys.readouterr()
    assert sink.resolve_sink_path(cwd=where.clone) == team / cf.RECORD_FILE
    err = capsys.readouterr().err
    assert err.splitlines() == [(f"alr: records go to {DEST} and are written to {team} "
                                f"per {where.proj}")]
    assert cf.routing_notice(c) == err.strip()
    sink._SESSION_NOTED.clear()          # a later turn: a new process, the same session
    sink.resolve_sink_path(cwd=where.clone)
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("proj_body,notice", [
    (f'destination = "{DEST}"\ntransmit = true\n', "alr: records go to {dest} per {proj}"),
    ("log_dir = '{team}'\n", "alr: records are written to {team} per {proj}"),
])
def test_the_notice_names_what_the_file_routes(where, reader, capsys, proj_body, notice):
    team = where.tmp / "srv" / "alr" / "team"
    fill = {"team": team, "proj": where.proj, "dest": DEST}
    _setup(where, ROUTE_ALL + _limits(where), proj_body.format(**fill))
    capsys.readouterr()
    sink.resolve_sink_path(cwd=where.clone)
    assert capsys.readouterr().err.splitlines() == [notice.format(**fill)]


def test_no_notice_without_a_route(where, reader, capsys):
    _setup(where, ROUTE_ALL + _limits(where), f'destination = "{DEST}"\n')   # transmit off
    capsys.readouterr()
    sink.resolve_sink_path(cwd=where.clone)
    assert "alr: records" not in capsys.readouterr().err


def test_hermes_says_it_when_its_sink_is_made(where, reader, capsys):
    """The Hermes plugin resolves its record file once, when it loads (an
    in-process emitter: once per gateway process)."""
    _routed(where)
    capsys.readouterr()
    observer = hermes.AlrEmitObserver(agent_id="tester")
    assert observer.record_sink.path == where.tmp / "srv" / "alr" / "team" / cf.RECORD_FILE
    assert capsys.readouterr().err.startswith("alr: records go to ")


@pytest.mark.parametrize("module", ["claude_code.py", "grok.py", "grok_tui.py"])
def test_every_hook_harness_resolves_its_record_file_where_the_notice_is(module):
    """The Claude Code and Grok emitters make their sink from ``--sink``
    (default None), so it resolves through ``resolve_sink_path``, which says
    the notice; the Hermes plugin is shown in-process above."""
    text = (ADAPTERS / module).read_text(encoding="utf-8")
    assert "JsonlSink(args.sink)" in text
    assert re.search(r'"--sink",\s*default=None,', text)
