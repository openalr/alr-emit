"""A harness or session id becomes a file name, so it is an allowlist:
ASCII letters, digits, ``.``, ``_`` and ``-``, 1 to 128 of them."""

from __future__ import annotations

import pytest

from alr_emit import session, tags

# The shapes the harnesses send, as the captured fixtures carry them.
REAL_SHAPES = [
    "0826d736-3a8a-4a5d-8caf-3644acebf8e8",   # Claude Code: a UUID
    "01a13f74-12f5-7841-b5c6-00675eac68c7",   # Grok: a time-ordered UUID
    "20261012_123849_b68d71",                 # Hermes: date_time_hex
    "claude-code", "grok-cli", "hermes",      # the harness names
    "sess-1", "a" * 128,
]


@pytest.mark.parametrize("sid", REAL_SHAPES)
def test_every_real_shape_is_safe(sid):
    assert tags.safe_session_id(sid)


@pytest.mark.parametrize("sid", [
    "C:x",                 # a drive-relative join on Windows
    "x:stream",            # an alternate data stream
    "a b", "tab\there", "line\nbreak", "bell\x07",
    "sess-café", "Ａ",
    "a" * 129,
    "../x", "a/b", "a\\b", "..", "a..b", "", "\x00",
    "%2e%2e", "~user", "$HOME",
])
def test_anything_outside_the_allowlist_is_refused(sid):
    assert not tags.safe_session_id(sid)


DEVICE_NAMES = (["CON", "PRN", "AUX", "NUL"]
                + [f"COM{n}" for n in range(1, 10)] + [f"LPT{n}" for n in range(1, 10)])


@pytest.mark.parametrize("sid", [
    ".", "..", "abc.", "sess-1.", "a.b.",            # a dot-only id, a trailing dot
    *DEVICE_NAMES,
    *(name.lower() for name in DEVICE_NAMES),
    "Com1", "lPt9", "Nul", "cOn", "aUx", "pRn",        # any case
    "nul.txt", "CON.jsonl", "com1.tags", "Lpt3.x.y",   # with an extension
])
def test_dots_and_windows_device_names_are_refused_on_every_platform(sid):
    """These name the harness directory itself, a stripped name or a device
    on Windows, so they are refused everywhere and records stay portable."""
    assert not tags.safe_session_id(sid)


SUPERSCRIPTS = (chr(0xB9), chr(0xB2), chr(0xB3))      # superscript one, two, three
NEWER_DEVICE_NAMES = (["COM0", "LPT0", "com0", "Lpt0", "COM0.tags", "lpt0.x"]
                      + [f"{port}{d}" for port in ("COM", "LPT", "com", "lPt")
                         for d in SUPERSCRIPTS]
                      + [f"COM{SUPERSCRIPTS[0]}.jsonl", f"lpt{SUPERSCRIPTS[2]}.txt"])


@pytest.mark.parametrize("sid", NEWER_DEVICE_NAMES)
def test_com0_lpt0_and_the_superscript_ports_are_device_names(sid):
    """Newer Windows reserves COM0 and LPT0 too, and takes a superscript 1, 2
    or 3 as a port number: each is a device name, in any case, with or
    without an extension."""
    assert sid.split(".", 1)[0].upper() in tags.WINDOWS_DEVICE_NAMES
    assert not tags.safe_session_id(sid)


@pytest.mark.parametrize("sid", [
    "CONSOLE", "con1", "COM10", "COM0x", "LPT", "nul-1", "auxiliary", "x.con", "a.b",
    ".hidden-ish", "PRN_2",
])
def test_names_that_only_resemble_a_device_still_pass(sid):
    assert tags.safe_session_id(sid)


@pytest.mark.parametrize("sid", ["C:x", "a" * 129, "a b", ".", "abc.", "CON", "nul.txt", "Com1"])
def test_an_unsafe_id_gets_no_tag_file_and_no_session_store(sid, tmp_path):
    env = {"ALR_EMIT_HOME": str(tmp_path / "emit"), "XDG_STATE_HOME": str(tmp_path / "state")}
    assert tags.session_file("claude-code", sid, env) is None
    with pytest.raises(session.UnsafeSession):
        session.SessionStore("claude-code", sid, env)


@pytest.mark.parametrize("obj", [None, 7, b"sess-1", ["sess-1"]])
def test_a_non_string_is_refused(obj):
    assert not tags.safe_session_id(obj)
