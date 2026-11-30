"""``alr syslog send`` over TLS needs Python 3.11 or later, and ``alr check`` warns
when this Python's OpenSSL is older than 3.0. Every version here is stubbed and no
test opens a connection: a connect attempt fails the test."""

from __future__ import annotations

import io
import json
import socket
from pathlib import Path

import pytest
import syslog_support as sup

from alr_emit import syslog_send as ss
from alr_emit.viewer import cli

LB = sup.LOOPBACK


@pytest.fixture(autouse=True)
def _no_network(monkeypatch, tmp_path):
    home = tmp_path / "emit-home"
    home.mkdir()
    monkeypatch.setenv("ALR_EMIT_HOME", str(home))

    def refuse(*args, **kwargs):
        raise AssertionError(f"a connection was attempted: {args!r}")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


@pytest.fixture
def data(tmp_path) -> Path:
    path = tmp_path / "r.jsonl"
    doc = {"alr_schema": "alr/0.1", "alr_id": "a1", "request_id": "r1",
           "finished_at": "2026-03-04T05:06:07Z"}
    path.write_text(json.dumps(doc) + "\n", encoding="utf-8")
    return path


def _send(argv, capsys, connect=None):
    if connect is None:
        out = io.StringIO()
        code = cli.main(["syslog", "send", *argv], out=out)
        return code, out.getvalue(), capsys.readouterr().err
    args = cli.build_parser().parse_args(["syslog", "send", *argv])
    out, err = io.StringIO(), io.StringIO()
    code = ss.run(args, out, err, connect=connect)
    return code, out.getvalue(), err.getvalue()


def test_a_tls_send_on_python_3_10_refuses_with_one_line(monkeypatch, data, tmp_path, capsys):
    monkeypatch.setattr(ss, "_python_version", lambda: (3, 10))
    code, out, err = _send(["--to", f"tls://{LB}:6514", str(data)], capsys)   # a connect fails
    assert code == 1 and out == ""
    assert err.splitlines() == [
        "alr: syslog over TLS needs Python 3.11 or later (this is Python 3.10); nothing was sent"]
    assert not (tmp_path / "emit-home" / "syslog").exists()          # no cursor either


def test_the_refusal_comes_before_any_transport_is_used(monkeypatch, data, capsys):
    monkeypatch.setattr(ss, "_python_version", lambda: (3, 9))
    calls = []
    with pytest.raises(ss.Refused, match="needs Python 3.11 or later"):
        _send(["--to", f"tls://{LB}:6514", str(data)], capsys,
              connect=lambda t, c: calls.append(t) or sup.FakeConnection(LB))
    assert calls == []


@pytest.mark.parametrize("version", [(3, 11), (3, 12), (3, 14), (4, 0)])
def test_python_3_11_and_later_may_send_over_tls(monkeypatch, version):
    monkeypatch.setattr(ss, "_python_version", lambda: version)
    assert ss.tls_python_refusal() is None


def test_a_tls_send_on_3_11_reaches_the_transport(monkeypatch, data, capsys):
    monkeypatch.setattr(ss, "_python_version", lambda: (3, 11))
    fake = sup.FakeConnection(LB)
    code, _, _ = _send(["--to", f"tls://{LB}:6514", str(data)], capsys,
                       connect=lambda t, c: fake)
    assert code == 0 and len(fake.sent) == 1


def test_tcp_and_a_tls_dry_run_are_not_refused_on_3_10(monkeypatch, data, capsys):
    monkeypatch.setattr(ss, "_python_version", lambda: (3, 10))
    fake = sup.FakeConnection(LB)
    code, _, _ = _send(["--to", f"tcp://{LB}:514", str(data)], capsys, connect=lambda t, c: fake)
    assert code == 0 and len(fake.sent) == 1
    code, out, err = _send(["--to", f"tls://{LB}:6514", "--dry-run", str(data)], capsys)
    assert code == 0 and "Python" not in err


# ------------------------------------------------------------- alr check

def _check_text(capsys) -> list[str]:
    out = io.StringIO()
    cli.main(["check"], out=out)
    return out.getvalue().splitlines()


@pytest.fixture
def check_home(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "records.jsonl"))
    (tmp_path / "records.jsonl").write_bytes(b"")


@pytest.mark.parametrize("info,text", [((1, 1), "OpenSSL 1.1.1w  11 Sep 2023"),
                                       ((0, 9), "OpenSSL 0.9.8zh 3 Dec 2015")])
def test_check_warns_once_on_an_openssl_older_than_3_0(monkeypatch, check_home, capsys,
                                                       info, text):
    monkeypatch.setattr(ss, "_openssl_version", lambda: (info, text))
    warned = [line for line in _check_text(capsys) if "OpenSSL" in line]
    assert warned == [f"warning: this Python is linked with {text}, older than OpenSSL 3.0; "
                      "alr syslog send over tls:// is not supported with it"]


@pytest.mark.parametrize("info", [(3, 0), (3, 5), (4, 0)])
def test_check_says_nothing_on_openssl_3_0_or_later(monkeypatch, check_home, capsys, info):
    monkeypatch.setattr(ss, "_openssl_version", lambda: (info, "OpenSSL x"))
    assert [line for line in _check_text(capsys) if "OpenSSL" in line] == []


def test_the_openssl_text_is_cleaned_and_cut(monkeypatch):
    hostile = "OpenSSL 1.0" + chr(0x1B) + "[2J" + chr(0x202E) + "x" * 200
    monkeypatch.setattr(ss, "_openssl_version", lambda: ((1, 0), hostile))
    [line] = ss.openssl_check_lines()
    assert chr(0x1B) not in line and chr(0x202E) not in line
    assert "OpenSSL 1.0?[2J?" in line and "x" * 65 not in line


def test_the_real_values_are_read_from_this_python():
    import ssl
    import sys

    assert ss._python_version() == tuple(sys.version_info[:2])
    assert ss._openssl_version() == (tuple(ssl.OPENSSL_VERSION_INFO[:2]), ssl.OPENSSL_VERSION)


def test_the_openssl_read_lives_in_the_transport_module():
    """The version is read where ``ssl`` is imported (syslog_transport), so
    syslog_send itself imports no networking module."""
    import ast
    import ssl

    from alr_emit import syslog_transport

    assert syslog_transport.openssl_version() == (tuple(ssl.OPENSSL_VERSION_INFO[:2]),
                                                  ssl.OPENSSL_VERSION)
    tree = ast.parse(Path(ss.__file__).read_text(encoding="utf-8"))
    imported = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import)
                for alias in node.names}
    assert "ssl" not in imported
