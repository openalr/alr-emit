"""TOML config, its sources, and the stdlib-only fallback."""

from __future__ import annotations

import pytest
from alr_emit import config as cf
from alr_emit import paths

TEXT = """# openalr
profile = "personal"   # a comment
transmit = true
destination = 'https://example.invalid/#frag'
default_tags = ["team:alpha", "café-free", ]
task_class = "batch"
[extra]
ignored = 1
"""


def test_minimal_parser_matches_tomllib_on_the_subset():
    got = cf.parse_toml_minimal(TEXT)
    assert got["profile"] == "personal" and got["transmit"] is True
    assert got["destination"] == "https://example.invalid/#frag"
    assert got["default_tags"] == ["team:alpha", "café-free"]
    assert got["extra"] == {"ignored": 1}
    tomllib = pytest.importorskip("tomllib")
    assert tomllib.loads(TEXT) == got


def test_minimal_parser_refuses_what_it_cannot_read():
    with pytest.raises(cf.ConfigError):
        cf.parse_toml_minimal("a = [1,\n2]")
    with pytest.raises(cf.ConfigError):
        cf.parse_toml_minimal("just words")


try:
    import tomllib as _tomllib
except ImportError:   # Python 3.10: the minimal reader alone
    _tomllib = None


def _same_as_tomllib(text):
    got = cf.parse_toml_minimal(text)
    if _tomllib is not None:
        assert _tomllib.loads(text) == got
    return got


@pytest.mark.parametrize("text, want", [
    ('"plain" = 1\n', {"plain": 1}),
    ('"caf\\u00e9 \\U0001F600" = "x"\n', {"café \U0001F600": "x"}),
    ('"tab\\there" = true\n', {"tab\there": True}),
    ('"acme:mobile" = "Mobile"\n', {"acme:mobile": "Mobile"}),
    ('"" = 2\n', {"": 2}),
    ('[projects]\nacme-web = "Web"\n"acme:mobile" = "Mobile"  # a comment\n',
     {"projects": {"acme-web": "Web", "acme:mobile": "Mobile"}}),
    ('a = 1\n[t]\n"a" = 2\n', {"a": 1, "t": {"a": 2}}),
])
def test_minimal_parser_reads_a_quoted_basic_string_key_as_tomllib_does(text, want):
    assert _same_as_tomllib(text) == want


@pytest.mark.parametrize("text", ['plain = 1\n"plain" = 2\n', '"plain" = 1\nplain = 2\n',
                                  '"x" = 1\n"\\u0078" = 2\n', 'a = 1\na = 2\n'])
def test_a_key_defined_twice_is_an_error_as_in_tomllib(text):
    with pytest.raises(cf.ConfigError):
        cf.parse_toml_minimal(text)
    if _tomllib is not None:
        with pytest.raises(_tomllib.TOMLDecodeError):
            _tomllib.loads(text)


@pytest.mark.parametrize("text", ['"\\ud800" = 1\n', '"\\U00110000" = 1\n'])
def test_a_quoted_key_that_is_not_unicode_is_refused(text):
    with pytest.raises(cf.ConfigError):
        cf.parse_toml_minimal(text)


@pytest.mark.parametrize("text", ["'x' = 1\n", "a.b = 1\n", '"a".b = 1\n', 'a."b" = 1\n'])
def test_a_literal_string_key_and_a_dotted_key_are_not_read(text):
    # tomllib reads these; the minimal reader keeps refusing them (not 'key = value')
    with pytest.raises(cf.ConfigError, match="not 'key = value'"):
        cf.parse_toml_minimal(text)


BS = chr(92)          # a backslash
BEL = chr(7)


def _both_refuse(text):
    """The minimal reader refuses ``text`` with a ConfigError, as tomllib refuses it
    (where tomllib is present); through parse_toml_bytes it is an unreadable file."""
    with pytest.raises(cf.ConfigError):
        cf.parse_toml_minimal(text)
    if _tomllib is not None:
        with pytest.raises(_tomllib.TOMLDecodeError):
            _tomllib.loads(text)


