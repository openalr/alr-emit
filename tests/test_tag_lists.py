"""The client and cost-center lists (``alr_emit.tag_lists``): their CSV files, the valid
values of each key, ``tag_checks`` over ``/alr-tag`` and a plan's import, and the names
``alr summary --by client|cost_center`` shows."""

from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path

import pytest

from alr_emit import commands as cmd
from alr_emit import tag_lists
from alr_emit.projects import ProjectsError
from alr_emit.viewer import cli, plan_cli

S = "5e551011-0000-4000-8000-0000000000e2"


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    env = {"HOME": str(home), "XDG_STATE_HOME": str(tmp_path / "state"),
           "XDG_CONFIG_HOME": str(tmp_path / "config"),
           "ALR_EMIT_HOME": str(tmp_path / "emit"),
           "ALR_EMIT_SINK": str(tmp_path / "records.jsonl")}
    (tmp_path / "emit").mkdir()
    for name in list(os.environ):
        if name.startswith("ALR_"):
            monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(plan_cli, "now", lambda: "2026-10-22T09:00:00Z")
    return env


def emit(env, name, text, raw=None):
    path = Path(env["ALR_EMIT_HOME"]) / name
    if raw is not None:
        path.write_bytes(raw)
    else:
        path.write_text(text, encoding="utf-8", newline="")
    return path


def user_config(env, text):
    path = Path(env["XDG_CONFIG_HOME"]) / "openalr"
    path.mkdir(parents=True, exist_ok=True)
    (path / "config.toml").write_text(text, encoding="utf-8")


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stderr(err):
        code = cli.main([str(a) for a in argv], out=out)
    return code, out.getvalue(), err.getvalue()


# ------------------------------------------------------------------ the files

def test_the_reader_takes_a_spreadsheets_csv_in_any_column_order(env):
    path = emit(env, "alr-clients.csv", None,
                raw=b"\xef\xbb\xbfname,client\r\nAcme Corp,acme\r\n,globex\r\n\r\n")
    rows, problems = tag_lists.load("client", path)
    assert {c: r.name for c, r in rows.items()} == {"acme": "Acme Corp", "globex": None}
    assert problems == []


def test_problems_and_warnings_are_named_by_file_and_line(env):
    path = emit(env, "alr-cost-centers.csv",
                "cost_center,name,owner\nCC-1,One,x\nCC-1,Again,y\nbad code,Z,\n,Empty,\n"
                "CC-2,Two,\n")
    rows, problems = tag_lists.load("cost_center", path)
    assert list(rows) == ["CC-2"]                    # a duplicate is used by none of its rows
    text = [str(p) for p in problems]
    assert text == [
        f"{path}:1: ignored unknown column: 'owner'",
        f"{path}:2: duplicate cost_center code 'CC-1' (lines 2, 3); no copy is used",
        f"{path}:3: duplicate cost_center code 'CC-1' (lines 2, 3); no copy is used",
        f"{path}:4: cost_center code 'bad code' cannot be a tag value (letters, digits and "
        ": _ . - only)",
        f"{path}:5: the cost_center code is empty"]
    assert [p.level for p in problems] == ["warning", "problem", "problem", "problem", "problem"]


def test_a_header_with_the_code_column_is_required(env):
    rows, problems = tag_lists.load("client", emit(env, "alr-clients.csv", "name\nAcme\n"))
    assert rows == {} and [p.message for p in problems] == ["no client column in the header row"]
    rows, problems = tag_lists.load("client", emit(env, "alr-clients.csv", ""))
    assert [p.message for p in problems] == [
        "empty file: a header row with a client column is required"]


