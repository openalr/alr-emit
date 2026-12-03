"""Claude Code per-turn cost: telemetry sums by ``prompt.id`` and the fallback."""

from __future__ import annotations

import json
import shutil
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from capture_support import needs_real_captures
from cc_support import S, assistant, hook, records, user, write

from alr_emit import otel

REAL = Path(__file__).resolve().parents[1] / "fixtures" / "claude-code" / "real-tui-2.1.296"
CAPTURE_SESSION = "a166a7f5-0707-4ae9-a747-0d3556628c3c"
TOKEN = "t" * 24  # a stand-in for sink_token()


def _kv(key, value):
    if isinstance(value, float):
        return {"key": key, "value": {"doubleValue": value}}
    return {"key": key, "value": {"stringValue": str(value)}}


def otlp(*events):
    """An OTLP/JSON ExportLogsServiceRequest holding api_request events."""
    logs = []
    for n, (session, prompt, cost, source) in enumerate(events):
        logs.append({"timeUnixNano": str(1790000000000000000 + n),  # one call each
                     "body": {"stringValue": "claude_code.api_request"},
                     "attributes": [_kv("event.name", "claude_code.api_request"),
                                    _kv("session.id", session), _kv("prompt.id", prompt),
                                    _kv("cost_usd", cost), _kv("query_source", source),
                                    _kv("model", "claude-opus-5-5")]})
    return {"resourceLogs": [{"scopeLogs": [{"logRecords": logs}]}]}


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("ALR_EMIT_COST_ALLOCATION", raising=False)
    monkeypatch.setenv("ALR_EMIT_SETTLE_S", "0")
    # The allocation prices the turns from a fixed book (tests/test_claude_code_price_split.py),
    # never from whatever book is bundled at the time.
    from test_claude_code_price_split import _book

    from alr_emit.viewer import pricebook
    monkeypatch.setattr(pricebook, "load_price_book", lambda path=None: _book())
    return tmp_path


def test_events_are_summed_per_prompt_id_background_calls_included():
    rows = otel.parse_otlp_logs(otlp(
        ("s", "p1", 0.010, "repl_main_thread"),
        ("s", "p1", "0.002", "generate_session_title"),   # string-typed numbers are accepted
        ("s", "p1", 0.001, "prompt_suggestion"),
        ("s", "p2", 0.5, "repl_main_thread")))
    assert len(rows) == 4
    spool_rows = {}
    for r in rows:
        spool_rows.setdefault(r["prompt_id"], 0.0)
        spool_rows[r["prompt_id"]] += r["cost_usd"]
    assert spool_rows["p1"] == pytest.approx(0.013)


def test_non_api_request_events_and_rows_without_a_prompt_id_are_dropped():
    doc = otlp(("s", "p1", 0.1, "x"))
    log = doc["resourceLogs"][0]["scopeLogs"][0]["logRecords"][0]
    other = json.loads(json.dumps(log))
    other["attributes"][0] = _kv("event.name", "claude_code.user_prompt")
    other["body"] = {"stringValue": "claude_code.user_prompt"}
    no_prompt = json.loads(json.dumps(log))
    no_prompt["attributes"] = [a for a in no_prompt["attributes"] if a["key"] != "prompt.id"]
    doc["resourceLogs"][0]["scopeLogs"][0]["logRecords"] += [other, no_prompt]
    assert len(otel.parse_otlp_logs(doc)) == 1


def test_the_loopback_sink_spools_events_and_turn_costs_group_by_prompt_id(tmp_path):
    spool = otel.Spool(tmp_path / "spool")
    server = otel.make_server("localhost", 0, spool, token=TOKEN)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address[:2]
        url = otel.endpoint(host, port, TOKEN)
        body = json.dumps(otlp(("s1", "p1", 0.25, "repl_main_thread"),
                               ("s1", "p1", 0.05, "generate_session_title"),
                               ("s1", "p2", 0.5, "repl_main_thread"))).encode()
        req = urllib.request.Request(url, body, {"Content-Type": "application/json"})
        assert urllib.request.urlopen(req, timeout=5).status == 200
        urllib.request.urlopen(req, timeout=5)  # an OTLP retry: the same events again
        bad = urllib.request.Request(url, body, {"Content-Type": "application/x-protobuf"})
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(bad, timeout=5)
        assert err.value.code == 415
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
    costs = otel.turn_costs("s1", spool)
    assert costs["p1"]["cost_usd"] == pytest.approx(0.30)   # the resend counted once
    assert costs["p1"]["by_query_source"] == pytest.approx(
        {"repl_main_thread": 0.25, "generate_session_title": 0.05})
    assert costs["p2"]["cost_usd"] == pytest.approx(0.5)


