"""The README's Local rates passage: the two rules, /alr-prices, and how paths are shown.

- A local rate is a view: shown beside the list-price figure, never written into
  a record, never posted by ``alr journal``.
- On a subscription it changes nothing, and a model the book does not list
  shows its cost as unknown.
"""

from __future__ import annotations

from pathlib import Path

README = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
FLAT = " ".join(README.split())

VIEW_RULE = ("A local rate is a view: it is shown beside the list-price figure in "
             "`alr summary` and `alr turns --json`, it is never written into a record, and "
             "`alr journal` never posts it.")
SUBSCRIPTION_RULE = ("On a subscription a local rate changes nothing: a subscription's "
                     "figures are valued from the signed book, and a model the book does "
                     "not list shows its cost as unknown.")


def _local_rates_passage() -> str:
    start = FLAT.index("**Local rates.**")
    return FLAT[start:FLAT.index("`alr grade` and `alr tag` refuse", start)]


def test_the_local_rates_passage_says_a_local_rate_is_a_view():
    assert FLAT.count(VIEW_RULE) == 1
    assert VIEW_RULE in _local_rates_passage()


def test_the_local_rates_passage_says_a_subscription_is_never_changed():
    assert FLAT.count(SUBSCRIPTION_RULE) == 1
    assert SUBSCRIPTION_RULE in _local_rates_passage()


# ------------------------------------------------------------- /alr-prices beside /alr-plan

def test_the_local_rates_passage_names_alr_prices_beside_alr_plan():
    passage = _local_rates_passage()
    assert ("In a harness, [`/alr-prices`](#alr-prices), beside [`/alr-plan`](#alr-plan), "
            "asks for one entry, shows OpenALR's preview (`alr prices local add ... --dry-run`) "
            "and, on your yes, saves it with `alr prices local add`.") in passage
    assert "with `--dry-run` it checks the entry, shows it as it would be saved, and " \
        "writes nothing" in passage
    assert ("It runs both steps with `--interview`, and saves with `--confirm` and the digest "
            "from its own preview; with `--interview`, OpenALR refuses a save that has no "
            "`--confirm`.") in passage


def test_the_local_rates_passage_says_the_save_is_bound_to_the_preview():
    passage = _local_rates_passage()
    assert ("The preview's entry digest is the SHA-256 of the entry exactly as it would be "
            "saved. Given `--confirm DIGEST`, the save writes only the entry with that "
            "digest; any other entry is refused, and nothing is written. Without "
            "`--confirm` (and without `--interview`), `alr prices local add` saves the entry it "
            "was given.") in passage
    assert "saves as it always has" not in passage
    # the example's digest is the one alr prints for the example's entry
    from alr_emit.viewer import local_rates

    digest = local_rates.entry_digest(
        {"model": "acme-large", "vendor": "acme", "input": 1.0, "output": 4.0,
         "cache_read": None, "cache_write": None, "paid": True})
    assert f"entry digest: {digest} " in passage
    assert f"--paid --confirm {digest} added 1." in passage
    assert ("and with `--confirm` and the preview's entry digest, so the entry is written by "
            "`alr prices local add` itself, and OpenALR refuses to save any entry but the one "
            "you said yes to.") in _section("/alr-prices")


def test_the_commands_list_names_alr_prices_after_alr_plan():
    assert ("Two more, [`/alr-plan`](#alr-plan) and [`/alr-prices`](#alr-prices), are the "
            "exceptions: agent interviews, so model turns.") in FLAT
    block = README.split("\n## Commands\n", 1)[1].split("```\n", 2)[1]
    rows = [line.split()[0] for line in block.splitlines() if line.startswith("/")]
    assert rows[-2:] == ["/alr-plan", "/alr-prices"]


def _section(heading: str) -> str:
    start = README.index(f"\n### `{heading}`\n")
    return " ".join(README[start:README.index("\n### ", start + 1)].split())


def test_the_alr_prices_section_names_each_harness_file_beside_alr_plan():
    from alr_emit import kit

    text = _section("/alr-prices")
    assert "it is a model turn, metered, and recorded like any other turn" in text
    assert "menus on Claude Code and Hermes, numbered questions on Grok Build" in text
    assert f"`~/.claude/commands/{kit.PRICES_COMMAND}.md`" in text
    assert f"`~/{kit.GROK_PRICES_SKILL}`" in text
    assert f"`~/.hermes/{kit.HERMES_PRICES_SKILL}`" in text
    # the section follows /alr-plan's
    assert README.index("\n### `/alr-plan`\n") < README.index("\n### `/alr-prices`\n")


HOME_LINE = ("The examples in this README show your home folder as `~`; OpenALR itself prints "
             "the full path.")


def test_the_readme_says_its_examples_show_the_home_folder_as_a_tilde():
    assert FLAT.count(HOME_LINE) == 1
    # said right after the Local rates example, whose paths start with ~/
    passage = _local_rates_passage()
    assert HOME_LINE in passage
    assert passage.index("wrote ~/.alr-emit/local-rates.json") < passage.index(HOME_LINE)


def test_the_install_table_names_the_alr_prices_files():
    table = README.split("| harness | what `alr install` does |", 1)[1]
    rows = {line.split(" | ", 1)[0]: line for line in table.splitlines()
            if line.startswith("| `")}
    assert "`alr-plan.md` ([`/alr-plan`](#alr-plan)), and `alr-prices.md` " \
        "([`/alr-prices`](#alr-prices))" in rows["| `claude-code`"]
    assert "`~/.grok/skills/alr-prices/SKILL.md`" in rows["| `grok`"]
    assert "`skills/alr-prices/SKILL.md` in the same home" in rows["| `hermes`"]