@pytest.mark.parametrize("text", [
    f'v = "{BS}x41"\n',                     # a hex escape TOML 1.0 does not define
    f'v = "{BS}u12"\n',                     # a short escape
    f'v = "{BS}U0001F60"\n',                # a short long escape
    f'v = "{BS}e"\n',                       # an unknown escape
    f'v = "a{BS}"\n',                       # a backslash at the very end
    f'"{BS}x41" = 1\n',                     # the same in a quoted key
    f'"{BS}u12" = 1\n',
    f'"k{BS}e" = 1\n',
    f'v = ["ok", "{BS}e"]\n',               # in an array item
    f'[projects]\n"p{BS}x31" = "x"\n',      # in a [projects] code
])
def test_an_escape_tomllib_refuses_is_refused(text):
    _both_refuse(text)


@pytest.mark.parametrize("text", [
    f'v = "a{BEL}b"\n',                     # inside a basic string value
    f"v = 'a{BEL}b'\n",                     # inside a literal string value
    f'"a{BEL}b" = 1\n',                     # inside a quoted key
    f'v = 1 # a{BEL}\n',                    # inside a comment
    f'v = "a{chr(0)}b"\n',                  # a NUL
    f'v = "a{chr(0x7F)}b"\n',               # DEL
    f'v = "a{chr(0x0B)}b"\n',               # a vertical tab (not a line end in TOML)
    f'v = "a{chr(0x0C)}b"\n',               # a form feed
    f'v = "a{chr(0x1C)}b"\n',               # a file separator
    f'v = "a{chr(13)}b"\n',                 # a carriage return that ends no line
    "v = 1" + chr(13),                      # a final carriage return, no newline after it
    "a = 1\nv = 1" + chr(13),               # the same on the last of several lines
    "v = 1 # note" + chr(13),               # after a comment on the last line
])
def test_a_raw_control_character_is_refused(text):
    _both_refuse(text)


def test_a_tab_and_a_crlf_line_end_are_still_read_as_tomllib_reads_them():
    text = 'v = "a' + chr(9) + 'b"' + chr(13) + '\n"k" = 1' + chr(13) + "\n"
    assert _same_as_tomllib(text) == {"v": "a" + chr(9) + "b", "k": 1}


@pytest.mark.parametrize("text", ["[t]\n[t]\n", "[t]\na = 1\n[t]\nb = 2\n",
                                  "a = 1\n[a]\n", "a = 1\n[a]\nb = 2\n"])
def test_a_table_given_twice_or_over_a_key_is_a_config_error(text, tmp_path):
    _both_refuse(text)
    # never another exception class: an unreadable config, as any other
    for minimal in (True, False):
        saved = cf._tomllib
        if minimal:
            cf._tomllib = None
        try:
            with pytest.raises(cf.ConfigError):
                cf.parse_toml_bytes(text.encode(), tmp_path / "config.toml")
        finally:
            cf._tomllib = saved


@pytest.mark.parametrize("text, line", [("projects.p1 = 'x'\n", 1),
                                        ("[projects]\n'p:1' = 'x'\np.2 = 'y'\n", 2)])
def test_a_projects_entry_the_reader_cannot_read_is_skipped_by_its_line(text, line):
    skipped = []
    got = cf.parse_toml_minimal(text, skipped)
    assert skipped[0] == line and "p1" not in got.get("projects", {})


