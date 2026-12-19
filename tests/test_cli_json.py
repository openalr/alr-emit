"""``--json`` on ``alr turns``, ``alr summary`` and ``alr check``.

The shapes are pinned key by key; every figure in the JSON is shown to be the
figure the human output prints (the text is rebuilt from the JSON values and
must equal what the command wrote); and the human output itself is unchanged
(it is compared with text captured before ``--json`` existed).
"""

from __future__ import annotations

import json
import re

import pytest
from cli_json_golden import CHECK, SUMMARY, TURNS
from cli_json_support import SESSION, corpus_file, run

from alr_emit.viewer import render
from alr_emit.viewer.summary import BASES


@pytest.fixture
def files(tmp_path, monkeypatch):
    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "no-such-sink.jsonl"))
    path, book = corpus_file(tmp_path)
    return path, book


def turns(files, *extra):
    path, book = files
    return run("turns", SESSION, "--tz", "utc", "--price-book", str(book), *extra, str(path))


def summary(files, *extra):
    path, book = files
    return run("summary", "--by", "model", "--tz", "utc", "--price-book", str(book), *extra,
               str(path))


# ------------------------------------------------------------------ human output unchanged

def test_the_human_output_is_what_it_was_before_json_existed(files):
    path, _ = files
    assert turns(files) == (0, TURNS)
    assert summary(files) == (0, SUMMARY)
    assert run("check", str(path)) == (1, CHECK.format(path=path))


# ------------------------------------------------------------------ turns

def test_turns_json_shape(files):
    code, text = turns(files, "--json")
    doc = json.loads(text)
    assert code == 0 and text.endswith("}\n")
    assert set(doc) == {"schema", "session", "harnesses", "agent_ids", "record_count", "tz",
                        "tz_label", "price_book", "turns", "footer"}
    assert doc["schema"] == "alr-turns/1" and doc["session"] == SESSION
    assert doc["harnesses"] == ["test-cli"] and doc["agent_ids"] == ["agent-1"]
    assert doc["record_count"] == 3 and doc["tz"] == "utc" and doc["tz_label"] == "UTC"
    assert set(doc["price_book"]) == {"schema", "as_of", "published_at", "label", "origin", "models"}
    assert doc["price_book"]["schema"] == "alr-prices/0.1" and doc["price_book"]["models"] == 3
    first, second, third = doc["turns"]
    assert set(first) == {"label", "alr_id", "request_id", "turn_index", "finished_at", "finished",
                          "model", "tokens", "cost", "estimate", "outcome", "grade", "tags"}
    assert set(first["tokens"]) == {"input", "output", "cache_read", "cache_write"}
    assert set(first["cost"]) == {"text", "bookings", "share_usd", "inclusion"}
    assert set(first["estimate"]) == {"kind", "text", "cost_usd", "lower_bound"}
    assert first["label"] == "1" and first["turn_index"] == 1 and first["request_id"] == "r-1"
    assert first["finished_at"] == "2026-10-01T12:00:00Z"
    assert first["finished"] == "2026-10-01 12\x3a00\x3a00"
    assert first["tokens"] == {"input": 1500, "output": 250, "cache_read": 20, "cache_write": 5}
    assert first["cost"]["bookings"] == [
        {"cost_usd": 0.5, "basis": "metered", "correction_id": None}]
    assert first["cost"]["text"] == "$0.5000 m" and first["cost"]["inclusion"] is None
    assert first["estimate"] == {"kind": "booked", "text": "", "cost_usd": None,
                                 "lower_bound": None}
    assert first["grade"] == 4 and first["outcome"] == "ok"
    assert first["tags"] == ["project:x", "effort:ACME-26-C-0001"]
    assert second["cost"]["bookings"] == [
        {"cost_usd": None, "basis": None, "correction_id": None}]
    assert second["estimate"]["kind"] == "own" and second["estimate"]["text"] == "$2.00"
    assert second["grade"] is None and second["tags"] == []
    assert third["estimate"] == {"kind": "own", "text": "no rate", "cost_usd": None,
                                 "lower_bound": None}
    assert third["outcome"] == "error"
    assert doc["footer"] == [line for line in TURNS.splitlines() if "another schema" in line
                             or "could not be used" in line]


