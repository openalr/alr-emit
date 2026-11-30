"""A hostile repository against the user's ``[routing]`` table: every
routing key under every user mode and every trust state of the project file,
hostile and malformed values, links and worktrees that lead back into the
clone, and the managed profile. A project value moves records only within the
user's own limits; everything else is refused and listed, never applied.

Everything runs in-process on synthetic homes and repositories under the
test's own directory; no address is ever dialled (no transmitter exists)."""

from __future__ import annotations

import io
import os
from pathlib import Path
from typing import NamedTuple

import pytest

from alr_emit import config as cf
from alr_emit import sink
from alr_emit.viewer import cli as viewer_cli

DEST = "syslog+tls://log.corp.invalid:6514"
DEST_PATTERN = "syslog+tls://*.corp.invalid:6514"
AT = "@"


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


def _alr(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    return viewer_cli.main(list(argv), out=out), out.getvalue()


def _limits(where: Where) -> str:
    return (f'allow_destinations = ["{DEST_PATTERN}"]\n'
            f"allow_log_dirs = ['{where.tmp / 'srv' / 'alr' / '*'}']\n")


def _refusals(c: cf.Config, source: str = "project") -> dict[str, str]:
    return {k: why for k, _v, src, why in c.routing_refused if src == source}


# ----------------------------------------------------- the whole matrix

MODES = {"no entry": None, "disable": '"disable"', "own value": None,
         "from_project_file": '"from_project_file"'}
OWN = {"log_dir": ("'/own/logs'", "/own/logs"),
       "destination": ('"syslog://own.invalid:514"', "syslog://own.invalid:514"),
       "transmit": ("false", False)}


def _project_value(where: Where, key: str) -> str:
    return {"log_dir": f"log_dir = '{where.tmp / 'srv' / 'alr' / 'team'}'\n",
            "destination": f'destination = "{DEST}"\n',
            "transmit": f'transmit = true\ndestination = "{DEST}"\n'}[key]


@pytest.mark.parametrize("state", ["untrusted", "changed", "trusted"])
@pytest.mark.parametrize("mode", sorted(MODES))
@pytest.mark.parametrize("key", ["log_dir", "transmit", "destination"])
def test_each_key_under_each_mode_and_trust_state(where, reader, key, mode, state):
    entry = {"no entry": "", "own value": f"{key} = {OWN[key][0]}\n"}.get(
        mode, f"{key} = {MODES[mode]}\n")
    extra = 'destination = "from_project_file"\n' if key == "transmit" else ""
    where.user.write_bytes(f"[routing]\n{entry}{extra}{_limits(where)}".encode())
    body = _project_value(where, key)
    where.proj.write_bytes(body.encode())
    if state != "untrusted":
        assert _alr("trust", "--yes")[0] == 0
    if state == "changed":
        where.proj.write_bytes((body + "# changed\n").encode())
    c = cf.load_config(where.clone, where.env)
    routed = mode == "from_project_file" and state == "trusted"
    want_source = {True: "project"}.get(routed, "user" if mode == "own value" else "default")
    assert c.sources[key] == want_source
    if routed:
        assert c.routing_allowed[key].startswith(f'your [routing] {key} = "from_project_file"')
    else:
        assert c.values[key] == (OWN[key][1] if mode == "own value" else cf.DEFAULTS[key])
        assert key not in c.routing_allowed
    why = _refusals(c).get(key)
    if mode == "from_project_file":
        assert why == {"untrusted": cf.ROUTE_UNTRUSTED, "changed": cf.ROUTE_CHANGED,
                       "trusted": None}[state]
    elif state == "trusted" and mode != "no entry":
        assert why == (cf.ROUTE_DISABLED_WHY if mode == "disable" else cf.ROUTE_OWN_WHY)
    elif state == "trusted":
        assert why is None and (key, "project") in {(k, s) for k, _v, s in c.refused}
    else:
        assert why is None
    if key == "log_dir" and not routed:
        assert cf.record_file(c, where.env).parent != where.tmp / "srv" / "alr" / "team"


# ----------------------------------------------------- hostile values

HOSTILE_DESTINATIONS = [
    "syslog+tls://log.corp.invalid:6514/../x",                  # another path
    "syslog+tls://log%2ecorp.invalid:6514",                      # an encoded dot
    "syslog+tls://log.corp.invalid" + "\\" + "@evil.invalid:6514",
    "syslog+tls://log.corp.invalid:6514" + AT + "evil.invalid",
    "syslog+tls://evil.invalid#.corp.invalid:6514",
    "syslog+tls://evil.invalid?.corp.invalid:6514",
    "syslog+tls://log.corp.invalid.:6514",
    "syslog+tls://log.CORP.invalid" + chr(0x2024) + "x:6514",   # a one-dot leader
    "syslog+tls://log.corp.invalid:+6514",
    "syslog+tls://log.corp.invalid:6514 ",
    "javascript://log.corp.invalid:6514",
]


@pytest.mark.parametrize("dest", HOSTILE_DESTINATIONS)
def test_a_hostile_destination_never_matches(dest):
    pat = cf.split_address(DEST_PATTERN, pattern=True)
    got = cf.split_address(dest)
    assert isinstance(got, str) or not cf.destination_matches(got, pat)


def test_hostile_values_in_the_project_file_are_refused_and_never_applied(where, reader):
    """Control characters, an oversized value and a value of the wrong type,
    each refused that key only, with the user's value or the default in force."""
    where.user.write_bytes(('[routing]\nlog_dir = "from_project_file"\n'
                            'transmit = "from_project_file"\n'
                            'destination = "from_project_file"\n' + _limits(where)).encode())
    where.proj.write_bytes((f'destination = "{DEST}\\u001b[2J"\n'
                            f'log_dir = "{"/x" * 3000}"\n'
                            'transmit = "maybe"\n').encode())
    assert _alr("trust", "--yes")[0] == 0
    c = cf.load_config(where.clone, where.env)
    assert c.project_error is None
    refused = _refusals(c)
    assert refused["destination"] == cf.ROUTE_DEST_BAD
    assert refused["log_dir"] == cf.ROUTE_TOO_LARGE
    assert refused["transmit"].startswith("transmit from project must be true or false")
    assert all(c.sources[k] == "default" for k in cf.ROUTING_KEYS)
    lines = "\n".join(viewer_cli._config_refused_lines())
    assert "\x1b" not in lines and "warning: routing: destination = " in lines


def test_a_control_character_in_a_project_log_dir_is_refused(where, reader):
    where.user.write_bytes(('[routing]\nlog_dir = "from_project_file"\n'
                            + _limits(where)).encode())
    team = where.tmp / "srv" / "alr" / "team"
    where.proj.write_bytes(f'log_dir = "{team.as_posix()}\\u0007"\n'.encode())
    assert _alr("trust", "--yes")[0] == 0
    c = cf.load_config(where.clone, where.env)
    assert _refusals(c) == {"log_dir": cf.ROUTE_LOG_CONTROL}


def test_the_log_dir_refusal_names_every_class_it_refuses():
    """The refusal names the line and paragraph separators beside the control and
    format characters, since each is refused."""
    assert cf.ROUTE_LOG_CONTROL == (
        "a repository's log_dir must hold no control character, format character, "
        "line separator (U+2028) or paragraph separator (U+2029)")
    for code in (0x2028, 0x2029):
        assert not cf._no_control("/srv/alr/te" + chr(code) + "am"), f"U+{code:04X}"


@pytest.mark.parametrize("code", [0x2028, 0x2029], ids=lambda code: f"U+{code:04X}")
def test_a_line_or_paragraph_separator_in_a_project_log_dir_is_refused(where, reader, code):
    """A trusted project file's log_dir holding U+2028 or U+2029, inside an
    allowed ``*`` part, is refused at load and the default stays."""
    where.user.write_bytes(('[routing]\nlog_dir = "from_project_file"\n'
                            + _limits(where)).encode())
    hostile = where.tmp / "srv" / "alr" / ("te" + chr(code) + "am")
    hostile.mkdir()
    where.proj.write_bytes(f'log_dir = "{(where.tmp / "srv" / "alr").as_posix()}/te\\u{code:04x}am"\n'
                           .encode())
    assert _alr("trust", "--yes")[0] == 0
    c = cf.load_config(where.clone, where.env)
    assert c.project_error is None
    assert _refusals(c) == {"log_dir": cf.ROUTE_LOG_CONTROL}
    assert c.sources["log_dir"] == "default"


# C1 controls (NEL, the last C1) and format characters (a bidi override, a
# bidi isolate, a zero-width space): each one a display would hide.
HIDDEN_IN_NAME = [0x85, 0x9F, 0x202E, 0x2066, 0x200B]


@pytest.mark.parametrize("code", HIDDEN_IN_NAME, ids=lambda code: f"U+{code:04X}")
def test_a_c1_or_format_character_in_a_project_log_dir_is_refused(where, reader, code):
    """A name the user cannot see as it is is refused, inside an allowed
    ``*`` part too, and the user's value or the default stays."""
    where.user.write_bytes(('[routing]\nlog_dir = "from_project_file"\n'
                            + _limits(where)).encode())
    hostile = where.tmp / "srv" / "alr" / ("te" + chr(code) + "am")
    hostile.mkdir()
    where.proj.write_bytes(f'log_dir = "{(where.tmp / "srv" / "alr").as_posix()}/te\\u{code:04x}am"\n'
                           .encode())
    assert _alr("trust", "--yes")[0] == 0
    c = cf.load_config(where.clone, where.env)
    assert c.project_error is None
    assert _refusals(c) == {"log_dir": cf.ROUTE_LOG_CONTROL}
    assert c.sources["log_dir"] == "default"


def test_a_project_file_that_is_not_utf8_routes_nothing(where, reader):
    where.user.write_bytes(('[routing]\ndestination = "from_project_file"\n'
                            + _limits(where)).encode())
    where.proj.write_bytes(b'destination = "' + DEST.encode() + b'\xff"\n')
    assert _alr("trust", "--yes")[0] == 0
    c = cf.load_config(where.clone, where.env)
    assert c.project_error is not None
    assert c.sources["destination"] == "default" and c.routing_allowed == {}


def test_hostile_routing_table_names_and_values_are_bounded(where, reader):
    names = "".join(f'"n{i}{"x" * 80}" = "{"v" * 9000}"\n' for i in range(40))
    where.user.write_bytes(f"[routing]\n{names}".encode())
    where.proj.write_bytes(b"")
    c = cf.load_config(where.clone, where.env)
    refused = [(k, why) for k, _v, src, why in c.routing_refused if src == "user"]
    assert len(refused) == 40 and all(why == cf.ROUTING_UNKNOWN_NAME for _k, why in refused)
    for line in viewer_cli._config_refused_lines():
        assert len(line) < 4 * cf.ROUTE_SHOWN_MAX


# ----------------------------------------------------- links and worktrees

def _log_dir_route(where: Where, value: Path, pattern: str) -> cf.Config:
    where.user.write_bytes((f'[routing]\nlog_dir = "from_project_file"\n'
                            f"allow_log_dirs = ['{pattern}']\n").encode())
    where.proj.write_bytes(f"log_dir = '{value}'\n".encode())
    assert _alr("trust", "--yes")[0] == 0
    return cf.load_config(where.clone, where.env)


def test_a_link_inside_the_allowed_dir_into_a_second_worktree_is_refused(where, reader):
    second = where.tmp / "second"
    second.mkdir()
    entry = where.clone / ".git" / "worktrees" / "second"
    entry.mkdir(parents=True)
    (entry / "gitdir").write_text(str(second / ".git") + "\n", encoding="utf-8")
    (second / ".git").write_text(f"gitdir: {entry}\n", encoding="utf-8")
    link = where.tmp / "srv" / "alr" / "linked"
    link.symlink_to(second, target_is_directory=True)
    c = _log_dir_route(where, link, f"{where.tmp}/srv/alr/*")
    assert _refusals(c) == {"log_dir": cf.ROUTE_LOG_INSIDE}


def test_a_link_inside_the_worktree_pointing_out_is_used_resolved(where, reader):
    """A link committed in the repository that points to an allowed directory
    outside it: the directory that passed the check is the one used, so
    retargeting the link into the worktree after the load moves nothing."""
    team = where.tmp / "srv" / "alr" / "team"
    link = where.clone / "outlink"
    link.symlink_to(team, target_is_directory=True)
    c = _log_dir_route(where, link, f"{where.tmp}/srv/alr/*")
    assert _refusals(c) == {}
    assert (c.values["log_dir"], c.sources["log_dir"]) == (str(team), "project")
    held = sink.JsonlSink()
    assert held.path == team / cf.RECORD_FILE
    inside = where.clone / "logs"
    inside.mkdir()
    link.unlink()
    link.symlink_to(inside, target_is_directory=True)
    assert cf.record_file(c, where.env) == team / cf.RECORD_FILE
    assert os.path.realpath(held.path) == str(team / cf.RECORD_FILE)


def test_the_git_directory_itself_is_refused(where, reader):
    c = _log_dir_route(where, where.clone / ".git", f"{where.tmp}/*/*")
    assert _refusals(c) == {"log_dir": cf.ROUTE_LOG_INSIDE}


def test_a_parent_repository_of_the_project_file_is_refused(where, reader, monkeypatch):
    """A project file in a subdirectory of a repository: the walk stops at the
    subdirectory, but the enclosing worktree is refused all the same."""
    outer = where.tmp / "outer"
    (outer / ".git").mkdir(parents=True)
    sub = outer / "sub"
    (sub / ".alr").mkdir(parents=True)
    where.user.write_bytes((f'[routing]\nlog_dir = "from_project_file"\n'
                            f"allow_log_dirs = ['{where.tmp}/*/*']\n").encode())
    (sub / ".alr" / "config.toml").write_bytes(f"log_dir = '{outer / 'logs'}'\n".encode())
    monkeypatch.chdir(sub)
    assert _alr("trust", "--yes")[0] == 0
    c = cf.load_config(sub, where.env)
    assert c.project_trust == cf.TRUST_RECORDED
    assert _refusals(c) == {"log_dir": cf.ROUTE_LOG_INSIDE}


def test_a_routed_record_file_is_written_outside_the_clone(where, reader):
    team = where.tmp / "srv" / "alr" / "team"
    c = _log_dir_route(where, team, f"{where.tmp}/srv/alr/*")
    assert cf.record_file(c, where.env) == team / cf.RECORD_FILE
    written = sink.JsonlSink()
    assert written.path == team / cf.RECORD_FILE
    assert not any(p.name == cf.RECORD_FILE for p in where.clone.rglob("*"))


# ----------------------------------------------------- the managed profile

def test_the_managed_profile_takes_a_route_only_by_its_provisioned_table(where, reader):
    where.user.write_bytes(('profile = "managed"\n[routing]\n'
                            'destination = "from_project_file"\n' + _limits(where)).encode())
    where.proj.write_bytes(f'destination = "{DEST}"\n'.encode())
    assert _alr("trust", "--yes")[0] == 0
    env = {**where.env, "ALR_DESTINATION": "syslog://env.invalid:514"}
    c = cf.load_config(where.clone, env)
    assert c.profile == cf.PROFILE_MANAGED
    assert (c.values["destination"], c.sources["destination"]) == (DEST, "project")


def test_the_managed_profile_without_a_table_takes_no_route(where, reader):
    where.user.write_bytes(b'profile = "managed"\n')
    where.proj.write_bytes(f'destination = "{DEST}"\n'.encode())
    assert _alr("trust", "--yes")[0] == 0
    c = cf.load_config(where.clone, where.env)
    assert c.sources["destination"] == "default"
    assert ("destination", "project") in {(k, s) for k, _v, s in c.refused}