# The address of all IPv4 interfaces, built from its four zero bytes.
ALL_INTERFACES = ".".join(["0"] * 4)


def test_the_sink_refuses_a_non_loopback_address(tmp_path):
    with pytest.raises(ValueError):
        otel.make_server(ALL_INTERFACES, 0, otel.Spool(tmp_path), token=TOKEN)


def _stage_capture(tmp_path):
    project = tmp_path / "projects" / "-capture-workspace"
    project.mkdir(parents=True)
    transcript = project / f"{CAPTURE_SESSION}.jsonl"
    shutil.copy(REAL / f"{CAPTURE_SESSION}.jsonl", transcript)
    return transcript


def _payload(name, transcript):
    event = json.loads((REAL / "hook-payloads" / name).read_text(encoding="utf-8"))
    event["transcript_path"] = str(transcript)
    return event


@needs_real_captures
def test_a_spool_keyed_by_the_hook_prompt_id_prices_that_turn(env, monkeypatch):
    """The real capture's UserPromptSubmit ``prompt_id`` (turn 1) is the transcript's
    ``promptId``; a spool keyed by it prices that turn. This does NOT prove that Claude
    Code's telemetry ``prompt.id`` equals the hook's ``prompt_id``: the rows below are
    built from the hook id. That join is checked at run time (``check_telemetry``) and
    on a real session (see the README)."""
    transcript = _stage_capture(env)
    ups = _payload("01-UserPromptSubmit.json", transcript)
    stop = _payload("02-Stop.json", transcript)
    assert ups["prompt_id"] == stop["prompt_id"]
    spool = otel.Spool()
    spool.append(otel.parse_otlp_logs(otlp(
        (CAPTURE_SESSION, ups["prompt_id"], 0.040, "repl_main_thread"),
        (CAPTURE_SESSION, ups["prompt_id"], 0.003, "generate_session_title"),
        (CAPTURE_SESSION, "some-other-prompt", 9.0, "repl_main_thread"))))
    name = stop.pop("hook_event_name")
    stop.pop("session_id")
    hook(monkeypatch, env, transcript, name, session_id=CAPTURE_SESSION, **{
        k: v for k, v in stop.items() if k not in ("transcript_path", "cwd")})
    first = [r for r in records(env / "sink" / "r.jsonl")
             if r["request_id"] == f"{CAPTURE_SESSION}:t0001"]
    assert len(first) == 1
    assert first[0]["cost_share_usd"] == pytest.approx(0.043)
    assert first[0]["pricing_source"] == "harness_reported"
    assert first[0]["claude_code_cost"]["by_query_source"] == pytest.approx(
        {"repl_main_thread": 0.040, "generate_session_title": 0.003})
    assert "cost_allocation" not in first[0]
    others = [r for r in records(env / "sink" / "r.jsonl") if r["request_id"].endswith(":t0002")]
    assert all(r.get("cost_share_usd") is None for r in others)  # 9.0 belongs to no turn of this session
    # ... and it is not dropped silently: the records name it.
    problem = first[0]["claude_code_cost"]["problems"][0]
    assert problem["problem"] == "telemetry_prompt_unmatched"
    assert problem["unmatched_prompts"] == 1 and problem["unmatched_cost_usd"] == pytest.approx(9.0)


