"""``/alr-prices``: the agent interview that saves one local rate, on every harness.

It is rendered by ``/alr-plan``'s machinery (``plan_interview.Interview``): menus on
Claude Code and Hermes, numbered questions on Grok Build. It asks the model (or a
provider), a rate or a discount, and whether the rate is what the developer pays,
then ends in alr's own preview (``alr prices local add ... --dry-run``) and, only on
a yes, alr's own save (the same command): the agent writes no file and runs nothing
after it. Each step the interview prescribes is run here in-process, on a scratch
home; nothing here starts a process. Every value is synthetic.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import stat
import sys
from pathlib import Path

import alr_emit
import pytest
from alr_emit import commands, kit, plan_interview, prices_interview, taghook
from alr_emit.viewer import cli
from alr_emit.viewer import local_rates as lr
from test_plan_slash_install import files_of, home, install, run  # noqa: F401  (fixture)
from test_plan_slash_passthrough import _registered

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
CLAUDE_FILE = PACKAGE_ROOT / "plugins" / "claude-code" / "commands" / "alr-prices.md"
HARNESSES = ("claude-code", "grok", "hermes")


# ------------------------------------------------------------- the files, one machinery

def test_the_shipped_claude_code_file_is_the_render():
    assert CLAUDE_FILE.read_text(encoding="utf-8") == prices_interview.claude_command()


def test_alr_prices_is_rendered_by_the_alr_plan_machinery():
    assert isinstance(prices_interview.PRICES, plan_interview.Interview)
    assert isinstance(plan_interview.PLAN, plan_interview.Interview)
    # /alr-plan's files are exactly as before: its render did not move
    assert plan_interview.claude_command() == (
        PACKAGE_ROOT / "plugins" / "claude-code" / "commands" / "alr-plan.md"
    ).read_text(encoding="utf-8")
    for harness in HARNESSES:
        step = prices_interview.PRICES.menu_step(harness)
        tool = plan_interview.MENU_TOOLS[harness]
        if tool is None:          # Grok: numbered questions
            assert "as a plain numbered question" in step and "tool" not in step
        else:                     # Claude Code and Hermes: their menu tool
            assert f"with the {tool} tool, as a short list of choices" in step
        assert step in prices_interview.body(harness)


def test_each_harness_gets_its_own_file_shape():
    version = alr_emit.__version__
    claude = prices_interview.claude_command()
    assert claude.startswith(f"---\ndescription: {prices_interview.DESCRIPTION}\n---\n\n")
    assert claude.endswith(": $ARGUMENTS\n")
    assert prices_interview.grok_skill().startswith(
        "---\nname: alr-prices\ndescription: ")
    assert "\nuser-invocable: true\n" in prices_interview.grok_skill()
    assert f"\nversion: {version}\n" in prices_interview.hermes_skill(version)


def _flat(harness: str) -> str:
    return " ".join(prices_interview.body(harness).split())


def test_claude_code_shows_alrs_preview_inside_the_save_question():
    assert prices_interview.SAVE_PREVIEW in _flat("claude-code")
    assert prices_interview.SAVE_PREVIEW not in _flat("grok")


def test_hermes_asks_whether_it_is_paid_with_no_choice_recommended():
    assert prices_interview.PAYS_AS_TEXT in _flat("hermes")
    assert prices_interview.PAYS_AS_TEXT not in _flat("claude-code")


# ------------------------------------------------------------- what it asks, how it ends


@pytest.mark.parametrize("harness", HARNESSES)
def test_it_asks_the_model_then_a_rate_or_a_discount_then_whether_it_is_paid(harness):
    text = _flat(harness)
    asked = [text.index("- the model:"), text.index("- a rate or a discount."),
             text.index("- whether it is the rate the developer PAYS")]
    assert asked == sorted(asked)
    assert "Neither answer is recommended" in text


@pytest.mark.parametrize("harness", HARNESSES)
def test_it_ends_in_alrs_preview_then_alrs_save_and_nothing_after(harness):
    text = _flat(harness)
    preview = text.index("4. Preview. Run `alr prices local add` with the answers, "
                         "`--interview` and `--dry-run`")
    save = text.index("5. Save. Ask whether to save the entry. Only on a yes, run the same "
                      "command without `--dry-run`")
    end = text.index("6. That ends the interview: after the save, or after the developer "
                     "says no, stop.")
    assert preview < save < end
    assert "Show alr's output exactly as it printed it" in text
    assert "Never describe the entry in your own words instead." in text
    assert "Never say the entry is saved before alr has printed `wrote`." in text
    assert "Never write or edit the local rates file or the record file yourself" in text


@pytest.mark.parametrize("harness", HARNESSES)
def test_the_only_alr_commands_it_runs_are_list_show_and_add(harness):
    # every alr command it names, by its words (the arguments after them left off)
    named = set(re.findall(r"`(alr(?: [a-z]+)+)", _flat(harness)))
    assert named == {"alr prices local list", "alr prices show", "alr prices local add",
                     "alr journal"}, named
    # alr journal is named only to say it never posts a local rate
    assert "`alr journal` never posts it" in _flat(harness)


# ------------------------------------------------------------- the preview and the save, run

@pytest.fixture
def emit(tmp_path, monkeypatch):
    """The alr home, where the local rates file goes by default (all synthetic)."""
    for name in list(os.environ):
        if name.startswith("ALR_"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("ALR_EMIT_HOME", str(tmp_path / "emit"))
    monkeypatch.chdir(tmp_path)
    return tmp_path / "emit"


def _alr(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    return cli.main(list(argv), out=out), out.getvalue()


# The interview's answers, as the developer gives them, and the command step 4 spells.
ANSWERS = {
    "rate": (["acme-large", "--vendor", "acme", "--input", "1", "--output", "4",
              "--cache-read", "0.1"], True),
    "model discount": (["acme-large", "--discount", "20"], True),
    "provider discount": (["--provider", "xai", "--discount", "12.5"], False),
}


@pytest.mark.parametrize("harness", HARNESSES)
def test_the_commands_run_here_are_the_ones_the_interview_spells(harness):
    text = _flat(harness)
    for spelt in (("`alr prices local add 'M' --vendor 'V' --input 'I' --output 'O' "
                   "--interview --dry-run`"),
                  "`--cache-read 'R'` and `--cache-write 'W'`",
                  "`alr prices local add 'M' --discount 'P' --interview --dry-run`",
                  "`alr prices local add --provider 'V' --discount 'P' --interview --dry-run`",
                  "add `--paid` only when the developer said it is the rate they pay",
                  ("run the same command without `--dry-run` and with `--confirm 'D'`, where "
                   "D is the digest from the `entry digest:` line of the preview the developer "
                   "said yes to")):
        assert spelt in text, spelt


@pytest.mark.parametrize("harness", HARNESSES)
def test_after_a_refused_preview_it_asks_again_and_never_works_around_it(harness):
    text = _flat(harness)
    preview = text[text.index("4. Preview."):text.index("5. Save.")]
    assert ("If alr refuses (a negative, huge or non-number value, a control character, an "
            "entry already saved), show alr's refusal line exactly, ask that question again, "
            "and run the preview again; never change a value yourself and never work around "
            "a refusal.") in preview
    # and the save is only ever the step after a preview the developer said yes to
    assert text.index("ask that question again, and run the preview again") < \
        text.index("5. Save. Ask whether to save the entry. Only on a yes")


@pytest.mark.parametrize("harness", HARNESSES)
def test_a_refused_save_sends_it_back_to_the_preview(harness):
    text = _flat(harness)
    save = text[text.index("5. Save."):text.index("6. That ends the interview")]
    assert ("alr refuses a save whose entry is not the one that preview showed, and a save "
            "with no `--confirm`; on such a refusal, show alr's line exactly and run the "
            "preview again.") in save


DIGEST_LINE = re.compile(r"^entry digest: ([0-9a-f]{64}) \(to save exactly this entry, run "
                         r"the same command without --dry-run and with --confirm \1\)$")


def _digest(preview: str) -> str:
    """The entry digest the preview printed, from its own line."""
    found = [m.group(1) for m in map(DIGEST_LINE.match, preview.splitlines()) if m]
    assert len(found) == 1, preview
    return found[0]


@pytest.mark.parametrize("kind", ANSWERS)
def test_the_preview_writes_nothing_and_shows_the_entry_the_save_writes(emit, kind):
    argv, paid = ANSWERS[kind]
    argv = [*argv, *(["--paid"] if paid else []), "--interview"]
    path = emit / "local-rates.json"
    code, preview = _alr("prices", "local", "add", *argv, "--dry-run")
    assert code == 0, preview
    assert not path.exists() and not emit.exists()            # the preview wrote nothing
    first, second, third, *rest = preview.splitlines()
    assert first.startswith("would add 1. ")
    assert second == f"dry run: nothing written; without --dry-run, alr writes {path}"
    digest = _digest(third)
    code, saved = _alr("prices", "local", "add", *argv, "--confirm", digest)   # a yes
    assert code == 0, saved
    # the entry shown is the entry saved, word for word, and so is any note
    assert saved.splitlines() == [first.replace("would add 1. ", "added 1. ", 1),
                                  f"wrote {path}", *rest]
    assert path.is_file()
    assert lr.entry_digest(json.loads(path.read_text(encoding="utf-8"))["entries"][0]) == digest


# ------------------------------------------------------------- the save is bound to the preview

def test_the_entry_digest_is_the_sha256_of_the_entrys_canonical_form(emit):
    # canonical form: the entry as stored, keys sorted, no whitespace, ASCII, UTF-8
    canonical = ('{"cache_read":null,"cache_write":null,"input":1.0,"model":"acme-large",'
                 '"output":4.0,"paid":true,"vendor":"acme"}')
    want = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    code, preview = _alr("prices", "local", "add", "acme-large", "--vendor", "acme",
                         "--input", "1", "--output", "4", "--paid", "--dry-run")
    assert code == 0 and _digest(preview) == want
    assert f"entry digest: {want} (to save exactly this entry, run the same command " \
        f"without --dry-run and with --confirm {want})" in preview.splitlines()
    entry = {"vendor": "acme", "model": "acme-large", "input": 1.0, "output": 4.0,
             "cache_read": None, "cache_write": None, "paid": True}
    assert lr.entry_digest(entry) == want
    # the order the keys are given in does not change it; any value does
    assert lr.entry_digest(dict(reversed(list(entry.items())))) == want
    assert lr.entry_digest({**entry, "input": 9.0}) != want


@pytest.mark.parametrize("interview", ([], ["--interview"]))
def test_a_save_with_a_value_other_than_the_previews_is_refused(emit, capsys, interview):
    base = ["m", "--vendor", "v", "--output", "4", "--paid", *interview]
    code, preview = _alr("prices", "local", "add", *base, "--input", "1", "--dry-run")
    assert code == 0, preview
    capsys.readouterr()
    code, text = _alr("prices", "local", "add", *base, "--input", "9",
                      "--confirm", _digest(preview))
    err = capsys.readouterr().err
    assert code != 0 and text == ""
    assert err == ("alr: --confirm does not match this entry's digest, so this is not the "
                   "entry the preview showed; run the preview again; nothing changed\n")
    assert not emit.exists()


def test_a_save_whose_digest_matches_the_preview_is_saved(emit):
    argv = ["m", "--vendor", "v", "--input", "1", "--output", "4", "--paid", "--interview"]
    _, preview = _alr("prices", "local", "add", *argv, "--dry-run")
    code, saved = _alr("prices", "local", "add", *argv, "--confirm", _digest(preview))
    assert code == 0, saved
    entries = json.loads((emit / "local-rates.json").read_text(encoding="utf-8"))["entries"]
    assert [e["input"] for e in entries] == [1.0]


def test_an_interview_save_with_no_confirm_is_refused(emit, capsys):
    argv = ["m", "--vendor", "v", "--input", "1", "--output", "4", "--paid", "--interview"]
    assert _alr("prices", "local", "add", *argv, "--dry-run")[0] == 0
    capsys.readouterr()
    code, text = _alr("prices", "local", "add", *argv)
    err = capsys.readouterr().err
    assert code != 0 and text == ""
    assert err == ("alr: an interview's save needs --confirm DIGEST, the entry digest its "
                   "--dry-run preview printed; run the preview again; nothing changed\n")
    assert not emit.exists()


def test_a_direct_add_with_no_preview_needs_no_confirm(emit):
    code, saved = _alr("prices", "local", "add", "m", "--input", "1", "--output", "4", "--paid")
    assert code == 0, saved
    assert saved.splitlines()[-1] == f"wrote {emit / 'local-rates.json'}"


def test_a_rate_of_minus_zero_is_previewed_digested_and_saved_as_zero(emit):
    argv = ["m", "--input", "-0", "--output", "1", "--cache-read", "-0", "--paid"]
    code, preview = _alr("prices", "local", "add", *argv, "--dry-run")
    assert code == 0, preview
    assert "rate input 0, output 1, cache_read 0, cache_write none" in preview
    assert "-0" not in preview.splitlines()[0]
    same = _alr("prices", "local", "add", "m", "--input", "0", "--output", "1",
                "--cache-read", "0", "--paid", "--dry-run")[1]
    assert _digest(preview) == _digest(same)
    assert _alr("prices", "local", "add", *argv, "--confirm", _digest(preview))[0] == 0
    stored = json.loads((emit / "local-rates.json").read_text(encoding="utf-8"))["entries"][0]
    assert stored["input"] == 0 and str(stored["input"]) == "0.0"
    assert str(stored["cache_read"]) == "0.0"


def test_confirm_on_the_preview_is_refused(emit, capsys):
    code, _ = _alr("prices", "local", "add", "m", "--input", "1", "--output", "4",
                   "--dry-run", "--confirm", "0" * 64)
    assert code != 0
    assert capsys.readouterr().err == ("alr: --confirm goes on the save, not on the --dry-run "
                                       "preview; nothing changed\n")
    assert not emit.exists()


@pytest.mark.parametrize("kind", ANSWERS)
def test_the_saved_entry_is_what_alr_prices_local_add_writes(emit, tmp_path, monkeypatch,
                                                              kind):
    argv, paid = ANSWERS[kind]
    argv = [*argv, *(["--paid"] if paid else [])]
    _alr("prices", "local", "add", *argv, "--dry-run")
    assert _alr("prices", "local", "add", *argv)[0] == 0
    through_interview = (emit / "local-rates.json").read_bytes()
    monkeypatch.setenv("ALR_EMIT_HOME", str(tmp_path / "direct"))
    assert _alr("prices", "local", "add", *argv)[0] == 0
    assert (tmp_path / "direct" / "local-rates.json").read_bytes() == through_interview
    entries = json.loads(through_interview)["entries"]
    assert len(entries) == 1 and entries[0]["paid"] is paid


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes")
def test_the_save_is_the_writers_own_0600_file(emit):
    _alr("prices", "local", "add", "m", "--input", "1", "--output", "1", "--paid", "--dry-run")
    _alr("prices", "local", "add", "m", "--input", "1", "--output", "1", "--paid")
    path = emit / "local-rates.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert [p.name for p in emit.iterdir()] == ["local-rates.json"]


def test_no_yes_means_nothing_is_saved(emit):
    # step 5: only on a yes is the save run; the preview alone leaves no file
    code, _ = _alr("prices", "local", "add", "m", "--input", "1", "--output", "1", "--dry-run")
    assert code == 0 and not (emit / "local-rates.json").exists()


# A hostile answer reaches alr's preview single-quoted, and alr refuses it with one line.
HOSTILE = [
    (["m" + chr(7), "--input", "1", "--output", "1"], "holds a space or a control"),
    (["a" + chr(27) + "]0;x", "--input", "1", "--output", "1"], "holds a space or a control"),
    (["a" + chr(0xDCFF), "--input", "1", "--output", "1"], "outside ASCII"),
    (["m", "--input", "1e9", "--output", "1"], "input is too large"),
    (["m", "--input", "1e400", "--output", "1"], "input must be a finite number"),
    (["m", "--input", "-1", "--output", "1"], "input must not be negative"),
    (["m", "--input", "1", "--output", "nan"], "output must be a finite number"),
    (["m", "--discount", "nan"], "must be a finite number"),
    (["--provider", "x" * 200, "--discount", "5"], "longer than 128 characters"),
]


@pytest.mark.parametrize("argv, why", HOSTILE)
def test_a_hostile_answer_is_refused_with_one_line_by_the_preview_and_the_save(
        emit, capsys, argv, why):
    for dry in (["--dry-run"], []):
        code, text = _alr("prices", "local", "add", *argv, "--paid", *dry)
        err = capsys.readouterr().err
        assert code != 0 and text == ""
        assert err.count("\n") == 1 and err.startswith("alr: "), err
        assert why in err and "nothing changed" in err, err
        assert chr(27) not in err and chr(7) not in err
        assert not emit.exists()


def test_the_preview_refuses_an_entry_already_saved(emit, capsys):
    _alr("prices", "local", "add", "m", "--input", "1", "--output", "1", "--paid")
    before = (emit / "local-rates.json").read_bytes()
    code, _ = _alr("prices", "local", "add", "m", "--input", "2", "--output", "2", "--dry-run")
    assert code != 0 and "already has this entry (number 1)" in capsys.readouterr().err
    assert (emit / "local-rates.json").read_bytes() == before


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX links")
def test_the_preview_refuses_a_target_the_save_would_refuse(emit, tmp_path, capsys):
    emit.mkdir()
    elsewhere = tmp_path / "elsewhere.json"
    elsewhere.write_text(json.dumps({"alr_local_rates": 1, "entries": []}), encoding="utf-8")
    (emit / "local-rates.json").symlink_to(elsewhere)
    code, _ = _alr("prices", "local", "add", "m", "--input", "1", "--output", "1", "--dry-run")
    assert code != 0 and "link" in capsys.readouterr().err
    assert json.loads(elsewhere.read_text(encoding="utf-8"))["entries"] == []


@pytest.mark.skipif(sys.platform == "win32" or getattr(os, "geteuid", lambda: 1)() == 0,
                    reason="POSIX modes, and root writes anywhere")
def test_the_preview_refuses_a_directory_the_save_could_not_write(tmp_path, monkeypatch,
                                                                  capsys):
    for name in list(os.environ):
        if name.startswith("ALR_"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    locked = tmp_path / "locked"
    locked.mkdir()
    monkeypatch.setenv("ALR_EMIT_HOME", str(locked / "emit"))
    monkeypatch.chdir(tmp_path)
    argv = ["m", "--input", "1", "--output", "1", "--paid"]
    locked.chmod(0o500)
    try:
        for dry in (["--dry-run"], []):
            code, text = _alr("prices", "local", "add", *argv, *dry)
            err = capsys.readouterr().err
            assert code != 0 and text == "", text
            assert err.count("\n") == 1 and "nothing changed" in err, err
        assert list(locked.iterdir()) == []
    finally:
        locked.chmod(0o700)


def test_dry_run_is_add_only():
    out = io.StringIO()
    with pytest.raises(SystemExit):
        cli.main(["prices", "local", "list", "--dry-run"], out=out)


def test_add_with_dry_run_calls_the_writer_never(emit, monkeypatch):
    called = []
    monkeypatch.setattr(lr, "save", lambda *a, **k: called.append(a))
    code, _ = _alr("prices", "local", "add", "m", "--input", "1", "--output", "1", "--dry-run")
    assert code == 0 and called == []


# ------------------------------------------------------------- installed beside /alr-plan

def _prices_file(name: str, root: Path) -> Path:
    if name == "claude-code":
        return root / ".claude" / "commands" / "alr-prices.md"
    if name == "grok":
        return root / ".grok" / "skills" / "alr-prices" / "SKILL.md"
    from fake_hermes import hermes_home_of
    return hermes_home_of(root) / "skills" / "alr-prices" / "SKILL.md"


def _expected(name: str) -> str:
    return {"claude-code": prices_interview.claude_command,
            "grok": prices_interview.grok_skill,
            "hermes": lambda: prices_interview.hermes_skill(alr_emit.__version__)}[name]()


def test_alr_prices_is_installed_beside_alr_plan_and_is_no_hook_command():
    assert kit.INTERVIEW_COMMANDS == ("alr-plan", "alr-prices")
    assert kit.CLAUDE_COMMAND_FILES[-2:] == kit.INTERVIEW_COMMANDS
    assert "alr-prices" not in kit.INSTALLED_COMMANDS and "alr-prices" not in commands.NAMES
    assert kit.GROK_PRICES_SKILL == ".grok/skills/alr-prices/SKILL.md"
    assert kit.HERMES_PRICES_SKILL == "skills/alr-prices/SKILL.md"


@pytest.mark.parametrize("name", HARNESSES)
def test_install_writes_it_and_uninstall_removes_it(home, name):  # noqa: F811
    path = _prices_file(name, home)
    out = install(name, home, yes=False)
    assert str(path) in out and not path.exists()
    install(name, home)
    assert path.read_text(encoding="utf-8") == _expected(name)
    again = install(name, home)
    assert f"{path}: already installed" in again
    code, out = run("uninstall", name, "--home", str(home), "--yes")
    assert code == 0, out
    assert not path.exists() and files_of(home) == {}


def test_check_names_a_missing_hermes_prices_skill(home):  # noqa: F811
    install("hermes", home)
    skill = _prices_file("hermes", home)
    skill.unlink()
    _, out = run("check", "--home", str(home))
    assert (f"problem: hermes: the /alr-prices skill {skill} is missing, so Hermes does not "
            "offer /alr-prices; recover with: alr install hermes --yes") in out.splitlines()


# ------------------------------------------------------------- it reaches the model

@pytest.mark.parametrize("prompt", ("/alr-prices", "/alr-prices acme-large", "alr-prices"))
def test_no_hook_reads_alr_prices_as_a_command(prompt):
    assert commands.recognize(prompt) is None


def test_claude_code_expansion_lets_alr_prices_through(tmp_path, monkeypatch):
    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "records.jsonl"))
    event = {"hook_event_name": "UserPromptExpansion", "session_id": "s-prices",
             "cwd": str(tmp_path), "command_name": "alr-prices", "command_args": ""}
    assert taghook.claude_response(event) is None
    assert not (tmp_path / "records.jsonl").exists()


def test_hermes_registers_no_inline_command_for_alr_prices(monkeypatch, tmp_path):
    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "records.jsonl"))
    registered = _registered(monkeypatch)
    assert "alr-prices" not in registered and tuple(registered) == kit.INSTALLED_COMMANDS
