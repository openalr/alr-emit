"""required_tags is warn-only (SPEC §2.3): counted and reported, never refused or dropped."""

import json

from test_viewer import rec, run, write_jsonl


def _setup(tmp_path, monkeypatch, required='["project", "task:"]'):
    cfg = tmp_path / "xdg" / "openalr"
    cfg.mkdir(parents=True)
    (cfg / "config.toml").write_text(
        'repo_settings = "trusted"\n'
        + ("" if required is None else f"required_tags = {required}\n"), encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    return write_jsonl(tmp_path / "r.jsonl", [
        rec(alr_id="a1", cost_usd=1.0, tags=["project:P", "task:P:x"]),
        rec(alr_id="a2", cost_usd=2.0, tags=["project:P"]),
        rec(alr_id="a3", cost_usd=4.0, tags=[]),
        # as another producer wrote it: two values of project: (build_record keeps one)
        {**rec(alr_id="a4", cost_usd=8.0), "tags": ["project:P", "project:Q", "task:t"]},
    ])


def test_check_reports_missing_and_ambiguous_without_refusing(tmp_path, monkeypatch):
    path = _setup(tmp_path, monkeypatch)
    code, out = run("check", str(path))
    assert code == 0, out
    assert "warning: 2 records carry no task: tag" in out and "a2, a3" in out
    assert "warning: 1 records carry no project: tag" in out and "a3" in out
    assert "record a4 holds two values of a reserved tag key" in out and "project: P / Q" in out


def test_summary_counts_them_and_keeps_every_record(tmp_path, monkeypatch):
    path = _setup(tmp_path, monkeypatch)
    _, out = run("summary", str(path), "--json")
    data = json.loads(out)
    assert data["required_tags_missing"] == {"project": 1, "task": 2}
    assert data["total"]["records"] == 4          # nothing dropped
    assert data["ambiguous_tag_records"] == {"a4": ["project"]}
    _, text = run("summary", str(path))
    assert "records carry no project: tag" in text


def test_no_policy_no_warning(tmp_path, monkeypatch):
    path = _setup(tmp_path, monkeypatch, required="[]")
    data = json.loads(run("summary", str(path), "--json")[1])
    assert data["required_tags_missing"] == {}


def test_by_tag_books_an_ambiguous_record_under_neither_value(tmp_path, monkeypatch):
    """SPEC §2.3: a4 holds project:P and project:Q; it is not allocated to
    either value but once in an explicit ambiguous row; the total is unchanged."""
    path = _setup(tmp_path, monkeypatch, required="[]")
    data = json.loads(run("summary", str(path), "--by", "tag", "--json")[1])
    rows = {r["key"]: r for r in data["rows"]}
    assert rows["project:P"]["records"] == 2              # a1, a2; not a4
    assert "project:Q" not in rows
    assert rows["project:(ambiguous)"]["records"] == 1
    assert rows["project:(ambiguous)"]["reported"]["unstated"]["cost_usd"] == 8.0
    assert rows["task:t"]["records"] == 1                 # its other tags still book it
    assert data["total"]["records"] == 4
    assert data["total"]["reported"]["unstated"]["cost_usd"] == 15.0


def test_an_unreadable_config_is_reported_not_swallowed(tmp_path, monkeypatch, capsys):
    path = _setup(tmp_path, monkeypatch, required='["project"')   # broken TOML
    code, out = run("summary", str(path), "--json")
    assert code == 0 and json.loads(out)["total"]["records"] == 4
    err = capsys.readouterr().err
    assert "config unreadable" in err and "required_tags not checked" in err


def test_the_policy_is_the_project_nearest_where_alr_runs(tmp_path, monkeypatch):
    # The user config sets no required_tags: a user value would win over the project's.
    path = _setup(tmp_path, monkeypatch, required=None)
    project = tmp_path / "proj"
    (project / ".git").mkdir(parents=True)
    (project / ".alr").mkdir()
    (project / ".alr" / "config.toml").write_text('required_tags = ["project"]\n',
                                                  encoding="utf-8")
    monkeypatch.chdir(project)
    assert json.loads(run("summary", str(path), "--json")[1])["required_tags_missing"] == {
        "project": 1}
    monkeypatch.chdir(tmp_path)
    assert json.loads(run("summary", str(path), "--json")[1])["required_tags_missing"] == {}
