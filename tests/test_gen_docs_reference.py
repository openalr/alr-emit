"""The docs site's reference pages, generated from the code by tools/gen_docs_reference.py.

Every expectation here is computed from the same objects the generator walks (the
``alr`` parser, the installed command table, the configuration tables, the package's
``ENV_*`` names), never from a hand-kept list of commands, keys or variables.
"""

from __future__ import annotations

import argparse
import ast
import functools
import importlib
import importlib.util
import io
import os
import re
import subprocess
import sys
import tokenize
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TOOL = ROOT / "tools" / "gen_docs_reference.py"


def _load(name: str, path: Path) -> types.ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # a dataclass in the module looks itself up here
    spec.loader.exec_module(module)
    return module


gen = _load("gen_docs_reference", TOOL)


@functools.cache
def _pages() -> dict[str, str]:
    return gen.pages()


_UNESCAPE = re.compile(r"\\([\\`*_\[\]<>|])")


def _plain(text: str) -> str:
    """Page text as a reader sees it: Markdown escapes undone, whitespace folded."""
    return " ".join(_UNESCAPE.sub(r"\1", text).split())


def _folded(text: str) -> str:
    return " ".join(gen.ascii_text(text).split())


def _section(page: str, anchor_id: str) -> str:
    """The text from ``anchor_id``'s anchor to the next anchor."""
    start = page.index(f'<a id="{anchor_id}"></a>')
    end = page.find('<a id="', start + 1)
    return page[start:] if end < 0 else page[start:end]


# ----------------------------------------------------------------- every page

def test_the_four_pages_are_written_each_with_the_notice_first_and_in_ascii():
    pages = _pages()
    assert sorted(pages) == sorted(gen.PAGES) == ["cli.md", "config-keys.md", "environment.md",
                                                  "slash-commands.md"]
    assert "generated" in gen.NOTICE.lower() and "do not edit by hand" in gen.NOTICE.lower()
    for name, text in pages.items():
        assert text.split("\n", 1)[0] == gen.NOTICE, name
        text.encode("ascii")  # raises on any other character
        assert text.endswith("\n") and not text.endswith("\n\n"), name


def test_a_character_with_no_ascii_form_fails_the_run():
    assert gen.ascii_text("SPEC §2.3") == "SPEC section 2.3"
    with pytest.raises(ValueError, match="U\\+00E9"):
        gen.ascii_text("café")


# ----------------------------------------------------------------- cli.md

def _commands(parser: argparse.ArgumentParser, path: tuple[str, ...] = ()):
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, child in action.choices.items():
                yield (*path, name), child
                yield from _commands(child, (*path, name))


def _arguments(parser: argparse.ArgumentParser):
    return [a for a in parser._actions
            if not isinstance(a, (argparse._HelpAction, argparse._SubParsersAction))
            and a.help != argparse.SUPPRESS]


def test_an_argument_help_hides_is_not_on_the_page():
    page = _pages()["cli.md"]
    assert "--pid-file" not in page and "pid_file" not in page


FACTS = re.compile(r"` \((option|positional)(, required)?\)")


def _argument_line(section: str, action: argparse.Action) -> str:
    lines = [line for line in section.splitlines() if line.startswith("- `") and FACTS.search(line)]
    if action.option_strings:
        first = re.compile("- `" + re.escape(action.option_strings[0]) + "[` ,]")
        hits = [line for line in lines if first.match(line)]
    else:
        # argparse writes a remainder argument as "..."
        shown = ("..." if action.nargs == argparse.REMAINDER
                 else action.metavar if action.metavar is not None else action.dest)
        hits = [line for line in lines if "(positional" in line and shown in line.split("` (")[0]]
    assert len(hits) == 1, (action.option_strings or action.dest, hits)
    return hits[0]


def _cli_parser():
    from alr_emit.viewer.cli import build_parser
    return build_parser()


def test_every_command_and_subcommand_has_its_section_and_stable_anchor():
    page = _pages()["cli.md"]
    paths = [path for path, _ in _commands(_cli_parser())]
    assert len(paths) > 20  # the walk reached the subcommands, not only the top level
    assert any(len(p) == 2 for p in paths)
    for path in paths:
        anchor_id = "alr-" + "-".join(path)
        section = _section(page, anchor_id)
        assert f"## `alr {' '.join(path)}`" in section, path
    assert '<a id="alr"></a>' in page


def test_every_argument_appears_with_its_help_choices_default_and_required_flag():
    page = _pages()["cli.md"]
    root = _cli_parser()
    checked = 0
    for path, parser in [((), root), *_commands(root)]:
        section = _section(page, "-".join(["alr", *path]) if path else "alr")
        for action in _arguments(parser):
            line = _argument_line(section, action)
            for option in action.option_strings:
                assert option in line, (path, option)
            text = parser._get_formatter()._expand_help(action) if action.help else ""
            if text:
                assert _folded(text) in _plain(line), (path, action.dest)
            if action.choices is not None:
                for choice in action.choices:
                    assert f"`{choice}`" in line, (path, action.dest, choice)
            if action.nargs != 0 and action.default not in (None, argparse.SUPPRESS):
                assert "Default: `" in line and str(action.default).lower() in line.lower(), (path, action.dest)
            required = action.required if action.option_strings else action.nargs not in ("?", "*",
                                                                                           argparse.REMAINDER)
            assert bool(FACTS.search(line).group(2)) is bool(required), (path, action.dest)
            checked += 1
    assert checked > 50


def test_each_command_section_carries_its_help_and_usage():
    page = _pages()["cli.md"]
    root = _cli_parser()
    for action in root._actions:
        if isinstance(action, argparse._SubParsersAction):
            for choice in action._choices_actions:
                section = _section(page, "alr-" + choice.dest)
                assert _folded(choice.help) in _plain(section), choice.dest
                assert f"usage: alr {choice.dest}" in section, choice.dest


