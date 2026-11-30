"""The user's ``[routing]`` table: where ``log_dir``, ``transmit`` and
``destination`` may come from (``disable``, the user's own value, or
``from_project_file``) and the limits a project value must meet.

Everything runs in-process on synthetic homes and repositories under the
test's own directory; no address is ever dialled (no transmitter exists)."""

from __future__ import annotations

import io
import os
import shutil
import subprocess
from pathlib import Path
from typing import NamedTuple

import pytest

from alr_emit import config as cf
from alr_emit import sink
from alr_emit.viewer import cli as viewer_cli

DEST = "syslog+tls://log.corp.invalid:6514"
DEST_PATTERN = "syslog+tls://*.corp.invalid:6514"
# Built from parts, so the source holds no address-shaped text.
AT = "@"
IP5 = "10.0.0." + "5"
IP6 = "10.0.0." + "6"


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
    """The synthetic home's environment, the clone, the user config path, the
    project file path and the test's directory."""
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
    proj.write_bytes(b'task_class = "batch"\n')
    user = Path(env["XDG_CONFIG_HOME"]) / "openalr" / "config.toml"
    user.parent.mkdir(parents=True)
    monkeypatch.chdir(clone)
    sink._SESSION_NOTED.clear()
    return Where(env, clone, user, proj.resolve(), tmp_path.resolve())


