"""``--tz local`` names the zone on Windows too.

Windows has no ``/etc/localtime`` and gives no IANA name, so the header read
``finished (local)`` and the JSON ``"tz_label": "local"``. With no IANA name, the label is
Windows's own zone name (``Central Standard Time`` in the reported case), with no new
dependency.
"""

from __future__ import annotations

import json

from test_viewer import _session, _turn, run, write_jsonl

from alr_emit.viewer import render


def _windows(monkeypatch, name="Central Standard Time"):
    monkeypatch.setattr(render, "_iana_zone", lambda: None)   # no IANA name on the platform
    monkeypatch.setattr(render, "_on_windows", lambda: True)
    monkeypatch.setattr(render, "_windows_zone_name", lambda: name)


def test_the_header_and_the_json_name_the_windows_zone(tmp_path, monkeypatch):
    _windows(monkeypatch)
    assert render.zone_label("local") == "local Central Standard Time"
    path = write_jsonl(tmp_path / "r.jsonl", [_session("s", cost=1.0), _turn("s", 1)])
    text = run("turns", "last", "5", str(path), "--tz", "local")[1]
    assert "finished (local Central Standard Time)" in text, text
    doc = json.loads(run("turns", "last", "5", str(path), "--tz", "local", "--json")[1])
    assert doc["tz"] == "local" and doc["tz_label"] == "local Central Standard Time"


def test_an_iana_name_wins_where_the_platform_gives_one(monkeypatch):
    _windows(monkeypatch)
    monkeypatch.setattr(render, "_iana_zone", lambda: "America/Chicago")
    assert render.zone_label("local") == "local America/Chicago"


def test_no_name_at_all_is_just_local(monkeypatch):
    _windows(monkeypatch, name=None)
    assert render.zone_label("local") == "local"


def test_off_windows_no_platform_name_is_used(monkeypatch):
    monkeypatch.setattr(render, "_iana_zone", lambda: None)
    monkeypatch.setattr(render, "_on_windows", lambda: False)
    monkeypatch.setattr(render, "_windows_zone_name", lambda: "CST")  # an abbreviation: never
    assert render.zone_label("local") == "local"
