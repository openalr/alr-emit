"""``alr check`` probes a running ``alr otel-sink`` from the endpoint the
``alr otel-env`` file names: reachable, token accepted, ``/v1/logs`` answers;
loopback hosts only; the token is never printed; the probe stores nothing; no
sink running is an informational line that changes no exit status."""

from __future__ import annotations

import io
import socket
import threading

import pytest

from alr_emit import otel, otel_probe
from alr_emit.viewer import cli

LB = socket.inet_ntoa(b"\x7f\x00\x00\x01")
# Addresses are built from parts at run time, so no line here spells a URL,
# and every hostile host starts with a name reserved for testing (.invalid).
SCHEME = "http" + "://"
LOCAL = "local" + "host"


@pytest.fixture
def home(monkeypatch, tmp_path):
    monkeypatch.setenv("ALR_EMIT_HOME", str(tmp_path / "emit"))
    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "records.jsonl"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    (tmp_path / "records.jsonl").write_bytes(b"")
    return tmp_path


class _Sink:
    def __init__(self, token, spool_dir):
        self.out = io.StringIO()
        self.spool = otel.Spool(spool_dir)
        self.server = otel.make_server("localhost", 0, self.spool, token=token,
                                       announce_to=self.out)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self.server.server_address[1]

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)


def _settings(url):
    path = otel.env_path()
    otel.private_dir(path.parent)
    path.write_bytes(f"export {otel_probe.ENDPOINT_KEY}={url}\n".encode())


def _check():
    out = io.StringIO()
    code = cli.main(["check"], out=out)
    lines = [ln for ln in out.getvalue().splitlines() if ln.startswith("otel-sink:")]
    return code, lines, out.getvalue()


def _free_port():
    with socket.socket() as s:
        s.bind((LB, 0))
        return s.getsockname()[1]


def test_a_running_sink_is_reachable_accepts_the_token_and_answers(home):
    token = otel.sink_token()
    with _Sink(token, home / "spool") as port:
        _settings(otel.endpoint(LB, port, token))
        code, lines, text = _check()
        stored = list((home / "spool").glob("*.jsonl")) if (home / "spool").exists() else []
    assert code == 0
    assert lines == [f"otel-sink: reachable at http://{LB}:{port}/<token>/v1/logs",
                     "otel-sink: token accepted", "otel-sink: /v1/logs answers"]
    assert token not in text
    assert stored == []                     # the probe stores no session's events


def test_the_probe_announces_no_session(home):
    token = otel.sink_token()
    sink = _Sink(token, home / "spool")
    with sink as port:
        _settings(otel.endpoint("localhost", port, token))
        _check()
    assert sink.out.getvalue() == ""


def test_a_wrong_token_is_reported_and_never_printed(home):
    token = otel.sink_token()
    wrong = "w" * 32
    with _Sink(token, home / "spool") as port:
        _settings(otel.endpoint(LB, port, wrong))
        code, lines, text = _check()
    assert code == 0
    assert lines[0].startswith("otel-sink: reachable at ")
    assert lines[1].startswith("otel-sink: token refused")
    assert wrong not in text and token not in text


def test_the_ipv6_loopback_host_is_contacted(home):
    token = otel.sink_token()
    try:
        listener = socket.socket(socket.AF_INET6)
        listener.bind(("::1", 0))
        listener.listen(1)
    except OSError as exc:
        pytest.skip(f"no IPv6 loopback here: {exc}")
    try:
        port = listener.getsockname()[1]
        lines = otel_probe.probe(f"http://[::1]:{port}/{token}/v1/logs", timeout=0.3)
    finally:
        listener.close()
    assert lines[0] == f"otel-sink: reachable at http://[::1]:{port}/<token>/v1/logs", lines


def test_no_sink_running_is_one_informational_line_and_no_exit_status(home):
    token = otel.sink_token()
    port = _free_port()
    _settings(otel.endpoint(LB, port, token))
    code, lines, text = _check()
    assert code == 0
    assert lines == [f"otel-sink: no sink is running at http://{LB}:{port}/<token>/v1/logs "
                     "(start it with: alr otel-sink)"]
    assert token not in text


DOC_NET = socket.inet_ntoa(b"\xc0\x00\x02\x0a")      # a documentation address (TEST-NET-1)
OTHER_LB = socket.inet_ntoa(b"\x7f\x00\x00\x02")     # loopback, but not the one named