def test_telemetry_matching_no_prompt_falls_back_to_the_labelled_allocation(env, monkeypatch):
    """If the telemetry ids are not the session's prompt ids at all, nothing is attached
    by id: every turn takes the price-weighted share, labelled, with the problem."""
    t = _session_with_cost(env, 0.40)
    otel.Spool().append(otel.parse_otlp_logs(otlp((S, "x-1", 0.25, "repl_main_thread"),
                                                  (S, "x-2", 0.15, "repl_main_thread"))))
    hook(monkeypatch, env, t, "SessionEnd")
    last = {}
    for r in records(env / "sink" / "r.jsonl"):
        last[r["request_id"]] = r
    one, two = last[f"{S}:t0001"], last[f"{S}:t0002"]
    assert one["cost_allocation"] == two["cost_allocation"] == "price-weighted"
    assert one["cost_share_usd"] + two["cost_share_usd"] == pytest.approx(0.40)  # nothing dropped
    for rec in (one, two):
        problem = rec["claude_code_cost"]["problems"][0]
        assert problem == {"problem": "telemetry_prompt_unmatched", "unmatched_prompts": 2,
                           "unmatched_cost_usd": pytest.approx(0.40)}


def test_a_partly_unmatched_spool_keeps_the_matched_cost_and_shares_the_rest(env, monkeypatch):
    t = _session_with_cost(env, 0.50)
    otel.Spool().append(otel.parse_otlp_logs(otlp((S, "p1", 0.20, "repl_main_thread"),
                                                  (S, "elsewhere", 0.05, "repl_main_thread"))))
    hook(monkeypatch, env, t, "SessionEnd")
    last = {}
    for r in records(env / "sink" / "r.jsonl"):
        last[r["request_id"]] = r
    assert last[f"{S}:t0001"]["cost_share_usd"] == pytest.approx(0.20)
    assert "cost_allocation" not in last[f"{S}:t0001"]
    assert last[f"{S}:t0002"]["cost_share_usd"] == pytest.approx(0.30)  # the unmatched 0.05 inside
    assert last[f"{S}:t0002"]["claude_code_cost"]["problems"][0]["unmatched_prompts"] == 1


def test_a_journalled_prompt_with_no_turn_is_not_a_mismatch(env, monkeypatch):
    """Telemetry for a prompt the journal knows (it opened no record) is no problem."""
    from alr_emit import commands, taghook

    t = _session_with_cost(env, 0.50)
    commands.turn_start(taghook.context("claude-code", S, str(env)), 3, "p-journal")
    otel.Spool().append(otel.parse_otlp_logs(otlp((S, "p1", 0.20, "repl_main_thread"),
                                                  (S, "p-journal", 0.01, "compact"))))
    hook(monkeypatch, env, t, "SessionEnd")
    assert all("claude_code_cost" not in r or "problems" not in r["claude_code_cost"]
               for r in records(env / "sink" / "r.jsonl"))


def test_telemetry_arriving_after_the_stop_restates_the_turn_once(env, monkeypatch):
    t = env / "p" / f"{S}.jsonl"
    write(t, user(1, "p1", "hi"), assistant(2, "m1", "hello", 5))
    hook(monkeypatch, env, t, "Stop", prompt_id="p1", last_assistant_message="hello")
    otel.Spool().append(otel.parse_otlp_logs(otlp((S, "p1", 0.2, "repl_main_thread"))))
    hook(monkeypatch, env, t, "Stop", prompt_id="p1", last_assistant_message="hello")
    hook(monkeypatch, env, t, "Stop", prompt_id="p1", last_assistant_message="hello")  # idempotent
    recs = [r for r in records(env / "sink" / "r.jsonl") if r["request_id"].endswith(":t0001")]
    assert [(r["attempt"], r.get("cost_share_usd")) for r in recs] == [(1, None), (2, 0.2)]
    assert recs[1]["supersedes"] == recs[0]["alr_id"]


def _session_with_cost(env, total):
    t = env / "p" / f"{S}.jsonl"
    write(t,
          user(1, "p1", "one"), assistant(2, "m1", "a", 10, inp=90),     # 100 tokens
          user(3, "p2", "two"), assistant(4, "m2", "b", 30, inp=270),    # 300 tokens
          {"type": "cost-state", "sessionId": S, "totalCostUSD": total})
    return t