def test_discovery_is_the_project_lists(env, tmp_path):
    assert tag_lists.discover("client", None, env).path is None
    default = emit(env, "alr-clients.csv", "client\nacme\n")
    assert tag_lists.discover("client", None, env).path == default
    other = tmp_path / "other.csv"
    other.write_text("client\nglobex\n", encoding="utf-8")
    found = tag_lists.discover("client", None, dict(env, ALR_CLIENTS=str(other)))
    assert (found.path, found.source) == (other, "ALR_CLIENTS")
    found = tag_lists.discover("client", str(default), dict(env, ALR_CLIENTS=str(other)))
    assert found.source == "--clients"
    with pytest.raises(ProjectsError, match="--cost-centers: an empty file name"):
        tag_lists.discover("cost_center", " ", env)
    with pytest.raises(ProjectsError, match="ALR_COST_CENTERS: .* does not exist"):
        tag_lists.discover("cost_center", None, dict(env, ALR_COST_CENTERS=str(tmp_path / "x")))
    # an empty variable reads as unset
    assert tag_lists.discover("client", None, dict(env, ALR_CLIENTS="")).path == default


@pytest.mark.skipif(os.name != "posix", reason="a symbolic link needs no privilege on POSIX")
def test_a_default_path_linked_out_of_the_state_directory_is_followed_and_said(env, tmp_path):
    target = tmp_path / "elsewhere.csv"
    target.write_text("cost_center\nCC-1\n", encoding="utf-8")
    (Path(env["ALR_EMIT_HOME"]) / "alr-cost-centers.csv").symlink_to(target)
    listing = tag_lists.open_list("cost_center", None, env)
    assert list(listing.rows) == ["CC-1"]
    assert "symbolic link out of" in str(listing.problems[0])


def test_the_valid_values_are_the_codes_and_the_config_list(env):
    emit(env, "alr-clients.csv", "client\nacme\n")
    values = {"clients": ["globex", "acme"], "work_types": ["pairing"], "cost_centers": []}
    assert tag_lists.valid_values("client", values, env=env) == ["acme", "globex"]
    assert tag_lists.valid_values("cost_center", values, env=env) == []
    assert tag_lists.valid_values("work_type", values, env=env)[-1] == "pairing"
    assert not tag_lists.unlisted("cost_center", "anything", [])     # no list: no check
    assert tag_lists.unlisted("work_type", "pairing2", ["plan"])


# ------------------------------------------------------------------ /alr-tag

def _ctx(env, tmp_path):
    return cmd.Context(harness="grok-cli", session_id=S, env=env, cwd=str(tmp_path),
                       who="tester")


def _warnings(text):
    return [line for line in text.splitlines() if line.startswith("(warning:")]


@pytest.mark.parametrize("key,file", [("client", "alr-clients.csv"),
                                      ("cost_center", "alr-cost-centers.csv")])
def test_alr_tag_checks_a_client_or_cost_center_against_its_list(env, tmp_path, key, file):
    ctx = _ctx(env, tmp_path)
    r = cmd.run(f"/alr-tag add {key}:anything", ctx)          # no list yet: no check
    assert r.changed and _warnings(r.text) == []
    listed = emit(env, file, f"{key}\nlisted\n")
    r = cmd.run(f"/alr-tag add {key}:listed", ctx)
    assert r.changed and _warnings(r.text) == []
    r = cmd.run(f"/alr-tag add {key}:unlisted-value", ctx)
    assert r.changed and _warnings(r.text) == [
        f"(warning: the {key}: value is on neither {listed} nor the configured "
        f"{tag_lists.LIST_FILES[key].config_key}; accepted)"]
    assert "unlisted-value" not in _warnings(r.text)[0]
    user_config(env, f'tag_checks = "refuse"\n{tag_lists.LIST_FILES[key].config_key} = '
                     '["from-config"]\n')
    r = cmd.run(f"/alr-tag add {key}:from-config", ctx)
    assert r.changed and _warnings(r.text) == []
    r = cmd.run(f"/alr-tag add {key}:other-value", ctx)
    assert r.refused == f"{key}_unlisted" and not r.changed
    assert "other-value" not in r.text


# ------------------------------------------------------------------ a plan's import

