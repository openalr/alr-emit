"""The hostile names a test writes to disk: the Windows-legal ones are legal, the
POSIX-only ones are not, and ``for_this_os`` keeps each where its OS can hold it."""

from __future__ import annotations

import types

import hostile_names
import pytest
import test_config_unreadable_note as config_note
import test_dashboard_hostile as dash
import test_dashboard_redact_grep as redact

POSIX_ONLY = [*dash.POSIX_ONLY_FILE_NAMES, config_note.NASTY_DIR,
              'x"><svg qzx>.jsonl', "qzx<img>.jsonl"]
LEGAL = [*dash.LEGAL_FILE_NAMES, config_note.LEGAL_NASTY_DIR,
         "x' onload='qzx' &amp;.jsonl", "qzx'&amp;.jsonl"]


@pytest.mark.parametrize("name", LEGAL)
def test_a_legal_hostile_name_is_one_windows_can_hold(name):
    assert hostile_names.windows_can_hold(name)


@pytest.mark.parametrize("name", POSIX_ONLY)
def test_a_posix_only_hostile_name_is_one_windows_refuses(name):
    assert not hostile_names.windows_can_hold(name)


def test_for_this_os_keeps_every_name_off_windows_and_the_legal_ones_on_it(monkeypatch):
    names = [*POSIX_ONLY, *LEGAL]
    monkeypatch.setattr(hostile_names, "os", types.SimpleNamespace(name="posix"))
    assert hostile_names.for_this_os(names) == names
    monkeypatch.setattr(hostile_names, "os", types.SimpleNamespace(name="nt"))
    assert hostile_names.for_this_os(names) == LEGAL


def test_each_hostile_name_test_keeps_a_legal_name_on_every_os():
    assert any(hostile_names.windows_can_hold(n) for n in dash.FILE_NAMES)
    assert set(dash.LEGAL_FILE_NAMES) <= set(dash.FILE_NAMES)
    assert redact.SECOND_FILE in (POSIX_ONLY + LEGAL) and redact.LONE_FILE in (POSIX_ONLY + LEGAL)
