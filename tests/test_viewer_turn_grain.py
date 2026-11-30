"""The viewer on records the turn-grain emitters write, against the spec's reference totals.

Runs where the Claude Code turn-mode and Grok interactive emitters and
their fixtures are present (it skips otherwise). It backfills both
fixture sets into one sink and requires the viewer's per-request,
per-basis cost and its tokens (parent inclusion applied) to equal
``openalr/tools/totals.py`` on the same records.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest
from capture_support import needs_real_captures

from alr_emit.viewer.corpus import load
from alr_emit.viewer.pricebook import load_price_book
from alr_emit.viewer.summary import summarize

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
CC_FIXTURE = PACKAGE_ROOT / "fixtures" / "claude-code" / "multi-turn"
GROK_HOME = PACKAGE_ROOT / "fixtures" / "grok-tui" / "real-1.0.50" / "grok-home"
# ALR_SPEC_ROOT points at a spec checkout kept elsewhere than beside the package
SPEC_ROOT = Path(os.environ.get("ALR_SPEC_ROOT") or PACKAGE_ROOT.parent / "openalr")
TOTALS = SPEC_ROOT / "tools" / "totals.py"

pytestmark = [needs_real_captures, pytest.mark.skipif(
    importlib.util.find_spec("alr_emit.adapters.grok_tui") is None
    or not CC_FIXTURE.is_dir() or not GROK_HOME.is_dir() or not TOTALS.exists(),
    reason="the turn-grain emitters, their fixtures or the spec tree are not here")]


def _oracle():
    spec = importlib.util.spec_from_file_location("openalr_totals_turns", TOTALS)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    if not hasattr(module, "effective_tags"):
        pytest.skip("the spec tree predates rc-0.1a")
    return module


@pytest.fixture
def sink(tmp_path, monkeypatch):
    from alr_emit.adapters import claude_code, grok_tui

    monkeypatch.delenv("ALR_EMIT_SINK", raising=False)
    path = tmp_path / "records.jsonl"
    claude_code.main(["--sink", str(path), "--agent-id", "demo", "backfill", str(CC_FIXTURE)])
    grok_tui.main(["--sink", str(path), "--agent-id", "demo", "--grok-home", str(GROK_HOME),
                   "backfill"])
    return path


def test_viewer_equals_reference_totals_on_turn_grain_records(sink):
    oracle = _oracle()
    docs = [json.loads(line) for line in sink.read_text(encoding="utf-8").splitlines()]
    records = [d for d in docs if d.get("alr_schema") == "alr/0.1"]
    assert {r.get("harness") for r in records} >= {"claude-code", "grok-cli"}
    assert any(r.get("parent_inclusion") == "cost_in_parent" for r in records)
    expected = oracle.effective_costs(records, [])
    corpus = load([sink])
    assert not corpus.problems, corpus.problems

    got: dict = {}
    for alr_id, bookings in corpus.bookings.items():
        rid = corpus.records[alr_id]["request_id"]
        for b in bookings:
            cost, complete = got.setdefault(rid, {}).get(b.basis, (0.0, True))
            got[rid][b.basis] = (cost + (b.cost_usd or 0.0), complete and b.cost_usd is not None)
    want = {rid: {basis: (t.cost_usd, t.complete) for basis, t in per.items()}
            for rid, per in expected.by_request.items()}
    assert set(got) == set(want)
    for rid in want:
        for basis, (cost, complete) in want[rid].items():
            assert got[rid][basis][0] == pytest.approx(cost) and got[rid][basis][1] == complete

    summary = summarize(corpus, "harness", load_price_book(), tz="utc", include_synthetic=True)
    assert summary.total.tokens == expected.overall_tokens()