def _plan(tmp_path, **tags):
    path = tmp_path / "plan.json"
    path.write_text(json.dumps({"tasks": [{"task": "P-1:a", "budget_usd": "5",
                                           "human_baseline": [], "baseline_method": "estimate",
                                           "baseline_note": "n", **tags}]}), encoding="utf-8")
    return path


def _new(env, path, *extra):
    return run("plan", "new", "--project", "P-1", "--basis", "metered", "--from", path,
               "--by", "owner-1", "--file", env["ALR_EMIT_SINK"], *extra)


def test_a_plans_import_warns_of_an_unlisted_value_by_key(env, tmp_path):
    listed = emit(env, "alr-clients.csv", "client\nacme\n")
    code, _, err = _new(env, _plan(tmp_path, client="globex", work_type="pairing"))
    assert code == 0
    assert err.splitlines() == [
        f"alr: warning: task P-1:a: the client: value is on neither {listed} nor the "
        "configured clients; accepted",
        "alr: warning: task P-1:a: " + tag_lists.unlisted_words("work_type") + "; accepted"]
    assert "globex" not in err and "pairing" not in err


def test_tag_checks_refuse_refuses_a_plans_import_and_writes_nothing(env, tmp_path):
    user_config(env, 'tag_checks = "refuse"\n')
    lists = tmp_path / "cc.csv"
    lists.write_text("cost_center\nCC-1\n", encoding="utf-8")
    code, _, err = _new(env, _plan(tmp_path, cost_center="CC-9"), "--cost-centers", lists)
    assert code == 1 and not Path(env["ALR_EMIT_SINK"]).exists()
    assert err.strip() == ("alr: refused (cost_center_unlisted): task P-1:a: the "
                           f"cost_center: value is on neither {lists} nor the configured "
                           "cost_centers; nothing was written")
    code, _, _ = _new(env, _plan(tmp_path, cost_center="CC-1"), "--cost-centers", lists)
    assert code == 0


def test_a_named_list_that_is_missing_is_a_usage_error(env, tmp_path):
    code, _, err = _new(env, _plan(tmp_path), "--clients", tmp_path / "none.csv")
    assert code == 2 and "--clients: " in err and "does not exist" in err


# ------------------------------------------------------------------ alr summary names

def _record(n, client):
    from alr_emit.record import build_record

    return build_record(
        request_id=f"r{n}", agent_id="agent-h", outcome="ok",
        finished_at="2026-10-23T10:20:00Z", emitted_at="2026-10-23T10:20:00Z",
        cost_usd=1.0, pricing_source="harness_reported", harness="acme-cli",
        cost_basis="metered", session_id=f"s{n}", tokens={"input": 1, "output": 1},
        tags=[f"client:{client}"])


def test_summary_by_client_shows_the_lists_names(env, tmp_path):
    records = tmp_path / "r.jsonl"
    docs = [_record(1, "acme"), _record(2, "globex")]
    records.write_text("".join(json.dumps(d) + "\n" for d in docs), encoding="utf-8")
    emit(env, "alr-clients.csv", "client,name\nacme,Acme Corp\n")
    code, out, err = run("summary", "--by", "client", records)
    assert code == 0, err
    header = out.splitlines()[0].split()
    assert header[:2] == ["client", "name"]
    assert "Acme Corp" in out
    code, out, _ = run("summary", "--by", "client", "--json", records)
    assert json.loads(out)["client_names"] == {"acme": "Acme Corp"}
    code, out, _ = run("summary", "--by", "cost_center", "--json", records)
    assert "cost_center_names" not in json.loads(out)


# ------------------------------------------------------------------ a broken list fails closed

BROKEN = "clinet,name\nacme,Acme Corp\n"          # a header typo: no client column