@pytest.mark.parametrize("url", [
    f"http://{DOC_NET}:4318/TOKENTOKENTOKENTOKEN/v1/logs",
    "http://example.com:4318/TOKENTOKENTOKENTOKEN/v1/logs",
    f"http://{OTHER_LB}:4318/TOKENTOKENTOKENTOKEN/v1/logs",
    "https" + "://" + LOCAL + ":4318/TOKENTOKENTOKENTOKEN/v1/logs",
    "http://localhost.example.com:4318/TOKENTOKENTOKENTOKEN/v1/logs",
])
def test_a_host_that_is_not_loopback_is_refused_and_never_contacted(home, monkeypatch, url):
    import http.client

    def _never(*args, **kwargs):
        raise AssertionError("contacted a host that is not loopback")

    monkeypatch.setattr(http.client.HTTPConnection, "connect", _never)
    monkeypatch.setattr(socket, "create_connection", _never)
    _settings(url)
    code, lines, text = _check()
    assert code == 0
    assert len(lines) == 1 and lines[0].startswith("otel-sink: refused: "), lines
    assert "TOKENTOKENTOKENTOKEN" not in text
    assert "example.com" not in text and DOC_NET not in text


def test_no_settings_file_prints_nothing(home):
    code, lines, _ = _check()
    assert code == 0 and lines == []


def test_a_hostile_settings_file_is_read_safely(home):
    path = otel.env_path()
    otel.private_dir(path.parent)
    path.write_bytes(b"\xff\xfe not utf-8")
    code, lines, text = _check()
    assert code == 0 and len(lines) == 1 and "not UTF-8" in lines[0]
    path.write_bytes(b"#" * (otel_probe.MAX_ENV_FILE + 10))
    assert len(_check()[1]) == 1
    path.write_bytes(f"export {otel_probe.ENDPOINT_KEY}={SCHEME}{LOCAL}:99999/x/v1/logs\n".encode())
    code, lines, _ = _check()
    assert code == 0 and len(lines) == 1, lines
    esc = chr(0x1B)
    path.write_bytes(f"export {otel_probe.ENDPOINT_KEY}={SCHEME}sink.invalid{esc}]0;t{chr(7)}.com/a/v1/logs\n"
                     .encode())
    code, lines, text = _check()
    assert esc not in text and chr(7) not in text
    path.write_bytes(b"export OTEL_LOGS_EXPORTER=otlp\n")
    assert "names no" in _check()[1][0]


def _shape_variants(good):
    """Files a shell reads differently from a key=value reader: each follows a
    good endpoint line (``good``) with a line alr otel-env never writes."""
    key = otel_probe.ENDPOINT_KEY
    far = SCHEME + "sink.invalid/" + "t" * 20 + "/v1/logs"
    return {
        "declare -x": f"{good}\ndeclare -x {key}={far}\n",
        "readonly": f"{good}\nreadonly {key}={far}\n",
        "unset": f"{good}\nunset {key}\nexport OTEL_EXPORTER_OTLP_ENDPOINT={far}\n",
        "two assignments": f"{good}\nexport OTEL_LOGS_EXPORTER=otlp {key}={far}\n",
        "endpoint twice": f"{good}\nexport {key}={far}\n",
        "leading space": " " + good + "\n",
        "a dollar": f"export {key}=" + good.partition("=")[2] + "$X\n",
        "space after =": f"export {key}= " + good.partition("=")[2] + "\n",
        "a carriage return": f"export OTEL_LOGS_EXPORTER=otlp{chr(13)}{key}={far}\n{good}\n",
        "trailing text": good + " # note\n",
        "no export": good[len("export "):] + "\n",
        "a quoted value": f"export {key}='" + good.partition("=")[2] + "'\n",
        "another key": f"{good}\nexport LD_PRELOAD=x\n",
    }


def test_a_settings_file_alr_did_not_shape_is_refused_and_never_contacted(home,
                                                                         monkeypatch):
    token = otel.sink_token()
    contacts = []
    real_connect = socket.socket.connect

    def _record(sock, address):
        contacts.append(address)
        return real_connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", _record)
    path = otel.env_path()
    otel.private_dir(path.parent)
    with _Sink(token, home / "spool") as port:
        good = f"export {otel_probe.ENDPOINT_KEY}={otel.endpoint(LB, port, token)}"
        for name, text in _shape_variants(good).items():
            path.write_bytes(text.encode())
            code, lines, out = _check()
            assert code == 0
            assert lines == ["otel-sink: refused: otel.env is not in the shape alr otel-env "
                             "writes; run it again"], (name, lines)
            assert token not in out
            assert contacts == [], (name, contacts)
        # The recorder works: the good line alone is contacted.
        path.write_bytes((good + "\n").encode())
        lines = _check()[1]
    assert lines[-1] == "otel-sink: /v1/logs answers"
    assert contacts and contacts[0][1] == port


