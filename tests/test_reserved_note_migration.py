"""An rc-0.1a tag file migrated into a session names a replaced reserved tag."""

from __future__ import annotations

from alr_emit import tags as rc01a
from alr_emit.session import SessionStore

NOTE = "alr-emit: {key}: holds one value; {new!r} replaces {old!r}\n"


def test_migration_names_the_reserved_tag_it_replaces_once(tmp_path, monkeypatch, capsys):
    old_file = tmp_path / "old.tags"
    old_file.write_text("", encoding="utf-8")
    monkeypatch.setattr(rc01a, "session_file", lambda *a, **k: old_file)
    monkeypatch.setattr(rc01a, "_session_state",
                        lambda path: (["project:a", "free", "project:b", "client:x"], []))
    store = SessionStore("claude-code", "s1", {"HOME": str(tmp_path)})
    state = store.fresh("personal")
    assert state["tags"] == ["free", "project:b", "client:x"]
    assert capsys.readouterr().err == NOTE.format(key="project", new="project:b",
                                                  old="project:a")
