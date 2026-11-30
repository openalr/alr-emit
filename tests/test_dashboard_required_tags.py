"""The data document's required-tags fields: health.required_tags and health.required_tags_missing."""

from __future__ import annotations

import json

import pytest
from dashboard_page_support import rec, run, write_jsonl

from alr_emit.dashboard import build_data
from alr_emit.viewer import cli
from alr_emit.viewer.corpus import load


def configure(monkeypatch, tmp_path, text):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    (tmp_path / "cfg" / "openalr").mkdir(parents=True, exist_ok=True)
    (tmp_path / "cfg" / "openalr" / "config.toml").write_text(text, encoding="utf-8")


def lines():
    """Four records: one carries both keys, one only project, two carry neither."""
    return [
        rec(cost_usd=4.0, cost_basis="metered", tags=["project:p", "task:t"]),
        rec(cost_usd=1.0, cost_basis="metered", tags=["project:p"],
            finished_at="2026-10-02T12:00:00Z", emitted_at="2026-10-02T12:00:01Z"),
        rec(cost_usd=0.5, cost_basis="metered", tags=["docs"],
            finished_at="2026-10-03T12:00:00Z", emitted_at="2026-10-03T12:00:01Z"),
        rec(cost_usd=2.0, cost_basis="api-equivalent",
            finished_at="2026-10-04T12:00:00Z", emitted_at="2026-10-04T12:00:01Z"),
    ]


def built(tmp_path, docs=None, **kw):
    return build_data([write_jsonl(tmp_path / "r.jsonl", docs or lines())], **kw)


def test_no_config_means_empty_fields(tmp_path):
    health = built(tmp_path)["health"]
    assert health["required_tags"] == []
    assert health["required_tags_missing"] == []


def test_the_missing_keys_carry_their_count_and_dollars_per_basis(tmp_path, monkeypatch):
    configure(monkeypatch, tmp_path, 'required_tags = ["task", "project", "client"]\n')
    health = built(tmp_path)["health"]
    assert health["required_tags"] == ["task", "project", "client"]
    missing = health["required_tags_missing"]
    # Config order; every record lacks client; the key list is never sorted.
    assert [m["key"] for m in missing] == ["task", "project", "client"]
    by_key = {m["key"]: m for m in missing}
    assert by_key["task"]["records"] == 3
    assert by_key["task"]["by_basis"]["metered"]["cost_usd"] == pytest.approx(1.5)
    assert by_key["task"]["by_basis"]["api-equivalent"]["cost_usd"] == pytest.approx(2.0)
    assert by_key["project"]["records"] == 2
    assert by_key["project"]["by_basis"]["metered"]["cost_usd"] == pytest.approx(0.5)
    assert by_key["project"]["by_basis"]["api-equivalent"]["cost_usd"] == pytest.approx(2.0)
    assert by_key["client"]["records"] == 4
    assert by_key["client"]["by_basis"]["metered"]["cost_usd"] == pytest.approx(5.5)


def test_a_key_no_record_misses_has_no_entry(tmp_path, monkeypatch):
    configure(monkeypatch, tmp_path, 'required_tags = ["project", "task"]\n')
    docs = [rec(cost_usd=1.0, cost_basis="metered", tags=["project:p", "task:t"])]
    health = built(tmp_path, docs)["health"]
    assert health["required_tags"] == ["project", "task"]
    assert health["required_tags_missing"] == []


def test_an_ambiguous_required_key_still_counts_as_carried(tmp_path, monkeypatch):
    configure(monkeypatch, tmp_path, 'required_tags = ["project"]\n')
    docs = [rec(cost_usd=3.0, cost_basis="metered", tags=["project:p1", "project:p2"])]
    health = built(tmp_path, docs)["health"]
    assert health["counts"]["rows_ambiguous_project"] == 1
    assert health["required_tags_missing"] == []


def test_the_builder_reads_the_list_through_the_viewers_own_function(tmp_path, monkeypatch):
    calls = []

    def fake():
        calls.append(1)
        return ["sentinel"]

    monkeypatch.setattr(cli, "_required_tags", fake)
    health = built(tmp_path)["health"]
    assert calls == [1]
    assert health["required_tags"] == ["sentinel"]
    assert [m["key"] for m in health["required_tags_missing"]] == ["sentinel"]