def test_the_usage_lines_do_not_follow_the_terminal_width(monkeypatch):
    first = gen.cli_page()
    monkeypatch.setenv("COLUMNS", "30")
    assert gen.cli_page() == first


# ----------------------------------------------------------------- slash-commands.md

def test_every_installed_slash_command_appears_with_every_form():
    from alr_emit import commands, kit

    page = _pages()["slash-commands.md"]
    # a verb folded into another's row on the screen still has its own form here
    assert "`/alr-tag move <old> <new> turn <N>[-<M>] [from-now] <reason>`" in _section(page, "alr-tag")
    # a two-value option with a metavar per value is shown once, as argparse shows it
    tag = _pages()["cli.md"]
    assert "`--move OLD NEW` (option)" in tag and "OLD NEW OLD NEW" not in tag
    assert kit.INSTALLED_COMMANDS
    for name in kit.INSTALLED_COMMANDS:
        section = _section(page, name)
        assert f"## `/{name}`" in section, name
        forms = (*commands.COMMAND_FORMS[name], *commands.FOLDED_FORMS.get(name, ()))
        for verb, args, what, under_managed in forms:
            usage = " ".join(p for p in (f"/{name}", verb, args) if p)
            assert f"`{usage}`" in section, (name, verb)
            assert _folded(what) in _plain(section), (name, verb)
            if under_managed:
                managed_usage = " ".join(p for p in (f"/{name}", verb, under_managed[0]) if p)
                assert f"Under the managed profile: `{managed_usage}`" in section, (name, verb)
                assert _folded(under_managed[1]) in _plain(section), (name, verb)


def _slash_page_with(monkeypatch, module) -> str:
    monkeypatch.setitem(sys.modules, gen.PLAN_MODULE, module)
    return gen.slash_page()


def test_without_the_planning_module_no_planning_command_is_invented(monkeypatch):
    from alr_emit import kit

    page = _slash_page_with(monkeypatch, None)  # None in sys.modules: the import fails
    assert gen.plan_command() is None
    assert ("## `/" + gen.PLAN_NAME + "`" in page) is (gen.PLAN_NAME in kit.INSTALLED_COMMANDS)


def test_a_planning_module_adds_its_command_from_what_it_defines(monkeypatch):
    module = types.ModuleType(gen.PLAN_MODULE, "Plan a project, one question at a time.\n\nMore text.")
    module.FORMS = (("", "", "start the planning interview", None),
                    ("", "<project>", "plan the project named", ("<project>", "plan it; locked here")))
    page = _slash_page_with(monkeypatch, module)
    section = _section(page, gen.PLAN_NAME)
    assert f"## `/{gen.PLAN_NAME}`" in section
    assert "Plan a project, one question at a time." in section and "More text" not in section
    assert f"`/{gen.PLAN_NAME}`: start the planning interview" in section
    assert f"Under the managed profile: `/{gen.PLAN_NAME} <project>`: plan it; locked here" in section
    assert f"[`/{gen.PLAN_NAME}`](#{gen.PLAN_NAME})" in page


def test_a_planning_module_that_names_its_command_is_listed_by_that_name(monkeypatch):
    module = types.ModuleType(gen.PLAN_MODULE, "Plan in a session.")
    module.COMMAND = "/alr-plan-x"
    page = _slash_page_with(monkeypatch, module)
    assert "## `/alr-plan-x`" in page and "Plan in a session." in page


def test_the_planning_command_follows_whatever_the_code_defines():
    # passes with the module (a later merge adds the command) and without it (today)
    from alr_emit import kit

    page = gen.slash_page()
    present = importlib.util.find_spec(gen.PLAN_MODULE) is not None
    assert (gen.plan_command() is not None) is present
    if present:
        name = gen.plan_command()[0]
        assert f"## `/{name}`" in page
    else:
        assert ("## `/" + gen.PLAN_NAME + "`" in page) is (gen.PLAN_NAME in kit.INSTALLED_COMMANDS)


def test_a_broken_planning_module_is_not_hidden(monkeypatch):
    def boom(name, *args, **kwargs):
        if name == gen.PLAN_MODULE:
            raise ModuleNotFoundError("No module named 'missing_dependency'", name="missing_dependency")
        return real(name, *args, **kwargs)

    real = importlib.import_module
    monkeypatch.setattr(gen.importlib, "import_module", boom)
    with pytest.raises(ModuleNotFoundError):
        gen.plan_command()


# ----------------------------------------------------------------- config-keys.md

