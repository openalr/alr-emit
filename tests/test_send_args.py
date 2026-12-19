"""``alr send``: its options, the destination (https only, never from a project file) and TLS."""

from __future__ import annotations

import ssl
from pathlib import Path

import pytest

pytest.importorskip("cryptography")

from ingest_stub import LOOPBACK, args_for, ingest, rec, run, waits, write  # noqa: E402,F401

from alr_emit import send_plan  # noqa: E402
from alr_emit.viewer import cli  # noqa: E402


def _user_config(tmp_path: Path, monkeypatch, text: str) -> None:
    root = tmp_path / "xdg"
    (root / "openalr").mkdir(parents=True)
    (root / "openalr" / "config.toml").write_text(text, encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(root))


# ------------------------------------------------------------------ options

def test_the_options_are_exactly_these_and_none_takes_a_token():
    send = cli.build_parser()._subparsers._group_actions[0].choices["send"]
    flags = {flag for action in send._actions for flag in action.option_strings}
    assert flags == {"-h", "--help", "--destination", "--ca-file", "--no-gzip", "--dry-run"}


@pytest.mark.parametrize("argv", [
    ["--token", "CANARY-ARG-77"],
    ["--token=CANARY-ARG-77"],
    ["-t", "CANARY-ARG-77"],
    ["--no-gzip=CANARY-ARG-77"],
    ["CANARY-FILE", "--bearer", "CANARY-ARG-77"],
])
def test_an_unknown_argument_is_refused_without_repeating_it(argv, tmp_path, capsys):
    code, out, err = run(argv, capsys)
    assert code == 2
    assert "CANARY-ARG-77" not in out + err
    assert "not repeated" in err


# ------------------------------------------------------------------ the destination

@pytest.mark.parametrize("text, url", [
    ("https://ingest.example.test", "https://ingest.example.test/v1/records"),
    ("https://ingest.example.test/", "https://ingest.example.test/v1/records"),
    ("HTTPS://Ingest.Example.Test:8443", "https://ingest.example.test:8443/v1/records"),
    ("https://ingest.example.test/alr", "https://ingest.example.test/alr/v1/records"),
])
def test_a_destination_becomes_its_records_endpoint(text, url):
    assert send_plan.parse_destination(text).url == url


@pytest.mark.parametrize("text, why", [
    ("http://ingest.example.test", "not https"),
    ("ftp://ingest.example.test", "not https"),
    ("ingest.example.test", "not https"),
    ("https://ingest.example.test/?k=v", "query or a fragment"),
    ("https://ingest.example.test/#f", "query or a fragment"),
    ("https://", "needs a host"),
    ("", "no destination"),
])
def test_a_bad_destination_is_refused(text, why):
    with pytest.raises(send_plan.Refused, match=why):
        send_plan.parse_destination(text)


def test_userinfo_in_the_destination_is_refused_and_never_shown(tmp_path, capsys):
    f = write(tmp_path / "r.jsonl", rec(1))
    # assembled here, so no scanner reads the source as a URL with a user and password
    url = "https://" + "alice" + ":" + "CANARY-PW-77" + "@" + "ingest.example.test"
    code, out, err = run(["--destination", url, "--dry-run", str(f)], capsys)
    assert code == 1 and "user name or password" in err
    assert "CANARY-PW-77" not in out + err and "alice" not in out + err


def test_an_http_destination_is_refused_before_anything_is_read(tmp_path, capsys):
    f = write(tmp_path / "r.jsonl", rec(1))
    code, out, err = run(["--destination", "http://ingest.example.test", str(f)], capsys)
    assert code == 1 and "https only" in err and out == ""


def test_no_destination_is_refused(tmp_path, capsys):
    f = write(tmp_path / "r.jsonl", rec(1))
    code, _, err = run([str(f)], capsys)
    assert code == 1 and "no destination" in err