def test_turns_json_equals_the_table(files):
    """Rebuild the table from the JSON values alone; it must be the text printed."""
    _, printed = turns(files)
    doc = json.loads(turns(files, "--json")[1])
    body = [[t["label"], t["finished"], t["model"] or "",
             *(render.fmt_tokens(t["tokens"][k]) for k in
               ("input", "output", "cache_read", "cache_write")),
             t["cost"]["text"], t["estimate"]["text"], t["outcome"],
             "" if t["grade"] is None else str(t["grade"]), " ".join(t["tags"])]
            for t in doc["turns"]]
    headers = ["#", f"finished ({doc['tz_label']})", "model", "input", "output", "cache rd",
               "cache wr", "cost", "est.", "outcome", "grade", "tags"]
    table = render.table(headers, body, left=3)
    lines = printed.splitlines()
    assert lines[2:2 + len(table)] == table
    assert lines[0].endswith(f"{doc['record_count']} records")
    assert doc["session"] in lines[0]
    assert lines[-len(doc["footer"]):] == doc["footer"]


def test_turns_json_estimate_is_the_estimate_in_the_table(files):
    doc = json.loads(turns(files, "--json")[1])
    est = doc["turns"][1]["estimate"]
    # 2,000,000 input at 1.00 + 10 output at 10.00 per million tokens
    assert est["cost_usd"] == pytest.approx(2.0001)
    assert render.fmt_usd(est["cost_usd"], est["lower_bound"]) == est["text"] == "$2.00"


def test_turns_json_refusals_are_the_same_as_without_it(files, capsys):
    path, _ = files
    assert run("turns", "no-such-session", "--json", str(path)) == (1, "")
    assert "no session or request matches" in capsys.readouterr().err


# ------------------------------------------------------------------ summary

def test_summary_json_shape(files):
    code, text = summary(files, "--json")
    doc = json.loads(text)
    assert code == 0
    assert set(doc) == {"schema", "by", "tz", "price_book", "rows", "total", "synthetic_left_out",
                        "problems", "unmatched_tag_events", "required_tags",
                        "required_tags_missing", "ambiguous_tag_records", "other_schemas"}
    assert doc["schema"] == "alr-summary/1" and doc["by"] == "model" and doc["tz"] == "utc"
    assert [r["key"] for r in doc["rows"]] == ["model-a", "model-b", "model-z"]
    row = doc["rows"][0]
    assert set(row) == {"key", "records", "requests", "tokens", "reported",
                        "unknown_cost_records", "included_in_parent_records", "estimate"}
    assert set(row["estimate"]) == {"cost_usd", "records", "lower_bound", "unpriced_records",
                                    "inside_reported_session", "for_parent_records",
                                    "for_parent_cost_usd", "no_token_records"}
    assert set(row["reported"]["metered"]) == {"cost_usd", "complete", "records"}
    assert doc["total"]["key"] == "total" and doc["total"]["records"] == 4
    assert doc["other_schemas"] == {"something-else/9": 1}
    assert len(doc["problems"]) == 1 and "not JSON" in doc["problems"][0]


def test_summary_json_equals_the_table(files):
    _, printed = summary(files)
    doc = json.loads(summary(files, "--json")[1])
    bases = [b for b in BASES if ("unstated" if b is None else b) in doc["total"]["reported"]]

    def cells(row):
        out = [row["key"], str(row["records"])]
        out += [render.fmt_tokens(row["tokens"][k])
                for k in ("input", "output", "cache_read", "cache_write")]
        for basis in bases:
            figure = row["reported"].get("unstated" if basis is None else basis)
            if figure is None:
                out.append("")
            else:
                out.append(render.fmt_usd(figure["cost_usd"], not figure["complete"]))
        est = row["estimate"]
        out.append(render.fmt_usd(est["cost_usd"], est["lower_bound"]) if est["records"] else "")
        return out

    headers = ["model", "records", "input", "output", "cache rd", "cache wr",
               *(render.BASIS_LABEL[b] for b in bases), "est."]
    table = render.table(headers, [cells(r) for r in doc["rows"]] + [cells(doc["total"])])
    table.insert(len(table) - 1, table[1])
    assert printed.splitlines()[:len(table)] == table
    total = doc["total"]
    assert f"{total['records']} current records, {total['requests']} requests." in printed
    assert f"{total['unknown_cost_records']} records have no reported cost" in printed
    assert f"{doc['synthetic_left_out']}" == "0" and "synthetic" not in printed