def _toml(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return "[" + ", ".join(_toml(v) for v in value) + "]"
    if isinstance(value, str):
        return '"' + value + '"'
    return str(value)


def test_every_configuration_key_appears_with_its_default_variable_and_scope():
    from alr_emit import config

    page = _pages()["config-keys.md"]
    assert config.DEFAULTS
    for key, default in config.DEFAULTS.items():
        section = _section(page, "key-" + key.replace("_", "-"))
        assert f"## `{key}`" in section
        assert f"- Default: `{_toml(default)}`" in section, key
        env = config.ENV_KEYS.get(key)
        assert (f"[`{env}`]" in section) if env else ("- Environment variable: none" in section), key
        only = key in config.PROVISIONED_ONLY and key not in config.MANAGED_CHECKS
        assert f"on every profile: {'yes' if only else 'no'}" in section, key
        if key in config.MANAGED_CHECKS:
            assert "under the managed profile" not in section, key
        else:
            assert (f"under the managed profile: {'yes' if key in config.MANAGED_PROVISIONED_ONLY else 'no'}"
                    in section), key
        assert f"for one session: {'yes' if key in config.SESSION_SETTABLE else 'no'}" in section, key


def test_a_key_the_managed_profile_decides_alone_is_described_once_not_contradicted():
    from alr_emit import config

    page = _pages()["config-keys.md"]
    assert config.MANAGED_CHECKS == ("tag_checks", "work_types", "clients", "cost_centers")
    for key in config.MANAGED_CHECKS:
        section = _section(page, "key-" + key.replace("_", "-"))
        assert section.count("the managed profile's provisioned configuration decides alone") == 1
        assert "under the managed profile: no" not in section, key


def test_every_comment_in_the_defaults_table_reaches_the_page():
    from alr_emit import config

    source = Path(config.__file__).read_text(encoding="utf-8")
    node = next(n for n in ast.parse(source).body
                if isinstance(n, (ast.Assign, ast.AnnAssign))
                and "DEFAULTS" in [t.id for t in (n.targets if isinstance(n, ast.Assign) else [n.target])
                                   if isinstance(t, ast.Name)])
    comments = [tok.string.lstrip("#").strip()
                for tok in tokenize.generate_tokens(io.StringIO(source).readline)
                if tok.type == tokenize.COMMENT and node.lineno <= tok.start[0] <= node.end_lineno]
    assert comments
    page = _plain(_pages()["config-keys.md"]).replace("`", "")
    for comment in comments:
        assert _folded(comment).replace("`", "") in page, comment



def test_the_page_says_what_a_project_file_may_do_to_work_types_and_tag_checks():
    """A trusted project file ADDS to work_types and TIGHTENS tag_checks on the personal
    profile; the managed profile refuses both. The page says that, not "provisioned only"."""
    for key, verb, tail in (("work_types", "ADD", "refuses a project file's work_types"),
                            ("tag_checks", "TIGHTEN", "refuses a project file's tag_checks")):
        section = _plain(_section(_pages()["config-keys.md"], "key-" + key.replace("_", "-")))
        text = section.replace("`", "")
        assert "a trusted project file may" in text, key
        assert verb in text and "personal profile" in text, key
        assert tail in text, key
        assert "Provisioned (user) config only" not in text, key


def test_a_key_a_project_file_may_add_to_is_not_printed_provisioned_only_on_every_profile():
    """work_types, clients, cost_centers and tag_checks: a trusted project file may add to or
    tighten them on the personal profile, so the page never says "on every profile: yes"."""
    from alr_emit import config

    page = _pages()["config-keys.md"]
    for key in config.MANAGED_CHECKS:
        section = _plain(_section(page, "key-" + key.replace("_", "-")))
        assert "on every profile: no" in section, key
        assert "A trusted project file may add to or tighten it on the personal profile" in section, key
        assert "on every profile: yes" not in section, key
    for key, verb in (("clients", "ADD"), ("cost_centers", "ADD")):
        text = _plain(_section(page, "key-" + key.replace("_", "-"))).replace("`", "")
        assert verb in text and "personal profile" in text, key
        assert f"refuses a project file's {key}" in text, key
        assert "Provisioned (user) config only" not in text, key

def test_the_list_key_comments_name_every_form_that_adds_a_tag():
    """The clients, cost_centers and work_types comments (and so the generated page) name
    every form that adds a tag, not ``/alr-tag`` alone, and a plan's import check."""
    page = _pages()["config-keys.md"]
    for key in ("clients", "cost_centers", "work_types"):
        text = _plain(_section(page, "key-" + key.replace("_", "-"))).replace("`", "")
        for form in ("/alr-tag add", "/alr-tag move", "a plain alr tag", "alr tag --move",
                     "plan's import check"):
            assert form in " ".join(text.split()), (key, form)
        # the four forms are a list (serial comma), and the singular subject takes "checks"
        assert "a plain alr tag, and alr tag --move" in " ".join(text.split()), key
        assert "check a value" not in " ".join(text.split()), key


def test_the_log_dir_default_is_named_as_the_openalr_home():
    text = " ".join(_plain(_section(_pages()["config-keys.md"], "key-log-dir")).split())
    assert "OpenALR home" in text
    assert "earlier releases" not in text

# ----------------------------------------------------------------- environment.md

def _package_dir() -> Path:
    import alr_emit

    return Path(alr_emit.__file__).parent


@functools.cache
def _walk():
    return gen.env_walk(_package_dir())


def _env_section(page: str, name: str) -> str:
    return _section(page, "env-" + re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-"))


# Every variable the package reads, as reviewed against the code. The drift test fails
# when the walk finds a read of a variable this set lacks (or this set names one the
# package no longer reads): check the new variable's group and its line on the page,
# then add it here.
REVIEWED_VARIABLES = frozenset({
    "ALR_CREDENTIAL_ID", "ALR_CREDENTIAL_KIND", "ALR_CREDENTIAL_LABEL", "ALR_DESTINATION",
    "ALR_EMIT_AGENT_ID", "ALR_EMIT_COST_ALLOCATION", "ALR_EMIT_COST_BASIS", "ALR_EMIT_HARNESS_VERSION",
    "ALR_EMIT_HERMES_TURN_TTL_S", "ALR_EMIT_HOME", "ALR_EMIT_LOCK_TIMEOUT_S", "ALR_EMIT_PRICES_DIR",
    "ALR_EMIT_PRICES_URL", "ALR_EMIT_PROBE_PLUGIN", "ALR_EMIT_PROJECT_DIR", "ALR_EMIT_SETTLE_S",
    "ALR_EMIT_SINK", "ALR_GRADER", "ALR_LOCAL_RATES", "ALR_LOG_DIR", "ALR_PLAN_FILE", "ALR_PRICE_BOOK_KEYS",
    "ALR_PRINCIPAL", "ALR_CLIENTS", "ALR_COST_CENTERS", "ALR_PROFILE", "ALR_PROJECT", "ALR_PROJECT_RATES_PAID", "ALR_PROJECTS", "ALR_PROVIDER",
    "ALR_RATES_FILE", "ALR_RATES_SHA256", "ALR_RECORD_FILE_MODE", "ALR_REPO_SETTINGS",
    "ALR_SEND_TOKEN", "ALR_TAG_CHECKS",
    "ALR_TAGGER", "ALR_TAGS", "ALR_TASK_CLASS", "ALR_TRANSMIT", "ALR_WORK_TYPES",
    "CLAUDE_CODE_ENABLE_TELEMETRY", "CLAUDE_CODE_USE_*", "CLAUDE_CONFIG_DIR", "OTEL_*", "GROK_HOME", "GROK_HOOK_EVENT", "GROK_SESSION_ID", "HERMES_HOME",
    "HOME", "LOCALAPPDATA", "PATH", "TZ", "USERPROFILE", "XDG_CONFIG_HOME", "XDG_STATE_HOME",
})

# The variables a review of every read found missing from an earlier page, with the
# group each belongs to; the family is listed by its prefix.
ONCE_MISSING = {
    "ALR_GRADER": "alr", "ALR_TAGGER": "alr", "ALR_PROFILE": "alr", "ALR_EMIT_PROBE_PLUGIN": "alr",
    "GROK_HOOK_EVENT": "harness", "GROK_SESSION_ID": "harness", "HERMES_HOME": "harness",
    "CLAUDE_CODE_USE_*": "harness",
    "HOME": "system", "USERPROFILE": "system", "XDG_CONFIG_HOME": "system", "XDG_STATE_HOME": "system",
    "TZ": "system", "PATH": "system", "LOCALAPPDATA": "system",
}


def _walked_names() -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for read in _walk().reads:
        for name in read.names:
            found.setdefault(name, []).append(f"{read.module}:{read.line}")
    return found


def test_every_environment_read_resolves_to_its_variables():
    unresolved = [f"{r.module}:{r.line} in {r.function or '<module>'}: {r.code}" for r in _walk().unresolved]
    assert unresolved == [], ("environment reads whose variable the walk cannot resolve and "
                              "COMPUTED_READS does not cover: " + "; ".join(unresolved))


def test_every_computed_read_entry_matches_a_read_in_the_code():
    reads = {(r.module, r.function, r.code) for r in _walk().reads}
    stale = sorted(key for key in gen.COMPUTED_READS if key not in reads)
    assert stale == [], f"COMPUTED_READS entries no read in the code matches: {stale}"


def test_the_walk_finds_no_variable_the_reviewed_list_lacks():
    found = _walked_names()
    new = sorted(f"{name} (read at {', '.join(where)})" for name, where in found.items()
                 if name not in REVIEWED_VARIABLES)
    assert new == [], "the package reads variables the reviewed list lacks: " + "; ".join(new)
    gone = sorted(REVIEWED_VARIABLES - set(found))
    assert gone == [], f"the reviewed list names variables the package no longer reads: {gone}"


def test_every_read_variable_is_on_the_page_in_its_group():
    page = _pages()["environment.md"]
    order = [gid for gid, _, _ in gen.ENV_GROUPS] + ["other"]
    for name in _walked_names():
        group = gen.env_group(name)
        assert f"### `{name}`" in _env_section(page, name), name
        assert f"[`{name}`](#" in _section(page, f"vars-{group}"), name
        start = page.index(f'<a id="vars-{group}"></a>')
        end = page.index(f'<a id="vars-{order[order.index(group) + 1]}"></a>')
        assert start < page.index(f"### `{name}`") < end, name


def test_each_variable_names_exactly_the_modules_that_read_it_sorted():
    page = _pages()["environment.md"]
    readers: dict[str, set[str]] = {}
    for read in _walk().reads:
        for name in read.names:
            readers.setdefault(name, set()).add(read.module)
    for name, modules in readers.items():
        expected = "- Read by: " + ", ".join(f"`{m}`" for m in sorted(modules))
        lines = [line for line in _env_section(page, name).splitlines() if line.startswith("- Read by: ")]
        assert lines == [expected], name
    # a module that only defines or re-exports the name is not a reader
    assert readers["ALR_EMIT_SINK"] >= {"alr_emit.config", "alr_emit.kit", "alr_emit.sink"}
    # one reader: the emit-time path builds its layers with commands.lower_layers
    assert readers["ALR_TAGS"] >= {"alr_emit.commands"} and "alr_emit.tags" not in readers["ALR_TAGS"]
    assert "alr_emit.tags" not in readers["ALR_EMIT_HOME"]


def test_the_once_missing_variables_and_the_family_are_on_the_page_in_their_groups():
    page = _pages()["environment.md"]
    for name, group in ONCE_MISSING.items():
        assert gen.env_group(name) == group, name
        assert f"### `{name}`" in _env_section(page, name), name
    family = _env_section(page, "CLAUDE_CODE_USE_*")
    assert "starts with `CLAUDE_CODE_USE_`" in family
    assert "`CLAUDE_CODE_USE_BEDROCK`" in family and "`CLAUDE_CODE_USE_VERTEX`" in family


def test_a_variable_no_group_holds_fails_the_run():
    with pytest.raises(ValueError, match="QA_UNGROUPED"):
        gen.env_group("QA_UNGROUPED")


def test_the_configuration_keys_variables_link_their_keys():
    from alr_emit import config

    page = _pages()["environment.md"]
    assert config.ENV_KEYS
    for key, value in config.ENV_KEYS.items():
        section = _env_section(page, value)
        assert f"configuration key [`{key}`](config-keys.md#key-{key.replace('_', '-')})" in section


def _string_constants(package: Path) -> set[tuple[str, str, str]]:
    """Every module-level ENV_* or *_ENV name that holds a string, as (module, name, value)."""
    found = set()
    for path in sorted(package.rglob("*.py")):
        parts = path.relative_to(package.parent).with_suffix("").parts
        module = ".".join(parts[:-1] if parts[-1] == "__init__" else parts)
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if (isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
                    and re.fullmatch(r"ENV_[A-Z0-9_]+|[A-Z0-9_]+_ENV", node.targets[0].id)
                    and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)):
                found.add((module, node.targets[0].id, node.value.value))
    return found


def test_every_variable_name_constant_is_a_variable_the_package_reads():
    constants = _string_constants(_package_dir())
    assert ("alr_emit.kit", "PROBE_PLUGIN_ENV", "ALR_EMIT_PROBE_PLUGIN") in constants
    names = _walked_names()
    # otel.ENV_FILE holds a file name ("otel.env"), not a variable name; its own name only
    # matches the ENV_* shape. Exactly that constant is left out, nothing wider.
    not_variables = {("alr_emit.otel", "ENV_FILE", "otel.env")}
    unread = sorted(f"{m}.{c} = {v!r}" for m, c, v in constants if v not in names and (m, c, v) not in not_variables)
    assert unread == [], f"variable-name constants no resolved read uses: {unread}"


def test_the_copies_of_the_whole_environment_and_the_standard_library_are_named():
    page = _pages()["environment.md"]
    other = _section(page, "vars-other")
    copiers = sorted({m for m, _, _ in _walk().copies})
    assert {"alr_emit.dashboard.builder", "alr_emit.kit", "alr_emit.viewer.cli"} <= set(copiers)
    assert "copies the whole environment" in other
    for module in copiers:
        assert f"`{module}`" in other, module
    assert "`getpass.getuser()`" in other and "`Path.home()`" in other


def _plant_package(tmp_path: Path, files: dict[str, str]) -> Path:
    package = tmp_path / "alr_emit"
    for name, text in {"__init__.py": "", **files}.items():
        (package / name).parent.mkdir(parents=True, exist_ok=True)
        (package / name).write_text(text, encoding="utf-8")
    return package


def test_the_walk_reads_every_form_and_resolves_literals_constants_and_imports(tmp_path):
    package = _plant_package(tmp_path, {
        "names.py": 'ENV_A = "ALR_A"\nB_ENV = "ALR_B"\nC = "ALR_C"\nALIAS = ENV_A\n',
        "sub/__init__.py": "",
        "sub/reader.py": (
            "import os\n"
            "from .. import names as nm\n"
            "from ..names import B_ENV, C, ALIAS\n"
            "\n"
            "def _env(env):\n"
            "    return os.environ if env is None else env\n"
            "\n"
            "def f(env=None, ctx=None):\n"
            "    os.environ.get('ALR_LIT')\n"
            "    os.environ['ALR_SUB']\n"
            "    'ALR_IN' in os.environ\n"
            "    os.getenv('ALR_GETENV')\n"
            "    (os.environ if env is None else env).get(nm.ENV_A)\n"
            "    env.get(B_ENV)\n"
            "    _env(env).get(C)\n"
            "    mine = dict(os.environ)\n"
            "    mine.get(ALIAS)\n"
            "    ctx.env.pop('ALR_POP', None)\n"
            "    os.environ['ALR_WRITTEN'] = 'x'\n"
            "\n"
            "def g(variable, env):\n"
            "    return env.get(variable), env.items()\n"
        ),
    })
    walk = gen.env_walk(package)
    got = {(r.module, r.code): (r.names, r.constants) for r in walk.reads}
    m = "alr_emit.sub.reader"
    assert got == {
        (m, "os.environ.get('ALR_LIT')"): (("ALR_LIT",), ()),
        (m, "os.environ['ALR_SUB']"): (("ALR_SUB",), ()),
        (m, "'ALR_IN' in os.environ"): (("ALR_IN",), ()),
        (m, "os.getenv('ALR_GETENV')"): (("ALR_GETENV",), ()),
        (m, "(os.environ if env is None else env).get(nm.ENV_A)"): (("ALR_A",), (("alr_emit.names", "ENV_A"),)),
        (m, "env.get(B_ENV)"): (("ALR_B",), (("alr_emit.names", "B_ENV"),)),
        (m, "_env(env).get(C)"): (("ALR_C",), (("alr_emit.names", "C"),)),
        (m, "mine.get(ALIAS)"): (("ALR_A",), (("alr_emit.names", "ALIAS"), ("alr_emit.names", "ENV_A"))),
        (m, "ctx.env.pop('ALR_POP', None)"): (("ALR_POP",), ()),
        (m, "env.get(variable)"): ((), ()),
        (m, "env.items()"): ((), ()),
    }
    assert [(r.function, r.code) for r in walk.unresolved] == [("g", "env.get(variable)"), ("g", "env.items()")]
    assert walk.copies == [(m, 16, "dict(os.environ)")]


def test_the_walk_resolves_a_name_imported_inside_the_reading_function(tmp_path):
    package = _plant_package(tmp_path, {
        "names.py": 'ENV_D = "ALR_D"\nENV_E = "ALR_E"\nSHADOW = "ALR_MODULE"\n',
        "reader.py": (
            "import os\n"
            "\n"
            "SHADOW = 'ALR_OWN'\n"
            "\n"
            "def f():\n"
            "    from alr_emit.names import ENV_D\n"
            "    os.environ.get(ENV_D, '')\n"
            "\n"
            "    def inner():\n"
            "        return os.environ.get(ENV_D)\n"
            "    return inner\n"
            "\n"
            "def g():\n"
            "    if True:\n"
            "        from .names import ENV_E as E, SHADOW\n"
            "        from . import names\n"
            "    os.environ[E]\n"
            "    os.environ.get(SHADOW)\n"
            "    os.getenv(names.ENV_D)\n"
            "\n"
            "def h():\n"
            "    os.environ.get(SHADOW)\n"
        ),
    })
    walk = gen.env_walk(package)
    got = {(r.function, r.code): (r.names, r.constants) for r in walk.reads}
    assert got == {
        ("f", "os.environ.get(ENV_D, '')"): (("ALR_D",), (("alr_emit.names", "ENV_D"),)),
        ("f.inner", "os.environ.get(ENV_D)"): (("ALR_D",), (("alr_emit.names", "ENV_D"),)),
        ("g", "os.environ[E]"): (("ALR_E",), (("alr_emit.names", "ENV_E"),)),
        ("g", "os.environ.get(SHADOW)"): (("ALR_MODULE",), (("alr_emit.names", "SHADOW"),)),
        ("g", "os.getenv(names.ENV_D)"): (("ALR_D",), (("alr_emit.names", "ENV_D"),)),
        ("h", "os.environ.get(SHADOW)"): (("ALR_OWN",), (("alr_emit.reader", "SHADOW"),)),
    }
    assert walk.unresolved == []


def test_a_function_import_does_not_reach_another_function_and_its_read_still_fails_the_run(
        tmp_path, monkeypatch):
    package = _plant_package(tmp_path, {
        "names.py": 'ENV_D = "ALR_D"\n',
        "reader.py": (
            "import os\n"
            "\n"
            "def f():\n"
            "    from alr_emit.names import ENV_D\n"
            "    return ENV_D\n"
            "\n"
            "def g():\n"
            "    from alr_emit.names import MISSING\n"
            "    os.environ.get(ENV_D)\n"
            "    os.environ.get(MISSING)\n"
            "\n"
            "class K:\n"
            "    from alr_emit.names import ENV_D\n"
            "\n"
            "    def m(self):\n"
            "        os.environ.get(ENV_D)\n"
        ),
    })
    walk = gen.env_walk(package)
    assert [(r.module, r.line, r.code) for r in walk.unresolved] == [
        ("alr_emit.reader", 9, "os.environ.get(ENV_D)"),
        ("alr_emit.reader", 10, "os.environ.get(MISSING)"),
        ("alr_emit.reader", 16, "os.environ.get(ENV_D)"),
    ]
    monkeypatch.setattr(gen, "env_walk", lambda package_dir, package=gen.PACKAGE: walk)
    with pytest.raises(ValueError, match=r"cannot be resolved: alr_emit\.reader:9 os\.environ\.get\(ENV_D\)"):
        gen.env_page()


def test_an_unresolved_read_in_the_package_fails_the_run(monkeypatch):
    real = gen.env_walk

    def with_a_parameter_read(package_dir, package=gen.PACKAGE):
        walk = real(package_dir, package)
        walk.reads.append(gen.EnvRead("alr_emit.qa", 7, "f", "env.get(name)"))
        return walk

    monkeypatch.setattr(gen, "env_walk", with_a_parameter_read)
    with pytest.raises(ValueError, match=r"alr_emit\.qa:7 env\.get\(name\)"):
        gen.env_page()


def _one_function(body: str) -> dict[str, str]:
    """A planted module ``alr_emit.reader`` whose function ``f`` starts on line 3."""
    return {"reader.py": "import os\n\ndef f(home, env=None, skip=None):\n" + body}


def _unparsed(code: str) -> str:
    """``code`` as this interpreter's ``ast.unparse`` spells it, the form the walk records.

    The spelling differs between Pythons: 3.10 writes a comprehension's tuple target as
    ``for (k, v) in``, later versions as ``for k, v in``.
    """
    return ast.unparse(ast.parse(code, mode="eval").body)


def test_a_copy_that_leaves_variables_out_by_name_is_a_copy_not_a_read(tmp_path):
    # the shape of ``alr check --home DIR``: the environment without one variable
    package = _plant_package(tmp_path, _one_function(
        "    env = {k: v for k, v in os.environ.items() if k != 'XDG_CONFIG_HOME'}\n"
        "    env['HOME'] = env['USERPROFILE'] = str(home)\n"
        "    return env\n"
    ))
    walk = gen.env_walk(package)
    assert walk.reads == []
    assert walk.copies == [
        ("alr_emit.reader", 4, _unparsed("{k: v for k, v in os.environ.items() if k != 'XDG_CONFIG_HOME'}"))]


@pytest.mark.parametrize("comprehension", [
    "{k: v for k, v in os.environ.items()}",
    "{name: value for name, value in env.items() if name not in ('ALR_X', 'ALR_Y')}",
    "{k: v for k, v in os.environ.items() if k != 'TZ' if not k == 'PATH'}",
    "{k: v for k, v in (os.environ if env is None else env).items() if k != 'TZ' and k != 'HOME' or k == ''}",
])
def test_each_copy_by_name_shape_is_a_copy(tmp_path, comprehension):
    package = _plant_package(tmp_path, _one_function(f"    return {comprehension}\n"))
    walk = gen.env_walk(package)
    assert walk.reads == []
    assert [(m, line) for m, line, _ in walk.copies] == [("alr_emit.reader", 4)]


@pytest.mark.parametrize("comprehension, scan", [
    ("{k: v.strip() for k, v in os.environ.items()}", "os.environ.items()"),
    ("{k: v for k, v in os.environ.items() if v}", "os.environ.items()"),
    ("{k: v for k, v in os.environ.items() if k != v}", "os.environ.items()"),
    ("{k.lower(): v for k, v in os.environ.items()}", "os.environ.items()"),
    ("{v: k for k, v in os.environ.items()}", "os.environ.items()"),
    ("{k: v for k, v in os.environ.items() for _ in (1, 2)}", "os.environ.items()"),
    ("{k: v for k, v in os.environ.items() if k != skip}", "os.environ.items()"),
    ("{k: v for k, v in os.environ.items() if k.startswith('ALR_')}", "os.environ.items()"),
    ("{k for k in os.environ.keys()}", "os.environ.keys()"),
    ("[(k, v) for k, v in os.environ.items()]", "os.environ.items()"),
])
def test_a_comprehension_that_is_not_a_copy_by_name_stays_an_unresolved_scan_and_fails_the_run(
        tmp_path, monkeypatch, comprehension, scan):
    package = _plant_package(tmp_path, _one_function(f"    return {comprehension}\n"))
    walk = gen.env_walk(package)
    assert walk.copies == []
    assert [(r.line, r.code, r.family) for r in walk.unresolved] == [(4, scan, "*")]
    monkeypatch.setattr(gen, "env_walk", lambda package_dir, package=gen.PACKAGE: walk)
    with pytest.raises(ValueError, match=r"cannot be resolved: alr_emit\.reader:4 " + re.escape(scan)):
        gen._package_walk()


def test_a_read_of_a_copy_by_name_is_still_a_read(tmp_path):
    package = _plant_package(tmp_path, {
        "names.py": 'ENV_Z = "ALR_Z"\n',
        **_one_function(
            "    from alr_emit.names import ENV_Z\n"
            "    mine = {k: v for k, v in os.environ.items() if k != 'TZ'}\n"
            "    mine['ALR_X']\n"
            "    mine.get(ENV_Z)\n"
            "    {k: v for k, v in os.environ.items() if k != 'TZ'}.get('ALR_Y')\n"
        ),
    })
    walk = gen.env_walk(package)
    got = {(r.line, r.code): r.names for r in walk.reads}
    assert got == {
        (6, "mine['ALR_X']"): ("ALR_X",),
        (7, "mine.get(ENV_Z)"): ("ALR_Z",),
        (8, _unparsed("{k: v for k, v in os.environ.items() if k != 'TZ'}.get('ALR_Y')")): ("ALR_Y",),
    }
    assert [line for _, line, _ in walk.copies] == [5, 8]


def test_the_package_copy_by_name_in_the_viewer_is_a_copy():
    walk = _walk()
    cli = "alr_emit.viewer.cli"
    copy = _unparsed('{k: v for k, v in os.environ.items() if k != "XDG_CONFIG_HOME"}')
    assert any(m == cli and code == copy for m, _, code in walk.copies)
    assert not [r for r in walk.reads if r.module == cli and r.code == "os.environ.items()"]


# ----------------------------------------------------------------- --out and --check

def _write(out: Path) -> None:
    assert gen.main(["--out", str(out)], out=io.StringIO()) == 0


def test_check_passes_on_fresh_output(tmp_path):
    _write(tmp_path / "pages")
    buf = io.StringIO()
    assert gen.main(["--check", str(tmp_path / "pages")], out=buf) == 0
    assert "up to date" in buf.getvalue()
    assert sorted(p.name for p in (tmp_path / "pages").iterdir()) == sorted(gen.PAGES)


@pytest.mark.parametrize("name", sorted(gen.PAGES))
def test_check_fails_naming_the_page_when_one_byte_changes(tmp_path, name):
    out = tmp_path / "pages"
    _write(out)
    path = out / name
    data = bytearray(path.read_bytes())
    middle = len(data) // 2
    data[middle] = ord("#") if data[middle] != ord("#") else ord("=")
    path.write_bytes(bytes(data))
    buf = io.StringIO()
    assert gen.main(["--check", str(out)], out=buf) == 1
    assert buf.getvalue().splitlines() == [f"differs: {name} (regenerate with --out)"]


def test_check_fails_naming_a_missing_page(tmp_path):
    out = tmp_path / "pages"
    _write(out)
    (out / "environment.md").unlink()
    buf = io.StringIO()
    assert gen.main(["--check", str(out)], out=buf) == 1
    assert "differs: environment.md" in buf.getvalue()


def test_check_fails_naming_a_stray_file_the_generator_would_not_write(tmp_path):
    out = tmp_path / "pages"
    _write(out)
    (out / "retired.md").write_text("an old page\n", encoding="ascii")
    (out / "notes").mkdir()
    buf = io.StringIO()
    assert gen.main(["--check", str(out)], out=buf) == 1
    assert buf.getvalue().splitlines() == [
        "stray: notes (not a page the generator writes; remove it)",
        "stray: retired.md (not a page the generator writes; remove it)",
    ]


def test_check_names_both_a_differing_page_and_a_stray_file(tmp_path):
    out = tmp_path / "pages"
    _write(out)
    (out / "cli.md").write_bytes(b"stale\n")
    (out / "old.md").write_bytes(b"old\n")
    buf = io.StringIO()
    assert gen.main(["--check", str(out)], out=buf) == 1
    assert buf.getvalue().splitlines() == ["differs: cli.md (regenerate with --out)",
                                           "stray: old.md (not a page the generator writes; remove it)"]


def test_one_of_out_or_check_is_required():
    with pytest.raises(SystemExit) as stop:
        gen.main([])  # one of --out or --check is required
    assert stop.value.code == 2


# ----------------------------------------------------------------- determinism

def test_output_is_identical_across_runs_homes_and_working_directories(tmp_path, monkeypatch):
    runs = []
    for n, columns in ((1, "200"), (2, "40")):
        home = tmp_path / f"home{n}"
        cwd = tmp_path / f"cwd{n}"
        home.mkdir()
        cwd.mkdir()
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
        monkeypatch.setenv("COLUMNS", columns)
        monkeypatch.chdir(cwd)
        out = tmp_path / f"out{n}"
        _write(out)
        runs.append({p.name: p.read_bytes() for p in out.iterdir()})
    assert runs[0] == runs[1]
    assert gen.pages() == gen.pages()


def test_no_page_names_a_path_of_the_machine_or_a_time(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name, text in gen.pages().items():
        for path in {str(ROOT), str(Path.home()), str(tmp_path), os.getcwd(), sys.prefix}:
            assert path not in text, (name, path)
        assert not re.search(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}", text), name


def test_the_generator_starts_no_process(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError(f"the generator started a process: {args!r}")

    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr(os, "system", refuse)
    for name in ("posix_spawn", "posix_spawnp", "execv", "execve", "fork"):
        if hasattr(os, name):
            monkeypatch.setattr(os, name, refuse)
    assert sorted(gen.pages()) == sorted(gen.PAGES)


# ----------------------------------------------------------------- the pages' vocabulary

# A prerelease name such as rc-0.1a: it means nothing to a reader of the site.
RELEASE_LABEL = re.compile(r"(?<![\w.-])rc-\d+\.\d+[a-z]\b")


def _label_lines(lines) -> list[int]:
    import test_no_internal_labels as labels

    return [n for _, n, line in lines
            if any(p.search(line) for p in (labels.WORK_ID, labels.SLICE_WORD, labels.SLICE_LABEL, RELEASE_LABEL))
            or labels._is_label(line)]


def test_the_page_label_check_catches_a_release_label():
    assert _label_lines([("p", 1, "The default is rc-0.1a's record location.")]) == [1]
    assert _label_lines([("p", 1, "the variable (rc-0.1b)")]) == [1]
    assert _label_lines([("p", 1, "The default is the earlier releases' record location.")]) == []


def test_the_pages_carry_no_internal_labels():
    import test_no_internal_labels as labels

    for page, text in _pages().items():
        name = f"docs/reference/{page}"
        lines = [(name, n, line) for n, line in enumerate(text.splitlines(), 1)]
        for rule in sorted(labels.RULES):
            assert labels._hits(rule, lines) == [], (page, rule)
        bad = _label_lines(lines)
        assert bad == [], (page, [lines[n - 1][2] for n in bad])


def test_the_pages_have_no_leak_scan_hit(tmp_path):
    leak_scan = _load("leak_scan_for_reference_pages", ROOT / "tools" / "leak_scan.py")
    out = tmp_path / "pages"
    _write(out)
    report = leak_scan.scan([out], root=out)
    assert report.files == len(gen.PAGES)
    assert report.hits == []


# ----------------------------------------------------------------- how it is documented

def _folded_lines(text: str) -> str:
    return " ".join(text.split())


def test_the_readme_says_how_the_pages_are_made_and_checked():
    # the maintainer tools' README, not the PyPI page
    readme = (ROOT / "tools" / "README.md").read_text(encoding="utf-8")
    heading = "## Reference pages for the docs site (development tool)"
    assert readme.count(heading) == 1
    assert heading not in (ROOT / "MANUAL.md").read_text(encoding="utf-8")
    section = _folded_lines(readme.split(heading, 1)[1].split("\n## ", 1)[0])
    for page in gen.PAGES:
        assert f"`{page}`" in section, page
    assert "`python tools/gen_docs_reference.py --out DIR`" in section
    assert "`python tools/gen_docs_reference.py --check DIR` exits 1 and names each page" in section
    assert "`tests/test_gen_docs_reference.py`" in section


def test_the_tool_says_how_the_pages_are_made_and_checked():
    doc = _folded_lines(gen.__doc__)
    assert "How the pages are made and checked:" in doc
    assert "starts no process" in doc and "no timestamp and no path of the machine" in doc
    assert "regenerates the pages from the pinned alr-emit version with ``--check``" in doc


# ---- every environment-variable name in the package's source is on environment.md

# A string in the package's source shaped like a variable of one of the page's groups.
_ENV_NAME_LITERAL = re.compile(r"^(?:ALR_|CLAUDE_CODE_|CLAUDE_CONFIG_DIR$|GROK_|HERMES_|OTEL_)"
                               r"[A-Z0-9_]*$")
# Such strings that name no variable the package reads, each with the reason.
NOT_A_READ_VARIABLE = {
    "ALR_": "the prefix config.load_config builds the provisioned-only keys' names from",
    "ALR_DASHBOARD_DATA": "the dashboard page's JavaScript global, not an environment variable",
}


def _env_name_literals() -> dict[str, list[str]]:
    """Every string constant in the package's source shaped like a variable name, by a
    plain scan of the syntax tree, apart from the walk, with where it is."""
    found: dict[str, list[str]] = {}
    root = _package_dir()
    for path in sorted(root.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) \
                    and _ENV_NAME_LITERAL.match(node.value):
                found.setdefault(node.value, []).append(f"{path.relative_to(root)}:{node.lineno}")
    return found


def test_every_variable_name_in_the_source_is_read_by_the_walk_or_listed_as_no_read():
    """A cross-check the walk cannot satisfy by itself: a variable name the source holds
    (a module constant, a helper's argument, a literal) that the walk does not resolve to a
    read, and that is not listed above as no read, fails here, so a read the walk misses
    is caught however the name reaches it."""
    walked = _walked_names()
    families = tuple(name[:-1] for name in walked if name.endswith("*"))
    missed = sorted(f"{name} ({', '.join(where)})" for name, where in _env_name_literals().items()
                    if name not in walked and not name.startswith(families)
                    and name not in NOT_A_READ_VARIABLE)
    assert missed == [], ("variable names in the source the walk does not find read (resolve the "
                          "read, or list the name in NOT_A_READ_VARIABLE): " + "; ".join(missed))
    stale = sorted(n for n in NOT_A_READ_VARIABLE if n not in _env_name_literals() or n in walked)
    assert stale == [], f"NOT_A_READ_VARIABLE names a string the source no longer holds or reads: {stale}"


def test_the_list_file_and_claude_config_variables_are_on_the_page_with_their_comments():
    page = _pages()["environment.md"]
    for name, comment in (
            ("ALR_CLIENTS", "The client list file (CSV, alr-clients.csv) read when --clients "
                            "does not name one."),
            ("ALR_COST_CENTERS", "The cost-center list (alr-cost-centers.csv) read when "
                                 "--cost-centers names none."),
            ("CLAUDE_CONFIG_DIR", "The variable that moves Claude Code's user settings "
                                  "directory")):
        section = " ".join(_plain(_env_section(page, name)).split())
        assert f"### {name}" in section.replace("`", ""), name
        assert comment in section.replace("`", ""), (name, section)
