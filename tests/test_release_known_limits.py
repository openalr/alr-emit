"""The README's Known limitations and the demo kit README carry this release's limits and setup lines."""

from __future__ import annotations

from pathlib import Path

import pytest
from capture_support import PREVIOUS_NOTES, needs_release_notes, release_notes

ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "MANUAL.md").read_text(encoding="utf-8")
DEMO = (ROOT / "examples" / "demo" / "README.md").read_text(encoding="utf-8")


def _flat(text: str) -> str:
    return " ".join(text.split())


def _known_limitations() -> str:
    return _flat(README.split("\n## Known limitations\n", 1)[1].split("\n## ", 1)[0])


LIMITS = (
    "`alr prices update` fetches https://prices.openalr.org/prices/v2/latest.json.gz (and its "
    ".sig); until that address serves a signed book, the update reports that it cannot fetch, "
    "stores nothing, and OpenALR keeps using the book in use",
    "On Python 3.10 a `tls://` send refuses with one line and sends nothing, whatever OpenSSL "
    "it is linked with.",
    "A Python 3.11 or later linked to an OpenSSL older than 3.0 still sends, and `alr check` "
    "prints one warning for it.",
    "Nothing is lost: the cursor stays and a re-run sends the records again.",
    "On the dashboard's Worth It rows, a leverage over an AC of 0 that is only a lower bound "
    "reads \"n/a (no spend yet)\", not that the spend is not known.",
    "`alr dashboard` has no `--as-of`: its Earned Value screen is always as of the build's clock.",
    "a relative `--file` stays relative",
    "`UserPromptSubmit operation blocked by hook`",
    "The dashboard's Overview projects table marks no lower bound",
    "A session whose turns state no share",
    "Table cell rules and the open filter picker's frame are light decorative lines",
    "the focus ring of a control at the panel's left or top edge can be partly cut off",
    "Windows high-contrast (forced colors) mode and user style sheets were not checked",
    "it has not yet been checked with a screen reader",
    "`/alr-prices` is not on the `/alr-help` screen.",
    ("the save is bound to its preview only through `/alr-prices` (`--interview --confirm`); "
     "a plain add binds to nothing."),
    "The PyPI path is not yet proven against a real Hermes",
)

# Limits the release notes carry that the README now carries too, one phrase per line.
CARRIED_LIMITS = (
    "**`alr journal` does not generate adjusting entries.** It reports a correction made after "
    "a period you exported",
    "**The QuickBooks Online profile:** the line's dimensions are text in `Journal/Description`",
    "**`alr syslog send` is at-least-once** for the failures it can observe",
    "A Claude Code turn's tokens of other models are priced at the turn's primary model",
    "`/alr-plan` on Grok Build asks its closed questions",
    "In a CSV plan every task states a baseline",
    "is refused naming its line but not its column.",
    "`alr plan` on its own saves the plan as JSON only",
    "The record file may still be reached through a configured symlink",
    "On Windows, POSIX modes do not apply",
    "A live symlink target is resolved once before its temporary file is written",
    "its installer honors `UV_NO_INDEX` and `PIP_NO_INDEX`",
    "After `alr uninstall --purge` removes the last records behind a configured symlink",
    "Someone who can write the prices folder can still delete stored books.",
    "A non-ASCII session id (none of the supported harnesses sends one)",
    "alr-emit ships the spec files from OpenALR spec commit 09dee8b",
    "Two `work_type:` values on one record (written by another producer)",
    "The `task:` check reads the record file on each `/alr-tag` change that adds a task",
    "`validate_session_event` is reached as `alr_emit.validate.validate_session_event`",
    "`alr prices reset` leaves a temporary `*.tmp` file",
    "The `alr-prices/0.3` reader checks each metadata key on its own entry only",
    "The `alr-prices/0.3` reader accepts an explicit null on any of the five entry keys",
    "The dashboard does not display the `alr-prices/0.3` metadata yet.",
    "`redirects_to` is informational only",
    "OpenALR makes no edition-to-edition comparison of price books",
    "The sink token stays under the state directory",
    "The QuickBooks Online Name and duplicate-number wording follows Intuit's pages as they were "
    "read when this profile was written",
    "At 80 columns it wraps the longer command summaries onto a second or third line, but its "
    "two lines that list the commands are each over 150 characters long and are not wrapped, so "
    "they run past the edge of an 80-column terminal.",
    "a `record_file_mode` written as a number that is not a TOML integer",
    "`ALR_EMIT_SINK` (a record file path) still overrides `log_dir`",
    "The worktree check reads git's own files",
    "The emitters' once-per-session note is keyed by the parent process id.",
    "the built-in TOML reader does not read literal-quoted (`'key'`) or dotted (`a.b`) keys",
    "A repository's `.alr-tags` file is filtered to project-scoped tags but is not covered by "
    "`alr trust`",
    "`plan_file` is the default `--from` of `alr plan`",
    "`record_file_mode` has no effect on Windows.",
    "The local rates file is always 0600",
    "A local rate is a read-time figure only",
    "One organization price-book key at a time",
    "a multi-line `price_book_keys` array is not read",
    "A routed `transmit` or `destination` is recorded and shown only: nothing sends by "
    "`transmit`, and a project file's `destination` is never where `alr send` goes.",
    "The Hermes plugin resolves its record file once, when it loads",
    "`allow_log_dirs` is matched case-sensitively against the resolved path",
    "A comment that is exactly `t <N>` or `-t <N>` (one whole number) cannot be written "
    "with `/alr-grade`",
    "A turn's first words are not kept",
    "`alr check`'s summary line for a project file's refusals says \"(a repository may not set "
    "these)\" for any refusal",
    "There is no automated accessibility scan in CI",
    "An issued plan carries no project name",
    "a dotted `[projects]` code (`acme.web = ...`) or one in single quotes is not read",
    "`alr otel-env` writes the sink's default address (`localhost`, port 4318)",
    "are protected only by your user profile's default access controls",
    "`alr otel-sink` listens on IPv4 only",
    "`alr otel-env --file FILE` does not check FILE's parent directories for links",
    "does not start again after a reboot, on Windows, macOS, or Linux",
    "On a one-value key (`task:`, `effort:`) the move's add of the new tag is so dated too",
    "On a one-value key, EVERY later plain tag of that key on those turns loses: an add of any "
    "value (the old one included) and a `--remove` of the new tag.",
    "This happens only when a tag event is dated later than now (a clock set back, or a "
    "future-dated record) and that event gave the old tag or names the new one.",
    "If the event names the new tag (an add or a remove of it, on any key), the move's add of "
    "the new tag is so dated.",
)