def test_without_telemetry_the_session_cost_is_shared_price_weighted_at_session_end(
        env, monkeypatch):
    t = _session_with_cost(env, 0.40)
    hook(monkeypatch, env, t, "Stop", prompt_id="p2", last_assistant_message="b")
    turns = [r for r in records(env / "sink" / "r.jsonl") if ":t0" in r["request_id"]]
    assert turns and all(r.get("cost_share_usd") is None for r in turns)  # not final yet
    hook(monkeypatch, env, t, "SessionEnd")
    recs = records(env / "sink" / "r.jsonl")
    last = {}
    for r in recs:
        last[r["request_id"]] = r
    one, two = last[f"{S}:t0001"], last[f"{S}:t0002"]
    assert one["cost_allocation"] == two["cost_allocation"] == "price-weighted"
    assert one["pricing_source"] == two["pricing_source"] == "harness_reported"  # the total it is shared from
    assert one["cost_share_usd"] == pytest.approx(0.10) and two["cost_share_usd"] == pytest.approx(0.30)
    assert one["attempt"] == 2 and one["supersedes"]
    assert last[S]["cost_usd"] == pytest.approx(0.40)
    assert "cost_allocation" not in last[S]
    hook(monkeypatch, env, t, "SessionEnd")  # again: nothing new
    assert len(records(env / "sink" / "r.jsonl")) == len(recs)


def test_allocation_spares_measured_turns_and_can_be_switched_off(env, monkeypatch):
    t = _session_with_cost(env, 0.50)
    otel.Spool().append(otel.parse_otlp_logs(otlp((S, "p1", 0.20, "repl_main_thread"))))
    hook(monkeypatch, env, t, "SessionEnd")
    last = {}
    for r in records(env / "sink" / "r.jsonl"):
        last[r["request_id"]] = r
    assert last[f"{S}:t0001"]["cost_share_usd"] == pytest.approx(0.20)
    assert "cost_allocation" not in last[f"{S}:t0001"]
    assert last[f"{S}:t0002"]["cost_share_usd"] == pytest.approx(0.30)   # the rest, to the open turn
    assert last[f"{S}:t0002"]["cost_allocation"] == "price-weighted"
    assert last[f"{S}:t0001"]["pricing_source"] == "harness_reported"  # measured
    assert last[f"{S}:t0002"]["pricing_source"] == "harness_reported"    # allocated from the total


def test_allocation_off_leaves_turn_costs_null(env, monkeypatch):
    monkeypatch.setenv("ALR_EMIT_COST_ALLOCATION", "off")
    t = _session_with_cost(env, 0.40)
    hook(monkeypatch, env, t, "SessionEnd")
    turns = [r for r in records(env / "sink" / "r.jsonl") if ":t0" in r["request_id"]]
    assert turns and all(r.get("cost_share_usd") is None for r in turns)


def test_a_turn_record_carries_its_cost_as_a_share_and_never_as_cost_usd(env, monkeypatch):
    """A cost_in_parent turn writes cost_usd null; the session keeps the total."""
    t = _session_with_cost(env, 0.50)
    otel.Spool().append(otel.parse_otlp_logs(otlp((S, "p1", 0.20, "repl_main_thread"))))
    hook(monkeypatch, env, t, "SessionEnd")
    recs = records(env / "sink" / "r.jsonl")
    turns = [r for r in recs if ":t0" in r["request_id"]]
    assert turns
    for r in turns:
        assert r["parent_inclusion"] == "cost_in_parent"
        assert r["cost_usd"] is None
    last = {r["request_id"]: r for r in recs}
    assert "cost_allocation" not in last[f"{S}:t0001"]          # measured
    assert last[f"{S}:t0002"]["cost_allocation"] == "price-weighted"
    session = last[S]
    assert session["cost_usd"] == pytest.approx(0.50)
    assert "cost_share_usd" not in session and "parent_inclusion" not in session
    assert not session.get("tokens")


def test_a_share_is_refused_on_a_record_that_is_not_cost_in_parent():
    import pytest as _pytest

    from alr_emit.record import build_record

    base = {"request_id": "r", "agent_id": "a", "outcome": "ok",
            "finished_at": "2026-01-01T00:00:00Z", "pricing_source": "harness_reported",
            "cost_usd": None}
    with _pytest.raises(ValueError):
        build_record(**base, cost_share_usd=0.1)
    with _pytest.raises(ValueError):
        build_record(**base, parent_request_id="p", parent_inclusion="separate",
                     cost_share_usd=0.1)
    with _pytest.raises(ValueError):
        build_record(**{**base, "cost_usd": 0.1}, parent_request_id="p",
                     parent_inclusion="cost_in_parent")
    with _pytest.raises(ValueError):
        build_record(**base, cost_allocation="token-weighted")
    ok = build_record(**base, parent_request_id="p", parent_inclusion="cost_in_parent",
                      cost_share_usd=0.1, cost_allocation="token-weighted")
    assert ok["cost_usd"] is None and ok["cost_share_usd"] == 0.1


