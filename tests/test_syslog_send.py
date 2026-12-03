"""``alr syslog send``: arguments, refusals, file reading and --dry-run (no network)."""

from __future__ import annotations

import ast
import io
import json
import socket
import subprocess
import sys
from pathlib import Path

import pytest
import syslog_support as sup

from alr_emit import syslog_frame as sf
from alr_emit import syslog_send as ss
from alr_emit.viewer import cli

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
LB = sup.LOOPBACK


def rec(n: int, **extra) -> bytes:
    doc = {"alr_schema": "alr/0.1", "alr_id": f"a{n}", "request_id": f"r{n}",
           "finished_at": f"2026-03-04T05:06:{n:02d}Z", **extra}
    return json.dumps(doc, separators=(",", ":")).encode("utf-8")


def write(path: Path, *lines: bytes, tail: bytes = b"") -> Path:
    path.write_bytes(b"".join(line + b"\n" for line in lines) + tail)
    return path


def run(argv, capsys):
    out = io.StringIO()
    code = cli.main(["syslog", "send", *argv], out=out)
    return code, out.getvalue(), capsys.readouterr().err


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """No test in this file may open a network connection."""
    def boom(*a, **k):
        raise AssertionError("network used")
    monkeypatch.setattr(socket, "socket", boom)
    monkeypatch.setattr(socket, "create_connection", boom)


# ------------------------------------------------------------------ targets

@pytest.mark.parametrize("text, scheme, host, port", [
    (f"tcp://{LB}:514", "tcp", f"{LB}", 514),
    ("tls://logs.example:6514", "tls", "logs.example", 6514),
    ("TLS://Logs.Example:6514", "tls", "logs.example", 6514),
    ("tls://[::1]:6514", "tls", "::1", 6514),
    ("tcp://localhost:65535", "tcp", "localhost", 65535),
])
def test_parse_target(text, scheme, host, port):
    target = ss.parse_target(text)
    assert (target.scheme, target.host, target.port) == (scheme, host, port)


def test_udp_is_refused_with_the_reason_and_nothing_is_sent(tmp_path, capsys):
    f = write(tmp_path / "r.jsonl", rec(1))
    code, out, err = run(["--to", f"udp://{LB}:514", str(f)], capsys)
    assert code == 1 and out == ""
    assert "UDP is not offered" in err and "tcp://" in err and "tls://" in err


@pytest.mark.parametrize("text", [
    "", f"{LB}:514", "tcp://", "tcp://host", "tcp://host:", "tcp://host:0",
    "tcp://host:65536", "tcp://host:abc", "tcp://:514", "tcp://host:514/path",
    "tcp://host:514?x=1", "tcp://host:514#f", "http://logs.example.com:514", "syslog://host:514",
    "tcp://user@host:514", "tcp://user:pw@host:514", "tls://[::1:6514",
])
def test_bad_targets_are_refused(text):
    with pytest.raises(ss.Refused):
        ss.parse_target(text)


def test_credentials_in_a_target_are_refused_without_echoing_them():
    with pytest.raises(ss.Refused) as caught:
        ss.parse_target("tls://alice:hunter2@host:6514")
    assert "hunter2" not in str(caught.value) and "alice" not in str(caught.value)


def test_no_option_takes_a_credential_or_turns_verification_off():
    sub = cli.build_parser()._subparsers._group_actions[0].choices["syslog"]
    send = sub._subparsers._group_actions[0].choices["send"]
    flags = {flag for action in send._actions for flag in action.option_strings}
    assert flags == {"-h", "--help", "--to", "--ca-file", "--facility", "--hostname",
                     "--dry-run"}


def test_to_is_required(capsys):
    with pytest.raises(SystemExit) as caught:
        cli.main(["syslog", "send", "--dry-run"])
    assert caught.value.code == 2


@pytest.mark.parametrize("facility", ["-1", "24", "100"])
def test_facility_must_be_0_to_23(facility, tmp_path, capsys):
    f = write(tmp_path / "r.jsonl", rec(1))
    code, out, err = run(["--to", f"tcp://{LB}:1", "--dry-run", f"--facility={facility}",
                          str(f)], capsys)
    assert code == 1 and "facility" in err and out == ""


@pytest.mark.parametrize("facility", ["x", "1.5", ""])
def test_facility_must_be_an_integer(facility, tmp_path):
    f = write(tmp_path / "r.jsonl", rec(1))
    with pytest.raises(SystemExit) as caught:
        cli.main(["syslog", "send", "--to", f"tcp://{LB}:1", "--dry-run",
                  f"--facility={facility}", str(f)])
    assert caught.value.code == 2