def test_summary_json_has_the_same_shape_for_every_dimension(files):
    path, book = files
    for by in ("day", "model", "harness", "agent", "tag"):
        doc = json.loads(run("summary", "--by", by, "--tz", "utc", "--price-book", str(book),
                             "--json", str(path))[1])
        assert doc["schema"] == "alr-summary/1" and doc["by"] == by
        assert doc["total"]["records"] == 4


# ------------------------------------------------------------------ check

def test_check_json_shape_and_exit_status(files):
    path, _ = files
    code, text = run("check", str(path), "--json")
    doc = json.loads(text)
    assert code == 1 and doc["ok"] is False
    assert set(doc) == {"schema", "ok", "records", "current", "grades", "cost_corrections",
                        "tag_events", "other_schemas", "problems", "collapsed_repeats",
                        "ignored_supersedes",
                        "ambiguous_cost_corrections", "ignored_cost_corrections",
                        "unmatched_tag_events", "notes", "required_tags_missing",
                        "ambiguous_reserved_tags", "nonconforming_work_type", "plan_tag_mismatches",
                        "list_problems", "hermes", "config"}
    assert doc["schema"] == "alr-check/1"
    assert doc["config"] == {"checked": False, "lines": []}
    assert (doc["records"], doc["current"], doc["grades"]) == (4, 4, 1)
    assert doc["cost_corrections"] == 0 and doc["tag_events"] == 0
    assert doc["other_schemas"] == {"something-else/9": 1}
    assert doc["problems"] == [f"{path}:7: not JSON (a partly written line?)"]
    assert doc["hermes"] == {"checked": False, "lines": []}
    for key in ("collapsed_repeats", "ignored_supersedes", "ambiguous_cost_corrections",
                "ignored_cost_corrections",
                "unmatched_tag_events", "notes", "required_tags_missing",
                "ambiguous_reserved_tags", "nonconforming_work_type"):
        assert doc[key] == [], key


def _readme_check_json_block() -> str:
    from pathlib import Path
    readme = (Path(__file__).resolve().parents[1] / "MANUAL.md").read_text(encoding="utf-8")
    start = readme.index('`alr check --json` (`"schema": "alr-check/1"`):')
    return readme[start:readme.index("\n## ", start)]


def test_the_readme_check_json_table_names_every_key_check_writes(files):
    path, _ = files
    _, text = run("check", str(path), "--json")
    rows = [line for line in _readme_check_json_block().splitlines() if line.startswith("| `")]
    named = {key for row in rows for key in re.findall(r"`([a-z_]+)", row.split("|")[1])}
    assert named == set(json.loads(text)) - {"schema"}


def test_the_readme_records_unavailable_shape_is_what_check_writes(tmp_path, monkeypatch):
    from alr_emit.viewer import cli
    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "no-such-sink.jsonl"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "_hermes_check", lambda args: [("ok", "a Hermes line")])
    code, text = run("check", "--json")
    doc = json.loads(text)
    assert code == 0 and "records_unavailable" in doc
    shape = re.search(r"writes\s+`\{([^}]*)\}`\s+instead", _readme_check_json_block())
    assert shape is not None
    assert set(shape.group(1).split(", ")) == set(doc)