# The one limit the manual rewrote when `alr send` shipped. The pre-release notes these tests
# read still print the old wording (they are history), so they are exempt from it here; the
# manual's own line is pinned above and by the guard below.
REWRITTEN_SINCE_NOTES = "A routed `transmit` or `destination` is recorded and shown only"
OLD_SEND_LIMIT = "- Nothing in this release transmits by `transmit` and `destination`"

# Limits an earlier release listed that this release closed; none may come back.
RETIRED_LIMITS = (
    "`alr help config`",
    "No phase verifier is wired",
    "has no project lookup yet",
    "A plan-level `--file` given before a subcommand",
    "does not yet treat a leading `|` as a formula start",
    "`grok-4.7-build`, while xAI's models page lists it",
    "section does not yet describe `--dry-run`",
    "are 162 characters long, so at 80 columns it takes 52 rows",
    "are 162 and 149 characters long, so at 80 columns it takes 51 rows",
    "`alr otel start` and `alr otel stop` run on Linux and macOS only",
    "set the variables by hand (the PowerShell recipe",
    "does not start again after a reboot: run",
    # test-suite and history notes a reader of the first release cannot place
    "keep a non-strict expected failure on a Python linked to OpenSSL older than 3.0",
    "These delivery tests set aside the Python version check",
    "A dashboard page built by an earlier version refuses a version-8 data document",
    "is drafted and lands in openalr separately",
    "No transmitter exists yet",
    "earlier test build",
    "so at 80 columns it takes 54 rows. Fifteen command summaries wrap to a second row",
    # a line count that holds on one Python version only
    "At 80 columns it prints 51 lines",
)


def test_no_known_limit_says_alr_prices_is_missing_from_this_build():
    section = _known_limitations()
    assert "not in this build" not in section


def test_no_known_limit_says_the_dashboard_lacks_local_rate_figures():
    """The dashboard shows the local-rate figure beside the estimate, so no limit may say it
    does not."""
    section = _known_limitations()
    assert "does not show local-rate figures" not in section
    assert "local-rate figures yet" not in section


def test_no_known_limit_names_a_python_that_refuses_a_tls_send():
    """A tls:// send on Python 3.10 refuses before it connects, so no limit may name the
    3.10 installers as Pythons where the clean close cannot be certified."""
    section = _known_limitations()
    assert "Python 3.10 installers" not in section
    assert "Python 3.10 on a distribution" not in section


