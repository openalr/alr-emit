"""Input parsing takes ASCII digits only.

Python's ``\\d`` (without ``re.ASCII``) also matches the digits of other
scripts, and ``int()`` and ``strptime`` read those digits, so a pattern
built on ``\\d`` lets a value that looks like no number at all through as one.
Each site that parses input is pinned here with other scripts' digits; the
plain ASCII spelling is the control.
"""

from __future__ import annotations

import copy
import json
import re
from importlib import resources

import pytest

from alr_emit import commands as cmd
from alr_emit import config as cf
from alr_emit import jsonedit, validate
from alr_emit import tagmodel as tm
from alr_emit.adapters import claude_code, grok_tui
from alr_emit.dashboard.redact import Redactor
from alr_emit.record import build_record
from alr_emit.viewer import pricebook, resolve

# Zero of each script; the nine digits after it follow in order.
ZEROS = {"arabic-indic": 0x0660, "devanagari": 0x0966, "fullwidth": 0xFF10}
STAMP = "2026-10-23T10:20:00Z"
SESSION = "5e551011-0000-4000-8000-0000000000d1"


def other(text: str, script: str) -> str:
    """``text`` with every ASCII digit written in ``script``'s digits."""
    zero = ZEROS[script]
    return "".join(chr(zero + int(ch)) if "0" <= ch <= "9" else ch for ch in text)


SCRIPTS = sorted(ZEROS)


def _record(**fields):
    record = build_record(
        request_id="r1", agent_id="agent-t", outcome="ok", finished_at=STAMP,
        emitted_at=STAMP, cost_usd=1.0, pricing_source="harness_reported",
        harness="acme-cli", cost_basis="metered", tokens={"input": 1, "output": 1})
    record.update(fields)
    return record


def _book() -> dict:
    text = resources.files("alr_emit.viewer").joinpath(pricebook.BUNDLED).read_text(
        encoding="utf-8")
    return json.loads(text)


def test_the_helper_writes_other_digits():
    for script in SCRIPTS:
        written = other("2026", script)
        assert written != "2026" and int(written) == 2026   # int() reads them


@pytest.mark.parametrize("script", SCRIPTS)
def test_the_stdlib_free_toml_reader_takes_no_other_digits(script):
    assert cf.parse_toml_minimal("n = 12") == {"n": 12}
    with pytest.raises(cf.ConfigError):
        cf.parse_toml_minimal("n = " + other("12", script))


@pytest.mark.parametrize("script", SCRIPTS)
def test_a_record_timestamp_in_other_digits_is_invalid(script):
    assert validate.validate_record(_record()) == (True, "")
    # Mixed spellings too: a leading ASCII digit passes ``[01]`` and ``\\d`` takes the rest.
    for stamp in (other(STAMP, script), "2026-10-23T1" + other("0", script) + ":20:00Z",
                  "2026-10-23T10:2" + other("0", script) + ":00Z"):
        ok, reason = validate.validate_record(_record(finished_at=stamp))
        assert not ok and "finished_at" in reason


@pytest.mark.parametrize("script", SCRIPTS)
def test_the_viewer_reads_no_timestamp_in_other_digits(script):
    assert resolve.is_rfc3339(STAMP)
    assert not resolve.is_rfc3339(other(STAMP, script))
    with pytest.raises(ValueError):
        resolve.instant(other(STAMP, script))


@pytest.mark.parametrize("script", SCRIPTS)
def test_a_price_book_date_in_other_digits_is_refused(script):
    pricebook.parse_price_book(_book(), "test")
    for as_of in (other("2026-10-12", script), "2026-10-1" + other("2", script),
                  "2026-1" + other("0", script) + "-12", "202" + other("6", script) + "-10-12"):
        book = copy.deepcopy(_book())
        book["as_of"] = as_of
        with pytest.raises(pricebook.PriceBookError) as caught:
            pricebook.parse_price_book(book, "test")
        assert "as_of" in str(caught.value)