@pytest.fixture
def env(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    return {"HOME": str(home), "XDG_CONFIG_HOME": str(tmp_path / "cfg")}


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_defaults_and_sources(env, tmp_path):
    c = cf.load_config(tmp_path, env)
    assert c.values == cf.DEFAULTS
    assert set(c.sources.values()) == {"default"}


def test_precedence_flag_env_user_project(env, tmp_path):
    write(tmp_path / "cfg" / "openalr" / "config.toml",
          'repo_settings = "trusted"\ntask_class = "u"\ndestination = "u"\n'
          'transmit = true\nlog_dir = "/u"\nrequired_tags = ["owner"]\n')
    repo = tmp_path / "repo"
    write(repo / ".alr" / "config.toml", 'task_class = "p"\ndestination = "p"\ntransmit = false\n'
          'required_tags = ["project"]\n')
    (repo / ".git").mkdir()
    sub = repo / "a" / "b"
    sub.mkdir(parents=True)
    c = cf.load_config(sub, dict(env, ALR_TASK_CLASS="e", ALR_DESTINATION="e"),
                       flags={"task_class": "f"})
    assert (c.values["task_class"], c.sources["task_class"]) == ("f", "flag")
    assert (c.values["destination"], c.sources["destination"]) == ("e", "env")
    # A project file never sets transmit or destination: the user's value stays.
    assert (c.values["transmit"], c.sources["transmit"]) == (True, "user")
    # A key a project may set: the user's value is above the project's.
    assert (c.values["required_tags"], c.sources["required_tags"]) == (["owner"], "user")
    assert (c.values["log_dir"], c.sources["log_dir"]) == ("/u", "user")
    assert sorted(c.refused) == [("destination", "p", "project"), ("transmit", False, "project")]


def test_project_walk_stops_at_git_and_never_enters_home(env, tmp_path):
    home = tmp_path / "home"
    write(home / ".alr" / "config.toml", 'task_class = "home"\n')
    inside = home / "work" / "x"
    inside.mkdir(parents=True)
    assert cf.project_config_path(inside, env) is None
    above = tmp_path / "outer"
    write(above / ".alr" / "config.toml", 'task_class = "outer"\n')
    repo = above / "repo"
    (repo / ".git").mkdir(parents=True)
    assert cf.project_config_path(repo, env) is None


def test_bad_values_refused(env, tmp_path):
    write(tmp_path / "cfg" / "openalr" / "config.toml", 'profile = "team"\n')
    with pytest.raises(cf.ConfigError):
        cf.load_config(tmp_path, env)


def test_state_root_xdg(env, tmp_path):
    assert paths.state_root(env) == tmp_path / "home" / ".local" / "state" / "openalr"
    assert paths.state_root(dict(env, XDG_STATE_HOME="/s")).as_posix() == "/s/openalr"


def test_python310_path_uses_the_minimal_parser(env, tmp_path, monkeypatch):
    monkeypatch.setattr(cf, "_tomllib", None)
    write(tmp_path / "cfg" / "openalr" / "config.toml", TEXT)
    c = cf.load_config(tmp_path, env)
    assert c.values["task_class"] == "batch" and c.user_tags == ["team:alpha", "café-free"]


# ------------------------------------------------ profile is provisioned-only

def test_profile_has_no_env_key():
    assert "profile" not in cf.ENV_KEYS


@pytest.mark.parametrize("layer", ["env", "flag", "project"])
def test_lower_layer_cannot_set_profile(env, tmp_path, layer):
    write(tmp_path / "cfg" / "openalr" / "config.toml",
          'profile = "managed"\nrepo_settings = "trusted"\n')
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    e, flags = dict(env), None
    if layer == "env":
        e["ALR_PROFILE"] = "personal"
    elif layer == "flag":
        flags = {"profile": "personal"}
    else:
        write(repo / ".alr" / "config.toml", 'profile = "personal"\n')
    c = cf.load_config(repo, e, flags)
    assert (c.profile, c.sources["profile"]) == ("managed", "user")
    assert c.refused == [("profile", "personal", layer)]


def test_lower_layer_cannot_raise_profile_either(env, tmp_path):
    c = cf.load_config(tmp_path, dict(env, ALR_PROFILE="managed"))
    assert (c.profile, c.sources["profile"]) == ("personal", "default")
    assert c.refused == [("profile", "managed", "env")]