def test_the_known_limitations_spell_the_page_headings_as_the_page_does():
    section = _known_limitations()
    for old in ("Worth it rows", "Earned value screen", "Data health"):
        assert old not in section, old


def test_the_known_limitations_carry_this_releases_lines():
    section = _known_limitations()
    missing = [line for line in LIMITS if line not in section]
    assert missing == []


def test_the_known_limitations_carry_every_limit_the_release_notes_carry():
    section = _known_limitations()
    missing = [line for line in CARRIED_LIMITS if line not in section]
    assert missing == []


def test_the_retired_os_limit_is_the_text_a_release_printed():
    """A retired entry only guards if it is the text a release printed: the Known limits line
    "run on Linux and macOS only" (the Windows support that closed it is the later change). An
    entry reworded to the current "macOS and Linux" order would match nothing and guard
    nothing."""
    printed = "`alr otel start` and `alr otel stop` run on Linux and macOS only"
    assert printed in RETIRED_LIMITS
    assert not any("macOS and Linux only" in line for line in RETIRED_LIMITS)


def test_the_manual_does_not_say_nothing_transmits_by_destination():
    """`alr send` posts to a destination, so "recorded and shown only" holds only for a routed
    `transmit` or `destination`, and no line may say nothing in the release transmits by it."""
    flat = _flat(README)
    assert "transmits by" not in flat
    assert "by these keys" not in flat
    for at in [i for i in range(len(flat)) if flat.startswith("recorded and shown only", i)]:
        assert "routed" in flat[max(0, at - 60):at], flat[max(0, at - 60):at + 40]


def test_no_closed_limit_returns():
    section = _known_limitations()
    back = [line for line in RETIRED_LIMITS if line in section]
    assert back == []


# This release's notes, read through capture_support.release_notes: the published source (git
# archive) leaves every release-notes file out, so an export skips these.
needs_notes = needs_release_notes


def _section(text: str, heading: str) -> str:
    return text.split(f"\n## {heading}\n", 1)[1].split("\n## ", 1)[0]


def _bullets(section: str) -> list[str]:
    """Each bullet of a list, its continuation lines joined, flattened."""
    bullets: list[str] = []
    for line in section.splitlines():
        if line.startswith("- "):
            bullets.append(line)
        elif line.startswith("  ") and bullets:
            bullets[-1] += " " + line
    return [_flat(b) for b in bullets]


def _notes_limits() -> list[str]:
    return _bullets(_section(release_notes().read_text(encoding="utf-8"), "Known limits"))


@needs_notes
def test_the_notes_known_limits_are_exactly_the_readme_known_limitations():
    readme = _bullets(README.split("\n## Known limitations\n", 1)[1].split("\n## ", 1)[0])
    notes = _notes_limits()
    assert [b for b in readme
            if b not in notes and not b.startswith("- " + REWRITTEN_SINCE_NOTES)] == []
    assert [b for b in notes if b not in readme and not b.startswith(OLD_SEND_LIMIT)] == []


@needs_notes
def test_the_notes_carry_every_carried_limit_and_no_retired_one():
    notes = " ".join(_notes_limits())
    assert [line for line in (*LIMITS, *CARRIED_LIMITS)
            if line not in notes and not line.startswith(REWRITTEN_SINCE_NOTES)] == []
    assert [line for line in RETIRED_LIMITS if line in notes] == []


@needs_notes
def test_the_notes_say_otel_start_and_stop_work_on_windows():
    text = release_notes().read_text(encoding="utf-8")
    new = " ".join(_bullets(_section(text, "Highlights")))
    assert "`alr otel start` runs `alr otel-sink`" in new
    assert "`alr otel start` (Linux and macOS)" not in new
    assert "`alr otel stop` (Linux and macOS)" not in new
    assert "refuse with one line that names the PowerShell recipe" not in text
    assert ("stop ends it by its locked pid with TerminateProcess, never a console break"
            in new)
    assert "(start and stop on Linux and macOS)" not in text


