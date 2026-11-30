"""The docs say that under the managed profile the environment and the session
cannot set ``transmit`` or ``destination``, and the code agrees."""

from __future__ import annotations

from pathlib import Path

from alr_emit import config as cf

ROOT = Path(__file__).resolve().parents[1]


def _one_paragraph(path: Path) -> str:
    return " ".join(path.read_text(encoding="utf-8").split())


def test_the_readme_says_env_and_session_cannot_set_them_under_managed():
    text = _one_paragraph(ROOT / "README.md")
    assert ("Under the managed profile the environment and the session cannot set "
            "`transmit` or `destination`: `ALR_TRANSMIT`, `ALR_DESTINATION`, and a "
            "session value are ignored, and the user config's value (else the default) "
            "stays in force, except where the user config's `[routing]` table takes "
            "`transmit` or `destination` `\"from_project_file\"`: there a trusted project "
            "file's value applies, within your limits.") in text
    assert "(else the default) stays in force. The other" not in text
    assert "table takes the key `\"from_project_file\"`" not in text


def test_the_try_page_says_it_too():
    text = _one_paragraph(ROOT / "kit" / "TRY.md")
    assert ("Under the managed profile the environment and the session cannot set "
            "`transmit` or `destination`: that user config does, or, where its `[routing]` "
            "table takes `transmit` or `destination` `\"from_project_file\"`, a project file "
            "your own `alr trust` record holds, within that table's limits.") in text
    assert "only that user config does" not in text
    assert "table takes the key `\"from_project_file\"`, a project file" not in text


def test_the_sentence_holds(tmp_path):
    user = tmp_path / "cfg" / "openalr" / "config.toml"
    user.parent.mkdir(parents=True)
    user.write_text('profile = "managed"\n', encoding="utf-8")
    env = {"HOME": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path / "cfg"),
           "ALR_TRANSMIT": "true", "ALR_DESTINATION": "https://collector.example.invalid/x",
           "ALR_PROVIDER": "env.provider"}
    c = cf.load_config(None, env)
    assert (c.values["transmit"], c.sources["transmit"]) == (False, "default")
    assert (c.values["destination"], c.sources["destination"]) == ("", "default")
    assert (c.values["provider"], c.sources["provider"]) == ("env.provider", "env")
    s = c.with_session({"transmit": True, "destination": "https://session.example.invalid/"})
    assert (s.values["transmit"], s.values["destination"]) == (False, "")
