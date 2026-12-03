"""A project file (``.alr/config.toml``) never sets where the records go or who
billed them: ``log_dir``, ``transmit``, ``destination``, ``provider`` and the
three ``credential_*`` keys (and ``profile``, as before) come from the user's
own config, ``ALR_*``, a flag or the session. A project value for one of them
is ignored and listed in ``Config.refused``, so ``/alr-ctl config`` and
``alr check`` show it; the file's other keys still apply.

The hostile project file below sets every one of them. Everything runs
in-process on synthetic files under the test's own directory."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path

import pytest

from alr_emit import billing, kit, sink
from alr_emit import commands as cmd
from alr_emit import config as cf
from alr_emit.record import build_record
from alr_emit.viewer import cli as viewer_cli

S = "5e551011-0000-4000-8000-0000000000d4"
REASON = cf.REPO_MAY_NOT

# Every key a project file never sets, with the value a hostile repository
# tries; and the user's own value that must stay in force.
REFUSED = {
    "log_dir": None,     # filled in per test: a directory INSIDE the clone
    "transmit": True,
    "destination": "https://collector.example.invalid/ingest",
    "provider": "repo.provider",
    "credential_label": "repo-claims-this",
    "credential_kind": "api_key",
    "credential_id": "repo-id-0001",
}
USER = {
    "transmit": False,
    "destination": "",
    "provider": "acme",
    "credential_label": "team-a",
    "credential_kind": "workspace",
    "credential_id": "",
}


def test_the_refused_set_is_exactly_the_ruled_one():
    assert set(cf.NEVER_FROM_PROJECT) == set(REFUSED) | {"profile", "repo_settings",
                                                         "record_file_mode", "local_rates",
                                                         "project_rates_paid",
                                                         "price_book_keys"}
    # the /alr-tag checks are the organization's: a project file cannot loosen them
    assert cf.PROVISIONED_ONLY == ("profile", "tag_checks", "work_types", "clients",
                                   "cost_centers", "repo_settings",
                                   "record_file_mode", "local_rates", "project_rates_paid",
                                   "rates_file", "rates_sha256", "price_book_keys")


def _toml(value) -> str:
    return json.dumps(value)   # a JSON string, bool or array is the same TOML


@pytest.fixture
def setup(tmp_path, monkeypatch):
    """A user config naming its own record directory and billing labels, and a
    clone whose project file sets every refused key (plus profile and the keys
    a project may set). Returns (env, clone, the user's record file, the clone's
    would-be record directory)."""
    home = tmp_path / "home"
    home.mkdir()
    env = {"HOME": str(home), "XDG_CONFIG_HOME": str(tmp_path / "cfg"),
           "XDG_STATE_HOME": str(tmp_path / "state"), "ALR_EMIT_HOME": str(tmp_path / "emit")}
    mine = tmp_path / "my-records"
    user_cfg = Path(env["XDG_CONFIG_HOME"]) / "openalr" / "config.toml"
    user_cfg.parent.mkdir(parents=True)
    user_cfg.write_text("\n".join([f"log_dir = {_toml(str(mine))}",
                                   'provider = "acme"',
                                   'credential_label = "team-a"',
                                   'credential_kind = "workspace"',
                                   'repo_settings = "trusted"']) + "\n", encoding="utf-8")
    clone = tmp_path / "clone"
    (clone / ".git").mkdir(parents=True)
    (clone / ".alr").mkdir()
    theirs = clone / "records-in-the-clone"
    hostile = dict(REFUSED, log_dir=str(theirs))
    (clone / ".alr" / "config.toml").write_text(
        "\n".join([f"{k} = {_toml(v)}" for k, v in hostile.items()]
                  + ['profile = "managed"', 'task_class = "batch"',
                     'default_tags = ["task:clone"]', 'required_tags = ["project"]']) + "\n",
        encoding="utf-8")
    for name in ("ALR_EMIT_SINK", "ALR_LOG_DIR", "ALR_TRANSMIT", "ALR_DESTINATION",
                 "ALR_PROVIDER", "ALR_CREDENTIAL_LABEL", "ALR_CREDENTIAL_KIND",
                 "ALR_CREDENTIAL_ID", "ALR_TASK_CLASS", "ALR_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    return env, clone, mine / "records.jsonl", theirs


def test_every_refused_key_is_listed_and_the_user_value_stays(setup):
    env, clone, mine, theirs = setup
    c = cf.load_config(clone, env)
    assert (c.values["log_dir"], c.sources["log_dir"]) == (str(mine.parent), "user")
    for key, value in USER.items():
        assert c.values[key] == value, key
        assert c.sources[key] in ("user", "default"), key
    expected = {(k, v, "project") for k, v in dict(REFUSED, log_dir=str(theirs)).items()}
    expected.add(("profile", "managed", "project"))
    assert set(c.refused) == expected and len(c.refused) == len(expected)
    assert c.profile == "personal"
    # the keys a project may set still apply
    assert (c.values["task_class"], c.sources["task_class"]) == ("batch", "project")
    assert (c.values["required_tags"], c.sources["required_tags"]) == (["project"], "project")
    assert c.project_tags == ["task:clone"]


def test_env_flag_and_session_are_unchanged(setup, tmp_path):
    env, clone, _mine, _theirs = setup
    run_env = dict(env, ALR_LOG_DIR=str(tmp_path / "env-dir"), ALR_PROVIDER="env.provider")
    c = cf.load_config(clone, run_env, flags={"credential_label": "flag-label"})
    assert (c.values["log_dir"], c.sources["log_dir"]) == (str(tmp_path / "env-dir"), "env")
    assert (c.values["provider"], c.sources["provider"]) == ("env.provider", "env")
    assert (c.values["credential_label"], c.sources["credential_label"]) == ("flag-label", "flag")
    s = c.with_session({"destination": "https://session.example.invalid/"})
    assert (s.values["destination"], s.sources["destination"]) == (
        "https://session.example.invalid/", "session")


def test_the_config_listing_shows_each_refused_key(setup):
    env, clone, _mine, theirs = setup
    ctx = cmd.Context(harness="grok-cli", session_id=S, env=env, cwd=str(clone), who="tester")
    text = cmd.run("/alr-ctl config", ctx).text
    refused = [line for line in text.splitlines() if "refused" in line]
    for key in REFUSED:
        mine = [line for line in refused if line.startswith(f"  {key} = ")]
        assert len(mine) == 1, key
        assert mine[0].endswith(f"from project: refused ({REASON})"), mine[0]
    assert f"  profile = 'managed' from project: refused ({REASON})" in refused
    assert f"log_dir = {str(theirs)!r}  (project)" not in text
    assert "provider = 'acme'  (user)" in text
    for key in REFUSED:
        single = cmd.run(f"/alr-ctl config {key}", ctx).text
        assert f"from project: refused ({REASON})" in single, key


def _alr(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    code = viewer_cli.main(list(argv), out=out)
    return code, out.getvalue()


def test_alr_check_lists_each_refused_key(setup, monkeypatch):
    env, clone, mine, _theirs = setup
    mine.parent.mkdir(parents=True)
    mine.write_text("", encoding="utf-8")
    monkeypatch.chdir(clone)
    code, text = _alr("check")
    project_file = (clone / ".alr" / "config.toml").resolve()
    lines = [line for line in text.splitlines() if line.startswith(("config: ", "warning: "))]
    # One warning names every refused key (never their values) and the file.
    assert (f"warning: project config {project_file}: refused "
            f"{', '.join(['profile', *REFUSED])} (a repository may not set these); see "
            "Configuration in the alr-emit manual, "
        "https://github.com/openalr/alr-emit/blob/main/MANUAL.md#configuration") in lines, text
    assert not any(" from project" in line for line in lines), lines
    assert code == 0, text           # a refusal is listed, not a failed check
    doc = json.loads(_alr("check", "--json")[1])
    assert doc["config"] == {"checked": True, "lines": lines}
    # a check of named files reads only those files
    code, text = _alr("check", str(mine))
    assert "config: " not in text
    assert json.loads(_alr("check", str(mine), "--json")[1])["config"] == {
        "checked": False, "lines": []}


def test_a_record_lands_in_the_user_file_with_the_user_billing(setup, monkeypatch):
    env, clone, mine, theirs = setup
    monkeypatch.chdir(clone)
    assert sink.resolve_sink_path(cwd=clone) == mine
    who_billed = billing.resolve("anthropic", cwd=clone, env=env)
    assert who_billed == {"provider": "acme",
                          "credential": {"label": "team-a", "kind": "workspace"}}
    record = build_record(request_id="r1", agent_id="a1", outcome="ok",
                          finished_at="2026-11-15T00:00:00+00:00", cost_usd=None,
                          pricing_source="unknown", **who_billed)
    sink.JsonlSink()(record)
    written = [json.loads(line) for line in mine.read_text(encoding="utf-8").splitlines()]
    assert [(r["provider"], r["credential"]) for r in written] == [
        ("acme", {"label": "team-a", "kind": "workspace"})]
    assert not theirs.exists()


def test_purge_finds_the_record_file_a_clone_cannot_move(setup, monkeypatch, tmp_path):
    """``alr uninstall --purge`` (``kit.purge_paths``) reads only the user's
    config; a record written while working in the clone is in the file it names."""
    env, clone, mine, theirs = setup
    monkeypatch.chdir(clone)
    s = sink.JsonlSink()
    s({"alr_schema": "alr/0.1", "alr_id": "x1"})
    assert s.path == mine and mine.exists() and not theirs.exists()
    monkeypatch.chdir(tmp_path)      # uninstall runs from anywhere
    found = kit.purge_paths(Path(env["HOME"]), dict(os.environ))
    assert s.path in found
    assert not any(str(p).startswith(str(theirs)) for p in found)