def _alr(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    return viewer_cli.main(list(argv), out=out), out.getvalue()


def _setup(where, user_body: str, proj_body: str, *, trust: bool = True) -> cf.Config:
    """Write the user config, then the project file, then trust it (the trust
    record is written into the user config, so the order matters)."""
    env = where.env
    clone = where.clone
    user = where.user
    proj = where.proj
    user.write_bytes(user_body.encode())
    proj.write_bytes(proj_body.encode())
    if trust:
        assert _alr("trust", "--yes")[0] == 0
    return cf.load_config(clone, env)


def _refusals(c: cf.Config, source: str = "project") -> dict[str, str]:
    return {k: why for k, _v, src, why in c.routing_refused if src == source}


# ----------------------------------------------------- the three modes, per key

def _allowed_dir(tmp: Path) -> Path:
    path = tmp / "srv" / "alr" / "team"
    path.mkdir(parents=True)
    return path


def _values(tmp: Path) -> dict[str, tuple[str, object]]:
    """Per key: (the project file's TOML value, the value it sets)."""
    team = str(tmp / "srv" / "alr" / "team")
    return {"log_dir": (f"'{team}'", team), "destination": (f'"{DEST}"', DEST),
            "transmit": ("true", True)}


def _limits(tmp: Path) -> str:
    return (f'allow_destinations = ["{DEST_PATTERN}"]\n'
            f"allow_log_dirs = ['{tmp / 'srv' / 'alr' / '*'}']\n")


@pytest.mark.parametrize("key", ["log_dir", "destination", "transmit"])
def test_from_project_file_takes_a_trusted_files_value(where, reader, key):
    env = where.env
    tmp = where.tmp
    _allowed_dir(tmp)
    toml, value = _values(tmp)[key]
    extra = f'destination = "{DEST}"\n' if key == "transmit" else ""
    c = _setup(where, f'[routing]\n{key} = "from_project_file"\n'
               + ('destination = "from_project_file"\n' if key == "transmit" else "")
               + _limits(tmp), f"{key} = {toml}\n{extra}")
    assert (c.values[key], c.sources[key]) == (value, "project")
    assert c.routing_allowed[key].startswith(f'your [routing] {key} = "from_project_file"')
    assert _refusals(c) == {}
    if key == "log_dir":
        assert cf.record_file(c, env) == Path(value) / cf.RECORD_FILE


@pytest.mark.parametrize("key", ["log_dir", "destination", "transmit"])
def test_disable_sets_the_default_and_refuses_every_layer(where, reader, key, monkeypatch):
    env = where.env
    clone = where.clone
    tmp = where.tmp
    _allowed_dir(tmp)
    toml, _value = _values(tmp)[key]
    own = {"log_dir": "'/own/logs'", "destination": '"syslog://own.invalid:514"',
           "transmit": "true"}[key]
    env_value = "1" if key == "transmit" else str(tmp / "env" / "value")  # absolute on every OS
    monkeypatch.setenv(cf.ENV_KEYS[key], env_value)
    env = {**env, cf.ENV_KEYS[key]: env_value}
    _setup(where, f"{key} = {own}\n[routing]\n{key} = \"disable\"\n" + _limits(tmp),
           f"{key} = {toml}\n")
    c = cf.load_config(clone, env)
    assert (c.values[key], c.sources[key]) == (cf.DEFAULTS[key], "default")
    assert c.routing_modes[key] == cf.ROUTE_DISABLE
    for source in ("project", "user", "env"):
        assert _refusals(c, source) == {key: cf.ROUTE_DISABLED_WHY}, source


@pytest.mark.parametrize("key", ["log_dir", "destination", "transmit"])
def test_the_users_own_value_wins_and_a_project_value_is_refused(where, reader, key):
    tmp = where.tmp
    _allowed_dir(tmp)
    toml, _value = _values(tmp)[key]
    own_toml, own = {"log_dir": ("'/own/logs'", "/own/logs"),
                     "destination": ('"syslog://own.invalid:514"', "syslog://own.invalid:514"),
                     "transmit": ("false", False)}[key]
    c = _setup(where, f"[routing]\n{key} = {own_toml}\n" + _limits(tmp), f"{key} = {toml}\n")
    assert (c.values[key], c.sources[key]) == (own, "user")
    assert c.routing_modes[key] == cf.ROUTE_OWN
    assert _refusals(c) == {key: cf.ROUTE_OWN_WHY}


@pytest.mark.parametrize("key", ["log_dir", "destination", "transmit"])
def test_with_no_routing_entry_a_project_value_is_refused_as_before(where, reader, key):
    tmp = where.tmp
    _allowed_dir(tmp)
    toml, _value = _values(tmp)[key]
    c = _setup(where, _limits(tmp).replace("allow", "# allow"), f"{key} = {toml}\n")
    assert c.routing_modes == {k: cf.ROUTE_DEFAULT for k in cf.ROUTING_KEYS}
    assert c.sources[key] == "default"
    assert (key, "project") in {(k, s) for k, _v, s in c.refused}
    assert cf.refusal_reason(key, "project") == cf.REPO_MAY_NOT
    assert c.routing_refused == []


def test_a_fresh_install_takes_nothing_routing_related(where, reader):
    c = _setup(where, "", f'log_dir = "/x"\ntransmit = true\ndestination = "{DEST}"\n')
    assert all(c.sources[k] == "default" for k in cf.ROUTING_KEYS)
    assert c.routing_allowed == {} and c.routing_modes[cf.ROUTING_KEYS[0]] == cf.ROUTE_DEFAULT


# ----------------------------------------------------- trust

ROUTE_ALL = ('[routing]\nlog_dir = "from_project_file"\ntransmit = "from_project_file"\n'
             'destination = "from_project_file"\n')


def test_an_untrusted_file_supplies_no_route(where, reader):
    tmp = where.tmp
    _allowed_dir(tmp)
    c = _setup(where, ROUTE_ALL + _limits(tmp), f'destination = "{DEST}"\n', trust=False)
    assert c.project_trust == cf.TRUST_UNTRUSTED
    assert c.sources["destination"] == "default"
    assert _refusals(c) == {"destination": cf.ROUTE_UNTRUSTED}


def test_a_changed_file_supplies_no_route(where, reader):
    env = where.env
    clone = where.clone
    proj = where.proj
    tmp = where.tmp
    _allowed_dir(tmp)
    _setup(where, ROUTE_ALL + _limits(tmp), f'destination = "{DEST}"\n')
    proj.write_bytes(f'destination = "{DEST}"\n# one more byte\n'.encode())
    c = cf.load_config(clone, env)
    assert c.project_trust == cf.TRUST_CHANGED and c.sources["destination"] == "default"
    assert _refusals(c) == {"destination": cf.ROUTE_CHANGED}


def test_a_blanket_trusted_setting_never_supplies_a_route(where, reader):
    tmp = where.tmp
    _allowed_dir(tmp)
    c = _setup(where, 'repo_settings = "trusted"\n' + ROUTE_ALL + _limits(tmp),
               f'destination = "{DEST}"\ntask_class = "batch"\n', trust=False)
    assert c.project_trust == cf.TRUST_BLANKET and c.values["task_class"] == "batch"
    assert c.sources["destination"] == "default"
    assert _refusals(c) == {"destination": cf.ROUTE_BLANKET}
    # the refusal says the trust record is what applies a route, and that a
    # blanket "trusted" alone never does (a record applies it in that mode too)
    assert cf.ROUTE_BLANKET == (
        "a route applies only when your own alr trust record holds this file; "
        "a blanket repo_settings = \"trusted\" alone never applies it")


def test_off_reads_no_route(where, reader):
    tmp = where.tmp
    c = _setup(where, 'repo_settings = "off"\n' + ROUTE_ALL + _limits(tmp),
               f'destination = "{DEST}"\n', trust=False)
    assert c.project_trust == cf.TRUST_OFF and c.sources["destination"] == "default"


# ----------------------------------------------------- the [routing] table itself

def test_an_unknown_routing_name_is_refused(where, reader):
    c = _setup(where, '[routing]\nprovider = "from_project_file"\ncolour = "blue"\n'
               'log_dir = "Disable"\ntransmit = "from-project-file"\n', "")
    assert _refusals(c, "user") == {"[routing] provider": cf.ROUTING_UNKNOWN_NAME,
                                    "[routing] colour": cf.ROUTING_UNKNOWN_NAME,
                                    "[routing] log_dir": cf.ROUTE_MISSPELT_MODE,
                                    "[routing] transmit": cf.ROUTE_MISSPELT_MODE}
    assert c.routing_modes == {k: cf.ROUTE_DEFAULT for k in cf.ROUTING_KEYS}
    assert c.values["provider"] == "" and c.values["log_dir"] == "~/.alr-emit"


def test_routing_that_is_not_a_table_is_refused(where):
    c = _setup(where, 'routing = "from_project_file"\n', "")
    assert _refusals(c, "user") == {"[routing]": cf.ROUTING_NOT_TABLE}


def test_a_repository_cannot_set_routing_itself(where, reader):
    """A repository's own [routing] table opts nothing in: it is refused and
    listed, and its log_dir is refused as a repository's always was."""
    tmp = where.tmp
    _allowed_dir(tmp)
    c = _setup(where, "", f"log_dir = '{tmp / 'srv' / 'alr' / 'team'}'\n" + ROUTE_ALL
               + _limits(tmp))
    named = {k: s for k, _v, s in c.refused}
    assert named.get("routing") == "project" and named.get("log_dir") == "project"
    assert cf.refusal_reason("routing", "project") == cf.ROUTING_NOT_FROM_REPO
    assert c.sources["log_dir"] == "default" and c.routing_allowed == {}


def test_a_disabled_key_is_not_set_for_the_session(where):
    env = where.env
    clone = where.clone
    _setup(where, '[routing]\ntransmit = "disable"\n', "")
    c = cf.load_config(clone, env).with_session({"transmit": True})
    assert c.values["transmit"] is False
    assert ("transmit", True, "session", cf.ROUTE_DISABLED_WHY) in c.routing_refused


def test_the_environment_and_a_flag_still_win_over_a_route(where, reader):
    env = where.env
    clone = where.clone
    tmp = where.tmp
    _allowed_dir(tmp)
    _setup(where, ROUTE_ALL + _limits(tmp), f'destination = "{DEST}"\n')
    c = cf.load_config(clone, {**env, "ALR_DESTINATION": "syslog://env.invalid:514"})
    assert (c.values["destination"], c.sources["destination"]) == ("syslog://env.invalid:514",
                                                                    "env")
    c = cf.load_config(clone, env, flags={"destination": "syslog://flag.invalid:514"})
    assert c.sources["destination"] == "flag"


# ----------------------------------------------------- destination patterns

MATCHES = [
    ("syslog+tls://log.corp.invalid:6514", True),
    ("syslog+tls://a.b.corp.invalid:6514", True),           # * is one or more labels
    ("syslog+tls://LOG.CORP.INVALID:6514", True),           # DNS names fold ASCII case
    ("SYSLOG+TLS://log.corp.invalid:6514", True),
    ("syslog+tls://corp.invalid:6514", False),              # * is at least one label
    ("syslog+tls://evilcorp.invalid:6514", False),          # * is never part of a label
    ("syslog+tls://log.corp.invalid.evil.invalid:6514", False),
    ("syslog+tls://log.corp.invalid:6515", False),          # a port outside the pattern
    ("syslog+tls://log.corp.invalid", False),               # no port is not 6514
    ("syslog://log.corp.invalid:6514", False),              # another scheme
    ("syslog+tls://log.corp.invalid:6514/x", False),        # another path
    ("syslog+tls://" + IP5 + ":6514", False),                  # an IP literal is no name
    ("syslog+tls://[::1]:6514", False),
]


@pytest.mark.parametrize("dest,matched", MATCHES)
def test_destination_patterns(dest, matched):
    pat = cf.split_address(DEST_PATTERN, pattern=True)
    got = cf.split_address(dest)
    assert not isinstance(got, str), got
    assert cf.destination_matches(got, pat) is matched


REFUSED_ADDRESSES = {
    "syslog+tls://user" + AT + "log.corp.invalid:6514": cf.ROUTE_DEST_USERINFO,
    "syslog+tls://log.corp.invalid:6514" + AT + "evil.invalid:6514": cf.ROUTE_DEST_USERINFO,
    "syslog+tls://log.corp.invalid.:6514": cf.ROUTE_DEST_BAD,        # a trailing dot
    "syslog+tls://log..corp.invalid:6514": cf.ROUTE_DEST_BAD,
    "syslog+tls://log.corp.invalid:06514": cf.ROUTE_DEST_BAD,         # a leading zero
    "syslog+tls://log.corp.invalid:65536": cf.ROUTE_DEST_BAD,
    "syslog+tls://log.corp.invalid:": cf.ROUTE_DEST_BAD,
    "syslog+tls://0x7f.0.0.1:6514": cf.ROUTE_DEST_BAD,                # not a dotted quad
    "syslog+tls://10.1:6514": cf.ROUTE_DEST_BAD,
    "syslog+tls://log.corp.invalid:6514?x=1": cf.ROUTE_DEST_BAD,
    "syslog+tls://log.corp.invalid:6514#x": cf.ROUTE_DEST_BAD,
    "syslog+tls://log.corp.invalid :6514": cf.ROUTE_DEST_BAD,
    "syslog+tls://log.corp.invalid:6514\x1b[2J": cf.ROUTE_DEST_BAD,
    "syslog+tls://log.c" + chr(0x043E) + "rp.invalid:6514": cf.ROUTE_DEST_BAD,  # a lookalike
    "log.corp.invalid:6514": cf.ROUTE_DEST_BAD,
    "": cf.ROUTE_DEST_BAD,
    "syslog+tls://" + "a" * 5000 + ".invalid:6514": cf.ROUTE_DEST_BAD,
}


@pytest.mark.parametrize("dest", sorted(REFUSED_ADDRESSES))
def test_addresses_alr_cannot_match_are_refused(dest):
    assert cf.split_address(dest) == REFUSED_ADDRESSES[dest]


def test_an_ip_literal_matches_only_itself():
    pat = cf.split_address("syslog+tls://" + IP5 + ":6514", pattern=True)
    assert cf.destination_matches(cf.split_address("syslog+tls://" + IP5 + ":6514"), pat)
    assert not cf.destination_matches(cf.split_address("syslog+tls://" + IP6 + ":6514"), pat)
    star = cf.split_address("syslog+tls://*:6514", pattern=True)
    assert not cf.destination_matches(cf.split_address("syslog+tls://" + IP5 + ":6514"), star)


@pytest.mark.parametrize("pattern", ["syslog+tls://log*.corp.invalid:6514",
                                     "syslog+tls://*corp.invalid:6514",
                                     "syslog+tls://user@*.corp.invalid:6514",
                                     "not a pattern", 7])
def test_a_pattern_alr_cannot_match_is_refused_and_listed(where, reader, pattern):
    shown = f'"{pattern}"' if isinstance(pattern, str) else str(pattern)
    c = _setup(where, f'[routing]\ndestination = "from_project_file"\n'
               f"allow_destinations = [{shown}]\n", f'destination = "{DEST}"\n')
    refused = _refusals(c, "user")
    assert refused.get("[routing] allow_destinations") in (cf.ROUTE_BAD_PATTERN,
                                                           "must be a list of strings")
    assert _refusals(c) == {"destination": cf.ROUTE_DEST_UNMATCHED}
    assert c.sources["destination"] == "default"


@pytest.mark.parametrize("dest,why", [
    ("syslog+tls://log.evil.invalid:6514", cf.ROUTE_DEST_UNMATCHED),
    ("syslog+tls://log.corp.invalid:9999", cf.ROUTE_DEST_UNMATCHED),
    ("syslog+tls://u" + AT + "log.corp.invalid:6514", cf.ROUTE_DEST_USERINFO),
    ("syslog+tls://log.corp.invalid.:6514", cf.ROUTE_DEST_BAD),
    ("syslog+tls://" + IP5 + ":6514", cf.ROUTE_DEST_UNMATCHED),
])
def test_a_project_destination_outside_the_patterns_is_refused(where, reader, dest, why):
    tmp = where.tmp
    c = _setup(where, ROUTE_ALL + _limits(tmp), f'destination = "{dest}"\n')
    assert _refusals(c) == {"destination": why}
    assert (c.values["destination"], c.sources["destination"]) == ("", "default")


def test_an_empty_allow_list_allows_no_destination(where, reader):
    c = _setup(where, ROUTE_ALL + "allow_destinations = []\n", f'destination = "{DEST}"\n')
    assert _refusals(c) == {"destination": cf.ROUTE_DEST_UNMATCHED}


# ----------------------------------------------------- transmit

def test_transmit_turns_on_only_with_a_destination(where, reader):
    tmp = where.tmp
    c = _setup(where, ROUTE_ALL + _limits(tmp), "transmit = true\n")
    assert c.values["transmit"] is False
    assert _refusals(c) == {"transmit": cf.ROUTE_TRANSMIT_ALONE}


def test_transmit_with_a_refused_destination_stays_off(where, reader):
    tmp = where.tmp
    c = _setup(where, ROUTE_ALL + _limits(tmp),
               'transmit = true\ndestination = "syslog+tls://log.evil.invalid:6514"\n')
    assert c.values["transmit"] is False and c.values["destination"] == ""
    assert _refusals(c) == {"destination": cf.ROUTE_DEST_UNMATCHED,
                            "transmit": cf.ROUTE_TRANSMIT_ALONE}


def test_transmit_with_the_users_own_destination(where, reader):
    c = _setup(where, 'destination = "syslog://own.invalid:514"\n[routing]\n'
               'transmit = "from_project_file"\n', "transmit = true\n")
    assert (c.values["transmit"], c.sources["transmit"]) == (True, "project")
    assert c.routing_allowed["transmit"].endswith("with your own destination")


def test_transmit_from_a_project_can_always_turn_it_off(where, reader):
    c = _setup(where, 'transmit = true\n[routing]\ntransmit = "from_project_file"\n',
               "transmit = false\n")
    assert (c.values["transmit"], c.sources["transmit"]) == (False, "project")


# ----------------------------------------------------- log_dir

def _log_dir_case(where, value: str, pattern: str) -> cf.Config:
    return _setup(where, '[routing]\nlog_dir = "from_project_file"\n'
                  f"allow_log_dirs = ['{pattern}']\n", f"log_dir = '{value}'\n")


def test_a_relative_project_log_dir_is_always_refused(where, reader):
    tmp = where.tmp
    for value in ("logs", "./logs", "../outside", "~/logs", "~"):
        c = _log_dir_case(where, value, f"{tmp}/*")
        assert _refusals(c) == {"log_dir": cf.ROUTE_LOG_RELATIVE}, value
        assert c.sources["log_dir"] == "default"


def test_a_log_dir_inside_the_worktree_is_refused_even_when_allowed(where, reader):
    clone = where.clone
    tmp = where.tmp
    c = _log_dir_case(where, str(clone / "logs"), f"{tmp}/*/*")
    assert _refusals(c) == {"log_dir": cf.ROUTE_LOG_INSIDE}
    c = _log_dir_case(where, str(clone), f"{tmp}/*")
    assert _refusals(c) == {"log_dir": cf.ROUTE_LOG_INSIDE}
    c = _log_dir_case(where, str(clone / ".git" / "alr"), f"{tmp}/*/*/*")
    assert _refusals(c) == {"log_dir": cf.ROUTE_LOG_INSIDE}


def test_a_log_dir_into_the_worktree_through_dotdot_is_refused(where, reader):
    tmp = where.tmp
    (tmp / "srv" / "alr").mkdir(parents=True)
    c = _log_dir_case(where, f"{tmp}/srv/alr/../../clone/logs", f"{tmp}/*/*")
    assert _refusals(c) == {"log_dir": cf.ROUTE_LOG_INSIDE}


def test_a_log_dir_into_the_worktree_through_a_symlink_is_refused(where, reader):
    clone = where.clone
    tmp = where.tmp
    team = _allowed_dir(tmp)
    (team / "link").symlink_to(clone, target_is_directory=True)
    c = _log_dir_case(where, str(team / "link"), f"{tmp}/srv/alr/*/*")
    assert _refusals(c) == {"log_dir": cf.ROUTE_LOG_INSIDE}
    (tmp / "srv" / "alr" / "other").symlink_to(clone / "logs", target_is_directory=True)
    c = _log_dir_case(where, str(tmp / "srv" / "alr" / "other"), f"{tmp}/srv/alr/*")
    assert _refusals(c) == {"log_dir": cf.ROUTE_LOG_INSIDE}


def test_a_log_dir_in_a_second_worktree_is_refused(where, reader):
    """The common git directory lists the repository's other worktrees
    (``worktrees/<name>/gitdir``); a log_dir inside one is refused too."""
    clone = where.clone
    tmp = where.tmp
    second = tmp / "second"
    second.mkdir()
    entry = clone / ".git" / "worktrees" / "second"
    entry.mkdir(parents=True)
    (entry / "gitdir").write_text(str(second / ".git") + "\n", encoding="utf-8")
    (second / ".git").write_text(f"gitdir: {entry}\n", encoding="utf-8")
    c = _log_dir_case(where, str(second / "logs"), f"{tmp}/*/*")
    assert _refusals(c) == {"log_dir": cf.ROUTE_LOG_INSIDE}


def test_a_linked_worktrees_main_worktree_is_refused(where, reader):
    """Run from a linked worktree (its ``.git`` a ``gitdir:`` file): the main
    worktree and the git directory are refused too."""
    clone = where.clone
    tmp = where.tmp
    main = tmp / "main"
    entry = main / ".git" / "worktrees" / "clone"
    entry.mkdir(parents=True)
    (entry / "commondir").write_text("../..\n", encoding="utf-8")
    (entry / "gitdir").write_text(str(clone / ".git") + "\n", encoding="utf-8")
    shutil.rmtree(clone / ".git")
    (clone / ".git").write_text(f"gitdir: {entry}\n", encoding="utf-8")
    for target in (main / "logs", main / ".git" / "alr"):
        c = _log_dir_case(where, str(target), f"{tmp}/main/*" if target.parent == main
                          else f"{tmp}/main/*/*")
        assert _refusals(c) == {"log_dir": cf.ROUTE_LOG_INSIDE}, target


def test_a_log_dir_in_a_real_git_worktree_is_refused(where, reader, monkeypatch):
    """The same, with worktrees git itself made (skipped where git is absent;
    CI has it)."""
    git = shutil.which("git")
    if git is None:
        pytest.skip("git is not on PATH")
    env = where.env
    user = where.user
    tmp = where.tmp
    repo = tmp / "real"
    repo.mkdir()
    run = {"cwd": repo, "capture_output": True,
           "env": {**env, "PATH": os.environ.get("PATH", ""), "GIT_CONFIG_NOSYSTEM": "1",
                   "ALR_EMIT_SINK": str(tmp / "git-records.jsonl")}}
    subprocess.run([git, "init", "-q"], check=True, **run)
    (repo / "f").write_text("x\n", encoding="utf-8")
    subprocess.run([git, "add", "f"], check=True, **run)
    subprocess.run([git, "-c", "user.name=t", "-c", "user.email=t" + AT + "example.invalid",
                    "commit", "-q", "-m", "init"], check=True, **run)
    subprocess.run([git, "worktree", "add", "-q", str(tmp / "real-wt2")], check=True, **run)
    (repo / ".alr").mkdir()
    user.write_bytes(f"[routing]\nlog_dir = \"from_project_file\"\n"
                     f"allow_log_dirs = ['{tmp}/*/*']\n".encode())
    (repo / ".alr" / "config.toml").write_bytes(
        f"log_dir = '{tmp / 'real-wt2' / 'logs'}'\n".encode())
    monkeypatch.chdir(repo)
    assert _alr("trust", "--yes")[0] == 0
    c = cf.load_config(repo, env)
    assert c.project_trust == cf.TRUST_RECORDED
    assert _refusals(c) == {"log_dir": cf.ROUTE_LOG_INSIDE}


def test_unreadable_worktree_facts_fail_closed(where, reader):
    clone = where.clone
    tmp = where.tmp
    team = _allowed_dir(tmp)
    shutil.rmtree(clone / ".git")
    (clone / ".git").write_bytes(b"not a gitdir line\n")
    c = _log_dir_case(where, str(team), f"{tmp}/srv/alr/*")
    assert _refusals(c) == {"log_dir": cf.ROUTE_LOG_UNCHECKED}


def test_a_log_dir_outside_the_allowlist_is_refused(where, reader):
    tmp = where.tmp
    _allowed_dir(tmp)
    for value in (f"{tmp}/srv/else/team", f"{tmp}/srv/alr/team/deeper", f"{tmp}/srv/alr"):
        c = _log_dir_case(where, value, f"{tmp}/srv/alr/*")
        assert _refusals(c) == {"log_dir": cf.ROUTE_LOG_UNMATCHED}, value


def test_an_allowed_log_dir_is_used(where, reader):
    env = where.env
    tmp = where.tmp
    team = _allowed_dir(tmp)
    c = _log_dir_case(where, str(team), f"{tmp}/srv/alr/*")
    assert (c.values["log_dir"], c.sources["log_dir"]) == (str(team), "project")
    assert c.routing_allowed["log_dir"] == (
        f'your [routing] log_dir = "from_project_file" and allow_log_dirs '
        f'"{tmp}/srv/alr/*"')
    assert cf.record_file(c, env) == team / cf.RECORD_FILE


def test_a_case_folding_file_system_cannot_hide_the_worktree(where, reader):
    clone = where.clone
    tmp = where.tmp
    if not (Path(str(tmp).swapcase()).exists()
            and os.path.samefile(Path(str(tmp).swapcase()), tmp)):
        pytest.skip("this file system does not fold case")
    folded = Path(str(clone).swapcase()) / "logs"
    c = _log_dir_case(where, str(folded), "/*" * len(folded.parts[1:]))
    assert _refusals(c) == {"log_dir": cf.ROUTE_LOG_INSIDE}


def test_an_allow_log_dirs_pattern_must_be_absolute(where, reader):
    tmp = where.tmp
    for pattern in ("srv/*", "~/alr", f"{tmp}/../x"):
        c = _log_dir_case(where, f"{tmp}/x", pattern)
        assert _refusals(c, "user") == {"[routing] allow_log_dirs": cf.ROUTE_BAD_PATTERN}