def test_an_explicit_list_overrides_the_read(tmp_path, monkeypatch):
    configure(monkeypatch, tmp_path, 'required_tags = ["project"]\n')
    health = built(tmp_path, required_tags=["task"])["health"]
    assert health["required_tags"] == ["task"]


def test_an_unreadable_config_is_a_note_on_stderr_and_no_list(tmp_path, monkeypatch, capsys):
    configure(monkeypatch, tmp_path, "required_tags = [\n")
    health = built(tmp_path)["health"]
    assert health["required_tags"] == [] and health["required_tags_missing"] == []
    err = capsys.readouterr().err
    assert "config unreadable" in err and "required_tags not checked" in err


def test_synthetic_records_follow_the_include_flag(tmp_path, monkeypatch):
    configure(monkeypatch, tmp_path, 'required_tags = ["project"]\n')
    docs = lines() + [rec(cost_usd=7.0, cost_basis="metered", synthetic=True,
                          finished_at="2026-10-05T12:00:00Z", emitted_at="2026-10-05T12:00:01Z")]
    plain = built(tmp_path, docs)["health"]["required_tags_missing"][0]
    both = built(tmp_path, docs, include_synthetic=True)["health"]["required_tags_missing"][0]
    assert plain["records"] == 2 and both["records"] == 3


def repeated_key_lines():
    """Five records; two of them (metered, $1.00 and $0.25) carry no project."""
    return [
        rec(cost_usd=4.0, cost_basis="metered", tags=["project:p", "task:t"]),
        rec(cost_usd=1.0, cost_basis="metered", tags=["task:t"],
            finished_at="2026-10-02T12:00:00Z", emitted_at="2026-10-02T12:00:01Z"),
        rec(cost_usd=2.0, cost_basis="api-equivalent", tags=["project:p"],
            finished_at="2026-10-03T12:00:00Z", emitted_at="2026-10-03T12:00:01Z"),
        rec(cost_usd=3.0, cost_basis="api-equivalent", tags=["project:a", "project:b", "task:t"],
            finished_at="2026-10-04T12:00:00Z", emitted_at="2026-10-04T12:00:01Z"),
        rec(cost_usd=0.25, cost_basis="metered", tags=["docs"],
            finished_at="2026-10-05T12:00:00Z", emitted_at="2026-10-05T12:00:01Z"),
    ]


REPEATED = 'required_tags = ["project", "project:", "project"]\n'


def test_a_repeated_key_is_read_once_in_first_seen_order(tmp_path, monkeypatch):
    configure(monkeypatch, tmp_path, 'required_tags = ["task", "project", "task:", "project"]\n')
    assert cli._required_tags() == ["task", "project"]


def test_a_repeated_key_counts_each_record_once_in_alr_check(tmp_path, monkeypatch):
    configure(monkeypatch, tmp_path, REPEATED)
    path = write_jsonl(tmp_path / "r.jsonl", repeated_key_lines())
    _, text = run("check", path, "--json")
    listed = json.loads(text)["required_tags_missing"]
    assert [m["key"] for m in listed] == ["project"]
    assert len(listed[0]["alr_ids"]) == 2


def test_a_repeated_key_counts_each_record_once_on_the_dashboard(tmp_path, monkeypatch):
    configure(monkeypatch, tmp_path, REPEATED)
    health = built(tmp_path, repeated_key_lines())["health"]
    assert health["required_tags"] == ["project"]
    [missing] = health["required_tags_missing"]
    assert missing["key"] == "project" and missing["records"] == 2
    assert set(missing["by_basis"]) == {"metered"}
    assert missing["by_basis"]["metered"]["cost_usd"] == pytest.approx(1.25)


def test_the_engine_lists_a_record_at_most_once_per_key(tmp_path):
    corpus = load([write_jsonl(tmp_path / "r.jsonl", repeated_key_lines())])
    corpus.required_tags = ["project", "project", "client", "project", "client"]
    missing = corpus.missing_required(include_synthetic=True)
    assert len(missing["project"]) == 2
    assert len(missing["client"]) == 5
    assert all(len(ids) == len(set(ids)) for ids in missing.values())


def test_redaction_keeps_the_key_names_and_the_figures(tmp_path, monkeypatch):
    configure(monkeypatch, tmp_path, 'required_tags = ["task", "project"]\n')
    plain = built(tmp_path)["health"]
    red = built(tmp_path, redact=True, redact_key=b"k" * 32)["health"]
    assert red["required_tags"] == ["task", "project"]
    assert red["required_tags_missing"] == plain["required_tags_missing"]
