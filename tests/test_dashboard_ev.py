"""The dashboard data document's ``ev`` key: the engine's earned-value report, as it is.

``build_data(..., as_of=T)["ev"]`` is ``viewer.ev.report(corpus, T)``, the dict ``alr ev
--json`` prints; DATA_CONTRACT.md names every member it holds; ``--redact`` tokens its
project, task and principal strings exactly as ``reserved_dicts`` tokens the same values,
and leaves every figure, date and fixed word as it was.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dashboard_page_support import run, write_jsonl
from test_ev import ac_corpus, acc, at, example, plan, spend, straddle_corpus

from alr_emit.dashboard import build_data, redact
from alr_emit.dashboard import site as site_mod
from alr_emit.viewer import corpus as corpus_mod
from alr_emit.viewer import ev

AS_OF = "2026-11-01T00:00:00Z"
KEY = b"0123456789abcdef0123456789abcdef"
CONTRACT = " ".join((Path(redact.__file__).parent / "DATA_CONTRACT.md").read_text(
    encoding="utf-8").split())


def rich(tmp_path):
    """Every member ev can hold: a re-plan, a drop, a not-yet-issued plan, both bases."""
    docs = [*ac_corpus(),
            spend(1.5, project="NOPLAN-X", task="t"),                 # no plan on record
            acc("t", 1, "2026-10-02T00:00:00Z", project="NOPLAN-X"),
            plan(project="P3", issued_at="2026-12-01T00:00:00Z"),
            plan(project="P1", basis="api-equivalent",
                 tasks=[{"task": "a", "budget_usd": 3, "planned_start": "2026-10-01",
                         "planned_finish": "2026-10-02", "human_baseline": [],
                         "baseline_method": "estimate", "baseline_note": "counted elsewhere"}])]
    return [write_jsonl(tmp_path / "rich.jsonl", docs),
            example("replan-withdrawal.json", tmp_path), example("plan-accepted.json", tmp_path)]


def keys_of(value, out=None):
    out = set() if out is None else out
    if isinstance(value, dict):
        for k, v in value.items():
            out.add(k)
            keys_of(v, out)
    elif isinstance(value, list):
        for v in value:
            keys_of(v, out)
    return out


def test_the_documents_ev_is_alr_ev_json(tmp_path):
    paths = rich(tmp_path)
    built = build_data(paths, tz="utc", as_of=at(AS_OF))
    seen = site_mod.read_data_js(site_mod.data_js(built))["ev"]
    code, said = run("ev", "--json", "--as-of", AS_OF, *paths)
    assert code == 0, said
    assert seen == json.loads(said) == ev.report(corpus_mod.load(paths), at(AS_OF))
    assert {p["status"] for p in seen["plans"]} == {ev.IN_FORCE, ev.NOT_ISSUED}


def test_ev_leaves_synthetic_records_out_whatever_include_synthetic_says(tmp_path):
    paths = rich(tmp_path)
    assert (build_data(paths, as_of=at(AS_OF), include_synthetic=True)["ev"]
            == build_data(paths, as_of=at(AS_OF))["ev"])


def test_as_of_defaults_to_the_builds_one_clock_reading(tmp_path):
    path = write_jsonl(tmp_path / "p.jsonl", [plan()])
    before = datetime.now(timezone.utc)
    doc = build_data([path])
    stamped = datetime.fromisoformat(doc["ev"]["as_of"].replace("Z", "+00:00"))
    assert stamped == datetime.fromisoformat(doc["header"]["generated_at"])
    assert before - timedelta(seconds=1) <= stamped <= datetime.now(timezone.utc)


def test_the_contract_names_every_member_ev_holds(tmp_path):
    section = CONTRACT.split("## Earned value", 1)[1].split(" ## ", 1)[0]
    held = keys_of(build_data(rich(tmp_path), as_of=at(AS_OF))["ev"])
    assert sorted(k for k in held if f"`{k}`" not in section) == []
    assert "| `ev` | object |" in CONTRACT
    for word in (ev.UNDEFINED, ev.UNAVAILABLE, ev.NO_HUMAN_EFFORT, ev.IN_FORCE, ev.NOT_ISSUED):
        assert f"`{word}`" in section or f'`"{word}"`' in section, word
    assert f"`places` ({ev.PLACES}) decimal places" in section
    assert "A record superseded by one emitted after `as_of` counts in neither" in section
    assert "`project:` together with `project:X` is ambiguous" in section


def _figures(value):
    """Every leaf that is not a project, task or principal string: the figures and words."""
    if isinstance(value, dict):
        return {k: _figures(v) for k, v in value.items()
                if k not in ("project", "task", "issued_by", "accepted_by")}
    if isinstance(value, list):
        return sorted((_figures(v) for v in value), key=json.dumps)
    return value


def test_redact_tokens_names_as_reserved_dicts_does_and_keeps_every_figure(tmp_path):
    paths = rich(tmp_path)
    plain = build_data(paths, as_of=at(AS_OF))
    red = build_data(paths, as_of=at(AS_OF), redact=True, redact_key=KEY)
    redactor = redact.Redactor(KEY)
    text = json.dumps(red["ev"])
    for name in ("P1", "P3", "NOPLAN-X", "ACME-2026-15", "ACME-2026-14:design", "owner-1",
                 "reviewer-1"):
        assert f'"{name}"' not in text, name
    assert "NOPLAN-X" not in text
    # a no_plan project takes the very token plans[].project and reserved_dicts give it
    assert [e["project"] for e in plain["ev"]["no_plan"]] == ["NOPLAN-X"]
    token = redactor.reserved_value("project", "NOPLAN-X")
    assert [e["project"] for e in red["ev"]["no_plan"]] == [token]
    assert token in red["reserved_dicts"]["project"]
    assert red["ev"]["no_plan"][0]["spend"] == plain["ev"]["no_plan"][0]["spend"]
    projects = {p["project"] for p in red["ev"]["plans"]}
    assert projects == {redactor.reserved_value("project", p["project"])
                        for p in plain["ev"]["plans"]}
    # the same token as the reserved dictionary holds for the same value
    assert redactor.reserved_value("project", "P1") in red["reserved_dicts"]["project"]
    assert redactor.reserved_value("task", "a") in red["reserved_dicts"]["task"]
    issued = {p["issued_by"] for p in red["ev"]["plans"]} - {None}
    assert issued == {redactor.token("principal", "owner-1")}
    for p in red["ev"]["plans"]:
        for t in p["tasks"] or []:
            assert re.fullmatch(r"val_[0-9a-f]{12,}", t["task"])
            if t["acceptance"]:
                assert t["acceptance"]["accepted_by"].startswith("principal_")
    assert _figures(red["ev"]) == _figures(plain["ev"])


def test_redact_tokens_a_straddling_correction_request_id_as_health_does(tmp_path):
    docs, rid = straddle_corpus()
    path = write_jsonl(tmp_path / "straddle.jsonl", docs)
    as_of = at("2026-10-20T00:00:00Z")
    plain = build_data([path], as_of=as_of)
    assert plain["ev"]["plans"][0]["ac_straddling_corrections"]["request_ids"] == [rid]
    red = build_data([path], as_of=as_of, redact=True, redact_key=KEY)
    assert red["ev"]["plans"][0]["ac_straddling_corrections"] == {
        "count": 1, "request_ids": [redact.Redactor(KEY).token("req", rid)]}
    # the raw request id reaches no byte of the redacted data.js
    assert rid not in site_mod.data_js(red)


def test_redact_re_sorts_the_lists_keyed_by_a_name_by_their_tokens(tmp_path):
    docs = [plan(tasks=[{"task": "a", "budget_usd": 1}])]
    docs += [acc(f"u{i}", 1, "2026-10-02T00:00:00Z") for i in range(6)]
    docs += [spend(1, task=f"x{i}") for i in range(6)]
    docs += [plan(project=f"Q{i}") for i in range(6)]
    docs += [spend(1, project=f"N{i}") for i in range(6)]
    path = write_jsonl(tmp_path / "s.jsonl", docs)
    red = build_data([path], as_of=at(AS_OF), redact=True, redact_key=KEY)["ev"]
    assert [p["project"] for p in red["plans"]] == sorted(p["project"] for p in red["plans"])
    assert len(red["no_plan"]) == 6
    assert [x["project"] for x in red["no_plan"]] == sorted(x["project"] for x in red["no_plan"])
    entry = next(p for p in red["plans"] if p["unplanned_acceptances"])
    for items in (entry["unplanned_acceptances"], entry["ac_split"]["unplanned"]):
        assert [x["task"] for x in items] == sorted(x["task"] for x in items)