@pytest.mark.parametrize("name", ["a b", "café", "x" * 256])
def test_hostname_is_validated(name, tmp_path, capsys):
    f = write(tmp_path / "r.jsonl", rec(1))
    code, out, err = run(["--to", f"tcp://{LB}:1", "--dry-run", "--hostname", name,
                          str(f)], capsys)
    assert code == 1 and "HOSTNAME" in err and out == ""


def test_ca_file_is_for_tls_only(tmp_path, capsys):
    f = write(tmp_path / "r.jsonl", rec(1))
    ca = tmp_path / "ca.pem"
    ca.write_text("x")
    code, _, err = run(["--to", f"tcp://{LB}:1", "--ca-file", str(ca), "--dry-run",
                          str(f)], capsys)
    assert code == 1 and "--ca-file" in err and "tls://" in err


def test_ca_file_must_exist(tmp_path, capsys):
    f = write(tmp_path / "r.jsonl", rec(1))
    code, _, err = run(["--to", f"tls://{LB}:1", "--ca-file", str(tmp_path / "none.pem"),
                          "--dry-run", str(f)], capsys)
    assert code == 1 and "none.pem" in err


def test_missing_file_is_refused_before_anything_is_read(tmp_path, capsys):
    good = write(tmp_path / "r.jsonl", rec(1))
    code, out, err = run(["--to", f"tcp://{LB}:1", "--dry-run", str(good),
                          str(tmp_path / "gone.jsonl")], capsys)
    assert code == 1 and out == "" and "gone.jsonl" in err


def test_default_file_is_the_emitters_sink(tmp_path, monkeypatch, capsys):
    sink = write(tmp_path / "sink.jsonl", rec(1))
    monkeypatch.setenv("ALR_EMIT_SINK", str(sink))
    code, out, _ = run(["--to", f"tcp://{LB}:1", "--dry-run"], capsys)
    assert code == 0 and out.count("\n") == 1


def test_no_default_file_is_a_refusal(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "none.jsonl"))
    code, _, err = run(["--to", f"tcp://{LB}:1", "--dry-run"], capsys)
    assert code == 1 and "no records yet" in err


# ------------------------------------------------------------------ reading

def test_dry_run_prints_the_exact_frames(tmp_path, capsys):
    f = write(tmp_path / "r.jsonl", rec(1), rec(2))
    code, out, _ = run(["--to", f"tcp://{LB}:514", "--dry-run", str(f)], capsys)
    expected = ""
    for n in (1, 2):
        message = sf.build_message(rec(n))
        expected += sf.frame(message).decode("utf-8") + "\n"
    assert (code, out) == (0, expected)
    assert out.splitlines()[0].startswith(
        f"{len(sf.build_message(rec(1)))} <14>1 2026-03-04T05:06:01Z - alr - alr - {{")


def test_dry_run_options_reach_the_header(tmp_path, capsys):
    f = write(tmp_path / "r.jsonl", rec(1))
    code, out, _ = run(["--to", f"tcp://{LB}:514", "--dry-run", "--facility", "16",
                        "--hostname", "box", str(f)], capsys)
    assert code == 0 and " <134>1 2026-03-04T05:06:01Z box alr - alr - {" in out


def test_malformed_lines_are_counted_reported_by_position_and_fail_the_run(tmp_path, capsys):
    f = write(tmp_path / "r.jsonl", rec(1), b'{"note":"PRIVATE-MARKER"', b"[1]", rec(2))
    code, out, err = run(["--to", f"tcp://{LB}:514", "--dry-run", str(f)], capsys)
    assert code == 1
    assert out.count("\n") == 2                       # both good records are still printed
    assert f"{f}:2: not JSON" in err and f"{f}:3: not a JSON object" in err
    assert "2 lines were not sent" in err
    assert "PRIVATE-MARKER" not in err and "PRIVATE-MARKER" not in out


def test_dry_run_continues_past_a_record_with_a_non_ascii_timestamp_digit(tmp_path, capsys):
    odd = rec(2, finished_at="2026-03-04T05:06:07.\u0663Z", note="PRIVATE-MARKER")
    f = write(tmp_path / "r.jsonl", rec(1), odd, rec(3))
    code, out, err = run(["--to", f"tcp://{LB}:514", "--dry-run", str(f)], capsys)
    assert code == 0 and out.count("\n") == 3 and "Traceback" not in err
    assert out.splitlines()[1].split(" ", 3)[1:3] == ["<14>1", "-"]       # TIMESTAMP is NILVALUE
    assert "PRIVATE-MARKER" not in err and "\u0663" not in err


