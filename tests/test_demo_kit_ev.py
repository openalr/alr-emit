"""The demo kit's earned-value steps (examples/demo/show.sh, steps 12 to 16), in-process.

./show.sh runs them through the ``alr`` command. Here the same argument lists go to the
CLI's entry function, ``alr_emit.viewer.cli.main``, in a demo directory laid out as
./setup.sh and seed_corpus.sh leave it: the sample corpus mined in-process by the Claude
Code emitter's own entry function, then the demo plan's records. Nothing is spawned.
A static check pins that ./show.sh runs exactly these commands, in this order.

The run day never comes from the wall clock: the plan's dates come from the kit's
helper with an explicit day, and "now" is frozen through the CLI's own clocks
(``plan_cli.now`` for issued_at and accepted_at, ``ev``'s default as-of, the
dashboard's ``generated_at``).
"""

from __future__ import annotations

import io
import json
import re
import shlex
import shutil
import types
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from alr_emit.adapters import claude_code
from alr_emit.dashboard import builder, site
from alr_emit.projects import visible
from alr_emit.sink import resolve_sink_path
from alr_emit.viewer import accept_cli, cli, ev, plan_cli

ROOT = Path(__file__).resolve().parent.parent
DEMO = ROOT / "examples" / "demo"
FIXTURES = ROOT / "fixtures" / "claude-code"
SHOW = DEMO / "./show.sh"

# The values ./show.sh's variables hold in the earned-value steps.
SHOW_VARS = {"PLAN_PROJECT": "demo-app", "PLAN_FILE": "out/plan.json",
             "RECORDS": "alr-home/records.jsonl", "DEMO_AGENT": "demo-dev"}
# Steps 12 to 16: what each runs, in order. ("helper",) is the plan dated off screen.
EV_STEPS = [
    (12, [("helper",),
          ["plan", "new", "--project", "demo-app", "--basis", "metered", "--from", "out/plan.json",
           "--by", "demo-dev", "--file", "alr-home/records.jsonl"]]),
    (13, [["summary", "--tz", "utc", "--by", "task"]]),
    (14, [["accept", "--project", "demo-app", "--task", "demo-app:design", "--grade", "4",
           "--by", "demo-dev", "--file", "alr-home/records.jsonl"]]),
    (15, [["ev", "--project", "demo-app"]]),
    (16, [["dashboard", "--redact", "--tz", "utc", "--out", "out/dashboard"]]),
]
HELPER_CALL = 'python -I "$HERE/dated_plan.py" "$HERE/plan.json" "$PLAN_FILE"'


def _helper():
    """examples/demo/dated_plan.py as a module, compiled from its text (no bytecode file
    is written into the kit)."""
    path = DEMO / "dated_plan.py"
    module = types.ModuleType("dated_plan")
    module.__file__ = str(path)
    exec(compile(path.read_text("utf-8"), str(path), "exec"), module.__dict__)  # noqa: S102
    return module


# ------------------------------------------------------------------ ./show.sh, read as text

def _function(text: str, name: str) -> str:
    match = re.search(rf"(?ms)^{name}\(\) \{{\n(.*?)^\}}", text)
    assert match, f"./show.sh defines no {name}()"
    return match.group(1)


def _arms(text: str) -> dict[int, str]:
    """step()'s case arms: step number -> its body, continuation lines joined."""
    body = _function(text, "step").replace("\\\n", " ")
    return {int(m.group(1)): m.group(2)
            for m in re.finditer(r"(?ms)^\s+(\d+)\)(.*?);;", body)}


def _actions(body: str, text: str) -> list:
    """What an arm runs: each `run alr ...` as its argument list (./show.sh's variables
    filled in), the dashboard() it calls expanded, and ("helper",) for dated_plan()."""
    out: list = []
    for statement in re.split(r"[;\n]", body):
        statement = statement.strip()
        if not statement or statement.startswith("caption "):
            continue
        if statement == "dated_plan":
            out.append(("helper",))
        elif statement == "dashboard":
            out += _actions(_function(text, "dashboard"), text)
        elif statement.startswith("run alr "):
            filled = re.sub(r"\$\{?(\w+)\}?", lambda m: SHOW_VARS[m.group(1)], statement)
            out.append(shlex.split(filled)[2:])
        elif statement.startswith(("mkdir ", "rm ")):
            continue
        else:
            raise AssertionError(f"./show.sh runs something this check does not know: {statement}")
    return out


