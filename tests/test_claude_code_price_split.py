"""Claude Code's session cost is split over its turns by tokens at list price.

Each turn's weight is its input, output, cache read and cache write tokens, each at its
rate in the price book in use, for the turn's model on the turn's UTC date: the book and
lookup the cost estimate uses. When a turn's model or date has no price, the session is
split by raw tokens, labelled ``token-weighted``, and the emitter says so on stderr. The
shares add up to the session's cost either way. All figures and models are synthetic.
"""

from __future__ import annotations

import pytest
from cc_support import S, records, user, write

from alr_emit.viewer import pricebook

MODEL = "claude-sonnet-5-5"


def _book(model: str = MODEL, start: str = "2026-10-01") -> pricebook.PriceBook:
    entry = {"vendor": "anthropic", "model": model, "effective_from": start,
             "input": 1.0, "output": 10.0, "cache_read": 0.1, "cache_write": 1.25,
             "higher_tier_above_prompt_tokens": None}
    return pricebook.PriceBook(as_of="2026-10-01", published_at="2026-10-01T00:00:00Z",
                               models={model: entry}, periods={model: [(start, entry)]},
                               schema=pricebook.PRICES_SCHEMA_DATED)


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("ALR_EMIT_COST_ALLOCATION", raising=False)
    monkeypatch.setenv("ALR_EMIT_SETTLE_S", "0")
    return tmp_path


def _assistant(n: int, mid: str, inp: int, out: int, model: str = MODEL) -> dict:
    return {"type": "assistant", "timestamp": f"2026-10-27T10:00:{n:02d}.500Z", "sessionId": S,
            "message": {"id": mid, "model": model, "content": [{"type": "text", "text": mid}],
                        "usage": {"input_tokens": inp, "output_tokens": out}}}


def _two_task_session(env, total: float, model: str = MODEL):
    """Two turns of 100 tokens each: the design task's turn reads (90 input, 10 output),
    the build task's turn writes (10 input, 90 output). By raw tokens they split 50/50;
    at list price (input 1, output 10 per million) 190 to 910."""
    t = env / "p" / f"{S}.jsonl"
    write(t,
          user(1, "p1", "design"), _assistant(2, "m1", 90, 10, model),
          user(3, "p2", "build"), _assistant(4, "m2", 10, 90, model),
          {"type": "cost-state", "sessionId": S, "totalCostUSD": total})
    return t


def _end(monkeypatch, env, t):
    from cc_support import hook

    hook(monkeypatch, env, t, "SessionEnd")
    last = {}
    for r in records(env / "sink" / "r.jsonl"):
        last[r["request_id"]] = r
    return last[f"{S}:t0001"], last[f"{S}:t0002"], last[S]


def test_the_session_cost_is_split_by_tokens_at_list_price(env, monkeypatch):
    monkeypatch.setattr(pricebook, "load_price_book", lambda path=None: _book())
    design, build, session = _end(monkeypatch, env, _two_task_session(env, 0.44))
    assert design["cost_allocation"] == build["cost_allocation"] == "price-weighted"
    # 0.44 x 190 / 1100 and 0.44 x 910 / 1100; by raw tokens it would be 0.22 each.
    assert design["cost_share_usd"] == pytest.approx(0.076, abs=1e-12)
    assert build["cost_share_usd"] == pytest.approx(0.364, abs=1e-12)
    assert design["cost_share_usd"] + build["cost_share_usd"] == pytest.approx(
        session["cost_usd"], abs=1e-12)
    assert "cost_allocation" not in session


def test_a_turn_with_no_price_splits_the_session_by_raw_tokens_and_says_so(
        env, monkeypatch, capsys):
    monkeypatch.setattr(pricebook, "load_price_book",
                        lambda path=None: _book(model="another-model-x"))
    design, build, session = _end(monkeypatch, env, _two_task_session(env, 0.44))
    assert design["cost_allocation"] == build["cost_allocation"] == "token-weighted"
    assert design["cost_share_usd"] == pytest.approx(0.22, abs=1e-12)
    assert build["cost_share_usd"] == pytest.approx(0.22, abs=1e-12)
    assert design["cost_share_usd"] + build["cost_share_usd"] == pytest.approx(
        session["cost_usd"], abs=1e-12)
    err = capsys.readouterr().err
    assert (f"alr-emit-claude: {S}: the session's cost is split over its turns by raw tokens "
            "(token-weighted), not by price: the price book has no price for "
            "claude-sonnet-5-5 on 2026-10-27") in err


def test_a_turn_before_the_models_first_price_falls_back_too(env, monkeypatch, capsys):
    monkeypatch.setattr(pricebook, "load_price_book",
                        lambda path=None: _book(start="2026-11-01"))
    design, build, _ = _end(monkeypatch, env, _two_task_session(env, 0.44))
    assert design["cost_allocation"] == build["cost_allocation"] == "token-weighted"
    assert design["cost_share_usd"] == pytest.approx(0.22, abs=1e-12)
    assert "no price for claude-sonnet-5-5 on 2026-10-27" in capsys.readouterr().err


@pytest.mark.parametrize("total", [0.44, 1.0, 0.123457, 37.5])
def test_the_price_weighted_shares_add_up_to_the_session_total(env, monkeypatch, total):
    monkeypatch.setattr(pricebook, "load_price_book", lambda path=None: _book())
    design, build, session = _end(monkeypatch, env, _two_task_session(env, total))
    assert design["cost_share_usd"] + build["cost_share_usd"] == pytest.approx(total, abs=1e-12)
    assert session["cost_usd"] == pytest.approx(total)


def test_the_readme_describes_the_price_weighted_split_and_its_fallback():
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    text = " ".join((root / "README.md").read_text(encoding="utf-8").split())
    assert "what is planned" not in text
    assert ("split from a session's own total by its tokens at list price "
            "(`cost_allocation: \"price-weighted\"`") in text
    assert ("by raw token count (`cost_allocation: \"token-weighted\"`, and the emitter says "
            "so on stderr)") in text
    assert "includes price-weighted allocation" in text
    demo = " ".join((root / "examples" / "demo" / "README.md").read_text(
        encoding="utf-8").split())
    assert "includes price-weighted allocation" in demo


def test_the_viewer_names_the_price_weighted_allocation():
    from alr_emit.viewer import summary

    assert summary.share_allocation({"cost_allocation": "price-weighted"}) == "price-weighted"
    assert summary.allocation_words("price-weighted") == "price-weighted allocation"
    assert summary.share_allocation({"cost_allocation": "token-weighted"}) == "token-weighted"