@needs_notes
def test_the_notes_open_with_what_they_list_and_repeat_none_of_the_earlier_notes_lines():
    text = release_notes().read_text(encoding="utf-8")
    assert text.splitlines()[2].startswith(
        "These notes describe OpenALR alr-emit 0.1.0, the first release")
    assert "test build" not in text
    assert [h for h in ("Requirements", "Highlights", "Install", "If you installed a pre-release build",
                        "Known limits") if f"\n## {h}\n" not in text] == []
    assert [h for h in ("New", "Changed", "Fixed", "Upgrading") if f"\n## {h}\n" in text] == []
    earlier = release_notes(PREVIOUS_NOTES).read_text(encoding="utf-8")
    mine = " ".join(_bullets(_section(text, "Highlights")))
    old = _bullets(_section(earlier, "New")) + _bullets(_section(earlier, "Changed"))
    assert [b for b in old if b in mine] == []
    assert "0.1.0" in text and "alr_emit-0.1.0-py3-none-any.whl" in text


def test_the_claude_code_setup_names_the_agent_the_basis_and_planned_value():
    setup = _flat(README.split("\n## Claude Code hook\n", 1)[1].split("\n## ", 1)[0])
    for phrase in ("`ALR_EMIT_AGENT_ID`", "`ALR_PRINCIPAL`", "`ALR_TAGGER`",
                   "set `ALR_EMIT_COST_BASIS=metered` before `claude` starts",
                   "counts toward PV only once that UTC day has ended"):
        assert phrase in setup, phrase


def test_the_demo_kit_names_its_static_check_limit_and_both_shell_forms():
    flat = _flat(DEMO)
    assert "the run-time check" in flat and "is the backstop" in flat
    assert "a name built from strings" in flat
    assert ("uv run alr dashboard --out ~/a11y-dash --tz utc "
            "examples/demo/plan_records.jsonl") in flat
    assert ("uv run alr dashboard --out \"$env:USERPROFILE\\a11y-dash\" --tz utc "
            "examples/demo/plan_records.jsonl") in flat
    for phrase in ("`ALR_EMIT_AGENT_ID`", "`ALR_EMIT_COST_BASIS=metered`",
                   "adds its whole budget to PV only once that UTC day has ended"):
        assert phrase in flat, phrase


def test_the_demo_readme_names_the_operating_systems_in_the_release_order():
    """The notes and the README name macOS before Linux; the demo's prerequisites do too."""
    text = _flat((ROOT / "examples" / "demo" / "README.md").read_text(encoding="utf-8"))
    assert "- macOS or Linux, with `bash` and `python3`" in text
    assert "Linux or macOS" not in text


@needs_notes
def test_the_notes_summary_names_this_releases_main_additions():
    text = " ".join(release_notes().read_text(encoding="utf-8").split())
    summary = text.split("## Requirements", 1)[0]
    for phrase in ("`alr tag --move`", "`client`, `cost_center`, and `work_type`",
                   "client and cost-center lists", "plan against actual",
                   "`alr plan workbook`", "FILE.xlsx", "a gzip price book",
                   "`alr otel start`, `alr otel stop`, and `alr otel status`",
                   "publishes a release to PyPI"):
        assert phrase in summary, phrase


@needs_notes
def test_the_notes_say_a_same_origin_redirect_with_a_misframed_body_is_followed():
    changed = " ".join(_bullets(_section(release_notes().read_text(encoding="utf-8"), "Highlights")))
    assert ("follows a same-origin redirect whose body the HTTP layer cannot frame" in changed)
    assert "read to at most 4 KiB and never used, and the final response is fully checked" in changed


@needs_notes
def test_the_notes_say_every_form_that_adds_a_tag_checks_it():
    changed = " ".join(_bullets(_section(release_notes().read_text(encoding="utf-8"), "Highlights")))
    assert ("A tag move (`alr tag --move`, `/alr-tag move`) checks the new tag as `/alr-tag add` "
            "does, past turns and `from-now` alike") in changed
    assert "refused, with nothing written, under `\"refuse\"`" in changed
    assert ("A plain `alr tag TARGET TAG` (an add, with or without `--session`) checks the tag "
            "as `/alr-tag add` does, so every form that adds a tag checks it") in changed
    assert "with, or without" not in changed
    assert "`--remove` never does" in changed
    assert "refuses the add or the move by name (`config_error`) and writes nothing" in changed


def test_the_help_width_limit_holds_on_this_python(monkeypatch, capsys):
    """Two unwrapped lines over 150 characters: true on every supported Python."""
    from alr_emit.viewer import cli

    monkeypatch.setenv("COLUMNS", "80")
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    lines = capsys.readouterr().out.splitlines()
    wide = [line for line in lines if len(line) > 80]
    assert len(wide) == 2 and all(len(line) > 150 for line in wide)