def test_show_sh_runs_exactly_the_earned_value_steps_in_order():
    text = SHOW.read_text("utf-8")
    arms = _arms(text)
    assert sorted(arms) == list(range(1, 17)), sorted(arms)
    assert [(n, _actions(arms[n], text)) for n in range(12, 17)] == EV_STEPS
    # The plan is dated off screen by the kit's helper, into the plan file step 12 reads.
    helper = _function(text, "dated_plan")
    assert [line.strip() for line in helper.splitlines() if line.strip()] == [
        "mkdir -p out", HELPER_CALL]
    # seed_corpus.sh adds the plan's records after the mined corpus, before its check,
    # as _seed does here.
    seed = (DEMO / "seed_corpus.sh").read_text("utf-8")
    added = seed.index('cat "$HERE/plan_records.jsonl" >> "$ALR_EMIT_SINK"\n')
    assert seed.index("backfill \"$CORPUS\"\n") < added < seed.index('alr check --home "$HOME"')
    # Every step has a caption, and the earned-value steps come after the eleven before.
    captions = re.search(r"(?ms)^CAPTIONS=\(\n(.*?)^\)", text).group(1)
    assert len(re.findall(r'(?m)^\s+"', captions)) == 17       # "" then one per step


# ------------------------------------------------------------------ the helper

def test_the_helper_dates_the_plan_around_the_run_day():
    helper = _helper()
    plan = json.loads((DEMO / "plan.json").read_text("utf-8"))
    day = date(2026, 6, 15)
    dated = helper.dated(plan, day)
    spans = {t["task"]: (t.get("planned_start"), t.get("planned_finish")) for t in dated["tasks"]}
    iso = [(day + timedelta(days=n)).isoformat() for n in range(-3, 3)]
    assert spans == {"demo-app:design": (iso[0], iso[1]),       # ended two days ago
                     "demo-app:build": (iso[2], iso[4]),        # spans the run day
                     "demo-app:review": (iso[5], iso[5])}       # two days ahead
    # Only the dates move: the shipped file itself is dated around the anchor day.
    assert helper.dated(plan, helper.ANCHOR) == plan
    assert [{k: v for k, v in t.items() if not k.startswith("planned_")} for t in dated["tasks"]] \
        == [{k: v for k, v in t.items() if not k.startswith("planned_")} for t in plan["tasks"]]


@pytest.mark.parametrize("instant, day", [
    ("2026-06-15T23:59:59+00:00", "2026-06-15"),
    ("2026-06-16T00:00:00+00:00", "2026-06-16"),
    ("2026-06-15T19:30:00-05:00", "2026-06-16"),     # evening west of UTC: already tomorrow
    ("2026-06-16T08:30:00+09:00", "2026-06-15"),     # morning east of UTC: still yesterday
])
def test_the_run_day_is_the_utc_day(instant, day):
    assert _helper().run_day(datetime.fromisoformat(instant)) == date.fromisoformat(day)


# ------------------------------------------------------------------ the steps, in-process

def _seed(demo: Path) -> Path:
    """The demo directory as ./setup.sh and seed_corpus.sh leave it, without spawning."""
    sink = demo / "alr-home" / "records.jsonl"
    for sub in ("home", "alr-home", "corpus"):
        (demo / sub).mkdir(parents=True)
    sink.write_bytes(b"")
    sources = [FIXTURES / "multi-turn" / "demo-project", FIXTURES / "subagent-layout" / "demo-project"]
    for n, src in enumerate(sources, 1):
        shutil.copytree(src, demo / "corpus" / f"project-{n}")
    assert claude_code.main(["--agent-id", "demo-dev", "--sink", str(sink), "backfill",
                             str(demo / "corpus")]) == 0
    with sink.open("ab") as fh:
        fh.write((DEMO / "plan_records.jsonl").read_bytes())
    return sink