# A serial's number, kept apart from its "C-" so the text holds no bare serial.
NUMBER = "1202"


@pytest.mark.parametrize("script", SCRIPTS)
def test_a_serial_in_other_digits_is_no_serial(script):
    assert re.fullmatch(tm.SERIAL, "ACME-26-C-1202")
    assert tm.check_tag("effort:ACME-26-C-1202") is None
    assert re.fullmatch(tm.SERIAL, "ACME-" + other("26", script) + "-C-" + NUMBER) is None
    assert re.fullmatch(tm.SERIAL, "ACME-26-C-" + other(NUMBER, script)) is None
    assert tm.check_tag("effort:ACME-" + other("26", script) + "-C-" + NUMBER) is not None


@pytest.mark.parametrize("script", SCRIPTS)
def test_a_held_turn_id_in_other_digits_is_no_turn(script):
    good = {f"{SESSION}:t0001": {"alr_id": "a"}}
    assert [r["_index"] for r in claude_code._held_session_turns(good, SESSION)] == [1]
    bad = {f"{SESSION}:t" + other("0001", script): {"alr_id": "b"}}
    assert claude_code._held_session_turns(bad, SESSION) == []


@pytest.mark.parametrize("script", SCRIPTS)
def test_the_json_editor_reads_no_number_in_other_digits(script):
    assert jsonedit.parse('{"a": 12}').get("a").value == 12
    for number in (other("12", script), "1" + other("2", script), "1." + other("5", script)):
        with pytest.raises(jsonedit.JsonEditError):
            jsonedit.parse('{"a": ' + number + "}")


@pytest.mark.parametrize("script", SCRIPTS)
def test_a_schema_name_in_other_digits_is_redacted(script):
    redactor = Redactor(b"k" * 32)
    assert redactor.summary_key("schema", "alr-x/0.1") == "alr-x/0.1"
    odd = "alr-x/" + other("0.1", script)
    assert redactor.summary_key("schema", odd) != odd


# ``str.isdigit`` is the same class: it is True for other scripts' digits and
# for digits ``int()`` cannot read at all (a superscript two).
SUPERSCRIPT_TWO = chr(0x00B2)
NOT_TURN_COUNTS = [SUPERSCRIPT_TWO, "1" + SUPERSCRIPT_TWO,
                   *(other("3", script) for script in SCRIPTS),
                   *("1" + other("2", script) for script in SCRIPTS)]


@pytest.fixture
def turns_ctx(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    env = {"HOME": str(home), "XDG_STATE_HOME": str(tmp_path / "state"),
           "XDG_CONFIG_HOME": str(tmp_path / "config"),
           "ALR_EMIT_HOME": str(tmp_path / "emit"),
           "ALR_EMIT_SINK": str(tmp_path / "records.jsonl")}
    return cmd.Context(harness="grok-cli", session_id=SESSION, env=env, cwd=str(tmp_path),
                       who="tester", records=[])


def test_the_turns_command_takes_an_ascii_count(turns_ctx):
    assert cmd.run("/alr-turns 2", turns_ctx).refused is None


@pytest.mark.parametrize("count", NOT_TURN_COUNTS)
def test_the_turns_command_refuses_a_count_in_other_digits(turns_ctx, count):
    assert count.isdigit()     # the pin's premise: str.isdigit takes it
    r = cmd.run(f"/alr-turns {count}", turns_ctx)
    assert r.refused == "usage" and r.records == []


@pytest.mark.parametrize("count", NOT_TURN_COUNTS)
def test_a_grok_request_id_in_other_digits_ends_in_no_turn_number(count):
    good = f"{SESSION}:t0003"
    bad = f"{SESSION}:t{count}"
    assert grok_tui._number_of(good) == 3
    assert grok_tui._number_of(bad) is None
    records = [{"request_id": good}, {"request_id": bad}]
    assert grok_tui._recorded(records, SESSION) == {3: [{"request_id": good}]}