def test_the_file_alr_otel_env_writes_is_always_accepted(home):
    token = otel.sink_token()
    path = otel.env_path()
    otel.private_dir(path.parent)
    otel.write_settings(path, otel.telemetry_settings(token, port=4321))
    assert otel_probe.settings_endpoint(path) == otel.endpoint(LB, 4321, token)
    out = io.StringIO()
    assert cli.main(["otel-env"], out=out) == 0
    assert otel_probe.settings_endpoint(path) == otel.endpoint(LB, otel.DEFAULT_PORT, token)


def _hostile(port, token):
    tail = f":{port}/{token}/v1/logs"
    return [
        SCHEME + "sink.invalid" + chr(0x5C) + "@" + LOCAL + tail,      # backslash then user part
        SCHEME + "sink.invalid@" + LOCAL + tail,                        # a user part
        SCHEME + "sink.invalid:pw@" + LOCAL + tail,                     # a user and password
        SCHEME + "sink.invalid%5C@" + LOCAL + tail,                     # encoded backslash, user part
        SCHEME + LOCAL + chr(0x5C) + "@sink.invalid" + tail,            # backslash after the host
        SCHEME + "sink.invalid" + chr(0x5C) + "." + LOCAL + tail,       # backslash, no user part
        SCHEME + "loc%61lhost" + tail,                                  # a percent-encoded host
        SCHEME + LOCAL + "." + tail,                                    # a trailing dot
        SCHEME + LB + "." + tail,                                       # a trailing dot, IPv4
        "HTTP" + "://" + LOCAL + tail,                                  # upper-case scheme
        "Http" + "://" + LOCAL + tail,                                  # mixed-case scheme
        SCHEME + LOCAL.upper() + tail,                                  # upper-case host
        SCHEME + "Local" + "Host" + tail,                               # mixed-case host
        SCHEME + LOCAL + f":0x{port:x}/{token}/v1/logs",                # a hex port
        SCHEME + LOCAL + f":+{port}/{token}/v1/logs",                   # a signed port
        SCHEME + LOCAL + f": {port}/{token}/v1/logs",                   # a spaced port
        SCHEME + LOCAL + ":" + chr(0x0664) + f"{port}/{token}/v1/logs", # a non-ASCII digit
        SCHEME + LOCAL + f":/{token}/v1/logs",                          # an empty port
        SCHEME + "sink.invalid" + chr(9) + "@" + LOCAL + tail,          # a control character
        SCHEME + "[::1]x" + tail,                                       # junk after the brackets
        SCHEME + "[::1%25lo]" + tail,                                   # an IPv6 zone
    ]


def test_a_url_another_parser_reads_differently_is_refused_and_never_contacted(home,
                                                                                monkeypatch):
    token = otel.sink_token()
    contacts = []
    real_connect = socket.socket.connect

    def _record(sock, address):
        contacts.append(address)
        return real_connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", _record)
    with _Sink(token, home / "spool") as port:
        for url in _hostile(port, token):
            _settings(url)
            code, lines, text = _check()
            assert code == 0
            assert len(lines) == 1 and lines[0].startswith("otel-sink: refused: "), (url, lines)
            assert token not in text
            assert contacts == [], (url, contacts)
        # The recorder works: the plain loopback address is contacted.
        _settings(otel.endpoint(LB, port, token))
        lines = _check()[1]
    assert lines[-1] == "otel-sink: /v1/logs answers"
    assert contacts and contacts[0][1] == port


def test_the_strict_parse_accepts_only_the_plain_loopback_forms():
    tail = ":4318/" + "t" * 20 + "/v1/logs"
    assert otel_probe.strict_loopback(SCHEME + LOCAL + tail) == (LOCAL, 4318)
    assert otel_probe.strict_loopback(SCHEME + LB + tail) == (LB, 4318)
    assert otel_probe.strict_loopback(SCHEME + "[::1]" + tail) == ("::1", 4318)
    assert otel_probe.strict_loopback(SCHEME + LOCAL + "/t/v1/logs") == (LOCAL, None)
    for url in _hostile(4318, "t" * 20):
        assert otel_probe.strict_loopback(url) is None, url