def test_check_json_equals_the_text(files):
    path, _ = files
    _, printed = run("check", str(path))
    doc = json.loads(run("check", str(path), "--json")[1])
    expected = [f"{doc['records']} records ({doc['current']} current), {doc['grades']} grades, "
                f"{doc['cost_corrections']} cost corrections, {doc['tag_events']} tag events"]
    expected += [f"{n} documents of another schema: {s}" for s, n in doc["other_schemas"].items()]
    expected += [f"problem: {p}" for p in doc["problems"]]
    assert printed.splitlines() == expected


def test_check_json_lists_the_plan_and_acceptance_lines_it_fails_on(tmp_path, monkeypatch):
    """An invalid plan line and two different acceptances under one key fail the
    check; --json lists them in ``problems`` as the text prints them, in its order."""
    from test_viewer import rec

    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "none.jsonl"))
    acceptance = {"alr_schema": "alr-acceptance/0.1", "project": "E", "task": "E:t", "seq": 1,
                  "accepted_at": "2026-11-01T00:00:00Z", "accepted_by": "a",
                  "withdrawn": False}
    plan = {"alr_schema": "alr-plan/0.1", "project": "E", "cost_basis": "metered",
            "plan_version": 0, "issued_at": "2026-11-01T00:00:00Z", "issued_by": "p",
            "tasks": [{"task": "E:t", "budget_usd": 1}]}
    path = tmp_path / "r.jsonl"
    path.write_text("".join(json.dumps(d) + "\n" for d in (
        rec(cost_usd=1.0), plan, acceptance, dict(acceptance, accepted_by="b"))),
        encoding="utf-8")
    code, text = run("check", str(path), "--json")
    doc = json.loads(text)
    _, printed = run("check", str(path))
    assert code == 1 and doc["ok"] is False
    assert doc["problems"] == [
        f"{path}:2: invalid alr-plan/0.1: plan_version must be an integer >= 1",
        (f"acceptance of E:t of E seq 1: 2 different documents ({path}:3, {path}:4); "
         "that seq is treated as missing")]
    assert doc["problems"] == [line[len("problem: "):] for line in printed.splitlines()
                               if line.startswith("problem: ")]


def test_a_clean_check_is_ok_and_exits_zero(tmp_path, monkeypatch):
    from test_viewer import rec, write_jsonl

    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "none.jsonl"))
    path = write_jsonl(tmp_path / "ok.jsonl", [rec(cost_usd=1.0)])
    code, text = run("check", str(path), "--json")
    doc = json.loads(text)
    assert code == 0 and doc["ok"] is True and doc["problems"] == [] and doc["records"] == 1
    assert run("check", str(path))[0] == 0


def test_check_json_lists_notes_unmatched_tags_and_missing_required_tags(tmp_path, monkeypatch):
    from test_viewer import rec, write_jsonl

    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "none.jsonl"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    (tmp_path / "cfg" / "openalr").mkdir(parents=True)
    (tmp_path / "cfg" / "openalr" / "config.toml").write_text('required_tags = ["project"]\n')
    event = {"alr_schema": "alr-tag/0.1", "tag_id": "11111111-1111-4111-8111-111111111111",
             "request_id": "nope", "action": "add", "tag": "a:b",
             "tagged_at": "2026-10-02T00:00:00Z", "tagged_by": "me"}
    path = write_jsonl(tmp_path / "r.jsonl", [rec(request_id="r-9"), event])
    code, text = run("check", str(path), "--json")
    doc = json.loads(text)
    _, printed = run("check", str(path))
    assert [m["key"] for m in doc["required_tags_missing"]] == ["project"]
    assert len(doc["required_tags_missing"][0]["alr_ids"]) == 1
    for m in doc["required_tags_missing"]:
        assert f"warning: {len(m['alr_ids'])} records carry no {m['key']}: tag" in printed
    for e in doc["unmatched_tag_events"]:
        assert set(e) == {"tag_id", "reason", "action", "tag", "request_id", "alr_id"}
        assert f"unmatched tag event {e['tag_id']} ({e['reason']})" in printed
    assert len(doc["unmatched_tag_events"]) == len(re.findall("unmatched tag event", printed)) == 1
    assert doc["unmatched_tag_events"][0]["reason"]
    assert code == 0