@pytest.fixture
def demo(tmp_path, monkeypatch):
    demo = tmp_path / "demo"
    sink = demo / "alr-home" / "records.jsonl"
    for name, value in {"HOME": demo / "home", "ALR_EMIT_HOME": demo / "alr-home",
                        "ALR_EMIT_SINK": sink, "XDG_CONFIG_HOME": demo / "home" / ".config",
                        "XDG_STATE_HOME": demo / "home" / ".local" / "state",
                        "XDG_DATA_HOME": demo / "home" / ".local" / "share",
                        "XDG_CACHE_HOME": demo / "home" / ".cache"}.items():
        monkeypatch.setenv(name, str(value))
    for name in ("ALR_PRINCIPAL", "ALR_EMIT_PRICES_DIR", "ALR_PROFILE", "ALR_LOG_DIR"):
        monkeypatch.delenv(name, raising=False)
    assert _seed(demo) == sink
    monkeypatch.chdir(demo)
    return demo


def _freeze(monkeypatch, moment: datetime) -> None:
    """``moment`` is "now" for every clock the steps read."""
    stamp = moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    monkeypatch.setattr(plan_cli, "now", lambda: stamp)
    monkeypatch.setattr(accept_cli, "now", lambda: stamp)
    monkeypatch.setattr(builder, "generated_at", lambda: moment.isoformat(timespec="seconds"))

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment if tz is None else moment.astimezone(tz)

    monkeypatch.setattr(ev, "datetime", Frozen)


def run_ev_steps(demo: Path, monkeypatch, moment: datetime) -> list[str]:
    """Steps 12 to 16 on the demo directory as of ``moment``; each step's output."""
    _freeze(monkeypatch, moment)
    helper = _helper()
    said = []
    for _, actions in EV_STEPS:
        for action in actions:
            if action == ("helper",):
                (demo / "out").mkdir(exist_ok=True)
                day = helper.run_day(moment)
                assert helper.main([str(DEMO / "plan.json"), SHOW_VARS["PLAN_FILE"],
                                    "--day", day.isoformat()]) == 0
                continue
            argv = list(action)
            if argv[0] == "dashboard":
                # The same directory, named absolutely: the tests' home guard cannot
                # place the relative os.open the site writer makes.
                argv[argv.index("--out") + 1] = str(demo / argv[argv.index("--out") + 1])
            out = io.StringIO()
            code = cli.main(argv, out=out)
            assert code == 0, (action, out.getvalue())
            said.append(out.getvalue())
    return said


def _ev_json(moment: datetime) -> dict:
    out = io.StringIO()
    as_of = moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert cli.main(["ev", "--json", "--project", "demo-app", "--as-of", as_of], out=out) == 0
    return json.loads(out.getvalue())


@pytest.mark.parametrize("moment", [
    "2026-06-15T12:00:00+00:00",
    "2026-06-15T23:59:59+00:00",          # the last second of a UTC day
    "2026-06-16T00:00:01+00:00",          # the first of the next
    "2026-06-15T19:30:00-05:00",          # a local evening that is already tomorrow in UTC
])
def test_the_kit_corpus_resolves_to_earned_value_on_the_run_day(demo, monkeypatch, moment):
    moment = datetime.fromisoformat(moment)
    said = run_ev_steps(demo, monkeypatch, moment)
    stamp = moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    # The record file as plan new names it: the --file path rendered the way the
    # sink holds it, with this platform's own separator.
    records = visible(resolve_sink_path(SHOW_VARS["RECORDS"]))
    assert said[0] == ("wrote plan demo-app (metered) version 1: 3 tasks, budget $18.00 "
                       f"metered, issued by demo-dev at {stamp}, to {records}\n")
    assert "demo-app:design" in said[1] and "demo-app:build" in said[1]
    assert said[2].startswith("accepted demo-app:design")
    assert "plan demo-app (metered): version 1 in force" in said[3]
    [plan] = _ev_json(moment)["plans"]
    assert plan["status"] == "in_force"
    assert Decimal(plan["bac"]) == Decimal(18)
    assert Decimal(plan["ev"]) == Decimal(6)                 # the accepted design task
    assert Decimal(plan["ac"]["cost_usd"]) == Decimal("7.80") and not plan["ac"]["lower_bound"]
    assert Decimal(6) < Decimal(plan["pv"]) < Decimal(18)    # design done, build under way
    assert plan["cpi"] != ev.UNDEFINED and plan["spi"] != ev.UNDEFINED
    assert {t["task"]: Decimal(t["ac"]["cost_usd"]) for t in plan["tasks"]} == {
        "demo-app:design": Decimal("4.8"), "demo-app:build": Decimal("3"),
        "demo-app:review": Decimal(0)}