def test_alr_check_and_plan_lists_show_a_list_files_problems_by_line(env, tmp_path):
    path = emit(env, "alr-clients.csv", BROKEN)
    records = tmp_path / "r.jsonl"
    records.write_text("", encoding="utf-8")
    code, out, err = run("check", records)
    assert code == 1, (out, err)
    assert f"problem: {path}:1: no client column in the header row" in out.splitlines()
    code, out, _ = run("check", records, "--json")
    doc = json.loads(out)
    assert doc["ok"] is False
    assert doc["list_problems"] == [{"key": "client", "file": str(path), "line": 1,
                                     "level": "problem",
                                     "message": "no client column in the header row"}]
    code, out, _ = run("plan", "lists")
    assert code == 1
    assert f"  problem: {path}:1: no client column in the header row" in out
    emit(env, "alr-cost-centers.csv", "cost_center,owner\nCC-1,x\n")
    code, out, _ = run("check", records)
    assert "warning: " in out and "ignored unknown column: 'owner'" in out


@pytest.mark.parametrize("checks", ["warn", "refuse"])
def test_a_broken_list_fails_closed_in_alr_tag(env, tmp_path, checks):
    emit(env, "alr-clients.csv", BROKEN)
    user_config(env, f'tag_checks = "{checks}"\n')
    r = cmd.run("/alr-tag add client:acme", _ctx(env, tmp_path))
    words = tag_lists.trouble_words("client", "alr-clients.csv has 1 problem (alr check "
                                              "names each by line)")
    if checks == "refuse":
        assert r.refused == "client_list_problem" and not r.changed
        assert words in r.text and ":acme" not in r.text.replace("client:acme", "")
    else:
        assert r.changed and _warnings(r.text) == [f"(warning: {words}; accepted)"]


@pytest.mark.parametrize("checks", ["warn", "refuse"])
def test_a_broken_list_fails_closed_in_a_plans_import(env, tmp_path, checks):
    emit(env, "alr-cost-centers.csv", "cost_center\nCC-1\nCC-1\n")    # a duplicate code
    user_config(env, f'tag_checks = "{checks}"\n')
    code, _, err = _new(env, _plan(tmp_path, cost_center="CC-1"))
    words = tag_lists.trouble_words("cost_center", "alr-cost-centers.csv has 2 problems (alr "
                                                   "check names each by line)")
    if checks == "refuse":
        assert code == 1 and not Path(env["ALR_EMIT_SINK"]).exists()
        assert err.strip() == f"alr: refused (cost_center_list_problem): {words}; nothing was written"
    else:
        assert code == 0 and err.strip() == f"alr: warning: {words}; accepted"
    # a plan that gives no cost_center is not held up by that list
    code, _, err = _new(env, _plan(tmp_path), "--file", tmp_path / "other.jsonl")
    assert code == 0 and err == ""


def test_a_variable_naming_a_missing_list_fails_closed_in_alr_tag(env, tmp_path):
    env = dict(env, ALR_CLIENTS=str(tmp_path / "gone.csv"))
    user_config(env, 'tag_checks = "refuse"\n')
    r = cmd.run("/alr-tag add client:acme", _ctx(env, tmp_path))
    assert r.refused == "client_list_problem"
    assert "ALR_CLIENTS names a client list that cannot be found" in r.text


@pytest.mark.parametrize("how", ["option", "variable", "default"])
def test_the_unlisted_words_name_the_list_file_actually_read(env, tmp_path, monkeypatch, how):
    user_config(env, 'tag_checks = "refuse"\n')
    if how == "default":
        used, extra = emit(env, "alr-clients.csv", "client\nacme\n"), ()
    else:
        used = tmp_path / "other-clients.csv"
        used.write_text("client\nacme\n", encoding="utf-8")
        extra = ("--clients", used) if how == "option" else ()
        if how == "variable":
            monkeypatch.setenv("ALR_CLIENTS", str(used))
    code, _, err = _new(env, _plan(tmp_path, client="globex"), *extra)
    assert code == 1 and not Path(env["ALR_EMIT_SINK"]).exists()
    assert f"value is on neither {used} nor the configured clients" in err, err
    assert "globex" not in err
    with_none = tag_lists.unlisted_words("client")
    assert with_none.endswith("on neither alr-clients.csv nor the configured clients")
