"""A tag with a trailing line feed is not a tag, at every place the tag pattern is checked.

``$`` matches before a final line feed, so ``^...$`` used with ``.match`` accepts
``project:alpha\\n``. Each check compares the whole string (``fullmatch``); one pin per site.
"""

from __future__ import annotations

import io
import json

import pytest

from alr_emit import validate
from alr_emit.amendments import build_tag
from alr_emit.record import build_record
from alr_emit.viewer import cli
from alr_emit.viewer import tags as viewer_tags

GOOD = "project:alpha"
BAD = ["project:alpha\n", "\nproject:alpha", "project:alpha\n\n", "\n"]


def _record(tags):
    record = build_record(
        request_id="r1", agent_id="agent-t", outcome="ok", finished_at="2026-10-23T10:20:00Z",
        emitted_at="2026-10-23T10:20:00Z", cost_usd=1.0, pricing_source="harness_reported",
        harness="acme-cli", cost_basis="metered", tokens={"input": 1, "output": 1})
    record["tags"] = tags
    return record


def _event(tag):
    event = build_tag(request_id="r1", tag=GOOD, tagged_by="tester")
    event["tag"] = tag
    return event


def test_the_control_values_are_valid():
    assert validate.validate_record(_record([GOOD])) == (True, "")
    assert validate.validate_tag_event(_event(GOOD)) == (True, "")
    assert viewer_tags._local_validate_tag(_event(GOOD)) == (True, "")


@pytest.mark.parametrize("tag", BAD)
def test_validate_record_refuses_a_tag_with_a_line_feed(tag):
    ok, reason = validate.validate_record(_record([GOOD, tag]))
    assert not ok and "does not match" in reason


@pytest.mark.parametrize("tag", BAD)
def test_validate_tag_event_refuses_a_tag_with_a_line_feed(tag):
    ok, reason = validate.validate_tag_event(_event(tag))
    assert not ok and "does not match" in reason


@pytest.mark.parametrize("tag", BAD)
def test_the_viewer_tag_check_refuses_a_tag_with_a_line_feed(tag):
    ok, reason = viewer_tags._local_validate_tag(_event(tag))
    assert not ok and "tag must match" in reason


@pytest.mark.parametrize("tag", BAD)
def test_alr_tag_refuses_a_tag_with_a_line_feed_and_writes_nothing(tmp_path, capsys, tag):
    path = tmp_path / "r.jsonl"
    path.write_text(json.dumps(_record([])) + "\n", encoding="utf-8")
    before = path.read_bytes()
    out = io.StringIO()
    assert cli.main(["tag", "r1", tag, "--by", "me", "--file", str(path)], out=out) == 1
    assert path.read_bytes() == before
    assert out.getvalue() == ""
    err = capsys.readouterr().err
    # the site's own refusal (cli.py cmd_tag, first check), not the later event validation
    assert "does not match" in err and "nothing was written" in err
    assert "tag not written" not in err