def test_blank_lines_are_skipped_and_counted(tmp_path, capsys):
    f = tmp_path / "r.jsonl"
    f.write_bytes(rec(1) + b"\n\n   \n" + rec(2) + b"\n")
    code, out, err = run(["--to", f"tcp://{LB}:514", "--dry-run", str(f)], capsys)
    assert code == 0 and out.count("\n") == 2 and "2 blank lines skipped" in err


def test_an_unterminated_last_line_is_left_for_a_later_run(tmp_path, capsys):
    f = write(tmp_path / "r.jsonl", rec(1), tail=rec(2))      # no final newline
    code, out, err = run(["--to", f"tcp://{LB}:514", "--dry-run", str(f)], capsys)
    assert code == 0 and out.count("\n") == 1
    assert "unterminated" in err and f"{f}:2" in err


def test_a_crlf_line_is_sent_without_its_terminator(tmp_path, capsys):
    f = tmp_path / "r.jsonl"
    f.write_bytes(rec(1) + b"\r\n")
    code, out, _ = run(["--to", f"tcp://{LB}:514", "--dry-run", str(f)], capsys)
    assert code == 0 and out.endswith("}\n") and "\r" not in out


def test_a_directory_contributes_its_jsonl_files_sorted(tmp_path, capsys):
    d = tmp_path / "d"
    d.mkdir()
    write(d / "b.jsonl", rec(2))
    write(d / "a.jsonl", rec(1))
    (d / "ignored.txt").write_text("x")
    code, out, _ = run(["--to", f"tcp://{LB}:514", "--dry-run", str(d)], capsys)
    assert code == 0
    assert [json.loads(line.split(" ", 8)[8])["alr_id"] for line in out.splitlines()] == ["a1", "a2"]


def test_a_non_utf8_line_is_reported_not_sent(tmp_path, capsys):
    f = tmp_path / "r.jsonl"
    f.write_bytes(b'{"a":"\xff"}\n' + rec(1) + b"\n")
    code, out, err = run(["--to", f"tcp://{LB}:514", "--dry-run", str(f)], capsys)
    assert code == 1 and out.count("\n") == 1 and f"{f}:1: not valid UTF-8" in err


def test_the_report_of_bad_lines_is_capped_but_the_count_is_exact(tmp_path, capsys):
    f = write(tmp_path / "r.jsonl", *([b"nope"] * 50))
    code, _, err = run(["--to", f"tcp://{LB}:514", "--dry-run", str(f)], capsys)
    assert code == 1 and "50 lines were not sent" in err
    assert err.count(": not JSON") == ss.MAX_REPORTED_LINES and "and 30 more" in err


