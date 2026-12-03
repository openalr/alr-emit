"""Sentences of the README that state what the code does, pinned word for word."""

from __future__ import annotations

from pathlib import Path

README = (Path(__file__).resolve().parents[1] / "MANUAL.md").read_text(encoding="utf-8")


def _flat(text: str) -> str:
    return " ".join(text.split())


def _section(heading: str) -> str:
    return _flat(README.split(f"\n{heading}\n", 1)[1].split("\n## ", 1)[0].split("\n### ", 1)[0])


def test_the_configuration_section_says_a_project_file_sets_project_facts_only():
    assert ("A repository's `.alr/config.toml` can set project facts; it can never set "
            "your billing labels, and it moves your records only where your own "
            "`[routing]` table lets it (below). See "
            "https://openalr.org/concepts/configuration/") in _section("### Configuration")
    assert "docs.openalr.org" not in README
    assert "https://openalr.org/concepts/costing/" in _flat(README)


def test_the_routing_passage_states_the_modes_the_limits_and_the_notice():
    section = _flat(README.split("\n#### Routing from a project: `[routing]`\n", 1)[1]
                    .split("\n#### ", 1)[0])
    for phrase in ('`"disable"` (no layer sets it', "your own value (an ordinary user setting",
                   '`"from_project_file"`', "a fresh install takes nothing",
                   "a blanket `repo_settings = \"trusted\"` never supplies a route",
                   "`*` stands for one or more whole host labels",
                   "an IP literal matches only itself", "An empty list allows nothing",
                   "is not inside any worktree of the repository",
                   "`transmit` turns on only with a destination in force",
                   "`alr: records go to <destination> per <repo>/.alr/config.toml`",
                   "`alr: records are written to <log_dir> per ...`"):
        assert phrase in section, phrase


def test_the_precedence_puts_the_user_config_above_the_project_file_for_every_key():
    section = _section("### Configuration")
    assert ("> user > project > default, where the user config is above the project file "
            "for every key, and a project file reaches only the keys a project may set. The "
            "one exception is your own `[routing]` table: where it takes `transmit`, "
            "`destination`, or `log_dir` `\"from_project_file\"`, a trusted project file's "
            "value applies within your limits (the environment and a flag still win; see "
            "below).") in section
    assert "> project > user >" not in section
    assert "above the user config only" not in section


def test_the_csv_revision_line_is_wrapped_to_the_readme_width():
    lines = [line for line in README.splitlines()
             if "exits 1 too" in line or "A CSV file holds no `change`" in line]
    assert lines and all(len(line) <= 80 for line in lines), lines


def test_the_sink_section_says_a_project_file_never_moves_the_record_file():
    section = _section("## Sink")
    assert ("3. `<log_dir>/records.jsonl`, when your user `config.toml` or `ALR_LOG_DIR` "
            "sets `log_dir` (see [Configuration](#configuration))") in section
    assert ("A project file moves it only where your own `[routing]` table takes `log_dir` "
            "from a trusted project file, within your `allow_log_dirs` and never inside the "
            "repository's worktree; any other `log_dir` in a repository's `.alr/config.toml` "
            "is refused, and `alr check` lists it (see the project config note under "
            "[Configuration](#configuration)).") in section
    assert "its own file" not in section
    assert "project `config.toml`" not in section


def test_the_profiles_table_says_where_managed_transmit_and_destination_come_from():
    section = _section("### Personal and managed profiles")
    assert ("| `transmit`, `destination` | the user config, `ALR_*`, or the session; a project "
            "file only by your `[routing]` table | the user config; a trusted project file "
            "only where the user config's `[routing]` table takes `transmit` or "
            "`destination` `\"from_project_file\"` |") in section
    assert "table takes the key `\"from_project_file\"`" not in section
    assert "the user config only (its `[routing]` table included)" not in section
    assert "| any layer |" not in section


def test_cost_honesty_claims_only_the_emitted_cost_usd():
    section = _section("## Cost honesty")
    assert section.startswith(
        "A record's emitted `cost_usd` is only ever the harness's own figure or `null`; the "
        "emitter never computes or invents one. OpenALR's allocated shares and read-time estimates "
        "are labeled as such (see \"How costs are computed\" above):")
    assert "this package never computes or invents one" not in _flat(README)
    assert "labelled" not in _flat(README)


def test_the_lower_bound_limit_names_the_tier_rule_not_one_model():
    limits = _section("## Known limitations")
    assert ("Every estimate from a price-book entry with a higher rate above a prompt-token "
            "threshold (`higher_tier_above_prompt_tokens`), or "
            "from an entry that does not say whether it has one, is marked a lower bound: the "
            "price book has no field for the higher rate, and a record does not say how large "
            "each request's prompt was.") in limits
    assert "Every estimate for grok-4.7 is marked a lower bound" not in _flat(README)


def test_the_tag_layer_order_is_the_order_the_code_applies():
    from alr_emit import tagmodel

    order = [name for name, _ in tagmodel.Layers().ordered()]
    assert order == ["default", "project", "user", "env"]
    flat = _flat(README)
    assert ("The tags in force are layered, lowest first: project config `default_tags` and the "
            "repository's `.alr-tags` file < user config `default_tags` < `ALR_TAGS` < the "
            "session layer.") in flat
    assert "lowest first: user config `default_tags` < project config" not in flat


def test_tagging_at_emit_states_the_same_layer_order():
    section = README.split("\n## Tagging at emit\n", 1)[1].split("\n## ", 1)[0]
    flat = _flat(section)
    assert "Both ways read the same layers in the same order, lowest first" in flat
    items = [line for line in section.splitlines() if line[:3] in ("1. ", "2. ", "3. ", "4. ")]
    assert [line[:3] for line in items] == ["1. ", "2. ", "3. ", "4. "]
    assert items[0].startswith("1. **Project config `default_tags` and `.alr-tags`.**")
    assert items[1] == "2. **User config `default_tags`.**"
    assert items[2].startswith("3. **`ALR_TAGS`**")
    assert items[3].startswith("4. **The session layer**")
    assert "default_tags` below `ALR_TAGS`)" not in flat