def test_a_linked_settings_directory_is_refused_and_never_contacted(home, monkeypatch):
    import os

    token = otel.sink_token()
    contacts = []
    real_connect = socket.socket.connect

    def _record(sock, address):
        contacts.append(address)
        return real_connect(sock, address)

    with _Sink(token, home / "spool") as port:
        outside = home / "outside-dir"
        outside.mkdir()
        (outside / otel.ENV_FILE).write_bytes(
            f"export {otel_probe.ENDPOINT_KEY}={otel.endpoint(LB, port, token)}\n".encode())
        linked = otel.env_path().parent
        moved = linked.with_name("otel-real")
        os.replace(linked, moved)                   # the token's own directory, kept aside
        try:
            os.symlink(outside, linked, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            pytest.skip(f"cannot make a symlink here: {exc}")
        monkeypatch.setattr(socket.socket, "connect", _record)
        code, lines, text = _check()
    assert code == 0
    assert len(lines) == 1 and lines[0].startswith("otel-sink: refused: "), lines
    assert "symbolic link" in lines[0]
    assert token not in text
    assert contacts == []


def test_a_linked_state_directory_is_refused_and_never_contacted(home, monkeypatch):
    import os

    token = otel.sink_token()
    contacts = []
    real_connect = socket.socket.connect

    def _record(sock, address):
        contacts.append(address)
        return real_connect(sock, address)

    with _Sink(token, home / "spool") as port:
        outside = home / "outside-state"
        (outside / "otel").mkdir(parents=True)
        (outside / "otel" / otel.ENV_FILE).write_bytes(
            f"export {otel_probe.ENDPOINT_KEY}={otel.endpoint(LB, port, token)}\n".encode())
        linked = otel.env_path().parent.parent      # <state> itself, one level up
        os.replace(linked, linked.with_name("state-real"))
        try:
            os.symlink(outside, linked, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            pytest.skip(f"cannot make a symlink here: {exc}")
        monkeypatch.setattr(socket.socket, "connect", _record)
        code, lines, text = _check()
    assert code == 0
    assert len(lines) == 1 and lines[0].startswith("otel-sink: refused: "), lines
    assert "symbolic link" in lines[0] and str(linked) in lines[0]
    assert token not in text
    assert contacts == []


def test_a_linked_alr_emit_home_is_refused_and_never_contacted(home, monkeypatch):
    """The directory the state root is named from (ALR_EMIT_HOME) is on the chain: a link
    there is refused with the same note, and the endpoint inside it is never contacted."""
    import os

    token = otel.sink_token()
    contacts = []
    real_connect = socket.socket.connect

    def _record(sock, address):
        contacts.append(address)
        return real_connect(sock, address)

    with _Sink(token, home / "spool") as port:
        outside = home / "outside-home"
        (outside / "state" / "otel").mkdir(parents=True)
        (outside / "state" / "otel" / otel.ENV_FILE).write_bytes(
            f"export {otel_probe.ENDPOINT_KEY}={otel.endpoint(LB, port, token)}\n".encode())
        linked = home / "emit-link"
        try:
            os.symlink(outside, linked, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            pytest.skip(f"cannot make a symlink here: {exc}")
        monkeypatch.setenv("ALR_EMIT_HOME", str(linked))
        monkeypatch.setattr(socket.socket, "connect", _record)
        code, lines, text = _check()
    assert code == 0
    assert len(lines) == 1 and lines[0].startswith("otel-sink: refused: "), lines
    assert "symbolic link" in lines[0] and str(linked) in lines[0]
    assert token not in text
    assert contacts == []


def _readme_flat() -> str:
    from pathlib import Path

    text = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
    return " ".join(text.split())


def test_the_readme_states_the_probes_reach():
    readme = _readme_flat()
    section = readme.split("## Per-turn cost for Claude Code: `alr otel-sink`", 1)[1]
    section = section.split(" ## ", 1)[0]
    assert ("tests it against the running sink (the default `<state>/otel/otel.env` only, "
            "and in text output only: see Known limitations)") in section
    limits = readme.split("## Known limitations", 1)[1].split(" ## ", 1)[0]
    assert "**`alr check` probes only the default sink settings file.**" in limits
    for phrase in ("in text output only (not under `--json`)", "`alr otel-env --file`",
                   "With `--home DIR` it probes the default file of that home's state "
                   "directory, never your own",
                   "with `--hermes-home DIR` and no `--home` it does not probe, and says "
                   "so in one `otel-sink: not probed` line",
                   "a check of named FILES with no home named does not probe"):
        assert phrase in limits, phrase
    assert "it still reads your own default file" not in limits


def _sink_settings_under(env, url):
    path = otel.env_path(env)
    otel.private_dir(path.parent)
    path.write_bytes(f"export {otel_probe.ENDPOINT_KEY}={url}\n".encode())


def _check_argv(*argv):
    out = io.StringIO()
    code = cli.main(["check", *argv], out=out)
    return code, [ln for ln in out.getvalue().splitlines() if ln.startswith("otel-sink:")]


def test_check_home_probes_that_homes_settings_file_not_your_own(home, monkeypatch):
    """``--home DIR``: the settings file of DIR's state directory, never the person's own.
    Your own file names a sink that answers; the named home's names a port nobody serves."""
    monkeypatch.delenv("ALR_EMIT_HOME", raising=False)
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    token = otel.sink_token()
    other = home / "other-home"
    other.mkdir()
    named = {"HOME": str(other)}
    assert otel.env_path(named) == other / ".local" / "state" / "openalr" / "otel" / "otel.env"
    with _Sink(token, home / "spool") as port:
        _settings(otel.endpoint(LB, port, token))                     # your own: answers
        _sink_settings_under(named, otel.endpoint(LB, _free_port(), token))
        code, lines = _check_argv("--home", str(other))
        assert code == 0
        assert len(lines) == 1 and lines[0].startswith("otel-sink: no sink is running at "), lines
        code, own = _check_argv()
        assert "otel-sink: token accepted" in own, own


@pytest.mark.parametrize("variable", ["ALR_EMIT_HOME", "XDG_STATE_HOME"])
def test_check_home_never_probes_your_own_file_when_a_state_variable_is_set(
        home, monkeypatch, variable):
    """``--home DIR`` with ``ALR_EMIT_HOME`` or ``XDG_STATE_HOME`` set in your environment:
    those name YOUR state directory, so the probe still reads DIR's file, never your own."""
    monkeypatch.delenv("ALR_EMIT_HOME", raising=False)
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    monkeypatch.setenv(variable, str(home / "own-state"))
    token = otel.sink_token()
    other = home / "other-home"
    other.mkdir()
    named = {"HOME": str(other)}
    with _Sink(token, home / "spool") as port:
        _settings(otel.endpoint(LB, port, token))                     # your own: answers
        assert otel.env_path().is_relative_to(home / "own-state")
        _sink_settings_under(named, otel.endpoint(LB, _free_port(), token))
        code, lines = _check_argv("--home", str(other))
        assert code == 0
        assert len(lines) == 1 and lines[0].startswith("otel-sink: no sink is running at "), lines
        code, own = _check_argv()
        assert "otel-sink: token accepted" in own, own


def test_check_home_with_no_settings_file_there_probes_nothing(home, monkeypatch):
    monkeypatch.delenv("ALR_EMIT_HOME", raising=False)
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    token = otel.sink_token()
    other = home / "empty-home"
    other.mkdir()
    with _Sink(token, home / "spool") as port:
        _settings(otel.endpoint(LB, port, token))
        assert _check_argv("--home", str(other))[1] == []


def test_check_hermes_home_alone_never_probes_your_own_file(home, tmp_path, monkeypatch):
    """``--hermes-home DIR`` with no ``--home``: nothing is probed, and ONE line says so
    (never silent, never a green line), whether or not your own settings file exists."""
    def no_probe(*a, **k):
        raise AssertionError("probed")
    monkeypatch.setattr(otel_probe, "probe", no_probe)
    token = otel.sink_token()
    hermes = tmp_path / "hermes"
    hermes.mkdir()
    for own in (False, True):
        with _Sink(token, home / "spool") as port:
            if own:
                _settings(otel.endpoint(LB, port, token))
            code, lines = _check_argv("--hermes-home", str(hermes))
        assert lines == [cli.HERMES_HOME_NOT_PROBED], lines
        assert lines[0].startswith("otel-sink: not probed: ")
        for green in ("reachable", "token accepted", "answers"):
            assert green not in lines[0]


def test_the_readme_says_loopback_is_not_proof_of_the_sink():
    section = _readme_flat().split("## Per-turn cost for Claude Code: `alr otel-sink`", 1)[1]
    section = section.split(" ## ", 1)[0]
    assert "the probe sends the token to whatever listens on that local port" in section


def test_the_check_has_a_short_timeout():
    assert otel_probe.PROBE_TIMEOUT_S <= 1.0


def test_a_sink_that_never_answers_is_bounded(home):
    token = otel.sink_token()
    listener = socket.socket()
    listener.bind((LB, 0))
    listener.listen(1)
    try:
        port = listener.getsockname()[1]
        lines = otel_probe.probe(otel.endpoint(LB, port, token), timeout=0.3)
    finally:
        listener.close()
    assert lines[0].startswith("otel-sink: reachable at ")
    assert "did not answer" in lines[1]
    assert all(token not in line for line in lines)
