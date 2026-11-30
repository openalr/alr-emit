"""Every hook entry point reads standard input as UTF-8 BYTES."""

from __future__ import annotations

import io
import json
import types

from alr_emit import hookio

TEXT = "list the files in café/日本語 — \U0001f600"


class ByteStdin:
    """A stdin whose text layer is NOT UTF-8 (a Windows console, a C locale):
    only ``.buffer`` is trustworthy."""

    def __init__(self, data: bytes) -> None:
        self.buffer = io.BytesIO(data)

    def read(self, *_):
        return self.buffer.read().decode("cp1252", errors="replace")


def feed(monkeypatch, doc) -> None:
    monkeypatch.setattr("sys.stdin", ByteStdin(json.dumps(doc, ensure_ascii=False).encode("utf-8")))


def test_the_helper_decodes_utf8_bytes_whatever_the_text_layer_is(monkeypatch):
    feed(monkeypatch, {"prompt": TEXT})
    assert hookio.read_stdin_json() == {"prompt": TEXT}


def test_the_helper_survives_bad_bytes_and_a_bom(monkeypatch):
    monkeypatch.setattr("sys.stdin", types.SimpleNamespace(
        buffer=io.BytesIO(b"\xef\xbb\xbf" + b'{"a": "x\xff"}')))
    assert hookio.read_stdin_json() == {"a": "x�"}


def test_a_text_only_stdin_still_works(monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO('{"a": 1}'))
    assert hookio.read_stdin_json() == {"a": 1}


def test_taghook_reads_the_prompt_as_utf8(monkeypatch, capsys):
    from alr_emit import taghook

    seen = []
    feed(monkeypatch, {"prompt": TEXT})
    assert taghook._main(lambda event: seen.append(event["prompt"]), "t") == 0
    assert seen == [TEXT]


def test_claude_code_hook_reads_utf8(monkeypatch, tmp_path):
    from alr_emit.adapters import claude_code

    seen = []
    monkeypatch.setattr(claude_code, "_subagent_stop_main", lambda event, a, s: seen.append(event) or 0)
    feed(monkeypatch, {"hook_event_name": "SubagentStop", "last_assistant_message": TEXT,
                       "cwd": str(tmp_path)})
    assert claude_code.main(["--sink", str(tmp_path / "r.jsonl"), "--event", "SubagentStop"]) == 0
    assert seen and seen[0]["last_assistant_message"] == TEXT


def test_grok_tui_hook_reads_utf8(monkeypatch, tmp_path):
    from alr_emit.adapters import grok_tui

    seen = {}

    def locate(home, session_id, cwds):
        seen["cwds"] = cwds

    monkeypatch.setattr(grok_tui, "locate_session", locate)
    monkeypatch.setattr(grok_tui, "_note", lambda m: None)
    feed(monkeypatch, {"hook_event_name": "Stop", "session_id": "sess-1", "cwd": TEXT})
    args = types.SimpleNamespace(grok_home=str(tmp_path))
    assert grok_tui._hook_main(args, None) == 0
    assert seen["cwds"] == [TEXT]


def test_grok_json_reads_utf8(monkeypatch, tmp_path):
    from alr_emit.adapters import grok

    captured = {}
    monkeypatch.setattr(grok, "record_from_grok_json",
                        lambda payload, **kw: captured.update(payload=payload))
    feed(monkeypatch, {"text": TEXT})
    assert grok.main(["--sink", str(tmp_path / "r.jsonl")]) == 0
    assert captured["payload"] == {"text": TEXT}