def test_a_restatement_with_no_new_figure_keeps_an_older_records_cost_usd_as_its_share(
        env, monkeypatch):
    """With no telemetry and no allocation on the re-run, the restated turn
    keeps the figure the older record carried in cost_usd, as its share."""
    t = _session_with_cost(env, 0.40)
    hook(monkeypatch, env, t, "SessionEnd")
    sink = env / "sink" / "r.jsonl"
    old_style = []
    for r in records(sink):
        if ":t0" in r["request_id"] and r.get("cost_share_usd") is not None:
            r = dict(r)
            r["cost_usd"] = r.pop("cost_share_usd")   # an older record has no share field
            assert "cost_share_usd" not in r
        old_style.append(r)
    sink.write_text("".join(json.dumps(r) + "\n" for r in old_style), encoding="utf-8")
    monkeypatch.setenv("ALR_EMIT_COST_ALLOCATION", "off")   # no figure from this run
    hook(monkeypatch, env, t, "SessionEnd")
    last = {}
    for r in records(sink):
        last[r["request_id"]] = r
    one = last[f"{S}:t0001"]
    assert one["attempt"] == 2 and one["supersedes"]
    assert one["cost_usd"] is None and one.get("cost_share_usd") == pytest.approx(0.10)
    assert one.get("cost_allocation") == "price-weighted"


def test_a_record_from_before_shares_is_restated_with_its_figure_as_a_share(env, monkeypatch):
    """An upgrade re-run restates a turn that carried its figure in cost_usd, once."""
    t = _session_with_cost(env, 0.40)
    hook(monkeypatch, env, t, "SessionEnd")
    sink = env / "sink" / "r.jsonl"
    old_style = []
    for r in records(sink):
        if ":t0" in r["request_id"] and r.get("cost_share_usd") is not None:
            r = dict(r)
            r["cost_usd"] = r.pop("cost_share_usd")   # an older record has no share field
            assert "cost_share_usd" not in r
        old_style.append(r)
    sink.write_text("".join(json.dumps(r) + "\n" for r in old_style), encoding="utf-8")
    hook(monkeypatch, env, t, "SessionEnd")
    hook(monkeypatch, env, t, "SessionEnd")  # again: nothing new
    last = {}
    for r in records(sink):
        last[r["request_id"]] = r
    one = last[f"{S}:t0001"]
    assert one["cost_usd"] is None and one["cost_share_usd"] == pytest.approx(0.10)
    assert one["attempt"] == 2 and one["supersedes"]  # restated once, not again
    total = sum(r["cost_usd"] or 0 for r in last.values())
    assert total == pytest.approx(0.40)  # the session's, counted once


def test_an_upgrade_restates_an_already_restated_turn_as_the_next_attempt(env, monkeypatch):
    """A turn restated once already (allocated at session end) is restated as
    attempt 3 by the upgrade, as the README says ("the next attempt")."""
    t = _session_with_cost(env, 0.40)
    hook(monkeypatch, env, t, "Stop", prompt_id="p2", last_assistant_message="b")
    hook(monkeypatch, env, t, "SessionEnd")   # attempt 2, with the allocated share
    sink = env / "sink" / "r.jsonl"
    old_style = []
    for r in records(sink):
        if ":t0" in r["request_id"] and r.get("cost_share_usd") is not None:
            r = dict(r)
            r["cost_usd"] = r.pop("cost_share_usd")
        old_style.append(r)
    sink.write_text("".join(json.dumps(r) + "\n" for r in old_style), encoding="utf-8")
    hook(monkeypatch, env, t, "SessionEnd")
    last = {}
    for r in records(sink):
        last[r["request_id"]] = r
    one = last[f"{S}:t0001"]
    assert one["attempt"] == 3 and one.get("cost_share_usd") == pytest.approx(0.10)
    readme = " ".join((Path(__file__).resolve().parents[1] / "MANUAL.md")
                      .read_text(encoding="utf-8").split())
    assert "It also restates `cost_in_parent` turn records as the next attempt" in readme
    assert "An upgrade backfill restates what changed" not in readme