def test_the_seeded_record_file_reads_cleanly_with_the_plan_records(demo):
    """seed_corpus.sh's and ./show.sh step 2's `alr check`: the plan's records are valid
    records by demo-dev, metered, each with one project: and one task: of the plan."""
    out = io.StringIO()
    assert cli.main(["check", "--home", str(demo / "home")], out=out) == 0, out.getvalue()
    plan_tasks = {t["task"] for t in json.loads((DEMO / "plan.json").read_text("utf-8"))["tasks"]}
    for line in (DEMO / "plan_records.jsonl").read_text("utf-8").splitlines():
        record = json.loads(line)
        assert (record["agent_id"], record["cost_basis"]) == ("demo-dev", "metered")
        project = [t for t in record["tags"] if t.startswith("project:")]
        task = [t[len("task:"):] for t in record["tags"] if t.startswith("task:")]
        assert project == ["project:demo-app"] and len(task) == 1 and task[0] in plan_tasks


def test_the_figures_at_noon_on_the_run_day(demo, monkeypatch):
    moment = datetime(2026, 6, 15, 12, tzinfo=timezone.utc)
    run_ev_steps(demo, monkeypatch, moment)
    [plan] = _ev_json(moment)["plans"]
    # design (6) is all planned; build (10) is half way through its three days
    assert (plan["pv"], plan["cpi"], plan["spi"]) == ("11.000000", "0.769231", "0.545455")


def test_the_rebuilt_redacted_dashboard_shows_the_plan_and_no_plan_command(demo, monkeypatch):
    run_ev_steps(demo, monkeypatch, datetime(2026, 6, 15, 12, tzinfo=timezone.utc))
    text = (demo / "out" / "dashboard" / "data.js").read_text("utf-8")
    data = site.read_data_js(text)
    assert data["header"]["redact"] is True
    [plan] = data["ev"]["plans"]
    assert plan["status"] == "in_force" and Decimal(plan["ac"]["cost_usd"]) > 0
    assert Decimal(plan["pv"]) > 0 and Decimal(plan["ev"]) > 0
    # the names are tokens; no project of the kit is without a plan
    assert "demo-app" not in text and "demo-dev" not in text
    assert data["ev"]["no_plan"] == []
    assert "alr plan new" not in text


def test_the_page_prints_no_plan_command_in_a_redacted_build():
    """The page's no-plan block: the command and its hint only when the build is not
    redacted (a token names no project a plan can be issued for). Read as text: the
    page tests run it on node."""
    js = (ROOT / "alr_emit" / "dashboard" / "static" / "dashboard.js").read_text("utf-8")
    commands = re.search(r"(?ms)^  function evPlanCommands\(entry, redacted\) \{\n(.*?)^  \}", js)
    assert commands, "evPlanCommands takes whether the build is redacted"
    assert commands.group(1).lstrip().startswith("if (redacted) { return []; }")
    assert "var redacted = plainObject(doc.header).redact === true;" in js
    assert "commands: evPlanCommands(e, redacted)" in js
    screen = re.search(r"(?ms)^  function evScreen\(app, doc\) \{\n(.*?)^  \}", js).group(1)
    hint = screen.index("The command that would create one")
    assert screen.rfind("if (entry.commands.length) {", 0, hint) != -1