def test_the_destination_comes_from_the_environment(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ALR_DESTINATION", "https://ingest.example.test")
    f = write(tmp_path / "r.jsonl", rec(1))
    code, _, err = run(["--dry-run", str(f)], capsys)
    assert code == 0 and "https://ingest.example.test/v1/records" in err


def test_the_destination_comes_from_the_user_config(tmp_path, monkeypatch, capsys):
    _user_config(tmp_path, monkeypatch, 'destination = "https://ingest.example.test"\n')
    f = write(tmp_path / "r.jsonl", rec(1))
    code, _, err = run(["--dry-run", str(f)], capsys)
    assert code == 0 and "https://ingest.example.test/v1/records" in err


def test_the_flag_wins_over_the_config(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ALR_DESTINATION", "https://ingest.example.test")
    f = write(tmp_path / "r.jsonl", rec(1))
    code, _, err = run(["--destination", "https://other.example.test", "--dry-run", str(f)],
                       capsys)
    assert code == 0 and "https://other.example.test/v1/records" in err


class _Cfg:
    def __init__(self, value, source, profile="personal"):
        self.values = {"destination": value, "profile": profile}
        self.sources = {"destination": source}


def test_a_project_files_destination_is_never_used_even_when_routed():
    with pytest.raises(send_plan.Refused, match="project file never chooses"):
        send_plan.resolve_destination(None, _Cfg("https://ingest.example.test", "project"))


def test_a_routed_project_destination_from_a_trusted_file_is_still_refused(
        tmp_path, monkeypatch, capsys):
    """A user [routing] grant lets a trusted project file set the destination for the
    hooks; alr send still refuses it (a repository must not choose where the token goes)."""
    import os

    from alr_emit import config

    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".alr").mkdir()
    (repo / ".alr" / "config.toml").write_text('destination = "https://ingest.example.test"\n',
                                               encoding="utf-8")
    monkeypatch.chdir(repo)
    project = str(config.project_config_path(str(repo), os.environ))
    digest = config.file_sha256(Path(project).read_bytes())
    _user_config(tmp_path, monkeypatch,
                 '[routing]\ndestination = "from_project_file"\n'
                 'allow_destinations = ["https://ingest.example.test"]\n'
                 f"[{config.TRUST_TABLE}]\n{config.trust_key(project)} = "
                 f"['{project}', '{digest}', '2026-01-01T00:00:00Z']\n")
    cfg = config.load_config(str(repo))
    assert cfg.sources["destination"] == "project"     # the hooks would take it
    f = write(tmp_path / "r.jsonl", rec(1))
    code, _, err = run(["--dry-run", str(f)], capsys)
    assert code == 1 and "project file never chooses" in err


def test_on_the_managed_profile_only_the_provisioned_destination_counts():
    cfg = _Cfg("https://ingest.example.test", "user", profile="managed")
    assert send_plan.resolve_destination(None, cfg).url == "https://ingest.example.test/v1/records"
    assert send_plan.resolve_destination("https://ingest.example.test", cfg).url.startswith(
        "https://ingest.example.test")
    with pytest.raises(send_plan.Refused, match="managed profile"):
        send_plan.resolve_destination("https://other.example.test", cfg)
    with pytest.raises(send_plan.Refused, match="managed profile"):
        send_plan.resolve_destination("https://other.example.test",
                                      _Cfg("", "default", profile="managed"))


def test_on_the_managed_profile_the_environment_cannot_set_it(tmp_path, monkeypatch, capsys):
    _user_config(tmp_path, monkeypatch, 'profile = "managed"\n')
    monkeypatch.setenv("ALR_DESTINATION", "https://ingest.example.test")
    f = write(tmp_path / "r.jsonl", rec(1))
    code, _, err = run(["--dry-run", str(f)], capsys)
    assert code == 1 and "no destination" in err


def test_the_ca_file_must_be_readable(tmp_path, capsys):
    f = write(tmp_path / "r.jsonl", rec(1))
    code, _, err = run(["--destination", "https://ingest.example.test", "--ca-file",
                        str(tmp_path / "none.pem"), "--dry-run", str(f)], capsys)
    assert code == 1 and "none.pem" in err


def test_a_missing_file_is_refused(tmp_path, capsys):
    code, _, err = run(["--destination", "https://ingest.example.test", "--dry-run",
                        str(tmp_path / "gone.jsonl")], capsys)
    assert code == 1 and "gone.jsonl" in err


# ------------------------------------------------------------------ TLS

def test_the_tls_context_always_verifies_the_host_on_tls_1_2_or_newer(tmp_path):
    from alr_emit import send

    context = send.tls_context(None)
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
    assert context.minimum_version >= ssl.TLSVersion.TLSv1_2


def test_nothing_turns_verification_off():
    import inspect

    from alr_emit import send

    assert list(inspect.signature(send.tls_context).parameters) == ["ca_file"]
    source = inspect.getsource(send)
    for weak in ("CERT_NONE", "check_hostname = False", "_create_unverified_context",
                 "verify=False"):
        assert weak not in source


def test_a_valid_ca_file_sends(ingest, tmp_path, capsys):
    stub = ingest()
    f = write(tmp_path / "r.jsonl", rec(1))
    code, out, _ = run(args_for(stub, f), capsys)
    assert code == 0 and "accepted 1" in out


def test_without_the_ca_file_the_test_certificate_is_not_trusted(ingest, tmp_path, capsys, waits):
    stub = ingest()
    f = write(tmp_path / "r.jsonl", rec(1))
    code, _, err = run(["--destination", stub.url, str(f)], capsys)
    assert code == 7 and "TLS verification failed" in err and "not retried" in err
    assert stub.requests == [] and waits == []


def test_a_certificate_for_another_host_is_refused_once(ingest, tmp_path, capsys, waits):
    stub = ingest(dns=["other.example.test"], ips=[])
    f = write(tmp_path / "r.jsonl", rec(1))
    code, _, err = run(args_for(stub, f), capsys)
    assert code == 7 and "TLS verification failed" in err
    assert stub.requests == [] and stub.connections == 1 and waits == []


def test_an_expired_certificate_is_refused_once(ingest, tmp_path, capsys, waits):
    stub = ingest(expired=True)
    f = write(tmp_path / "r.jsonl", rec(1))
    code, _, err = run(args_for(stub, f), capsys)
    assert code == 7 and "TLS verification failed" in err
    assert stub.requests == [] and stub.connections == 1 and waits == []


def test_the_loopback_address_is_built_not_written():
    assert LOOPBACK.count(".") == 3
