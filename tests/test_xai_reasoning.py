"""xAI reports reasoning tokens BESIDE the output (completion) tokens and bills them at the
output rate, so every adapter that reads xAI usage writes ``output`` = output + reasoning and
keeps ``reasoning`` as the breakdown. Keyed on the provider or model field, never the counts.

Pinned with the reported records: a Hermes turn on ``x-ai/grok-4.6`` through Nous
(``out 10 / reasoning 906``) and a Grok turn (``out 12 / reasoning 85``). A cost Grok
reports is unchanged.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from capture_support import needs_real_captures
from test_grok_tui_turn_close_and_subagents import (
    SID,
    _events,
    _records,
    _stop,
    _submit,
    _write_session,
)

from alr_emit import billing
from alr_emit.adapters.grok import record_from_grok_json
from alr_emit.adapters.hermes import TurnCapture
from alr_emit.viewer.pricebook import bundled_price_book

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "grok"


def test_the_rule_is_keyed_on_the_provider_or_model_field():
    assert billing.xai_usage("xai") and billing.xai_usage("x-ai") and billing.xai_usage("x_ai")
    assert billing.xai_usage("nous", "x-ai/grok-4.6") and billing.xai_usage(None, "grok-4.7")
    assert not billing.xai_usage("nous", "anthropic/claude-sonnet-5-5")
    assert not billing.xai_usage("anthropic", "claude-opus-5-5")
    assert not billing.xai_usage(None, None)


def test_hermes_on_an_xai_model_adds_reasoning_into_output():
    turn = TurnCapture(turn_id="t", session_id="s", last_seen=0.0)
    turn.add_usage({"input_tokens": 500, "output_tokens": 10, "reasoning_tokens": 906},
                   xai=billing.xai_usage("nous", "x-ai/grok-4.6"))
    assert turn.tokens["output"] == 916 and turn.tokens["reasoning"] == 906
    other = TurnCapture(turn_id="u", session_id="s", last_seen=0.0)
    other.add_usage({"input_tokens": 500, "output_tokens": 640, "reasoning_tokens": 600},
                    xai=billing.xai_usage("anthropic", "claude-sonnet-5-5"))
    assert other.tokens["output"] == 640  # another vendor's reasoning is already inside output


def test_hermes_xai_estimate_prices_reasoning_at_the_output_rate():
    book = bundled_price_book()
    turn = TurnCapture(turn_id="t", session_id="s", last_seen=0.0)
    turn.add_usage({"input_tokens": 0, "output_tokens": 10, "reasoning_tokens": 906}, xai=True)
    record = {"model": "grok-4.6", "finished_at": "2026-10-12T00:00:00Z",
              "tokens": {k: v for k, v in turn.tokens.items() if v}}
    estimate = book.estimate(record)
    assert estimate.cost_usd == pytest.approx(916 * 6.0 / 1e6)


def test_hermes_reads_a_ticks_cost_when_no_usd_figure_is_given():
    turn = TurnCapture(turn_id="t", session_id="s", last_seen=0.0)
    turn.add_usage({"output_tokens": 1, "cost_in_usd_ticks": 368588000}, xai=True)
    assert turn.cost_usd == pytest.approx(0.0368588)


@needs_real_captures
def test_grok_headless_output_holds_reasoning_and_the_reported_cost_is_unchanged():
    payload = json.loads((FIXTURES / "result-cost-reported.json").read_text(encoding="utf-8"))
    record = record_from_grok_json(payload, agent_id="t")
    usage = payload["usage"]
    assert record["tokens"]["output"] == usage["output_tokens"] + usage["reasoning_tokens"]
    assert record["tokens"]["reasoning"] == usage["reasoning_tokens"]
    assert record["cost_usd"] == payload["total_cost_usd"]  # ticks / 10^10, the same figure
    assert record["pricing_source"] == "harness_reported"


def test_grok_headless_takes_the_ticks_figure_when_the_usd_one_is_missing():
    payload = {"sessionId": "s", "total_cost_usd_ticks": 450720000,
               "usage": {"output_tokens": 12, "reasoning_tokens": 85}}
    record = record_from_grok_json(payload, agent_id="t")
    assert record["cost_usd"] == 0.045072
    assert record["tokens"] == {"output": 97, "reasoning": 85}


def test_grok_tui_output_holds_reasoning(tmp_path, monkeypatch):
    home, sink = tmp_path / "grok-home", tmp_path / "sink.jsonl"
    _submit("p1")
    turn = {"turnNumber": 1, "endedAt": "2026-10-20T10:00:05.000Z", "modelCalls": 1,
            "inputTokens": 140, "outputTokens": 12, "reasoningTokens": 85,
            "cachedReadTokens": 0, "cacheCreationTokens": 0, "totalTokens": 152,
            "costUsdTicks": 75 * 10**6, "primaryModelId": "grok-4.7",
            "modelUsage": {"grok-4.7": {}}}
    _write_session(home, SID, [turn], _events((1, 5, None, None)))
    assert _stop(home, sink, monkeypatch) == 0
    rec = _records(sink)[f"{SID}:t0001"]
    assert rec["tokens"]["output"] == 97 and rec["tokens"]["reasoning"] == 85
    assert rec["cost_usd"] == 0.0075  # the harness-reported cost is unchanged