def test_dry_run_touches_no_cursor_and_no_network(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("ALR_EMIT_HOME", str(home))
    f = write(tmp_path / "r.jsonl", rec(1))
    code, _, _ = run(["--to", f"tls://{LB}:6514", "--dry-run", str(f)], capsys)
    assert code == 0 and list(home.iterdir()) == []


# ------------------------------------------------------------------ hooks

def test_hook_entry_points_import_nothing_from_the_syslog_modules():
    code = (
        "import sys; sys.path.insert(0, sys.argv[1])\n"
        "import alr_emit.kit, alr_emit.taghook, alr_emit.sink, alr_emit.session\n"
        "import alr_emit.viewer.cli\n"
        "import alr_emit.adapters.claude_code, alr_emit.adapters.grok, alr_emit.adapters.grok_tui\n"
        "bad = sorted(m for m in sys.modules if m.startswith('alr_emit.syslog'))\n"
        "print(bad)\n"
        "sys.exit(1 if bad else 0)\n"
    )
    done = subprocess.run([sys.executable, "-I", "-c", code, str(PACKAGE_ROOT)],
                          check=False, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, cwd=str(PACKAGE_ROOT.parent))
    assert done.returncode == 0, done.stdout + done.stderr


def _imports(path: Path) -> list[tuple[str, bool]]:
    """(module, at_top_level) for every import in a file."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    top = set(map(id, tree.body))
    found = []
    for node in ast.walk(tree):
        names = []
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [(node.module or "") + "." + a.name for a in node.names] + [node.module or ""]
        found.extend((n, id(node) in top) for n in names)
    return found


def test_only_the_viewer_command_imports_the_syslog_modules_and_only_inside_a_function():
    for path in (PACKAGE_ROOT / "alr_emit").rglob("*.py"):
        if path.name.startswith("syslog_"):
            continue
        for module, top in _imports(path):
            if "syslog_" in module:
                assert path.name == "cli.py" and not top, (path, module)


def test_the_frame_builder_has_no_network_or_file_imports():
    modules = {m.split(".")[0] for m, _ in _imports(PACKAGE_ROOT / "alr_emit" / "syslog_frame.py")}
    assert not modules & {"socket", "ssl", "select", "selectors", "urllib", "http", "os", "pathlib"}


# ------------------------------------------------------------------ README

README = (PACKAGE_ROOT / "MANUAL.md").read_text(encoding="utf-8")


def _syslog_section() -> str:
    start = README.index("## Forwarding records to syslog")
    end = README.index("\n## ", start + 1)
    return README[start:end]


@pytest.mark.parametrize("needle", [
    "https://www.rfc-editor.org/rfc/rfc5424", "The Syslog Protocol",
    "https://www.rfc-editor.org/rfc/rfc5425",
    "Transport Layer Security (TLS) Transport Mapping for Syslog",
    "https://www.rfc-editor.org/rfc/rfc6587", "Transmission of Syslog Messages over TCP",
    "octet counting", "UDP is not offered", "SHOULD use a stream transport",
    "clear text", "--hostname", "--facility", "--dry-run", "--ca-file", "at-least-once",
    "duplicates", "ALR_EMIT_HOME", "not re-serialized", "byte order mark",
])
def test_readme_section_covers(needle):
    assert needle in _syslog_section()


@pytest.mark.parametrize("needle", [
    "confirmed checkpoint", "SIOCOUTQ", "256 frames or 1 MiB", "close_notify",
    "the cursor stays at the last confirmed checkpoint", "written, unconfirmed",
    "never skips a record it could not confirm", "deduplicate on `alr_id`",
    "dies before processing them", "judges the connected address, not the name you typed",
    "closes after it has seen the end of `alr`'s stream",
    "already there before `alr` ends its own confirms nothing",
    "cannot be told from a clean close that answers it",
    ("an end of stream that reaches `alr` after its last look, just before it ends its own, "
     "is taken as the answer, whether or not the receiver read that end"),
    "That last look is what orders the two ends, for `tls://` as for `tcp://`",
    "the window runs from that look to the end of the close_notify exchange",
    "the first byte of data `alr` receives from it, at any point in the run",
    "(TLS session tickets are not data), makes the close not clean",
    "every record since the last saved cursor",
    "a reset, or any error, while `alr` waits for it is never a clean close",
])
def test_readme_states_what_sent_means(needle):
    assert needle in " ".join(_syslog_section().split())


def test_readme_measures_the_tls_window_only_on_a_python_that_sends_over_tls():
    """A tls:// send refuses on Python 3.10, so the close-window measurement names only
    the Pythons that send."""
    flat = " ".join(_syslog_section().split())
    assert ("(100 runs for each case, on Python 3.11 and 3.14, with and without the TCP state; "
            "a `tls://` send needs Python 3.11 or later)") in flat
    assert "3.10, 3.11 and 3.14" not in flat


def test_readme_does_not_promise_a_record_is_never_skipped():
    assert "a record is never skipped" not in " ".join(_syslog_section().split())


def test_readme_never_calls_delivery_at_least_once_without_the_qualifier():
    section = " ".join(_syslog_section().split())
    count = section.count("at-least-once")
    assert count >= 1
    assert section.count("at-least-once only for the failures `alr` can observe") == count
    assert "Delivery is at-least-once." not in section


def test_the_tls_tests_cryptography_dependency_has_a_floor_and_stays_dev_only():
    import re

    text = (PACKAGE_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    dev = re.search(r"^dev = \[(.*)\]$", text, re.MULTILINE).group(1)
    assert '"cryptography>=3.1"' in dev
    runtime = re.search(r"^dependencies = \[(.*?)\]", text, re.MULTILINE | re.DOTALL)
    assert runtime is None or "cryptography" not in runtime.group(1)


def test_readme_no_longer_says_prices_update_is_the_only_network_use():
    assert "the one network use" not in README
    assert "is the only command that touches the network" not in README
    assert "except `alr prices update`, which runs only when you type it" not in README
